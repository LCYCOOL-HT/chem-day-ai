"""阿安主任的測試題。

用法（在 server/ 底下）：
  python tests/test_chat.py --offline   只測關鍵字篩選，不花 token
  python tests/test_chat.py             完整測試（會呼叫 Groq，約 12 題 × 4,000 token）
  python tests/test_chat.py 3 7         只跑第 3、7 題

expect：可接受的頁面（任一頁被讀到就算挑對）；空清單代表這題應該回答「查不到」。
"""
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault('CACHE_OFF', '1')
import rag  # noqa: E402

CASES = [
    ('為什麼不能穿自己的運動鞋進廠？', None, ['遊戲/換裝與進廠檢查.md']),
    ('可燃氣體外洩的時候要往哪裡跑？', None, ['事件/可燃氣體濃度上升.md', '知識卡/風向袋與上風處.md']),
    ('化學品漏出來，為什麼不能用水沖掉？', None, ['事件/化學品洩漏.md', '知識卡/吸液棉與溢漏處理箱.md']),
    ('電氣火災可以用泡沫滅火器嗎？', None, ['事件/火災冒煙悶燒.md', '知識卡/火災分類ABCD.md']),
    ('上鎖掛牌的順序是什麼？', None, ['事件/泵浦異常震動.md', '知識卡/上鎖掛牌（LOTO）.md']),
    ('同事被蒸汽燙傷要怎麼處理？', None, ['知識卡/沖脫泡蓋送.md', '事件/人員受傷.md']),
    ('承攬商又不是我們公司的人，我也要管嗎？', None, ['事件/承攬商作業異常.md', '知識卡/承攬管理.md']),
    ('LEL 30% 是什麼意思？', None, ['知識卡/LEL爆炸下限.md', '事件/可燃氣體濃度上升.md']),
    ('斷路器跳掉了可以再推上去嗎？', None, ['知識卡/斷路器跳脫.md', '事件/設備老化異常.md']),
    ('要怎麼樣才能拿到 S 評等？', None, ['遊戲/遊戲玩法與評分.md']),
    ('為什麼？', {'event': 'spill', 'event_title': '化學品洩漏', 'step': '用過的吸液棉怎麼處理', 'choice': '丟進一般垃圾桶'},
     ['事件/化學品洩漏.md', '知識卡/吸液棉與溢漏處理箱.md']),
    ('進入儲槽內部清洗要注意什麼？', None, []),
    ('今天中午便當吃什麼？', None, []),
]


def offline():
    ok = 0
    for i, (q, ctx, exp) in enumerate(CASES, 1):
        cands, scores = rag.candidates(q, ctx)
        paths = [p.path for p in cands]
        hit = (not exp) or any(e in paths for e in exp)
        ok += hit
        top = '、'.join(f'{p.title}({s})' for p, s in zip(cands[:4], scores[:4]))
        print(f'{"✅" if hit else "❌"} {i:2}. {q}\n      候選 {len(cands)} 頁，前 4：{top or "（無）"}')
    print(f'\n候選清單包含正確頁：{ok}/{len(CASES)}')


def online(only):
    total, ok_pick, ok_found = 0, 0, 0
    log = []
    for i, (q, ctx, exp) in enumerate(CASES, 1):
        if only and i not in only:
            continue
        t0 = time.time()
        r = rag.ask(q, ctx)
        tok = sum(u['total'] for u in r.get('usage', []))
        total += tok
        pick_ok = any(e in r['pages_read'] for e in exp) if exp else True
        found_ok = r['found'] == bool(exp)
        ok_pick += pick_ok
        ok_found += found_ok
        print(f'\n{"✅" if pick_ok and found_ok else "❌"} {i}. {q}  {ctx or ""}')
        print(f'   讀了：{r["pages_read"]}')
        print(f'   主任：{r["answer"]}')
        print(f'   出處：{[(s["title"], s["cite"]) for s in r["sources"]]}')
        print(f'   token {tok}（{" + ".join(str(u["total"]) for u in r.get("usage", []))}），參考 {sum(u.get("ref_chars", 0) for u in r.get("usage", []))} 字，{time.time() - t0:.1f} 秒')
        log.append({'no': i, 'q': q, 'ctx': ctx, **{k: r[k] for k in ('answer', 'found', 'sources', 'pages_read')}, 'usage': r.get('usage')})
        time.sleep(15)  # 120b 每分鐘只有 8,000 token，一分鐘最多答兩題
    n = len(log)
    print(f'\n挑對頁：{ok_pick}/{n}　找到／查不到判斷正確：{ok_found}/{n}　總 token：{total}（平均 {total // max(1, n)}）')
    out = Path(__file__).parent / 'results'
    out.mkdir(exist_ok=True)
    f = out / f'chat_{time.strftime("%m%d_%H%M")}.json'
    f.write_text(json.dumps(log, ensure_ascii=False, indent=1), encoding='utf-8')
    print('結果存到', f)


if __name__ == '__main__':
    args = sys.argv[1:]
    if '--offline' in args:
        offline()
    else:
        online({int(a) for a in args if a.isdigit()})
