// Side-by-side comparison e2e: presets, deep links, cap, mobile scroll.
// Runs under tests/run-e2e.mjs (vite preview on 4173, base /benchmark_arena/).
// Expectations are derived from the committed snapshot, so a data refresh
// cannot silently invalidate the suite.
import { chromium } from 'playwright';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
// stats-35: score replica imported from the shared mirror (independent
// re-derivation of the harmonized CL blend) — no inline formula to drift
import { scoreForModel as mirrorScore } from '../helpers/snapshot.mjs';
// stats-59: the price cells must render the exact store ladder output
import { fmtUsd } from '../../src/lib/format.js';

const REPO = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..');
const SHOTS = path.join(REPO, 'tests', 'e2e', 'shots');
const BASE = process.env.E2E_BASE || 'http://127.0.0.1:4173/benchmark_arena/';

// Expectations computed from the real snapshot (mirrors stores/data.js logic)
const data = JSON.parse(fs.readFileSync(path.join(REPO, 'public/benchmark_results.json'), 'utf8'));
const CORE = ['Artificial Analysis','BenchLM.ai','Arena','SimpleBench.com','ARC-AGI-2','Design Arena','SWE-Marathon','FrontierSWE'];
const avg = r => { const v = CORE.map(b => r[b]).filter(x => x != null); return v.length ? v.reduce((a,b)=>a+b,0)/v.length : -1; };
// stats-35 harmonized CL blend via the mirror (-1 sentinel preserved)
const score = r => mirrorScore(r);
const slugify = s => String(s).toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '');

const closedRows = data.unified_closed || [];
const openRows = data.unified_open || [];
const closedNames = new Set(closedRows.map(r => r.name));
const pivotAll = [];
{ const seen = new Set();
  for (const r of [...closedRows, ...openRows]) { if (seen.has(r.name)) continue; seen.add(r.name); pivotAll.push(r); } }
const META = data.models_meta || {};
const isSup = r => !!(META[r.name] && (META[r.name].superseded_by || META[r.name].stale)); // mirror store: presets use current models only
const sorted = pivotAll.filter(r => !isSup(r)).sort((a, b) => score(b) - score(a));
const top3 = sorted.slice(0, 3);
const topOpen3 = sorted.filter(r => !closedNames.has(r.name)).slice(0, 3);
const top5 = sorted.slice(0, 5);
const withMeta = pivotAll.filter(r => (data.models_meta || {})[r.name]).length;
const BENCHES = data.benchmarks || [];
console.log('top3:', top3.map(r => r.name), '| topOpen3:', topOpen3.map(r => r.name));

function fail(msg) { console.error('FAIL:', msg); process.exitCode = 1; }
const ok = (msg) => console.log('  ok:', msg);

(async () => {
  fs.mkdirSync(SHOTS, { recursive: true });
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  await page.addInitScript(() => window.localStorage.setItem('bl_card_v1', JSON.stringify({ version: 1, on: false })));
  // CI-box hardening: goto can exceed the 30s default when the gate's  // preview server + chromium contend for CPU (stats-36 gate flakes)
  page.setDefaultNavigationTimeout(60000);
  const errors = [];
  page.on('pageerror', e => errors.push('pageerror: ' + e.message));
  page.on('console', m => { if (m.type() === 'error') errors.push('console: ' + m.text()); });

  const heads = () => page.locator('.cmp-headcell');

  // ── 1. Empty state + presets ──
  await page.goto(BASE + '#/compare', { waitUntil: 'networkidle' });
  await page.waitForSelector('.panel-lab .chip', { timeout: 10000 });
  const h1 = (await page.locator('h1.section-title').innerText()).trim();
  if (h1 !== 'Side by side') fail('compare h1, got ' + h1);
  else ok('empty state renders with title "Side by side"');
  if (await page.locator('.panel-lab .chip').count() !== 3) fail('expected 3 preset chips');
  else ok('3 preset chips offered');

  // ── 2. Preset "Top 3 overall" loads columns + URL ──
  await page.locator('.panel-lab .chip', { hasText: 'Top 3 overall' }).click();
  await page.waitForSelector('.cmp-headcell', { timeout: 10000 });
  await page.waitForTimeout(500);
  if ((await heads().count()) !== 3) fail('preset should load 3 columns, got ' + (await heads().count()));
  else ok('preset loads 3 model columns');
  const urlSlugs = decodeURIComponent(page.url().split('models=')[1] || '');
  if (urlSlugs !== top3.map(r => slugify(r.name)).join(',')) fail(`URL models= mismatch: ${urlSlugs}`);
  else ok(`URL synced: ?models=${urlSlugs}`);
  const groupTexts = (await page.locator('.cmp-group').allInnerTexts()).map(s => s.trim().toLowerCase());
  if (groupTexts.length !== 4 || !groupTexts.some(t => t.startsWith('specs')) || !groupTexts.some(t => t.startsWith('pricing')))
    fail('expected 4 group headers (Headline/Specs/Pricing/Scores), got ' + JSON.stringify(groupTexts));
  else ok('group headers: ' + groupTexts.join(' | '));

  // ── 3. Winner highlighting + metadata hints ──
  const winners = await page.locator('.winner-cell').count();
  if (winners < 8) fail(`expected >= 8 winner cells with 3 models, got ${winners}`);
  else ok(`winner cells highlight row bests (${winners} teal cells)`);
  const hint = (await page.locator('.cmp-corner .cmp-hint').innerText()).trim();
  if (!hint.startsWith(`${withMeta}/`)) fail(`meta coverage hint should start ${withMeta}/, got "${hint}"`);
  else ok(`meta coverage hint: "${hint}"`);
  const labels = await page.locator('.cmp-label').count();
  if (labels !== 5 + 10 + 4 + BENCHES.length) fail(`spec label count: expected ${5+10+4+BENCHES.length}, got ${labels}`);
  else ok(`matrix rows: ${labels} (headline 5 + specs 10 + pricing 4 + scores ${BENCHES.length})`);
  const chipsCells = await page.locator('.cmp-cell .chips').count();
  if (chipsCells < 1) fail('modalities chips row missing');
  else ok('modalities rendered as icon chips');
  await page.screenshot({ path: SHOTS + '/compare-desktop.png', fullPage: false });

  // ── 4. Autocomplete add / remove ──
  const before = await heads().count();
  await page.fill('.cmp-toolbar input.input', 'grok');
  await page.waitForSelector('.dropdown-content .dropdown-item', { timeout: 10000 });
  await page.locator('.dropdown-content .dropdown-item').first().click();
  await page.waitForTimeout(600);
  if ((await heads().count()) !== before + 1) fail(`autocomplete add failed (${before} → ${(await heads().count())})`);
  else ok(`autocomplete added a Grok model (${before} → ${await heads().count()} columns)`);
  if (!page.url().includes('models=') || decodeURIComponent(page.url().split('models=')[1]).split(',').length !== before + 1)
    fail('URL should carry ' + (before + 1) + ' slugs, got ' + page.url());
  else ok('URL updated after add');
  await page.locator('.cmp-x').first().click();
  await page.waitForTimeout(500);
  if ((await heads().count()) !== before) fail('remove should shrink columns back');
  else ok('x button removes a column');

  // ── 5. Deep link with 2 models + title ──
  const closed1 = [...closedRows].filter(r => !isSup(r)).sort((a, b) => avg(b) - avg(a))[0];
  const open1 = [...openRows].filter(r => !isSup(r)).sort((a, b) => avg(b) - avg(a))[0];
  const duo = [closed1, open1].map(r => slugify(r.name)).join(',');
  await page.goto(BASE + '#/compare?models=' + duo, { waitUntil: 'networkidle' });
  await page.waitForSelector('.cmp-headcell', { timeout: 10000 });
  if ((await heads().count()) !== 2) fail('duo deep link should resolve 2 columns');
  else ok(`deep link resolves ${closed1.name} vs ${open1.name}`);
  const headNames = (await page.locator('.cmp-headcell .model-link').allInnerTexts()).map(s => s.trim());
  if (headNames.join('|') !== [closed1.name, open1.name].join('|')) fail('column order should follow URL: ' + headNames);
  else ok('column order follows URL order');
  const title = await page.title();
  if (!title.includes(closed1.name) || !title.includes(open1.name)) fail('title should name both models: ' + title);
  else ok(`document.title = "${title}"`);
  const firstHref = await page.locator('.cmp-headcell .model-link').first().getAttribute('href');
  if (!firstHref.includes('#/model/')) fail('column name should link to model page, got ' + firstHref);
  else ok('column names link to model score cards');

  // ── 5b. Archived-source link in the score matrix (stats-58) ──
  // Mirror of stores/data.js archiveLinkFor: AA cells only, verified URL only.
  // Fixture is derived from the committed snapshot so a data refresh cannot
  // silently invalidate the section (falls back to a clear fixture failure).
  const archModel = pivotAll.find(r => r['Artificial Analysis'] == null
    && META[r.name] && META[r.name].archive_links && META[r.name].archive_links.aa);
  const scoredPartner = sorted.find(r => r['Artificial Analysis'] != null && r.name !== (archModel || {}).name);
  if (!archModel || !scoredPartner) {
    fail('fixture: snapshot has no (archived-AA row + AA-scored partner) pair');
  } else {
    const expectedUrl = META[archModel.name].archive_links.aa;
    const pair = [archModel, scoredPartner].map(r => slugify(r.name)).join(',');
    await page.goto(BASE + '#/compare?models=' + pair, { waitUntil: 'networkidle' });
    await page.waitForSelector('.cmp-headcell', { timeout: 10000 });
    const rowCells = await page.evaluate((lbl) => {
      // NB: .cmp-label also contains the hint span ("core"/"context only"),
      // so compare against the FIRST span's text, not the div's textContent
      const el = [...document.querySelectorAll('.cmp-label')]
        .find(e => (e.querySelector('span') || {}).textContent?.trim() === lbl);
      if (!el) return null;
      const cells = [];
      let sib = el.nextElementSibling;
      while (sib && sib.classList.contains('cmp-cell')) { cells.push(sib); sib = sib.nextElementSibling; }
      return cells.map(c => ({
        arch: c.querySelectorAll('.arch-link').length,
        href: c.querySelector('.arch-link')?.href || null,
        aria: c.querySelector('.arch-link')?.getAttribute('aria-label') || null,
        text: c.textContent.trim(),
      }));
    }, 'AA'); // SHORT['Artificial Analysis']
    if (!rowCells || rowCells.length !== 2) fail('AA score row not found with 2 cells, got ' + JSON.stringify(rowCells));
    else {
      const [archCell, scoredCell] = rowCells;
      if (archCell.arch !== 1) fail(`archived cell should carry exactly 1 arch-link, got ${archCell.arch} (text "${archCell.text}")`);
      else ok('archived model AA cell shows the arch-link icon');
      if (archCell.href !== expectedUrl) fail(`arch-link href mismatch: got ${archCell.href}`);
      else ok(`arch-link points at the verified archived page (${expectedUrl})`);
      if (!archCell.aria || !archCell.aria.includes('archived')) fail('arch-link aria-label should explain the archived state');
      else ok('arch-link aria-label carries the explanation (icon-only per stats-49)');
      if (archCell.arch && archCell.text.includes(expectedUrl)) fail('URL text leaked into the cell');
      if (scoredCell.arch !== 0) fail(`AA-scored partner cell must keep the plain score (no arch-link), got ${scoredCell.arch}`);
      else ok(`AA-scored partner keeps its score (${scoredPartner.name}: ${scoredCell.text})`);
    }
    await page.screenshot({ path: SHOTS + '/compare-arch-link.png' });
  }

  // ── 5c. Price ladder on the Compare page (stats-59) ──
  // The Compare page must render the SAME price the store ladder produces
  // (AA list → OpenRouter → cheapest seller → free $0) — never its own
  // OpenRouter-only copy. Fixture pairs a seller-fallback model (no AA/OR
  // list price, a priced seller exists) with an AA-priced list model.
  const listRow = pivotAll.find(r => {
    const m = META[r.name] || {};
    return typeof m.pricing_aa_usd_per_1m?.input === 'number';
  });
  const sellerRow = pivotAll.find(r => {
    const m = META[r.name] || {};
    if (typeof m.pricing_aa_usd_per_1m?.input === 'number'
      || typeof m.pricing_usd_per_1m?.input === 'number') return false;
    return (m.available_at || []).some(a => typeof a.in === 'number');
  });
  if (!listRow || !sellerRow) {
    fail('fixture: snapshot lacks (AA-priced row + seller-fallback row) pair');
  } else {
    const seller = (META[sellerRow.name].available_at || [])
      .filter(a => typeof a.in === 'number')
      .sort((a, b) => ((3 * a.in + (a.out ?? 0)) / 4) - ((3 * b.in + (b.out ?? 0)) / 4))[0];
    const pair = [sellerRow, listRow].map(r => slugify(r.name)).join(',');
    await page.goto(BASE + '#/compare?models=' + pair, { waitUntil: 'networkidle' });
    await page.waitForSelector('.cmp-headcell', { timeout: 10000 });
    const readRow = await page.evaluate((lbl) => {
      const el = [...document.querySelectorAll('.cmp-label')]
        .find(e => (e.querySelector('span') || {}).textContent?.trim() === lbl);
      if (!el) return null;
      const cells = [];
      let sib = el.nextElementSibling;
      while (sib && sib.classList.contains('cmp-cell')) { cells.push(sib); sib = sib.nextElementSibling; }
      return cells.map(c => ({ main: c.querySelector('.cmp-main')?.textContent.trim() ?? null, sub: c.querySelector('.cmp-sub')?.textContent.trim() ?? null }));
    }, 'Input');
    if (!readRow || readRow.length !== 2) fail('Input price row not found with 2 cells');
    else {
      const wantSeller = fmtUsd(seller.in);
      if (readRow[0].main !== wantSeller)
        fail(`seller-fallback input should render "${wantSeller}" (cheapest seller ${seller.p}), got "${readRow[0].main}"`);
      else ok(`seller-fallback model renders ${wantSeller} instead of a dash (${sellerRow.name} via ${seller.n})`);
      if (!readRow[0].sub || !readRow[0].sub.includes('no AA/OR'))
        fail(`seller-fallback provenance sub missing, got "${readRow[0].sub}"`);
      else ok(`provenance sub shown: "${readRow[0].sub}"`);
      const wantList = fmtUsd(META[listRow.name].pricing_aa_usd_per_1m.input);
      if (readRow[1].main !== wantList)
        fail(`AA-priced model input should render "${wantList}", got "${readRow[1].main}"`);
      else ok(`AA-priced model keeps its list price ${wantList} (${listRow.name})`);
    }
    // the ÷0 guard: a $0-priced row shows an honest dash under Score per $1M
    const valueCells = await page.evaluate((lbl) => {
      const el = [...document.querySelectorAll('.cmp-label')]
        .find(e => (e.querySelector('span') || {}).textContent?.trim() === lbl);
      if (!el) return null;
      const cells = [];
      let sib = el.nextElementSibling;
      while (sib && sib.classList.contains('cmp-cell')) { cells.push(sib); sib = sib.nextElementSibling; }
      return cells.map(c => c.textContent.trim());
    }, 'Score per $1M');
    if (!valueCells || valueCells.length !== 2) fail('Score per $1M row not found');
    else if (seller.in === 0 && !valueCells[0].startsWith('—'))
      fail(`$0-priced model must show an honest dash under value, got "${valueCells[0]}"`);
    else if (seller.in === 0) ok('÷0 guard holds on the page: $0-priced model shows value dash');
    await page.screenshot({ path: SHOTS + '/compare-price-ladder.png' });
  }

  // ── 6. Unknown slug cleans up to empty state ──
  await page.goto(BASE + '#/compare?models=does-not-exist', { waitUntil: 'networkidle' });
  await page.waitForSelector('.panel-lab .chip', { timeout: 10000 });
  if (page.url().includes('models=')) fail('unknown-only URL should be cleaned, got ' + page.url());
  else ok('fully-unknown deep link falls back to empty state (URL cleaned)');

  // ── 7. 5-model cap: autocomplete disabled ──
  await page.goto(BASE + '#/compare?models=' + top5.map(r => slugify(r.name)).join(','), { waitUntil: 'networkidle' });
  await page.waitForSelector('.cmp-headcell', { timeout: 10000 });
  if ((await heads().count()) !== 5) fail('cap deep link should show 5 columns, got ' + (await heads().count()));
  else ok('5-model deep link loads at cap');
  if ((await page.locator('.cmp-toolbar input.input[disabled]').count()) !== 1) fail('autocomplete should be disabled at cap');
  else ok('add-model disabled at 5/5 (cap enforced)');
  const capTag = (await page.locator('.cmp-toolbar .tag').first().innerText()).trim();
  if (capTag !== '5/5') fail('cap tag, got ' + capTag);
  else ok('counter tag shows 5/5');
  await page.screenshot({ path: SHOTS + '/compare-cap5.png' });

  // ── 8. Navbar pill entry seeds URL from home checkboxes ──
  await page.goto(BASE, { waitUntil: 'networkidle' });
  await page.waitForSelector('.b-table .table tbody tr');
  await page.locator('label.switch:has-text("Compare")').click();
  await page.locator('.b-table .table tbody tr .b-checkbox input').nth(0).click({ force: true });
  await page.locator('.b-table .table tbody tr .b-checkbox input').nth(1).click({ force: true });
  await page.waitForTimeout(400);
  await page.click('.compare-pill');
  await page.waitForSelector('.cmp-headcell', { timeout: 10000 });
  await page.waitForTimeout(400);
  const pillSlugs = decodeURIComponent(page.url().split('models=')[1] || '').split(',');
  if (pillSlugs.length !== 2) fail('pill entry should seed 2 slugs, got ' + pillSlugs);
  else ok('navbar pill → /compare seeds URL with checked models (2)');
  // clearing returns to empty state
  await page.click('.cmp-toolbar button:has-text("Clear all")');
  await page.waitForSelector('.panel-lab .chip', { timeout: 10000 });
  ok('Clear all returns to the empty state');

  // ── 9. Home panel "Full comparison" CTA ──
  await page.goto(BASE, { waitUntil: 'networkidle' });
  await page.waitForSelector('.b-table .table tbody tr');
  await page.locator('label.switch:has-text("Compare")').click();
  await page.locator('.b-table .table tbody tr .b-checkbox input').nth(0).click({ force: true });
  await page.locator('.b-table .table tbody tr .b-checkbox input').nth(1).click({ force: true });
  await page.waitForTimeout(400);
  await page.locator('button:has-text("Full comparison")').click();
  await page.waitForSelector('.cmp-headcell', { timeout: 10000 });
  if (!page.url().includes('/compare')) fail('panel CTA should route to /compare, got ' + page.url());
  else ok('home panel "Full comparison" CTA → /compare');

  // ── 10. Mobile 390px: grid scrolls horizontally ──
  const mob = await browser.newPage({ viewport: { width: 390, height: 844 } });
  await mob.addInitScript(() => window.localStorage.setItem('bl_card_v1', JSON.stringify({ version: 1, on: false })));
  // CI-box hardening: goto can exceed the 30s default when the gate's  // preview server + chromium contend for CPU (stats-36 gate flakes)
  mob.setDefaultNavigationTimeout(60000);
  mob.on('pageerror', e => errors.push('mobile pageerror: ' + e.message));
  await mob.goto(BASE + '#/compare?models=' + top3.map(r => slugify(r.name)).join(','), { waitUntil: 'networkidle' });
  await mob.waitForSelector('.cmp-headcell', { timeout: 10000 });
  const scroll = await mob.locator('.cmp-scroll').evaluate(el => ({ sw: el.scrollWidth, cw: el.clientWidth }));
  if (scroll.sw <= scroll.cw) fail(`mobile grid should overflow-x (sw=${scroll.sw}, cw=${scroll.cw})`);
  else ok(`mobile 390px: comparison scrolls horizontally (${scroll.sw}px > ${scroll.cw}px)`);
  const labelVisible = await mob.locator('.cmp-label').first().isVisible();
  if (!labelVisible) fail('sticky label column should stay visible on mobile');
  else ok('sticky metric labels visible on mobile');
  await mob.screenshot({ path: SHOTS + '/compare-mobile.png' });

  // ── stats-92 prep: exact slug map (mirrors modelSlugs — suffix order) ──
  const slugMap = new Map();
  {
    const used = new Set();
    const assign = (r) => {
      let s = slugify(r.name); const base = s; let n = 2;
      while (used.has(s)) s = `${base}-${n++}`;
      used.add(s); slugMap.set(r.name, s);
    };
    for (const r of pivotAll) assign(r);
    for (const r of (data.card_models || [])) if (!slugMap.has(r.name)) assign(r);
  }
  const fs1 = (v) => (v === null || v === undefined ? '—' : Number.isInteger(v) ? String(v) : v.toFixed(1));
  // row cells helper: .cmp-grid children after a .cmp-label until the next row/group
  // (label match uses the FIRST span — the label div also carries the hint text)
  const rowCells = (bench) => page.evaluate((b) => {
    const kids = [...document.querySelectorAll('.cmp-grid > *')];
    let i = kids.findIndex(k => k.classList.contains('cmp-label') && k.querySelector('span')?.textContent.trim() === b);
    if (i < 0) return null;
    const out = [];
    for (let j = i + 1; j < kids.length && !kids[j].classList.contains('cmp-label') && !kids[j].classList.contains('cmp-group'); j++) out.push(kids[j].textContent.trim());
    return out;
  }, bench);

  // ── 11. stats-92: creator-reported benchmarks join Side by side ──
  const vendorRows = (data.card_models || []).filter(r => Array.isArray(r.vendor_scores) && r.vendor_scores.length);
  if (vendorRows.length < 2) fail('snapshot should carry >=2 vendor-scored census models');
  const longcat = vendorRows.find(r => /longcat/i.test(r.name)) || vendorRows[0];
  const mate = vendorRows.find(r => r.name !== longcat.name
    && r.vendor_scores.some(v => longcat.vendor_scores.some(w => w.benchmark === v.benchmark)));
  const pair = [longcat, mate].filter(Boolean);
  const shared = mate
    ? longcat.vendor_scores.filter(w => mate.vendor_scores.some(v => v.benchmark === w.benchmark)).map(w => w.benchmark)
    : [];
  console.log('vendor pair:', pair.map(r => r.name).join(' + '), '| shared benchmarks:', shared.length);
  await page.goto(BASE + '#/compare?models=' + pair.map(r => slugMap.get(r.name)).join(','), { waitUntil: 'networkidle' });
  await page.waitForSelector('.cmp-headcell', { timeout: 10000 });
  await page.waitForTimeout(400);
  if ((await heads().count()) !== pair.length) fail('vendor pair should load columns, got ' + (await heads().count()));
  else ok('census pair loads side by side');
  // census honesty: dash Global Score + census chip on every census column
  const headNums = await page.locator('.cmp-headcell .num').allInnerTexts();
  if (headNums.some(t => t.trim() !== '—')) fail('census columns must show dash Global Score, got ' + JSON.stringify(headNums));
  else ok('census columns show honest dash Global Score');
  const mutedChips = await page.locator('.cmp-headcell .tag-lab.muted').count();
  if (mutedChips !== pair.length) fail(`expected ${pair.length} census chips, got ${mutedChips}`);
  else ok('census columns carry the OR-only chip');
  // the vendor group renders with its disclaimer + qualifier cells
  const vendorLabel = page.locator('.cmp-group', { hasText: 'Creator-reported benchmarks' });
  if ((await vendorLabel.count()) !== 1) fail('Creator-reported benchmarks group missing');
  else ok('Creator-reported benchmarks group renders');
  if (!/not measured by us/i.test(await vendorLabel.innerText())) fail('vendor group hint missing the disclaimer');
  else ok('vendor group hint carries the self-reported disclaimer');
  // no winner highlighting inside the vendor group (claims, not measured)
  const winnersAfterVendor = await page.evaluate(() => {
    const kids = [...document.querySelectorAll('.cmp-grid > *')];
    const vi = kids.findIndex(k => k.classList.contains('cmp-group') && /creator-reported/i.test(k.textContent));
    if (vi < 0) return -1;
    return kids.slice(vi + 1).filter(k => k.classList.contains('winner-cell')).length;
  });
  if (winnersAfterVendor !== 0) fail(`creator-reported rows must have no teal winner cells, got ${winnersAfterVendor}`);
  else ok('no winner highlighting in the creator-reported group');
  // a shared benchmark row shows BOTH creator numbers with qualifiers
  if (shared.length) {
    const cells = await rowCells(shared[0]);
    const want = pair.map(r => fs1(r.vendor_scores.find(v => v.benchmark === shared[0]).score));
    if (!cells || cells.length !== 2 || cells.some(c => c === '—')) fail(`shared row "${shared[0]}" should hold 2 creator numbers, got ${JSON.stringify(cells)}`);
    else if (!want.every((w, i) => cells[i].includes(w))) fail(`shared row numbers mismatch: want ${JSON.stringify(want)}, got ${JSON.stringify(cells)}`);
    else if (!cells.every(c => /in-house|cited|reported/.test(c))) fail(`shared row cells missing qualifiers: ${JSON.stringify(cells)}`);
    else ok(`shared benchmark "${shared[0]}" compares both creators (${cells.map(c => c.split(' ')[0]).join(' vs ')})`);
  }
  // footnote disclaimer visible when creator rows are on the page
  if (!/self-reported, <b>not measured by us<\/b>|not measured by us/.test(await page.locator('.panel-lab.mt .row.mt-sm').last().innerText().catch(() => ''))) {
    // tolerant check: just look for the sentence anywhere on the page
    const bodyTxt = await page.locator('section').innerText();
    if (!/Creator-reported benchmarks.*are claims|not measured by us/s.test(bodyTxt)) fail('vendor footnote disclaimer missing');
    else ok('footnote disclaimer present');
  } else ok('footnote disclaimer present');
  // picker search now finds census models with their creator-score status
  // (the store still holds the vendor pair — deep links live in the SPA
  // store — so clear the selection to reach the empty state first)
  await page.goto(BASE + '#/compare', { waitUntil: 'networkidle' });
  await page.waitForSelector('.cmp-headcell', { timeout: 10000 });
  await page.click('.cmp-toolbar button:has-text("Clear all")');
  await page.waitForSelector('.panel-lab .chip', { timeout: 10000 });
  await page.fill('.panel-lab input', longcat.name.split(' ').slice(0, 2).join(' '));
  await page.waitForTimeout(600);
  const opt = page.locator('.dropdown-item', { hasText: longcat.name }).first();
  if (!(await opt.isVisible().catch(() => false))) fail('picker search should surface census models');
  else if (!/creator scores/.test(await opt.innerText())) fail('census picker option should say "creator scores", got: ' + (await opt.innerText()));
  else ok(`picker search surfaces "${longcat.name}" with creator-score status`);

  // ── 12. stats-92: unranked rows compare honestly (no ghost rating) ──
  const unranked = [...closedRows, ...openRows].find(r => r.unranked && (r['Artificial Analysis'] != null));
  if (unranked) {
    await page.goto(BASE + '#/compare?models=' + slugMap.get(top3[0].name) + ',' + slugMap.get(unranked.name), { waitUntil: 'networkidle' });
    await page.waitForSelector('.cmp-headcell', { timeout: 10000 });
    await page.waitForTimeout(400);
    const ghost = await page.evaluate((unName) => {
      const cols = [...document.querySelectorAll('.cmp-headcell')];
      const col = cols.find(c => c.textContent.includes(unName));
      if (!col) return { found: false };
      return {
        found: true,
        num: col.querySelector('.num')?.textContent.trim(),
        chip: col.textContent.includes('unranked'),
        crown: /wins/.test(col.textContent),
        value: (() => {
          const kids = [...document.querySelectorAll('.cmp-grid > *')];
          let i = kids.findIndex(k => k.classList.contains('cmp-label') && /Score per/.test(k.textContent));
          if (i < 0) return null;
          return kids[i + 1 + cols.findIndex(c => c.textContent.includes(unName))]?.textContent.trim();
        })(),
      };
    }, unranked.name);
    if (!ghost.found) fail('unranked column not found in compare');
    else if (ghost.num !== '—') fail(`unranked Global Score must be dash, got ${ghost.num} (stats-90 ghost-rating leak)`);
    else if (!ghost.chip) fail('unranked column missing the unranked chip');
    else if (ghost.crown) fail('unranked column must never carry a wins crown');
    else if (ghost.value !== null && !/—/.test(ghost.value)) fail(`unranked Value must be dash, got ${ghost.value}`);
    else ok('unranked column: dash Global Score, unranked chip, no crown, dash Value');
    // vendor group must NOT render for a selection without vendor models
    const vGroups = await page.locator('.cmp-group', { hasText: 'Creator-reported benchmarks' }).count();
    if (vGroups !== 0) fail('creator-reported group must hide when no selected model reports scores');
    else ok('creator-reported group stays hidden without vendor models');
    // regression: the ranked column still shows its real blend score
    const rankedNum = await page.evaluate((rkName) => {
      const col = [...document.querySelectorAll('.cmp-headcell')].find(c => c.textContent.includes(rkName));
      return col?.querySelector('.num')?.textContent.trim();
    }, top3[0].name);
    if (rankedNum !== fs1(mirrorScore(top3[0]))) fail(`ranked Global Score changed: want ${fs1(mirrorScore(top3[0]))}, got ${rankedNum}`);
    else ok(`ranked column keeps its blend score (${rankedNum})`);
  }

  // ── 13. stats-105: archived cells on the full comparison page ──
  // The stats-104 lane must agree across surfaces: the leaderboard pivot and
  // this page render the last-known value DIMMED + STAMPED where a source
  // removed the cell (the home side-by-side panel is covered in home.e2e).
  // Conditional per convention — an archive-free snapshot keeps the lane
  // silent, not failing.
  const arch105Model = [...closedRows, ...openRows].find(r => !r.unranked
    && r['Artificial Analysis'] == null
    && (META[r.name]?.archived_scores || {})['Artificial Analysis']);
  if (!arch105Model) ok('stats-105: no archived AA cell in this snapshot (lane correctly silent)');
  else {
    await page.goto(BASE + '#/compare?models=' + slugMap.get(top3[0].name) + ',' + slugMap.get(arch105Model.name), { waitUntil: 'networkidle' });
    await page.waitForSelector('.cmp-headcell', { timeout: 10000 });
    await page.waitForTimeout(400);
    const arch = await page.evaluate((mName) => {
      const kids = [...document.querySelectorAll('.cmp-grid > *')];
      // NB: the label renders the SHORT name — first span is 'AA', the div
      // also carries the hint span (mirrors section 5b's match)
      const i = kids.findIndex(k => k.classList.contains('cmp-label') && k.querySelector('span')?.textContent.trim() === 'AA');
      if (i < 0) return { row: false };
      const cols = [...document.querySelectorAll('.cmp-headcell')];
      const ci = cols.findIndex(c => c.textContent.includes(mName));
      if (ci < 0) return { row: true, col: false };
      const cell = kids[i + 1 + ci];
      const main = cell?.querySelector('.cmp-main');
      return {
        row: true, col: true,
        text: main?.textContent.trim(),
        dim: main ? main.style.opacity === '0.55' : false,
        tip: main?.getAttribute('title') || '',
        link: !!cell?.querySelector('.arch-link'),
      };
    }, arch105Model.name);
    const aRec = META[arch105Model.name].archived_scores['Artificial Analysis'];
    const want = fs1(aRec.value);
    if (!arch.row) fail('Artificial Analysis row missing on the comparison page');
    else if (!arch.col) fail(`column for "${arch105Model.name}" missing`);
    else if (!arch.text || !arch.text.includes(want)) fail(`archived AA cell should render ${want}, got "${arch.text}"`);
    else if (!arch.dim) fail('archived AA cell should render dimmed (opacity .55)');
    else if (!(arch.tip.includes('Last known score') && arch.tip.includes('last seen'))) fail('archived AA tooltip missing the last-seen stamp: ' + arch.tip);
    else if (META[arch105Model.name]?.archive_links?.aa && !arch.link) fail('archived AA cell missing the verified source link');
    else ok(`full comparison renders the archived AA cell dimmed + stamped (${want}, last seen ${String(aRec.last_seen).slice(0, 10)})`);
  }

  if (errors.length) fail('page errors: ' + errors.join(' | '));
  else ok('zero console/page errors');

  await browser.close();
  console.log(process.exitCode ? 'COMPARE SMOKE FAILED' : 'COMPARE SMOKE PASSED');
})().catch(e => { console.error('FATAL:', e); process.exit(1); });
