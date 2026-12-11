"""阿安主任：LLM Wiki 做法的 RAG。

流程（規格書 6.3、4.3.1）：
  1. 關鍵字比對：用每頁的標題、別名、目錄說明，篩出最多 10 個候選頁（不花 token）
  2. 小模型挑頁：把候選頁清單交給 gpt-oss-20b，挑最多 3 頁
  3. 只取相關段落：頁面依標題切段，挑和問題最相關的段落，總量約 2,500 字；「依據」段一定附上
  4. 大模型回答：gpt-oss-120b 只根據這些段落回答，附出處
  5. 檢查出處：只保留真的讀過的頁面
免費額度每分鐘只有 8,000 token，所以第 1、3 步是為了省 token。
"""
import hashlib
import json
import os
import re
import threading
from pathlib import Path

import llm

HERE = Path(__file__).parent
WIKI = HERE / 'wiki'
CACHE_FILE = HERE / 'cache' / 'answers.json'
SKIP = {'index.md', 'AGENTS.md', 'log.md'}
NOT_FOUND = '這個我手邊的資料沒有寫，要問你們廠的工安單位喔。'
BUDGET = 2500        # 送給回答模型的參考內容總字數
BASIS_MAX = 600      # 每頁「依據」段落最多字數
N_CANDIDATES = 10
MAX_PAGES = 3

PROMPT_PICK = (HERE / 'prompts' / 'chat_pick.md').read_text(encoding='utf-8')
PROMPT_ANSWER = (HERE / 'prompts' / 'chat_answer.md').read_text(encoding='utf-8')


# ---------------------------------------------------------------- 讀 wiki
def _frontmatter(text):
    m = re.match(r'^---\n(.*?)\n---\n', text, re.S)
    meta = {}
    if not m:
        return meta, text
    for line in m.group(1).split('\n'):
        k = re.match(r'^(\w+): (.*)$', line)
        if not k:
            continue
        v = k.group(2).strip()
        if v.startswith('[') and v.endswith(']'):
            v = [x.strip() for x in v[1:-1].split(',') if x.strip()]
        meta[k.group(1)] = v
    return meta, text[m.end():]


def _clean(md):
    md = re.sub(r'\[([^\]]+)\]\([^)]*\)', r'\1', md)          # 連結只留文字
    lines = [l for l in md.split('\n') if not l.startswith('🏠') and l.strip() not in ('---',) and '🏠' not in l]
    return '\n'.join(lines)


def _sections(body):
    """依 ## / ### 標題切段；回傳 [(標題, 內容)]，第一段標題為 ''。"""
    out, head, buf = [], '', []
    for line in body.split('\n'):
        if re.match(r'^#{2,3} ', line):
            out.append((head, '\n'.join(buf).strip()))
            head, buf = line.lstrip('#').strip(), []
        else:
            buf.append(line)
    out.append((head, '\n'.join(buf).strip()))
    return [(h, t) for h, t in out if h or t]


def _bigrams(s):
    s = re.sub(r'[\s\W_]+', '', s.lower())
    return {s[i:i + 2] for i in range(len(s) - 1)}


class Page:
    def __init__(self, path):
        raw = (WIKI / path).read_text(encoding='utf-8')
        meta, body = _frontmatter(raw)
        self.path = path
        self.title = meta.get('title', Path(path).stem)
        self.type = meta.get('type', '')
        self.game_id = meta.get('game_id', '')
        self.aliases = meta.get('aliases', []) if isinstance(meta.get('aliases'), list) else []
        body = _clean(body)
        body = body.split('\n## 相關知識卡')[0]
        self.sections = _sections(body)
        self.desc = ''
        self.events = meta.get('events', []) if isinstance(meta.get('events'), list) else []


def load_wiki():
    pages = {}
    for f in sorted(WIKI.rglob('*.md')):
        rel = f.relative_to(WIKI).as_posix()
        if rel in SKIP:
            continue
        pages[rel] = Page(rel)
    index = (WIKI / 'index.md').read_text(encoding='utf-8')
    for m in re.finditer(r'^- \[(.+?)\]\((.+?)\) — (.*)$', index, re.M):
        if m.group(2) in pages:
            pages[m.group(2)].desc = m.group(3).strip()
    for p in pages.values():
        p.keys = _bigrams(p.title + ''.join(p.aliases) + p.desc)
    return pages


PAGES = load_wiki()


# ---------------------------------------------------------------- 1. 關鍵字篩選
def _context_text(ctx):
    if not ctx:
        return ''
    return ' '.join(str(ctx.get(k, '')) for k in ('event_title', 'step', 'choice') if ctx.get(k))


def candidates(question, ctx=None):
    q = question + ' ' + _context_text(ctx)
    qb = _bigrams(q)
    ev = (ctx or {}).get('event')
    scored = []
    for p in PAGES.values():
        s = 0.0
        if p.title.replace(' ', '') in q.replace(' ', ''):
            s += 5
        for a in p.aliases:
            if len(a) >= 2 and a.lower() in q.lower():
                s += 3 if len(a) >= 3 else 2
        if ev and p.game_id == ev and p.type == '事件':
            s += 4
        s += min(4, 0.5 * len(qb & p.keys))
        if s > 0:
            scored.append((s, p))
    scored.sort(key=lambda x: -x[0])
    return [p for s, p in scored[:N_CANDIDATES]], [round(s, 1) for s, p in scored[:N_CANDIDATES]]


# ---------------------------------------------------------------- 2. 小模型挑頁
def pick(question, ctx, cands, tier='normal'):
    lines = [f'{i + 1}｜{p.title}｜{p.desc}' for i, p in enumerate(cands)]
    user = f'學員的問題：{question}\n遊戲情境：{_context_text(ctx) or "（無）"}\n\n候選頁面：\n' + '\n'.join(lines)
    msg, usage = llm.call([{'role': 'system', 'content': PROMPT_PICK}, {'role': 'user', 'content': user}],
                          llm.chain(tier, 'pick'), json_mode=True, max_tokens=500, tag='挑頁', tier=tier, purpose='chat')
    data = llm.parse_json(msg.content) or {}
    nums = [n for n in data.get('pages', []) if isinstance(n, int) and 1 <= n <= len(cands)]
    seen, out = set(), []
    for n in nums:
        if n not in seen:
            seen.add(n)
            out.append(cands[n - 1])
    out = out[:MAX_PAGES]
    # 只挑到知識卡時，補上這張卡所屬、而且也在候選清單裡的事件頁（步驟寫在事件頁）
    if out and len(out) < MAX_PAGES and all(p.type == '知識卡' for p in out):
        titles = {t for p in out for t in p.events}
        extra = next((c for c in cands if c.type == '事件' and c.title in titles and c not in out), None)
        if extra:
            out.append(extra)
    return out, usage


# ---------------------------------------------------------------- 3. 取相關段落
def excerpt(question, ctx, pages):
    qb = _bigrams(question + ' ' + _context_text(ctx))
    step = (ctx or {}).get('step', '')
    fixed, optional = [], []
    for rank, p in enumerate(pages):
        for i, (h, t) in enumerate(p.sections):
            text = (f'## {h}\n' if h else '') + t
            if i == 0:                       # 頁首：標題與核心觀念
                fixed.append((rank, i, text[:250]))
            elif h == '依據':
                fixed.append((rank, i, text[:BASIS_MAX]))
            else:
                score = len(qb & _bigrams(h + t)) / (1 + len(t) / 400) + (6 if step and step[:8] in text else 0) - rank * 0.5
                optional.append((score, rank, i, text))
    used = sum(len(t) for _, _, t in fixed)
    chosen = list(fixed)
    for score, rank, i, text in sorted(optional, key=lambda x: -x[0]):
        if used + len(text) > BUDGET:
            if used < BUDGET * 0.6 and len(text) > 600:   # 長段落截斷後放入
                text = text[:BUDGET - used] + '…'
            else:
                continue
        chosen.append((rank, i, text))
        used += len(text)
    out = []
    for rank, p in enumerate(pages):
        parts = [t for r, i, t in sorted(chosen, key=lambda x: x[1]) if r == rank]
        out.append(f'[{rank + 1}] {p.title}（{p.path}）\n' + '\n\n'.join(parts))
    return '\n\n====\n\n'.join(out), used


# ---------------------------------------------------------------- 4. 回答
def answer(question, ctx, pages, history, tier='normal'):
    ref, chars = excerpt(question, ctx, pages)
    hist = '\n'.join(f'學員：{h.get("q", "")}\n主任：{h.get("a", "")}' for h in (history or [])[-3:])
    user = (f'【學員的問題】{question}\n'
            f'【遊戲情境】{_context_text(ctx) or "（無）"}\n'
            + (f'【之前的對話】\n{hist}\n' if hist else '')
            + f'【參考頁面】\n{ref}')
    msg, usage = llm.call([{'role': 'system', 'content': PROMPT_ANSWER}, {'role': 'user', 'content': user}],
                          llm.chain(tier, 'answer'), json_mode=True, max_tokens=1200, tag='回答', tier=tier, purpose='chat')
    data = llm.parse_json(msg.content) or {}
    usage['ref_chars'] = chars
    return data, usage


# ---------------------------------------------------------------- 快取
_lock = threading.Lock()
try:
    _cache = json.loads(CACHE_FILE.read_text(encoding='utf-8'))
except Exception:
    _cache = {}


# wiki 或指示文字改了，舊答案就失效
_h = hashlib.sha1()
for _f in sorted(list(WIKI.rglob('*.md')) + list((HERE / 'prompts').glob('chat_*.md'))):
    _h.update(_f.read_bytes())
VERSION = _h.hexdigest()[:8]


def _key(question, ctx):
    norm = re.sub(r'[\s？?！!。，,]', '', question)
    c = ctx or {}
    return VERSION + ':' + hashlib.sha1(f'{norm}|{c.get("event", "")}|{c.get("step", "")}|{c.get("choice", "")}'.encode('utf-8')).hexdigest()[:16]


def _save_cache():
    CACHE_FILE.parent.mkdir(exist_ok=True)
    tmp = CACHE_FILE.with_suffix('.tmp')
    tmp.write_text(json.dumps(_cache, ensure_ascii=False, indent=1), encoding='utf-8')
    tmp.replace(CACHE_FILE)


_GUIDE_WORDS = ('消防署', '健保署', '健康保險署', 'AHA', '紅十字', '消防法', '高壓氣體', '起重升降', '管理辦法')


def _clean_cite(c):
    """出處只保留：法規條號、官方來源、「公司常見做法」；模型填的段落文字一律清掉。"""
    c = str(c or '').strip()
    if '§' in c and len(c) <= 40:
        return c
    if c in ('公司常見做法', '設備知識', '官方指引') or (len(c) <= 30 and any(w in c for w in _GUIDE_WORDS)):
        return c
    return ''


# ---------------------------------------------------------------- 對外
def ask(question, ctx=None, history=None, use_cache=True, tier='normal'):
    use_cache = use_cache and not history and os.environ.get('CACHE_OFF') != '1'
    key = _key(question, ctx)
    if use_cache and key in _cache:
        return dict(_cache[key], cached=True)

    usage = []
    cands, scores = candidates(question, ctx)
    result = {'answer': NOT_FOUND, 'found': False, 'sources': [], 'pages_read': [], 'cached': False,
              'candidates': [p.path for p in cands], 'scores': scores}
    if not cands:                       # 一個關鍵字都沒對到：不花 token，直接回答查不到
        result['usage'] = usage
        return result

    pages, u = pick(question, ctx, cands, tier)
    usage.append(u)
    if not pages:
        result['usage'] = usage
        return result

    data, u = answer(question, ctx, pages, history, tier)
    usage.append(u)
    result['pages_read'] = [p.path for p in pages]
    text = str(data.get('answer') or '').strip()
    found = bool(data.get('found')) and bool(text) and NOT_FOUND not in text
    if found:
        srcs, seen = [], set()
        for s in data.get('sources') or []:
            n = s.get('page') if isinstance(s, dict) else None
            if isinstance(n, int) and 1 <= n <= len(pages) and n not in seen:
                seen.add(n)
                p = pages[n - 1]
                srcs.append({'title': p.title, 'path': p.path, 'cite': _clean_cite(s.get('cite'))})
        if not srcs:
            srcs = [{'title': pages[0].title, 'path': pages[0].path, 'cite': ''}]
        result.update(answer=text, found=True, sources=srcs)
    result['usage'] = usage

    if use_cache:
        with _lock:
            _cache[key] = {k: v for k, v in result.items() if k not in ('usage', 'cached')} | {'question': question}
            _save_cache()
    return result
