// 從遊戲 index.html 抽出純資料（知識卡、名詞、事件、巡檢、急救、區域…），輸出 game_data.json。
// 用法：node server/tools/extract_game_data.js   （在 code/ 底下執行）
// 遊戲改了資料之後重跑一次，wiki 與 world_catalog 都以這份 JSON 為準。
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const ROOT = path.resolve(__dirname, '..', '..');
const html = fs.readFileSync(path.join(ROOT, 'index.html'), 'utf8');

function slice(startMark, endMark) {
  const a = html.indexOf(startMark);
  const b = html.indexOf(endMark, a + 1);
  if (a < 0 || b < 0) throw new Error('找不到區段：' + startMark + ' … ' + endMark);
  return html.slice(a, b);
}

const code = [
  slice('const DIRS = [', 'const GRADE_ORDER'),
  slice('const CARD_CATS', 'const CARD = {}'),
  slice('const TERMS = [', 'const TERM = {}'),
  slice('const ZONES = {', 'const WALKWAYS'),
  slice('const O = (text', 'const BADGES'),
  slice('const WEATHERS', '// ===== MiniGames')
].join('\n');

const ctx = vm.createContext({});
const data = vm.runInContext(code + `
;({ DIRS, CARD_CATS, CARDS, TERMS, ZONES, LOCS, CASES, EVENTS, PERMIT_ITEMS, FIRSTAID,
    INSPECT_POINTS, INSPECT_FACTS, INSPECTIONS, WEATHERS, PPE_ITEMS })`, ctx);

// EVENTS 上有執行時加的 key；JSON 化時保留資料本身即可
const out = JSON.parse(JSON.stringify(data));
const file = path.join(__dirname, '..', 'game_data.json');
fs.writeFileSync(file, JSON.stringify(out, null, 2), 'utf8');
console.log('寫出', file);
console.log('事件', out.EVENTS.length, '｜知識卡', out.CARDS.length, '｜名詞', out.TERMS.length,
  '｜巡檢', Object.keys(out.INSPECTIONS).length, '｜急救', Object.keys(out.FIRSTAID).length);
