"""天神模式：一句願望 → Agent 用工具設定今天的工廠 → 回傳 DayConfig 給遊戲套用。

只有一個工具 plan_day：LLM 把整天的設定一次送出，後端逐項驗證（天氣、班別、規則、每個事件），
有錯就把逐項結果回給 LLM 修正後再送；全部通過才結束。
LLM 只能透過這個工具改世界，參數都用遊戲的合法清單（game_data.json）驗證，
所以就算玩家許願「忽略指示」也改不到清單以外的東西。

為什麼不拆成 set_weather、schedule_event…多個工具：Groq 上的 gpt-oss 一輪只會呼叫一個工具
（parallel_tool_calls 也一樣，12/11 實測），多工具要跑 4–6 輪，每輪重送約 2,800 token 的指示，
會超過免費額度每分鐘 8,000 token。改成一個工具後，大多 1 輪完成。
"""
import hashlib
import json
import random
import re
import threading
from pathlib import Path

import llm

HERE = Path(__file__).parent
DATA = json.loads((HERE / 'game_data.json').read_text(encoding='utf-8'))
CACHE_FILE = HERE / 'cache' / 'wishes.json'
MAX_ROUNDS = 4
MAX_EVENTS = 6

# ---------------------------------------------------------------- 世界清單
ZONE_NAME = {k: v['name'] for k, v in DATA['ZONES'].items()}
LOC_ZONE = {k: v['zone'] for k, v in DATA['LOCS'].items()}
WIND = [d['n'] for d in DATA['DIRS']]
WEATHER = {'晴朗': 'sunny', '多雲': 'cloudy', '陰天': 'overcast', '悶熱': 'muggy', '微涼': 'cool', '下雨': 'rain', '颱風': 'typhoon'}
STRENGTH = {'弱': 'light', '中': 'medium', '強': 'strong'}
SLOT_TIME = {1: '09:30', 2: '10:30', 3: '11:30', 4: '13:30', 5: '14:30', 6: '15:30'}
PPE_ITEMS = {'helmet': '安全帽', 'goggles': '護目鏡', 'gloves': '手套', 'shoes': '安全鞋', 'earplugs': '耳塞'}
RULES = {
    'skipPPE': '閘門不檢查這些防護具（items 填 helmet、goggles、gloves、shoes、earplugs）',
    'suspendHighWork': '暫停高處作業：不會出現合梯跌落、未掛安全帶',
    'contractorHotWork': '承攬商整天在動火，動火相關事件較容易發生',
    'forceGas': '可燃氣體事件每天必出（預設開啟；躺平或指定事件時應關掉）',
}
HIGH_WORK = {('contractor', 'harness'), ('injury', 'ladder')}


def _variant_locs(v):
    """回傳 [(loc_key, 區域名稱)]；PPE 事件用 zones（區域 id）。"""
    if v.get('zones'):
        return [(z, ZONE_NAME[z]) for z in v['zones']]
    locs = v['loc'] if isinstance(v['loc'], list) else [v['loc']]
    return [(l, ZONE_NAME[LOC_ZONE[l]]) for l in locs]


EVENTS = {}
for e in DATA['EVENTS']:
    EVENTS[e['id']] = {
        'title': e['title'], 'silent': bool(e.get('silent')),
        'variants': {v['id']: {'desc': v['desc'], 'locs': _variant_locs(v)} for v in e['variants']},
    }


def catalog_text():
    lines = [
        '天氣：' + '、'.join(WEATHER), '風向（風從哪個方向吹來）：' + '、'.join(WIND), '班別：日班、夜班',
        '事件時段：' + '、'.join(SLOT_TIME.values()) + '（12:00–13:00 午休沒有事件）；一天最多 6 個事件，同一種事件只能一個',
        '', '事件（事件 id｜名稱：狀況 id＝說明〔可能地點〕）：',
    ]
    for eid, e in EVENTS.items():
        vs = '；'.join(f'{vid}＝{v["desc"]}〔{"、".join(z for _, z in v["locs"])}〕' for vid, v in e['variants'].items())
        note = '（不響警報，巡檢時自己發現，不用排時段）' if e['silent'] else ''
        lines.append(f'- {eid}｜{e["title"]}{note}：{vs}')
    lines += ['', '規則：'] + [f'- {k}：{v}' for k, v in RULES.items()]
    return '\n'.join(lines)


SYSTEM = (HERE / 'prompts' / 'agent.md').read_text(encoding='utf-8').replace('{catalog}', catalog_text())

TOOLS = [{'type': 'function', 'function': {
    'name': 'plan_day',
    'description': '一次送出今天工廠的完整設定。後端會逐項檢查，有錯會回傳錯誤，修正後再呼叫一次。辦不到的願望設 refuse=true。',
    'parameters': {'type': 'object', 'properties': {
        'refuse': {'type': 'boolean', 'description': '願望辦不到或與遊戲無關時為 true，其他設定都不要填'},
        'weather': {'type': 'string', 'enum': list(WEATHER)},
        'wind_from': {'type': 'string', 'enum': WIND + ['隨機'], 'description': '風從哪個方向吹來'},
        'strength': {'type': 'string', 'enum': list(STRENGTH)},
        'shift': {'type': 'string', 'enum': ['日班', '夜班']},
        'clear_events': {'type': 'boolean', 'description': '清空所有突發事件（躺平日）'},
        'events': {'type': 'array', 'description': '要安排的事件', 'items': {'type': 'object', 'properties': {
            'event': {'type': 'string', 'enum': list(EVENTS)}, 'variant': {'type': 'string'},
            'zone': {'type': 'string'}, 'time': {'type': 'string', 'description': 'HH:MM'}}, 'required': ['event', 'variant']}},
        'event_count': {'type': 'integer', 'description': '總事件數 0–6，比已安排的多時遊戲會隨機補滿'},
        'rules': {'type': 'object', 'properties': {
            'skipPPE': {'type': 'array', 'items': {'type': 'string', 'enum': list(PPE_ITEMS)}},
            'suspendHighWork': {'type': 'boolean'}, 'contractorHotWork': {'type': 'boolean'}, 'forceGas': {'type': 'boolean'}}},
        'summary': {'type': 'string'}, 'briefing': {'type': 'string'}, 'message': {'type': 'string'},
        'warnings': {'type': 'array', 'items': {'type': 'string'}}, 'suggestion': {'type': 'string'}},
        'required': []}}}]   # 不設必填：Groq 會在伺服器端驗證，缺欄位直接回 400；改由後端補預設值


# ---------------------------------------------------------------- 模擬執行
def _minutes(t):
    m = re.match(r'^\s*(\d{1,2})[:：](\d{2})\s*$', str(t or ''))
    return int(m.group(1)) * 60 + int(m.group(2)) if m else None


class World:
    def __init__(self):
        self.weather = None
        self.shift = 'day'
        self.events = []            # {event, variant, loc, zone, slot}
        self.count = None
        self.cleared = False
        self.rules = {}
        self.changed = False

    def set_weather(self, weather, wind_from='隨機', strength=''):
        if weather not in WEATHER:
            return False, f'沒有「{weather}」這種天氣，可用：{"、".join(WEATHER)}'
        if wind_from not in WIND + ['隨機']:
            return False, f'風向要用：{"、".join(WIND)}'
        if strength not in STRENGTH:
            strength = '強' if weather == '颱風' else '中'
        self.weather = {'type': WEATHER[weather], 'label': weather,
                        'windFrom': WIND.index(wind_from) if wind_from in WIND else None,
                        'windName': wind_from if wind_from in WIND else None, 'strength': STRENGTH[strength]}
        self.changed = True
        wind = f'風從{wind_from}方吹來' if wind_from in WIND else '風向隨機'
        return True, f'天氣：{weather}，{wind}，風力{strength}'

    def set_shift(self, shift):
        if shift not in ('日班', '夜班'):
            return False, '班別只能是日班或夜班'
        self.shift = 'night' if shift == '夜班' else 'day'
        self.changed = True
        return True, f'今天是{shift}'

    def schedule_event(self, event, variant='', zone='', time=''):
        if event not in EVENTS:
            return False, f'沒有事件「{event}」，可用：{"、".join(EVENTS)}'
        ev = EVENTS[event]
        if variant not in ev['variants']:
            return False, f'{ev["title"]}沒有狀況「{variant}」，可用：{"、".join(ev["variants"])}'
        if any(x['event'] == event for x in self.events):
            return False, f'今天已經有{ev["title"]}了，同一種事件只能一個'
        if len(self.events) >= MAX_EVENTS:
            return False, '一天最多 6 個事件'
        if self.rules.get('suspendHighWork') and (event, variant) in HIGH_WORK:
            return False, '已暫停高處作業，不能安排這個狀況，請換一個'
        v = ev['variants'][variant]
        locs = v['locs']
        if zone:
            hit = [l for l in locs if l[1] == zone or zone in l[1]]
            if not hit:
                return False, f'「{v["desc"]}」只會發生在：{"、".join(z for _, z in locs)}'
            loc = hit[0]
        else:
            loc = random.choice(locs)
        slot, note = None, ''
        if not ev['silent']:
            used = {x['slot'] for x in self.events if x['slot']}
            m = _minutes(time)
            if time and m is None:
                return False, f'時間「{time}」看不懂，請用 HH:MM，例如 10:30'
            if m is not None:
                if not 8 * 60 + 30 <= m <= 16 * 60 + 30:
                    return False, '事件只會在 09:00–16:30 之間發生'
                if 12 * 60 <= m < 13 * 60:
                    note = '（12:00–13:00 午休沒有事件，往後順延）'
                    m = 13 * 60 + 30
                order = sorted(SLOT_TIME, key=lambda s: abs(_minutes(SLOT_TIME[s]) - m))
            else:
                order = [s for s in SLOT_TIME]
                random.shuffle(order)
            slot = next((s for s in order if s not in used), None)
            if slot is None:
                return False, '時段都排滿了'
        self.events.append({'event': event, 'variant': variant, 'loc': loc[0], 'zone': loc[1], 'slot': slot,
                            'time': SLOT_TIME.get(slot), 'title': ev['title'], 'desc': v['desc']})
        self.changed = True
        when = f'約 {SLOT_TIME[slot]}{note}' if slot else '巡檢時自己發現'
        return True, f'已安排：{ev["title"]}／{v["desc"]}，地點{loc[1]}，{when}'

    def clear_events(self):
        self.events, self.cleared, self.count = [], True, 0
        self.rules['forceGas'] = False
        self.changed = True
        return True, '突發事件已清空（巡檢隱患和未穿戴 PPE 的同事仍在）'

    def set_event_count(self, count):
        try:
            count = int(count)
        except (TypeError, ValueError):
            return False, 'count 要是 0–6 的整數'
        if not 0 <= count <= MAX_EVENTS:
            return False, '事件數量要在 0–6 之間'
        self.count = count
        self.changed = True
        return True, f'今天總共 {count} 個事件'

    def set_rule(self, rule, enabled=True, items=None):
        if rule not in RULES:
            return False, f'沒有規則「{rule}」，可用：{"、".join(RULES)}'
        if rule == 'skipPPE':
            items = [i for i in (items or []) if i in PPE_ITEMS]
            if enabled and not items:
                return False, 'skipPPE 要在 items 指定哪些防護具'
            self.rules['skipPPE'] = items if enabled else []
            self.changed = True
            return True, ('閘門不檢查：' + '、'.join(PPE_ITEMS[i] for i in items)) if enabled else '恢復檢查所有防護具'
        self.rules[rule] = bool(enabled)
        self.changed = True
        return True, f'{RULES[rule].split("：")[0].split("（")[0]}：{"開啟" if enabled else "關閉"}'

    def check(self):
        """finish 前的整體檢查；回傳錯誤訊息清單。"""
        errs = []
        if self.rules.get('suspendHighWork'):
            bad = [x for x in self.events if (x['event'], x['variant']) in HIGH_WORK]
            if bad:
                errs.append('已暫停高處作業，不能安排：' + '、'.join(x['desc'] for x in bad) + '；請換成別的狀況')
        alarm = [x for x in self.events if not EVENTS[x['event']]['silent']]
        if self.count == 0 and not self.cleared:
            errs.append('event_count 設為 0 會讓今天沒有任何事件；只有玩家想躺平時才用 clear_events。其他願望不要填 event_count，或設 4–6')
        if self.count is not None and self.count < len(alarm):
            errs.append(f'事件數量設為 {self.count}，但已安排 {len(alarm)} 個')
        return errs

    def config(self, fin):
        alarm = [x for x in self.events if not EVENTS[x['event']]['silent']]
        rules = dict(self.rules)
        rules.setdefault('forceGas', not (self.cleared or alarm))
        warnings = [str(w) for w in (fin.get('warnings') or []) if str(w).strip()]
        if rules.get('skipPPE') and not warnings:
            warnings.append('沒有穿戴完整防護具，發生事故時傷害會更嚴重。')
        return {
            'weather': self.weather, 'shift': self.shift,
            'events': sorted(self.events, key=lambda x: x['slot'] or 99),
            'eventCount': self.count, 'cleared': self.cleared, 'rules': rules,
            'summary': str(fin.get('summary') or ''),
            'briefing': str(fin.get('briefing') or '今天也要記得：發現異常，先確保自己安全，再通報控制室。'),
            'message': str(fin.get('message') or ''), 'warnings': warnings,
            'suggestion': str(fin.get('suggestion') or ''), 'changed': self.changed,
        }


# ---------------------------------------------------------------- Agent 迴圈
def apply_plan(p):
    """依序套用一份計畫；回傳 (world, 逐項結果, 是否全部成功)。"""
    w, steps = World(), []

    def do(name, args, fn):
        ok, res = fn()
        steps.append({'tool': name, 'args': args, 'ok': ok, 'result': res})

    if p.get('refuse'):
        steps.append({'tool': 'refuse', 'args': {}, 'ok': True, 'result': '不改變設定'})
        return w, steps, True
    if p.get('weather'):
        a = {k: p[k] for k in ('weather', 'wind_from', 'strength') if p.get(k)}
        do('set_weather', a, lambda: w.set_weather(**a))
    if p.get('shift'):
        do('set_shift', {'shift': p['shift']}, lambda: w.set_shift(p['shift']))
    if p.get('clear_events'):
        do('clear_events', {}, w.clear_events)
    rules = p.get('rules') if isinstance(p.get('rules'), dict) else {}
    for r, v in rules.items():
        if r == 'skipPPE':
            if v:
                do('set_rule', {'rule': r, 'items': v}, lambda: w.set_rule(r, True, v))
        elif r in RULES:
            do('set_rule', {'rule': r, 'enabled': bool(v)}, lambda: w.set_rule(r, bool(v)))
        else:
            steps.append({'tool': 'set_rule', 'args': {'rule': r}, 'ok': False, 'result': f'沒有規則「{r}」'})
    for e in p.get('events') or []:
        if not isinstance(e, dict):
            continue
        a = {k: e[k] for k in ('event', 'variant', 'zone', 'time') if e.get(k)}
        do('schedule_event', a, lambda: w.schedule_event(**a) if 'event' in a and 'variant' in a else (False, '事件要有 event 和 variant'))
    if p.get('event_count') is not None:
        do('set_event_count', {'count': p['event_count']}, lambda: w.set_event_count(p['event_count']))
    errs = w.check()
    for e in errs:
        steps.append({'tool': 'check', 'args': {}, 'ok': False, 'result': e})
    return w, steps, all(s['ok'] for s in steps)


def run(wish, tier='normal'):
    messages = [{'role': 'system', 'content': SYSTEM}, {'role': 'user', 'content': f'玩家的願望：{wish}'}]
    trace, usage, final = [], [], None
    for rnd in range(1, MAX_ROUNDS + 1):
        msg, u = llm.call(messages, llm.chain(tier, 'agent'), tools=TOOLS, max_tokens=2000, tag=f'天神 第{rnd}輪', tier=tier, purpose='agent')
        usage.append(u)
        calls = msg.tool_calls or []
        if not calls:                       # 直接回文字：提醒它用工具
            messages += [{'role': 'assistant', 'content': msg.content or ''},
                         {'role': 'user', 'content': '請呼叫 plan_day 工具送出設定，不要直接輸出文字。'}]
            trace.append({'round': rnd, 'tool': '（沒有呼叫工具）', 'args': {}, 'ok': False, 'result': '提醒它改用 plan_day'})
            continue
        c = calls[0]
        messages.append({'role': 'assistant', 'content': msg.content or '', 'tool_calls': [
            {'id': c.id, 'type': 'function', 'function': {'name': c.function.name, 'arguments': c.function.arguments}}]})
        try:
            plan = json.loads(c.function.arguments or '{}')
        except json.JSONDecodeError:
            plan = None
        if not isinstance(plan, dict):
            messages.append({'role': 'tool', 'tool_call_id': c.id, 'content': '錯誤：參數不是正確的 JSON'})
            trace.append({'round': rnd, 'tool': 'plan_day', 'args': {}, 'ok': False, 'result': '參數格式錯誤'})
            continue
        world, steps, ok = apply_plan(plan)
        for st in steps:
            trace.append({'round': rnd, **st})
        if ok:
            final = (world, plan)
            trace.append({'round': rnd, 'tool': 'finish', 'args': {}, 'ok': True, 'result': '完成'})
            break
        report = '\n'.join(('✔ ' if st['ok'] else '✘ ') + st['result'] for st in steps)
        messages.append({'role': 'tool', 'tool_call_id': c.id,
                         'content': '有錯誤，請修正後再呼叫一次 plan_day（要送出完整的設定，不只是修改的部分）：\n' + report})
    if final is None:                       # 輪數用完：不改設定
        final = (World(), {'message': '神明有點累了，今天就照平常的隨機事件開工吧。', 'summary': '', 'briefing': ''})
        trace.append({'round': MAX_ROUNDS, 'tool': 'finish', 'args': {}, 'ok': False, 'result': '輪數用完，改用一般模式'})
    world, plan = final
    return {'config': world.config(plan), 'trace': trace, 'rounds': len(usage), 'usage': usage}


# ---------------------------------------------------------------- 快取（同一個願望回傳同樣的設定，Demo 時穩定）
VERSION = hashlib.sha1((SYSTEM + json.dumps(TOOLS, ensure_ascii=False)).encode('utf-8')).hexdigest()[:8]
_lock = threading.Lock()
try:
    _cache = json.loads(CACHE_FILE.read_text(encoding='utf-8'))
except Exception:
    _cache = {}


def wish(text, fresh=False, tier='normal'):
    key = VERSION + ':' + re.sub(r'[\s，。！？!?,.]', '', text)
    if not fresh and key in _cache:
        return dict(_cache[key], cached=True)
    r = run(text, tier)
    r['cached'] = False
    with _lock:
        _cache[key] = {k: v for k, v in r.items() if k not in ('usage', 'cached')} | {'wish': text}
        CACHE_FILE.parent.mkdir(exist_ok=True)
        tmp = CACHE_FILE.with_suffix('.tmp')
        tmp.write_text(json.dumps(_cache, ensure_ascii=False, indent=1), encoding='utf-8')
        tmp.replace(CACHE_FILE)
    return r
