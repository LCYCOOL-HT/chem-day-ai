"""化工人的一天：後端（Flask）。

GET  /health       叫醒伺服器（Render 免費版閒置會休眠）
POST /api/verify   檢查秘笈碼：{"code": "..."} → {"ok": true, "tier": "teacher" | "normal"}
POST /api/chat     阿安主任（RAG），需要秘笈碼
POST /api/agent    天神模式（Agent），需要秘笈碼

秘笈碼放在請求標頭 X-Access-Code（或 JSON 的 code 欄位）。沒有碼或碼錯就不呼叫任何 LLM。
  老師碼 teacher_code → OpenAI；一般碼 normal_code → Groq（見 llm.py）

本機：python app.py（讀 server/.env）
Render：gunicorn app:app --timeout 120（金鑰與秘笈碼設在 Environment）
"""
import hmac
import os
import time
from collections import defaultdict, deque

from flask import Flask, jsonify, request
from flask_cors import CORS

import llm  # 先載入：會讀 .env
import agent
import rag

app = Flask(__name__)
app.json.ensure_ascii = False

# 只接受遊戲網址的瀏覽器請求；本機測試時也允許 localhost。
# 注意：CORS 只擋「別的網站在瀏覽器裡呼叫」，擋不住直接打 API 的程式，真正的門是秘笈碼。
ORIGINS = [o.strip() for o in llm.env('ALLOWED_ORIGIN', default='https://lcycool-ht.github.io').split(',') if o.strip()]
ORIGINS += [r'http://localhost(:\d+)?', r'http://127\.0\.0\.1(:\d+)?']
CORS(app, resources={r'/(api/.*|health)': {'origins': ORIGINS, 'allow_headers': ['Content-Type', 'X-Access-Code']}})

TIER_LABEL = {'teacher': '老師', 'normal': '一般'}


def _ip():
    return (request.headers.get('X-Forwarded-For') or request.remote_addr or '').split(',')[0].strip()


# ---------------------------------------------------------------- 秘笈碼
def _codes():
    return [(llm.env('teacher_code', 'TEACHER_CODE'), 'teacher'), (llm.env('normal_code', 'NORMAL_CODE'), 'normal')]


def tier_of(code):
    code = (code or '').strip()
    if not code:
        return None
    for secret, tier in _codes():
        if secret and hmac.compare_digest(code.encode('utf-8'), secret.encode('utf-8')):
            return tier
    return None


# 防猜碼：同一個 IP 10 分鐘內錯 10 次，之後的錯碼直接擋（正確的碼不受影響）
FAIL_MAX, FAIL_WINDOW = 10, 600
_fails = defaultdict(deque)


def _locked_out(ip):
    q, now = _fails[ip], time.time()
    while q and now - q[0] > FAIL_WINDOW:
        q.popleft()
    return len(q) >= FAIL_MAX


def _check_code(code):
    """回傳 (tier, 錯誤回應)；碼對時錯誤回應為 None。"""
    # 正確的碼一律放行：學校網路很多人共用同一個 IP，不能因為別人亂猜就把老師也鎖住。
    # 碼夠長，猜不到；鎖定只用來擋同一個 IP 一直試錯的碼。
    tier = tier_of(code)
    if tier:
        return tier, None
    ip = _ip()
    if _locked_out(ip):
        return None, _err('秘笈碼錯太多次了，10 分鐘後再試。', 429, locked=True)
    if code:
        _fails[ip].append(time.time())
    return None, _err('需要正確的秘笈碼才能使用這個功能。', 403, locked=True)


def _code_from_request(data):
    return request.headers.get('X-Access-Code') or str(data.get('code') or '')


# ---------------------------------------------------------------- 每分鐘次數（預設關閉；要開就設 RATE_PER_MIN）
RATE = int(llm.env('RATE_PER_MIN', default='0'))
_hits = defaultdict(deque)


def _too_fast():
    if RATE <= 0:
        return False
    q, now = _hits[_ip()], time.time()
    while q and now - q[0] > 60:
        q.popleft()
    if len(q) >= RATE:
        return True
    q.append(now)
    return False


def _err(msg, status, **extra):
    return jsonify({'error': msg, **extra}), status


# ---------------------------------------------------------------- API
@app.get('/health')
def health():
    return jsonify({'ok': True, 'pages': len(rag.PAGES)})


@app.post('/api/verify')
def verify():
    data = request.get_json(silent=True) or {}
    tier, bad = _check_code(_code_from_request(data))
    if bad:
        return bad
    print(f'[auth] {TIER_LABEL[tier]}碼 驗證成功', flush=True)
    return jsonify({'ok': True, 'tier': tier, 'label': TIER_LABEL[tier]})


@app.post('/api/chat')
def chat():
    data = request.get_json(silent=True) or {}
    tier, bad = _check_code(_code_from_request(data))
    if bad:
        return bad
    if _too_fast():
        return _err('問太快了，主任喘口氣，等一下再問喔。', 429)
    q = str(data.get('question') or '').strip()
    if not q:
        return _err('請輸入問題', 400)
    if len(q) > 200:
        return _err('問題請在 200 字以內', 400)
    ctx = data.get('context') if isinstance(data.get('context'), dict) else None
    if ctx:
        ctx = {k: str(v)[:100] for k, v in ctx.items() if k in ('event', 'event_title', 'step', 'choice', 'zone')}
    history = data.get('history') if isinstance(data.get('history'), list) else None
    if history:
        history = [{'q': str(h.get('q', ''))[:200], 'a': str(h.get('a', ''))[:300]} for h in history[-3:] if isinstance(h, dict)]
    try:
        r = rag.ask(q, ctx, history, tier=tier)
    except llm.LLMError as e:
        return _err(str(e), e.status)
    print(f'[chat] {TIER_LABEL[tier]}碼 cached={r.get("cached")} found={r.get("found")}', flush=True)
    if not llm.env('DEBUG'):
        for k in ('candidates', 'scores', 'usage'):
            r.pop(k, None)
    return jsonify(r)


@app.post('/api/agent')
def god():
    data = request.get_json(silent=True) or {}
    tier, bad = _check_code(_code_from_request(data))
    if bad:
        return bad
    if _too_fast():
        return _err('神明在忙，等一下再許願喔。', 429)
    w = str(data.get('wish') or '').strip()
    if not w:
        return _err('請輸入願望', 400)
    if len(w) > 100:
        return _err('願望請在 100 字以內', 400)
    try:
        r = agent.wish(w, fresh=bool(data.get('fresh')), tier=tier)
    except llm.LLMError as e:
        return _err(str(e), e.status)
    print(f'[agent] {TIER_LABEL[tier]}碼 cached={r.get("cached")} rounds={r.get("rounds")}', flush=True)
    if not llm.env('DEBUG'):
        r.pop('usage', None)
    return jsonify(r)


@app.get('/api/stats')
def stats():
    """用量統計（重啟歸零）；只有老師碼看得到。"""
    tier, bad = _check_code(request.headers.get('X-Access-Code', ''))
    if bad:
        return bad
    if tier != 'teacher':
        return _err('只有老師碼可以看', 403)
    return jsonify(llm.STATS)


if __name__ == '__main__':
    app.run(host='127.0.0.1', port=int(llm.env('PORT', default='5000')), debug=False)
