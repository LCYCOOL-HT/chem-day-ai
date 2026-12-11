// 產生阿安主任的知識庫 server/wiki/。
// 用法（在 code/ 底下）：node server/tools/extract_game_data.js && node server/tools/build_wiki.js
//
// 產生的頁面：事件/、知識卡/、名詞/、遊戲/換裝與進廠檢查.md、遊戲/巡檢與自動檢查.md、index.md
// 手寫的頁面（不會被覆蓋）：遊戲/ 底下其他檔案、AGENTS.md、log.md
// 要改內容：遊戲文字改 index.html 後重跑；依據、別名改 tools/wiki_sources.js 後重跑。不要直接改產生的頁面。
const fs = require('fs');
const path = require('path');
const S = require('./wiki_sources');

const SERVER = path.resolve(__dirname, '..');
const WIKI = path.join(SERVER, 'wiki');
const D = JSON.parse(fs.readFileSync(path.join(SERVER, 'game_data.json'), 'utf8'));
const TODAY = new Date().toISOString().slice(0, 10);
const GENERATED = new Set(); // 本次產生的檔案（相對 wiki/）

const CAT = Object.fromEntries(D.CARD_CATS);
const CARD = Object.fromEntries(D.CARDS.map(c => [c.id, c]));
const cardFile = c => c.title.replace(/\s+/g, '');
const cardLink = (id, from) => `[${CARD[id].title}](${from === 'root' ? '' : '../'}知識卡/${cardFile(CARD[id])}.md)`;
const eventLink = (id, from) => `[${evTitle(id)}](${from === 'root' ? '' : '../'}事件/${S.EVENTS[id].file}.md)`;
const evTitle = id => D.EVENTS.find(e => e.id === id).title;
const zoneName = z => (D.ZONES[z] || {}).name || z;

function write(rel, text) {
  const file = path.join(WIKI, rel);
  fs.mkdirSync(path.dirname(file), { recursive: true });
  fs.writeFileSync(file, text.replace(/\n{3,}/g, '\n\n'), 'utf8');
  GENERATED.add(rel.replace(/\\/g, '/'));
}

function frontmatter(o) {
  const lines = ['---'];
  for (const [k, v] of Object.entries(o)) {
    if (v == null || (Array.isArray(v) && !v.length)) continue;
    if (k === 'sources') {
      lines.push('sources:');
      for (const [law, arts] of Object.entries(v)) lines.push(`  - ${law}: [${arts.join(', ')}]`);
    } else if (Array.isArray(v)) lines.push(`${k}: [${v.join(', ')}]`);
    else lines.push(`${k}: ${v}`);
  }
  lines.push('generated: ' + TODAY + '（由 tools/build_wiki.js 產生，請勿直接修改）', '---', '');
  return lines.join('\n');
}

// 依據 → frontmatter 的 sources，以及頁面的「依據」段落
function sourcesOf(basis) {
  const out = {};
  for (const b of basis) {
    if (b.kind === 'law') (out[b.law] = out[b.law] || []).push(b.art);
    if (b.kind === 'extlaw') (out[b.name] = out[b.name] || []).push(b.art || '全文');
    if (b.kind === 'guide') (out['官方指引'] = out['官方指引'] || []).push(S.GUIDES[b.key][0]);
  }
  for (const k in out) out[k] = [...new Set(out[k])];
  return out;
}
function basisSection(basis) {
  const g = { law: [], extlaw: [], guide: [], practice: [], know: [] };
  basis.forEach(b => g[b.kind].push(b));
  const out = ['## 依據', ''];
  if (g.law.length) {
    out.push('**法規**（條號可在 safety-wiki 查看原文）', '');
    g.law.forEach(b => out.push(`- ${b.law} §${b.art}：${b.note}`));
    out.push('');
  }
  if (g.extlaw.length) {
    out.push('**其他法規**（safety-wiki 未收錄）', '');
    g.extlaw.forEach(b => out.push(`- ${b.name}${b.art ? ' §' + b.art : ''}：${b.note}${b.url ? `（[全國法規資料庫](${b.url})）` : ''}`));
    out.push('');
  }
  if (g.guide.length) {
    out.push('**官方指引**', '');
    g.guide.forEach(b => { const [n, u] = S.GUIDES[b.key]; out.push(`- ${b.note}（來源：${u ? `[${n}](${u})` : n}）`); });
    out.push('');
  }
  if (g.practice.length) {
    out.push('**公司常見做法**（沒有對應的法規條文，實際以各廠規定為準）', '');
    g.practice.forEach(b => out.push(`- ${b.note}`));
    out.push('');
  }
  if (g.know.length) {
    out.push('**設備知識**（常識，不是法規要求）', '');
    g.know.forEach(b => out.push(`- ${b.note}`));
    out.push('');
  }
  return out.join('\n');
}

const fill = s => String(s)
  .replace(/\{source\}，\{desc\}/g, '發現洩漏（桶裝破損、法蘭墊片滴漏、泵浦軸封洩漏或閥門未關確實）')
  .replace(/\{chemical\}（\{hazard\}）/g, '洩漏的化學品')
  .replace(/^\{desc\}！/, '發現起火或冒煙！').replace(/\{chemical\}/g, '化學品').replace(/\{desc\}/g, '發現狀況').replace(/\{windName\}/g, '（當天風向）')
  .replace(/\{fix\}/g, '針對缺失確實改善（各狀況的改善方式見下方表格）').replace(/\{cls\}/g, '（火災類別）');

const GRADE = { correct: '✅ **正確**', ok: '🟡 可接受', wrong: '❌ 錯誤', danger: '☠️ 危險' };
const RANK_NOTE = { 1: '工程師以上才會出現', 2: '資深工程師以上才會出現' };

function variantScope(e, s) {
  const name = id => (e.variants.find(v => v.id === id) || {}).desc || id;
  if (s.only) return `> 只在這些狀況出現：${s.only.map(name).join('；')}`;
  if (s.not) return `> 這些狀況不會出現這一步：${s.not.map(name).join('；')}`;
  if (s.flag === 'splash') return '> 氫氧化鈉洩漏時，有機會加碼出現這一步';
  return '';
}

function stepBlock(e, s, n) {
  const out = [];
  const scope = variantScope(e, s);
  if (s.type === 'minigame') {
    const [name, desc] = S.MINIGAMES[s.game] || [s.game, ''];
    out.push(`### ${n}. 🎮 小遊戲「${name}」`, '', fill(s.prompt), '');
    if (scope) out.push(scope, '');
    if (desc) out.push(desc, '');
    if (s.feedback) {
      if (s.feedback.correct) out.push(`- ✅ 過關：${s.feedback.correct}`);
      if (s.feedback.wrong) out.push(`- ❌ 失敗：${s.feedback.wrong}`);
      if (s.feedback.danger) out.push(`- ☠️ 危險：${s.feedback.danger}`);
    }
    return out.join('\n');
  }
  out.push(`### ${n}. ${fill(s.prompt)}`, '');
  if (scope) out.push(scope, '');
  if (s.type === 'direction') {
    out.push(`- ✅ **正確**：往上風或側風方向撤離 — ${s.feedback.correct}`, `- ❌ 錯誤：往下風處走 — ${s.feedback.wrong}`, '', S.DIRECTION_NOTE);
    return out.join('\n');
  }
  if (s.gradeKey === 'cls') { // 判斷火災類別：答案依狀況而定
    out.push('| 狀況 | 正確類別 |', '| --- | --- |');
    e.variants.filter(v => v.cls && !(s.not || []).includes(v.id)).forEach(v => {
      const opt = s.options.find(o => o.gradeBy && o.gradeBy[v.cls] === 'correct');
      out.push(`| ${v.desc} | ${opt ? opt.text : v.cls + ' 類'} |`);
    });
    if (s.feedback && s.feedback.wrong) out.push('', '判斷方法：' + s.feedback.wrong.replace(/^類別判斷錯了。/, ''));
    return out.join('\n');
  }
  if (s.options.some(o => o.gradeBy || o.fbBy)) { // 選滅火器：依類別判定
    const classes = [...new Set(e.variants.map(v => v.cls).filter(Boolean))].sort();
    out.push('| 火災類別 | 可以用 | 不可以用（原因） |', '| --- | --- | --- |');
    for (const c of classes) {
      const ok = [], bad = [];
      s.options.forEach(o => {
        const g = (o.gradeBy && o.gradeBy[c]) || o.grade;
        const fb = (o.fbBy && o.fbBy[c]) || o.feedback;
        (g === 'correct' ? ok : bad).push(g === 'correct' ? o.text : `${o.text}${g === 'danger' ? '（危險）' : ''}：${String(fb).replace(/。$/, '')}`);
      });
      const note = s.noteBy && s.noteBy[c] ? `<br>${s.noteBy[c]}` : '';
      out.push(`| ${c} 類 | ${ok.join('、')}${note} | ${bad.join('；')} |`);
    }
    return out.join('\n');
  }
  if (s.type === 'multi') {
    const req = s.options.filter(o => o.grade === 'correct');
    const bad = s.options.filter(o => o.grade !== 'correct');
    out.push('- ✅ **要選**：' + req.map(o => o.text + (o.reqIf === 'resp' ? '（只有甲醇這類易燃又有毒的才需要）' : '')).join('、'));
    bad.forEach(o => out.push(`- ${GRADE[o.grade]}：${o.text}${o.feedback ? ' — ' + o.feedback : ''}`));
    return out.join('\n');
  }
  ['correct', 'ok', 'wrong', 'danger'].forEach(g => s.options.filter(o => o.grade === g).forEach(o => {
    const r = o.minRank ? `（${RANK_NOTE[o.minRank]}）` : '';
    out.push(`- ${GRADE[g]}：${fill(o.text)}${r}${o.feedback ? ' — ' + o.feedback : ''}`);
  }));
  return out.join('\n');
}

function locText(e, v) {
  if (v.zones) return v.zones.map(zoneName).join('、');
  const locs = Array.isArray(v.loc) ? v.loc : [v.loc];
  return [...new Set(locs.map(l => zoneName(D.LOCS[l].zone)))].join('、');
}

function eventCards(e) {
  const ids = [...e.cards];
  e.variants.forEach(v => (v.cards || []).forEach(c => ids.push(c)));
  return [...new Set(ids)].filter(id => CARD[id]);
}

function buildEvent(e) {
  const src = S.EVENTS[e.id];
  const cards = eventCards(e);
  const body = [];
  body.push(frontmatter({
    type: '事件', title: e.title, game_id: e.id, aliases: src.aliases,
    zones: [...new Set(e.variants.map(v => locText(e, v)).join('、').split('、'))],
    cards: cards.map(id => CARD[id].title), sources: sourcesOf(src.basis)
  }));
  body.push('[🏠 目錄](../index.md) › 事件', '', `# ${e.title}`, '', `> **核心觀念**：${e.concept}`, '');
  if (e.silent) body.push('這個事件不會響警報，要在巡檢時自己發現。', '');
  body.push('## 會在哪裡發生', '', '| 狀況 | 地點 | 備註 |', '| --- | --- | --- |');
  e.variants.forEach(v => body.push(`| ${v.desc} | ${locText(e, v)} | ${v.minRank ? RANK_NOTE[v.minRank] : ''}${v.chemical ? `${v.minRank ? '；' : ''}${v.chemical}（${v.hazard}）` : ''} |`));
  body.push('');
  body.push('## 處理步驟', '', '所有事件都依同一個原則：**發現異常 → 確保自身安全 → 通報 → 依程序處理 → 不獨自冒險**。', '');
  e.steps.forEach((s, i) => body.push(stepBlock(e, s, i + 1), ''));

  if (e.id === 'injury') {
    body.push('## 急救處置（小遊戲「急救排序」的正確順序）', '');
    const users = {};
    e.variants.forEach(v => (users[v.aidType] = users[v.aidType] || []).push(v.desc));
    for (const [k, fa] of Object.entries(D.FIRSTAID)) {
      body.push(`### ${fa.title}`, '', users[k] ? `適用：${users[k].join('；')}` : '', '');
      fa.order.forEach((t, i) => body.push(`${i + 1}. ${t}`));
      body.push('', `不要做：${fa.wrong.join('；')}`, '');
    }
    body.push('倒地無反應（感電、疑似氣體中毒）：先排除危害（斷電，或等配備空氣呼吸器的救援人員），再做「叫叫壓電」。', '', '> 這裡只介紹基本概念，實際急救請參加合格的急救訓練。', '');
  }
  if (e.id === 'contractor') {
    body.push('## 各種狀況與改善方式', '', '| 狀況 | 許可單上寫的 | 改善方式 | 備註 |', '| --- | --- | --- | --- |');
    e.variants.forEach(v => body.push(`| ${v.desc} | ${(D.PERMIT_ITEMS[v.bad] || {}).text || ''} | ${v.fix} | ${v.minRank ? RANK_NOTE[v.minRank] : ''} |`));
    body.push('');
  }
  body.push('## 處理不好會怎樣', '', `答錯會讓事件惡化，惡化到第 3 級就成為事故：${fill(e.accident)}。`, '', e.why, '');

  const caseKeys = [...new Set([e.caseKey, ...e.variants.map(v => v.caseKey)].filter(Boolean))];
  if (caseKeys.length) {
    body.push('## 真實案例（去識別化）', '');
    caseKeys.forEach(k => { const c = D.CASES[k]; body.push(`- **發生原因**：${c.cause}`, `  **防範對策**：${c.fix}（${c.src}）`); });
    body.push('');
  }
  body.push(basisSection(src.basis));
  body.push('## 相關知識卡', '', cards.map(id => '- ' + cardLink(id)).join('\n'), '', '---', '', '[🏠 回目錄](../index.md)', '');
  write(`事件/${src.file}.md`, body.join('\n'));
}

function buildCard(c) {
  const src = S.CARDS[c.id] || { aliases: [], basis: [] };
  const terms = D.TERMS.filter(t => t.card === c.id);
  const aliases = [...new Set([...src.aliases, ...terms.flatMap(t => t.aliases)])];
  const evs = D.EVENTS.filter(e => eventCards(e).includes(c.id)).map(e => e.id);
  const body = [];
  body.push(frontmatter({ type: '知識卡', title: c.title, category: CAT[c.cat], game_id: c.id, aliases, events: evs.map(evTitle), sources: sourcesOf(src.basis) }));
  body.push('[🏠 目錄](../index.md) › 知識卡', '', `# ${c.title}`, '', `> 分類：${CAT[c.cat]}`, '', '## 白話說明', '', c.plain, '', '## 你知道嗎', '', c.fact, '');
  if (terms.length) {
    body.push('## 相關名詞', '');
    terms.forEach(t => body.push(`- **${t.term}**（${t.full}）：${t.plain}為什麼重要：${t.why}`));
    body.push('');
  }
  if (evs.length) body.push('## 在遊戲哪裡會遇到', '', evs.map(id => '- ' + eventLink(id)).join('\n'), '');
  body.push(basisSection(src.basis), '---', '', '[🏠 回目錄](../index.md)', '');
  write(`知識卡/${cardFile(c)}.md`, body.join('\n'));
}

function buildOrphanTerms() {
  const terms = D.TERMS.filter(t => !t.card);
  const body = [frontmatter({ type: '名詞', title: S.ORPHAN_TERMS_PAGE.file, aliases: [...new Set(terms.flatMap(t => [t.term, ...t.aliases]))], summary: '法蘭、泵浦、聯軸器、軸承、軸封、高液位警報' })];
  body.push('[🏠 目錄](../index.md) › 名詞', '', `# ${S.ORPHAN_TERMS_PAGE.file}`, '', '遊戲中可以點開的設備名詞（沒有獨立的知識卡）。', '');
  terms.forEach(t => body.push(`## ${t.term}`, '', `${t.full}。${t.plain}`, '', `為什麼重要：${t.why}`, ''));
  body.push('## 依據', '', '**設備知識**（常識，不是法規要求）', '', '---', '', '[🏠 回目錄](../index.md)', '');
  write(`名詞/${S.ORPHAN_TERMS_PAGE.file}.md`, body.join('\n'));
}

function buildDressing() {
  const basis = [
    { kind: 'law', law: S.LAW.設施, art: '277', note: '雇主要提供足夠的防護具，保持清潔與性能' },
    { kind: 'law', law: S.LAW.設施, art: '278', note: '使用腐蝕性、毒性物質時，要有手套、安全鞋、安全帽、防護眼鏡等' },
    { kind: 'law', law: S.LAW.設施, art: '280', note: '有物體飛落之虞時要確實使用安全帽' },
    { kind: 'law', law: S.LAW.設施, art: '283', note: '強烈噪音的場所要戴耳塞、耳罩' }
  ];
  const need = D.PPE_ITEMS.filter(p => p.need), trap = D.PPE_ITEMS.filter(p => !p.need && p.why);
  const body = [frontmatter({ type: '遊戲', title: '換裝與進廠檢查', aliases: ['更衣室', '換裝', '閘門', '學長檢查', '安全鞋', '運動鞋', '拖鞋', '棒球帽', '棉紗手套', '耳塞'], summary: '08:00 更衣室穿戴 PPE、閘門檢查、哪些東西不能穿', sources: sourcesOf(basis) })];
  body.push('[🏠 目錄](../index.md) › 遊戲', '', '# 換裝與進廠檢查', '',
    '08:00 報到後先到更衣室換裝。學長會先說今天要去的區域，依區域需求挑選防護具；走到廠區閘門時學長會檢查，漏穿的人會被攔下，補齊才能進廠。', '',
    '## 一定要穿戴的', '', need.map(p => `- ${p.name}`).join('\n'), '',
    '耳塞：在高噪音的區域（例如泵浦房）要戴。', '',
    '## 置物櫃裡的陷阱', '', trap.map(p => `- ❌ ${p.name}：${p.why}`).join('\n'), '',
    '一般運動鞋、自己的鞋子也一樣不行：廠區有重物掉落、化學品噴濺的風險，要穿安全鞋。', '',
    basisSection(basis), '## 相關知識卡', '', '- ' + cardLink('ppe_last'), '', '---', '', '[🏠 回目錄](../index.md)', '');
  write('遊戲/換裝與進廠檢查.md', body.join('\n'));
}

function buildInspection() {
  const basis = [
    { kind: 'law', law: S.LAW.設施, art: '224', note: '2 公尺以上的開口要有護欄、護蓋，只掛警告標示不算' },
    { kind: 'law', law: S.LAW.設施, art: '318', note: '腐蝕性、毒性物質污染的場所要設沖淋設備' },
    { kind: 'extlaw', name: '職業安全衛生管理辦法', art: '', note: '機械設備的定期與作業前自動檢查（safety-wiki 未收錄）', url: '' },
    { kind: 'practice', note: '檢點要實際到現場、實際操作確認，不能看一眼就打勾；異常要處理並記錄' }
  ];
  const body = [frontmatter({ type: '遊戲', title: '巡檢與自動檢查', aliases: ['巡檢', '巡檢點', '自動檢查', '檢點', '滅火器檢點', '堆高機檢點', '消防箱', '開口', '洗眼器試水', '過期'], summary: '6 個巡檢點、5 種檢點任務的正確做法', sources: sourcesOf(basis) })];
  body.push('[🏠 目錄](../index.md) › 遊戲', '', '# 巡檢與自動檢查', '',
    `廠區有 ${D.INSPECT_POINTS.length} 個巡檢點（${D.INSPECT_POINTS.map(p => p.name).join('、')}）。每局隨機有幾個點會變成「自動檢查」小任務，其餘走過去按互動就完成打卡。突發事件會在巡檢途中觸發。`, '',
    '重點是**實際到現場、實際操作確認**。有些檢點表的「正常」和「異常」符號故意相反，要看清楚再勾。', '');
  for (const ins of Object.values(D.INSPECTIONS)) {
    body.push(`## ${ins.title}`, '');
    ins.items.forEach(it => {
      if (it.na) { body.push(`- **${it.q}**：${it.ok}，這一項不適用，不要勾。`); return; }
      body.push(`- **${it.q}**（${it.act}）：${it.ok ? `正常是「${it.ok}」；` : ''}發現「${it.bad}」時 → ✅ ${it.rem[0]}；❌ 不可以：${it.rem.slice(1).join('、')}`);
    });
    if (ins.law) body.push('', ins.law);
    body.push('');
  }
  body.push('## 巡檢小知識', '', D.INSPECT_FACTS.map(f => '- ' + f).join('\n'), '', basisSection(basis), '## 相關知識卡', '', ['autocheck', 'forklift', 'shower', 'harness'].map(id => '- ' + cardLink(id)).join('\n'), '', '---', '', '[🏠 回目錄](../index.md)', '');
  write('遊戲/巡檢與自動檢查.md', body.join('\n'));
}

// ---------------------------------------------------------------- index.md
function readFm(rel) {
  const t = fs.readFileSync(path.join(WIKI, rel), 'utf8');
  const m = t.match(/^---\n([\s\S]*?)\n---/);
  const o = {};
  if (m) m[1].split('\n').forEach(l => { const k = l.match(/^(\w+): (.*)$/); if (k) o[k[1]] = k[2]; });
  return o;
}
const short = (s, n = 30) => { const t = s.split(/[；。]/)[0]; return t.length > n ? t.slice(0, n) + '…' : t; };

function buildIndex() {
  const lines = [
    '# 阿安主任的知識庫（化工人的一天）', '',
    '> 只收錄遊戲《化工人的一天》裡教的內容。法規條號來自 safety-wiki（第 10 堂），急救與消防來自官方指引；沒有法規依據的會標示「公司常見做法」。', '',
    '**使用方式**：問題和某個突發事件有關，先看「事件」；問某個名詞或觀念，看「知識卡」；問遊戲怎麼玩、換裝、巡檢，看「遊戲」。', '',
    '## 事件（9 類突發事件的處理步驟）', ''
  ];
  D.EVENTS.forEach(e => lines.push(`- [${e.title}](事件/${S.EVENTS[e.id].file}.md) — ${e.concept}`));
  lines.push('', '## 遊戲', '');
  const gameDir = path.join(WIKI, '遊戲');
  fs.readdirSync(gameDir).filter(f => f.endsWith('.md')).sort().forEach(f => {
    const fm = readFm('遊戲/' + f);
    lines.push(`- [${fm.title || f.replace('.md', '')}](遊戲/${f}) — ${fm.summary || ''}`);
  });
  lines.push('', '## 知識卡（44 張，依分類）', '');
  for (const [cat, name] of D.CARD_CATS) {
    lines.push(`### ${name}`, '');
    D.CARDS.filter(c => c.cat === cat).forEach(c => lines.push(`- [${c.title}](知識卡/${cardFile(c)}.md) — ${short(c.plain)}`));
    lines.push('');
  }
  lines.push('## 名詞', '', `- [${S.ORPHAN_TERMS_PAGE.file}](名詞/${S.ORPHAN_TERMS_PAGE.file}.md) — 法蘭、泵浦、聯軸器、軸承、軸封、高液位警報`, '');
  write('index.md', lines.join('\n'));
}

// ---------------------------------------------------------------- 執行
// 先清掉上次產生、這次不再產生的頁面（只清有 generated 標記的檔案）
function cleanOld() {
  const walk = d => fs.existsSync(d) ? fs.readdirSync(d, { withFileTypes: true }).flatMap(x => x.isDirectory() ? walk(path.join(d, x.name)) : [path.join(d, x.name)]) : [];
  return walk(WIKI).filter(f => f.endsWith('.md') && /\ngenerated: /.test(fs.readFileSync(f, 'utf8')));
}
const old = cleanOld();
D.EVENTS.forEach(buildEvent);
D.CARDS.forEach(buildCard);
buildOrphanTerms();
buildDressing();
buildInspection();
buildIndex();
old.forEach(f => { const rel = path.relative(WIKI, f).replace(/\\/g, '/'); if (!GENERATED.has(rel)) { fs.unlinkSync(f); console.log('刪除過期頁面', rel); } });

const missing = D.CARDS.filter(c => !S.CARDS[c.id]).map(c => c.id);
if (missing.length) console.warn('⚠️ 這些知識卡沒有依據資料：', missing.join(', '));
console.log('產生', GENERATED.size, '個檔案');
