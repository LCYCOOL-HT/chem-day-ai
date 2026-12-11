"""呼叫 LLM：依秘笈碼分流、重試、換模型、記錄 token 用量。

分流（.env 或 Render 環境變數）：
  老師碼 teacher_code → OpenAI（TEACHER_MODEL，預設 gpt-6-luna）；失敗時退回 Groq
  一般碼 normal_code  → Groq（gpt-oss-120b → gpt-oss-20b）

Groq 免費額度（2026-12 查）：120b、20b 各自每分鐘 8,000 token、每天 200,000 token。
gpt-6-luna 的限制（12/11 實測）：temperature 只能用預設值；在 chat completions 用工具時，
reasoning_effort 必須是 'none'。
"""
import json
import os
import re
import time
from pathlib import Path

import groq
import openai

HERE = Path(__file__).parent


def _load_env():
    """本機讀 server/.env；已存在的環境變數（例如 Render 上設定的）不覆蓋。"""
    f = HERE / '.env'
    if not f.exists():
        return
    for line in f.read_text(encoding='utf-8-sig').splitlines():
        if '=' not in line or line.strip().startswith('#'):
            continue
        k, _, v = line.partition('=')
        os.environ.setdefault(k.strip(), v.strip().strip('"\''))


_load_env()


def env(*names, default=''):
    for n in names:
        if os.environ.get(n):
            return os.environ[n]
    return default


# 公司網路會用自己的憑證檢查 HTTPS；本機設定 USE_SYSTEM_CERTS=1 時改用 Windows 的憑證庫（仍會驗證憑證）。
if env('USE_SYSTEM_CERTS') == '1':
    import truststore
    truststore.inject_into_ssl()

BIG = env('MODEL_BIG', default='openai/gpt-oss-120b')
SMALL = env('MODEL_SMALL', default='openai/gpt-oss-20b')
TEACHER_MODEL = env('TEACHER_MODEL', default='gpt-6-luna')

RATE_ERRORS = (groq.RateLimitError, openai.RateLimitError)
CONN_ERRORS = (groq.APIConnectionError, groq.APITimeoutError, openai.APIConnectionError, openai.APITimeoutError)
STATUS_ERRORS = (groq.APIStatusError, openai.APIStatusError)

_clients = {}


def client(provider):
    if provider not in _clients:
        if provider == 'openai':
            key = env('openai_api', 'OPENAI_API_KEY')
            if not key:
                raise LLMError('沒有設定 OpenAI 金鑰', 502)
            _clients[provider] = openai.OpenAI(api_key=key, timeout=45, max_retries=0)
        else:
            key = env('groq_api', 'GROQ_API_KEY')
            if not key:
                raise LLMError('沒有設定 Groq 金鑰', 502)
            _clients[provider] = groq.Groq(api_key=key, timeout=45, max_retries=0)
    return _clients[provider]


class LLMError(Exception):
    """所有模型都失敗；status 用來決定回給前端的狀態碼。"""

    def __init__(self, msg, status=502):
        super().__init__(msg)
        self.status = status


def chain(tier, purpose):
    """依秘笈碼等級與用途，回傳要依序嘗試的 [(provider, model)]。"""
    if tier == 'teacher':
        return [('openai', TEACHER_MODEL), ('groq', BIG), ('groq', SMALL)]
    if purpose == 'pick':
        return [('groq', SMALL), ('groq', BIG)]
    return [('groq', BIG), ('groq', SMALL)]


# 用量統計（記憶體內，重啟歸零；同時印在 log 裡）
STATS = {}


def _record(tier, purpose, usage):
    s = STATS.setdefault(f'{tier}/{purpose}', {'calls': 0, 'tokens': 0})
    s['calls'] += 1
    s['tokens'] += usage['total']


def _retry_after(err):
    try:
        return float(err.response.headers.get('retry-after', '0'))
    except Exception:
        return 0.0


def call(messages, models, *, json_mode=False, tools=None, max_tokens=1200, tag='', tier='normal', purpose=''):
    """依序嘗試 models（[(provider, model)]）；回傳 (message, usage dict)。"""
    last = None
    for provider, model in models:
        for attempt in range(2):
            try:
                kw = dict(model=model, messages=messages, max_completion_tokens=max_tokens)
                if provider == 'openai':
                    kw['reasoning_effort'] = 'none' if tools else 'low'
                else:
                    kw.update(temperature=0.3, reasoning_effort='low')
                if json_mode:
                    kw['response_format'] = {'type': 'json_object'}
                if tools:
                    kw['tools'] = tools
                    kw['tool_choice'] = 'auto'
                t0 = time.time()
                r = client(provider).chat.completions.create(**kw)
                u = r.usage
                usage = {'model': model, 'prompt': u.prompt_tokens, 'completion': u.completion_tokens,
                         'total': u.total_tokens, 'sec': round(time.time() - t0, 1)}
                _record(tier, purpose or tag, usage)
                print(f'[llm] {tier} {tag} {model} 輸入 {u.prompt_tokens} + 輸出 {u.completion_tokens} = {u.total_tokens} token，{usage["sec"]} 秒', flush=True)
                return r.choices[0].message, usage
            except RATE_ERRORS as e:
                wait = _retry_after(e)
                print(f'[llm] {tier} {tag} {model} 超過額度（429），retry-after={wait}', flush=True)
                last = LLMError('主任忙線中（超過額度），等一下再試', 429)
                if attempt == 0 and 0 < wait <= 8:
                    time.sleep(wait)
                    continue
                break
            except CONN_ERRORS as e:
                print(f'[llm] {tier} {tag} {model} 連線失敗：{e}', flush=True)
                last = LLMError('連不上 AI 服務', 502)
                break
            except STATUS_ERRORS as e:
                print(f'[llm] {tier} {tag} {model} 錯誤 {e.status_code}：{str(e)[:200]}', flush=True)
                last = LLMError('AI 服務回傳錯誤', 502)
                break
            except LLMError as e:          # 金鑰沒設定：換下一個
                print(f'[llm] {tier} {tag} {provider}：{e}', flush=True)
                last = e
                break
    raise last or LLMError('AI 服務失敗', 502)


def parse_json(text):
    """解析模型回的 JSON；外面包了說明文字或 ``` 時也盡量取出來。"""
    if not text:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        m = re.search(r'\{.*\}', text, re.S)
        if m:
            try:
                return json.loads(m.group(0))
            except json.JSONDecodeError:
                return None
    return None
