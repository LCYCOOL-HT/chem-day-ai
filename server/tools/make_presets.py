"""產生天神模式的「預設願望」離線設定（沒有秘笈碼時也能玩），輸出 presets.json 給前端內嵌。
用法（在 server/ 底下）：python tools/make_presets.py
"""
import json, sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import agent  # noqa: E402

WISHES = [
    ('🛋️', '我今天想躺平，不要有任何事件'),
    ('🌀', '颱風要來了'),
    ('🔥', '給我最難的一天'),
    ('⛑️', '讓大家都不用戴安全帽'),
]
out = []
for i, (icon, w) in enumerate(WISHES):
    if i:
        time.sleep(25)
    r = agent.run(w, tier='normal')
    trace = [{k: t[k] for k in ('tool', 'ok', 'result')} for t in r['trace']]
    out.append({'icon': icon, 'wish': w, 'config': r['config'], 'trace': trace})
    print('完成', w, r['config']['summary'], flush=True)
f = Path(__file__).resolve().parents[1] / 'presets.json'
f.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding='utf-8')
print('寫出', f)
