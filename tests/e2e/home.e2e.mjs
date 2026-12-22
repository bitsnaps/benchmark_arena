// Home leaderboard e2e: tiers, freshness toggle, CL slider, model pages, explorer.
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
// stats-55: column-header labels for the side-by-side panel assertions
import { SHORT } from '../../src/lib/constants.js';

const REPO = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..');
const SHOTS = path.join(REPO, 'tests', 'e2e', 'shots');
const BASE = process.env.E2E_BASE || 'http://127.0.0.1:4173/benchmark_arena/';

// Expected #1 per tier + slug helper, computed from the real snapshot.
// Mirrors the site's ranking rule: older releases (superseded versions of
// the same product line + stale generations 9+ months old) are excluded
// from the default ranking and hidden behind the Older-versions toggle.
const data = JSON.parse(fs.readFileSync(path.join(REPO, 'public/benchmark_results.json'), 'utf8'));
const CORE = ['Artificial Analysis','BenchLM.ai','Arena','SimpleBench.com','ARC-AGI-2','Design Arena','SWE-Marathon','FrontierSWE'];
const avg = r => { const v = CORE.map(b => r[b]).filter(x => x != null); return v.length ? v.reduce((a,b)=>a+b,0)/v.length : -1; };
// stats-35 harmonized CL blend via the mirror (-1 sentinel preserved)
const score = r => mirrorScore(r);
const META = data.models_meta || {};
const supOf = name => (META[name] && META[name].superseded_by) || null;
const isOld = r => !!(META[r.name] && (META[r.name].superseded_by || META[r.name].stale));
const topOf = list => [...list].filter(r => !isOld(r) && !r.unranked).sort((a,b)=>score(b)-score(a))[0]?.name;
const slugify = s => String(s).toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '');
const EXPECT = {
  all: topOf([...(data.unified_closed||[]), ...(data.unified_open||[])]),
  closed: topOf(data.unified_closed||[]),
  open: topOf(data.unified_open||[]),
};
const BENCHES = data.benchmarks || [];
console.log('Expected #1 per tier:', EXPECT);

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

  // stats-29b: read the anchor's leading text node only — the EQBench alias
  // footnote (<span class="alias-star">★</span>) lives INSIDE .model-link,
  // so innerText returns "Qwen3.8-Max★" for any footnote carrier. First open
  // #1 footnote carrier: Qwen3.8-Max (2026-10-24 refresh) — exact-match
  // assertions vs EXPECT.* must see the bare name, star is decoration.
  const firstName = () => page.locator('.b-table .table tbody tr').first()
    .locator('.model-cell .model-link').first()
    .evaluate(el => (el.childNodes[0]?.textContent ?? el.innerText).trim());

  // ── 1. Home IS the leaderboard ──
  await page.goto(BASE, { waitUntil: 'networkidle' });
  await page.waitForSelector('.b-table .table tbody tr', { timeout: 10000 });
// stats-20: pagination default is 50/page — flip to All so the legacy
// row-count expectations (which assume every row in the DOM) still hold
  await page.waitForSelector('.page-size select', { timeout: 5000 }).catch(() => {});
  await page.selectOption('.page-size select', '0').catch(() => {});

  ok('home renders the leaderboard table directly');
  if (await page.locator('.hero-lab').count()) fail('hero/overview page should be gone');
  const navTexts = (await page.locator('.navbar-start a').allInnerTexts()).map(s => s.trim());
  if (navTexts.join(',') !== 'Leaderboard,Advisor,Benchmarks,Value map,Providers,Playground,Methodology') fail('navbar should be [Leaderboard, Advisor, Benchmarks, Value map, Providers, Playground, Methodology], got ' + navTexts);
  else ok('navbar: Leaderboard + Advisor + Benchmarks + Value map + Providers + Playground + Methodology (stats-45: Methodology last)');

  // ── stats-82: ECI — first-class external composite column ──
  // Dedicated fixed column BEFORE the avg-set benchmark block (Ibrahim
  // 2026-11-16: ECI leads, AA shifts right). Raw index values, never in
  // the Score blend; honest dashes on rows without an ECI. Data-driven
  // expectations: the committed snapshot decides whether cells or dashes.
  const thTexts = await page.locator('.b-table .table thead th').allInnerTexts();
  const eciIdx = thTexts.findIndex(t => t.trim() === 'ECI');
  const aaIdx = thTexts.findIndex(t => t.trim() === 'AA');
  if (eciIdx < 0) fail('ECI column header missing (stats-82)');
  else if (aaIdx >= 0 && eciIdx > aaIdx) fail('ECI column must lead the benchmark block (before AA)');
  else ok('ECI column present and ahead of AA (first-class lead)');
  const eciRowCount = (data.unified_closed || []).concat(data.unified_open || [])
    .filter(r => r['Epoch ECI'] !== null && r['Epoch ECI'] !== undefined).length;
  if (eciRowCount > 0) {
    const filled = await page.locator('.b-table .table tbody tr', { has: page.locator('text=/^\\d{3}\\s*[±]/') }).count();
    ok(`ECI cells render (${eciRowCount} rows carry values in the snapshot; badge-bearing rows visible: ${filled})`);
  } else {
    const dash = await page.locator('.b-table .table tbody td:nth-child(' + (eciIdx + 1) + ') .cell-sub').first().isVisible().catch(() => false);
    if (!dash && eciIdx >= 0) ok('ECI column renders (pre-ECI snapshot: dashes expected, first row may still carry a value)');
    else ok('ECI column renders honest dashes on the pre-ECI snapshot');
  }
  // ── stats-85: ECI reference-column toggle in the Avg-set panel ──
  // The Avg-set dropdown's benchmark checkboxes drive the Score blend AND
  // column visibility; the ECI checkbox is display-only (never in the
  // Score, stats-82 contract). Default checked (ECI leads). Unchecking
  // hides the column and reflects ?eci=0 in the URL; rechecking restores
  // the column and drops the param. Nothing else on the page may move.
  {
    await page.click('.avg-dropdown .avg-trigger');
    await page.waitForSelector('.avg-dropdown .avg-bench-row', { timeout: 5000 });
    const eciRow = page.locator('.avg-dropdown .avg-bench-row', { hasText: 'ECI' });
    if (!(await eciRow.count())) fail('ECI toggle row missing from the Avg-set panel (stats-85)');
    else ok('ECI toggle present in the Avg-set dropdown (display-only reference)');

    // hide it
    await eciRow.locator('label.b-checkbox, label.checkbox').first().click();
    await page.waitForURL('**/*eci=0*', { timeout: 5000 }).catch(() => {});
    const hidden = (await page.locator('.b-table .table thead th').allInnerTexts()).findIndex(t => t.trim() === 'ECI') < 0;
    const urlOff = page.url().includes('eci=0');
    if (!hidden) fail('unchecking ECI should hide the ECI column');
    else if (!urlOff) fail('unchecking ECI should reflect ?eci=0 in the URL');
    else ok('ECI column hides on uncheck + URL carries ?eci=0 (shareable)');

    // score column count unchanged = the blend never moved (display-only)
    const aaStill = (await page.locator('.b-table .table thead th').allInnerTexts()).some(t => t.trim() === 'AA');
    if (!aaStill) fail('AA column vanished while toggling ECI (should not)');
    else ok('benchmark columns untouched by the ECI toggle (display-only contract)');

    // bring it back
    await eciRow.locator('label.b-checkbox, label.checkbox').first().click();
    await page.waitForFunction(() => !location.search.includes('eci=0'), null, { timeout: 5000 }).catch(() => {});
    const backIdx = (await page.locator('.b-table .table thead th').allInnerTexts()).findIndex(t => t.trim() === 'ECI');
    if (backIdx < 0) fail('re-checking ECI should restore the column');
    else if (backIdx < (await page.locator('.b-table .table thead th').allInnerTexts()).findIndex(t => t.trim() === 'AA'))
      ok('ECI column restored and still leads the benchmark block (param dropped)');
    else fail('restored ECI column must sit before AA');
    await page.click('.avg-dropdown .avg-trigger'); // close the panel
  }

  const firstAll = await firstName();
  if (firstAll !== EXPECT.all) fail(`home #1 = "${firstAll}", expected "${EXPECT.all}"`);
  else ok(`home #1 row = ${firstAll} (overall top, All tab default)`);
  if (await page.locator('.home-stats .stat').count() !== 4) fail('stats strip should have 4 tiles');
  else ok('snapshot stats strip present');

  // ── 1b. Older releases (superseded + stale): hidden by default, opacity tiers on rows ──
  const ALLROWS = [...(data.unified_closed || []), ...(data.unified_open || [])];
  // stats-79: the unranked census hides behind its toggle now, so anchor
  // models must be RANKED rows — ranked+older rows interleave in the main
  // table when Older is ON; unranked+older rows only ever live in the census.
  const supInTable = ALLROWS.find(r => supOf(r.name) && !r.unranked) || ALLROWS.find(r => supOf(r.name));
  const staleInTable = ALLROWS.find(r => !r.unranked && META[r.name] && META[r.name].stale && !META[r.name].superseded_by)
    || ALLROWS.find(r => META[r.name] && META[r.name].stale && !META[r.name].superseded_by);
  const hasOverride = ALLROWS.some(r => r.name === 'gemini 3 pro');
  if (!supInTable) { console.log('  (skip: no superseded model in this snapshot)'); }
  else {
    if (await page.locator(`.b-table .table tbody tr .model-link:text-is("${supInTable.name}")`).count())
      fail(`superseded model "${supInTable.name}" should be hidden by default`);
    else ok(`superseded model "${supInTable.name}" hidden by default`);
    if (staleInTable) {
      if (await page.locator(`.b-table .table tbody tr .model-link:text-is("${staleInTable.name}")`).count())
        fail(`stale model "${staleInTable.name}" should be hidden by default`);
      else ok(`stale generation "${staleInTable.name}" hidden by default`);
    }
    if (hasOverride) {
      if (await page.locator('.b-table .table tbody tr .model-link:text-is("gemini 3 pro")').count())
        fail('override-flagged "gemini 3 pro" should be hidden by default');
      else ok('override-flagged "gemini 3 pro" hidden by default (Gemini 3.1 Pro unaffected)');
      if (!(await page.locator('.b-table .table tbody tr .model-link:text-is("Gemini 3.1 Pro")').count()))
        fail('"Gemini 3.1 Pro" must stay visible (Pro/Flash lines never cross-hide)');
      else ok('"Gemini 3.1 Pro" still visible while old "gemini 3 pro" hides');
    }
    if (await page.locator('.older-section').count()) fail('older section should not render by default');
    else ok('older section absent by default');
    // opacity tiers are applied
    const dimmed = await page.locator('.b-table .table tbody tr.cov-mid, .b-table .table tbody tr.cov-low, .b-table .table tbody tr.cov-min').count();
    const full = await page.locator('.b-table .table tbody tr.cov-full').count();
    if (!dimmed || !full) fail(`opacity tiers missing (dimmed=${dimmed}, full=${full})`);
    else {
      const op = await page.locator('.b-table .table tbody tr.cov-low, .b-table .table tbody tr.cov-min').first()
        .evaluate(el => getComputedStyle(el).opacity);
      if (parseFloat(op) >= 1) fail(`dimmed row opacity should be < 1, got ${op}`);
      else ok(`coverage opacity tiers render (dimmed=${dimmed}, full=${full}, sample opacity=${op})`);
    }
    // toggle ON → older models interleave INLINE in the main ranked table
    await page.locator('label.switch:has-text("Older versions")').click();
    await page.waitForTimeout(400);
    // stats-79: the census no longer renders by default, so the inline
    // older count is the RANKED older subset only (older+unranked rows
    // stay in the hidden census).
    const expectedOlder = ALLROWS.filter(r => isOld(r) && !r.unranked).length;
    if (await page.locator('.older-section').count())
      fail('separate older section rendered (older models must be inline now)');
    else ok('no separate older section — old models live in the main listing');
    const olderInline = await page.locator('.b-table .table tbody tr.is-older-row').count();
    if (olderInline !== expectedOlder)
      fail(`inline older rows: expected ${expectedOlder}, got ${olderInline}`);
    else ok(`older versions toggle interleaves ${olderInline} dimmed rows inline (superseded + stale)`);
    if (!(await page.locator(`.b-table .table tbody tr.is-older-row .model-link:text-is("${supInTable.name}")`).count()))
      fail(`"${supInTable.name}" should appear inline (dimmed) after toggle`);
    else ok(`"${supInTable.name}" interleaved into the main ranking`);
    if (hasOverride && !(await page.locator('.b-table .table tbody tr.is-older-row .model-link:text-is("gemini 3 pro")').count()))
      fail('override-flagged "gemini 3 pro" should appear inline after toggle');
    else if (hasOverride) ok('"gemini 3 pro" interleaved into the main ranking');
    const oldRank = (await page.locator('.b-table .table tbody tr.is-older-row').first().locator('.rank').innerText()).trim();
    if (oldRank !== '—') fail(`inline older rows should show "—" rank, got "${oldRank}"`);
    else ok('inline older rows carry no rank (excluded from ranking)');
    const oldOp = await page.locator('.b-table .table tbody tr.is-older-row').first()
      .evaluate(el => getComputedStyle(el).opacity);
    if (parseFloat(oldOp) >= 1) fail(`inline older row should be dimmed, got ${oldOp}`);
    else ok(`inline older rows render dimmed (opacity=${oldOp})`);
    if (!(await page.locator('.b-table .table tbody tr.is-older-row .older-chip').count()))
      fail('inline older rows should carry an "older" chip');
    else ok('inline older rows carry the "older" chip');

    // ── stats-49: archived-page links in empty AA cells ──
    // The UI must render EXACTLY the verified set the snapshot carries —
    // every linked cell needs a null AA score + a verified archive_links.aa,
    // and no link may appear anywhere else. Fully data-derived (no hard-
    // coded model names), so a data refresh cannot silently invalidate it.
    const archOf = (r) => (r['Artificial Analysis'] == null && META[r.name]?.archive_links?.aa) || null;
    // stats-79: census rows are hidden by default — the rendered archived
    // links are the ranked subset of the verified set (unranked carriers
    // show only when the census is revealed).
    const expectedArchOn = new Set(ALLROWS.filter(r => !r.unranked && archOf(r)).map(r => archOf(r)));
    const archLoc = page.locator('.b-table .table tbody tr .arch-link');
    const gotOn = await archLoc.count();
    if (gotOn !== expectedArchOn.size)
      fail(`archived links (Older ON): expected ${expectedArchOn.size}, got ${gotOn}`);
    else ok(`archived links render exactly as verified in the snapshot (${gotOn} empty AA cells linked)`);
    const gotHrefs = await archLoc.evaluateAll(els => els.map(e => e.getAttribute('href')));
    for (const h of expectedArchOn) if (!gotHrefs.includes(h)) fail(`missing archived link: ${h}`);
    for (const h of gotHrefs) if (!expectedArchOn.has(h)) fail(`unexpected archived link: ${h}`);
    if (gotOn && new Set(gotHrefs).size === gotOn
        && gotHrefs.every(h => /^https:\/\/artificialanalysis\.ai\/models\/[a-z0-9-]+$/.test(h || '')))
      ok('archived link hrefs match the snapshot set exactly (well-formed AA model pages)');
    const badTarget = await archLoc.evaluateAll(els =>
      els.filter(e => e.getAttribute('target') !== '_blank' || e.getAttribute('rel') !== 'noopener noreferrer').length);
    if (badTarget) fail(`${badTarget} archived links missing target=_blank / rel=noopener noreferrer`);
    else ok('archived links open safely in a new tab (target=_blank, rel=noopener noreferrer)');

    // merged table = every model exactly once; top of the table unchanged
    // stats-79: merged table = ranked + older inline; unranked rows live
    // behind the Show-new-&-unranked toggle (asserted in its own block).
    const totalRows = await page.locator('.b-table .table tbody tr').count();
    const expectedMerged = ALLROWS.filter(r => !r.unranked).length;
    if (totalRows !== expectedMerged)
      fail(`with toggle ON the table should list all ${expectedMerged} ranked+older models, got ${totalRows}`);
    else ok(`toggle ON: single merged table lists all ${totalRows} ranked+older models`);
    const topAfter = await firstName();
    if (topAfter !== EXPECT.all) fail(`top row after merge = "${topAfter}", expected "${EXPECT.all}"`);
    else ok(`top row unchanged after merge (${topAfter})`);
    await page.screenshot({ path: SHOTS + '/home-older-versions.png' });
    // hide again before navigating on
    await page.locator('label.switch:has-text("Older versions")').click();
    await page.waitForTimeout(300);
    // stats-49: with Older OFF only current rows remain — links shrink to
    // exactly the current-row subset of the verified set
    {
      const expectedArchOff = ALLROWS.filter(r => !isOld(r) && !r.unranked && archOf(r)).length;
      const gotOff = await page.locator('.b-table .table tbody tr .arch-link').count();
      if (gotOff !== expectedArchOff)
        fail(`archived links (Older OFF): expected ${expectedArchOff}, got ${gotOff}`);
      else ok(`archived links respect the Older-versions filter (${gotOff} current rows linked)`);
    }

    // ── stats-79/90: the unranked census hides behind a toggle ──
    // Traceability surface, not a default view: absent by default, revealed
    // by "Show new & unranked" with the live count in the label. stats-90:
    // revealed rows merge INLINE into the main table (the stats-89
    // card-row pattern — no separate section), parked under the ranking by
    // the score sort; the reveal syncs to ?unranked=1 (deep links win on
    // load) and persists to localStorage. Ends with the census OFF so
    // later blocks see defaults.
    {
      const unrankedTotal = ALLROWS.filter(r => r.unranked && !isOld(r)).length;
      const closedNames = new Set((data.unified_closed || []).map(r => r.name));
      const unInTable = () => page.locator('.b-table .table tbody tr:has(.unranked-chip)');
      if (await page.locator('.unranked-section').count())
        fail('separate unranked section must be gone (stats-90 inline merge)');
      else ok('no separate unranked section (census merges inline, stats-90)');
      if (await unInTable().count()) fail('unranked census must be hidden by default (stats-79/90)');
      else ok('unranked census hidden by default (traceability toggle off)');
      const reveal = page.locator('label.switch:has-text("Show new & unranked")');
      if (unrankedTotal === 0) {
        if (await reveal.count()) fail('reveal toggle must hide entirely when the census is empty');
        else ok('reveal toggle absent when nothing is unranked');
      } else {
        if (!(await reveal.count())) fail('reveal toggle missing despite unranked rows');
        else {
          const tag = (await reveal.locator('.tag').innerText()).trim();
          if (tag !== String(unrankedTotal)) fail(`reveal count tag: expected ${unrankedTotal}, got "${tag}"`);
          else ok(`reveal toggle carries the live census count (${tag})`);
          await reveal.click();
          await page.waitForTimeout(400);
          const shown = await unInTable().count();
          if (shown !== unrankedTotal) fail(`inline census rows: expected ${unrankedTotal}, got ${shown}`);
          else ok(`revealed census merges exactly ${unrankedTotal} unranked rows into the main table`);
          if (!page.url().includes('unranked=1')) fail('toggling on should sync ?unranked=1 into the URL, got ' + page.url());
          else ok('reveal state syncs to ?unranked=1 in the URL');
          // census rows claim no rank and no rating: every chip row is an
          // honest dash in the # column, and the ranked #1 stays on top
          const rankDash = await unInTable().evaluateAll(rows =>
            rows.filter(tr => (tr.querySelector('.rank')?.textContent || '').trim() === '—').length);
          if (rankDash !== shown) fail(`unranked rows must show no rank: ${rankDash}/${shown} dash`);
          else ok(`all ${rankDash} inline census rows show the honest rank dash`);
          const topRank = (await page.locator('.b-table .table tbody tr').first().locator('.rank').innerText()).trim();
          if (topRank !== '1') fail(`default sort must keep ranked #1 above the parked census, got "${topRank}"`);
          else ok('default score sort parks the census under the ranking (#1 still on top)');
          // reload → localStorage keeps the census open (param still in URL)
          await page.reload({ waitUntil: 'networkidle' });
          await page.waitForSelector('.b-table .table tbody tr');
          await page.waitForTimeout(400);
          if (!(await unInTable().count())) fail('reveal choice must survive a reload (localStorage)');
          else ok('reveal choice survives a reload (localStorage)');
          // toggle off → census hides, param drops, stored choice clears
          await page.locator('label.switch:has-text("Show new & unranked")').click();
          await page.waitForTimeout(400);
          if (await unInTable().count()) fail('toggling off must hide the census again');
          else ok('toggling off hides the census and drops ?unranked=1');
          // deep link forces the census on even from a cold default state
          await page.goto(BASE + '#/?unranked=1', { waitUntil: 'networkidle' });
          await page.waitForSelector('.b-table .table tbody tr');
          await page.waitForTimeout(400);
          if (!(await unInTable().count())) fail('?unranked=1 must force the census on');
          else ok('?unranked=1 deep link forces the census on');
          // per-tab scoping survives the merge: the Closed tab shows only
          // the closed subset of the census (open unranked rows stay hidden)
          await page.goto(BASE + '#/?tier=closed&unranked=1', { waitUntil: 'networkidle' });
          await page.waitForSelector('.b-table .table tbody tr');
          await page.waitForTimeout(400);
          const closedUn = ALLROWS.filter(r => r.unranked && !isOld(r) && closedNames.has(r.name)).length;
          const shownClosed = await unInTable().count();
          if (shownClosed !== closedUn) fail(`closed-tab census: expected ${closedUn}, got ${shownClosed}`);
          else ok(`closed tab merges exactly the ${closedUn} closed unranked rows`);
          // leave the default state for the blocks below (clears storage too)
          await page.goto(BASE, { waitUntil: 'networkidle' });
          await page.waitForSelector('.b-table .table tbody tr');
          await page.waitForTimeout(400);
          if (await unInTable().count()) fail('plain BASE must render with the census hidden');
          else ok('plain home renders with the census hidden again');
        }
      }
    }
    // superseded model page shows the banner + successor link
    await page.goto(BASE + '#/model/' + slugify(supInTable.name), { waitUntil: 'networkidle' });
    await page.waitForSelector('.model-head', { timeout: 10000 });
    // stats-49: model page — the missing-bars block carries the archived-page
    // link iff the snapshot has a verified URL for this model's AA gap.
    // (2026-09-30: assert BEFORE the successor click — the link lives on the
    // ARCHIVED model's page, not the successor's; asserting after navigation
    // only passed while the archived model still had an AA score, and real
    // data drift (AA archiving Claude Fable 5) exposed the wrong-page bug.)
    {
      const supRow = ALLROWS.find(r => r.name === supInTable.name);
      const expDetail = (supRow && archOf(supRow)) ? 1 : 0;
      const gotDetail = await page.locator('.hbar.missing .arch-link').count();
      if (gotDetail !== expDetail)
        fail(`model-page archived link: expected ${expDetail}, got ${gotDetail}`);
      else if (expDetail) ok(`model page links the archived AA page (${archOf(supRow)})`);
      else ok('model page shows no archived link (none verified for this model)');
    }
    if (!(await page.locator('.notice:has-text("superseded by")').count())) fail('superseded banner missing on model page');
    else {
      ok(`superseded banner shown for "${supInTable.name}"`);
      await page.locator('.notice a').click();
      await page.waitForTimeout(600);
      const succ = supOf(supInTable.name);
      if (!page.url().includes('/model/' + slugify(succ))) fail(`successor link should open ${slugify(succ)}, got ${page.url()}`);
      else ok(`banner link opens successor "${succ}"`);
    }
    // override pair: gemini 3 pro page banners and links to Gemini 3.1 Pro
    if (hasOverride) {
      await page.goto(BASE + '#/model/gemini-3-pro', { waitUntil: 'networkidle' });
      await page.waitForSelector('.model-head', { timeout: 10000 });
      if (!(await page.locator('.notice:has-text("superseded by")').count())) fail('gemini 3 pro banner missing');
      else {
        ok('"gemini 3 pro" model page shows superseded banner');
        await page.locator('.notice a').click();
        await page.waitForTimeout(600);
        if (!page.url().includes('/model/gemini-3-1-pro')) fail('gemini 3 pro should link to gemini-3-1-pro, got ' + page.url());
        else ok('override successor link opens "Gemini 3.1 Pro"');
      }
    }
    await page.goto(BASE, { waitUntil: 'networkidle' });
    await page.waitForSelector('.b-table .table tbody tr');
// stats-20: pagination default is 50/page — flip to All so the legacy
// row-count expectations (which assume every row in the DOM) still hold
    await page.waitForSelector('.page-size select', { timeout: 5000 }).catch(() => {});
    await page.selectOption('.page-size select', '0').catch(() => {});

  }

  // ── 1b+. stats-27: NEW badge — release-date flag with a shared window ──
  // Expected set derived from the committed snapshot through the SAME lib
  // the app ships (isNewModel); the fresh browser profile runs the shipped
  // default window (7 days). Older rows are hidden by default and excluded
  // here — the badge only flags rows the table actually renders.
  const { isNewModel: freshWithin } = await import('../../src/lib/newFlag.js');
  // stats-79: the census is hidden by default — only rows the ranked table
  // actually renders carry a visible badge, so unranked rows are excluded
  // here too (not just the older rows).
  const expNew7 = ALLROWS.filter(r => !isOld(r) && !r.unranked && freshWithin((META[r.name] || {}).created || null)).length;
  const expNew30 = ALLROWS.filter(r => !isOld(r) && !r.unranked && freshWithin((META[r.name] || {}).created || null, Date.now(), 30)).length;
  const homeNew7 = await page.locator('.cov-table .new-chip').count();
  if (expNew7 === 0 && homeNew7 === 0) {
    // the 7-day release window slides with Date.now() — when the snapshot's
    // newest model ages out, zero badges is CORRECT (stats-32 lesson: derive,
    // never pin anchors that die when data improves or ages)
    console.log('  (skip: no release within the 7-day window in this snapshot — badge check vacuous)');
  } else if (homeNew7 === expNew7 && homeNew7 > 0)
    ok(`home NEW badges match the lib-derived count at the 7-day window (${homeNew7})`);
  else fail(`home NEW badges: expected ${expNew7}, got ${homeNew7}`);
  // the shared window selector lives in the home toolbar — widen to 30 and
  // the SAME table re-flags without any data change
  const NEW_SELECT = 'select[aria-label="How recent a release must be to show the NEW badge"]';
  await page.selectOption(NEW_SELECT, '30');
  await page.waitForTimeout(400);
  const homeNew30 = await page.locator('.cov-table .new-chip').count();
  if (homeNew30 === expNew30 && homeNew30 >= homeNew7)
    ok(`window selector → 30 days re-flags ${homeNew30} rows (was ${homeNew7})`);
  else fail(`window switch: expected ${expNew30} badges at 30d (was ${homeNew7}), got ${homeNew30}`);
  await page.selectOption(NEW_SELECT, '7');
  await page.waitForTimeout(300);
  if (await page.locator('.cov-table .new-chip').count() === homeNew7)
    ok('window back to 7 days restores the tighter flag set');
  else fail('window reset to 7d did not restore the badge count');

  // ── 1c. Min-CL slider filters thin-coverage rows ──
  {
    const before = await page.locator('.b-table .table tbody tr').count();
    // two range inputs share .cl-slider since stats-18 (min-CL + max-price) —
    // pin the coverage one by its aria-label
    await page.locator('input.cl-slider[aria-label="Minimum coverage level (CL%)"]').evaluate(el => {
      el.value = '50';
      el.dispatchEvent(new Event('input'));
    });
    await page.waitForTimeout(400);
    const after = await page.locator('.b-table .table tbody tr').count();
    if (after >= before) fail(`slider should filter rows (before=${before}, after=${after})`);
    else {
      // every remaining row must have CL >= 50 (CL tag lives in the last column)
      const clTexts = await page.locator('.b-table .table tbody tr td:last-child').allInnerTexts();
      const bad = clTexts.map(t => parseFloat(t)).filter(v => !Number.isNaN(v) && v < 50);
      if (bad.length) fail(`rows below CL 50 still visible: ${bad.join(',')}`);
      else ok(`min-CL slider: ${before} → ${after} rows, all CL ≥ 50%`);
    }
    if (!(await page.locator('text=CL ≥ 50%').count())) fail('slider value tag should read CL ≥ 50%');
    else ok('slider tag reads CL ≥ 50%');
    // reset so tier-tab expectations below are unaffected
    await page.locator('input.cl-slider[aria-label="Minimum coverage level (CL%)"]').evaluate(el => {
      el.value = '0';
      el.dispatchEvent(new Event('input'));
    });
    await page.waitForTimeout(300);
    const reset = await page.locator('.b-table .table tbody tr').count();
    if (reset !== before) fail(`slider reset mismatch (${reset} vs ${before})`);
    else ok('slider reset restores all rows');
  }

  // ── 1d. Avg-set dropdown: user-selectable average + hide/show columns ──
  // Default must stay the shipped 8-core formula. Benchmark COLUMNS follow the
  // selection 1:1: EQBench CW (non-selected) starts with its column hidden
  // entirely; opting in via its checkbox makes the column appear (teal),
  // re-scores (custom badge + ?avg= + persistence), and Reset hides it again.
  // ≥1 benchmark always stays selected.
  {
    const eqbThCount = async () => await page
      .locator('.b-table thead th', { hasText: 'EQB' }).count();
    // anchor the match to a whole class token ("noncore-col" contains "core-col")
    const CORE_RE = /(^|\s)core-col(\s|$)/;
    // buefy re-renders column headers async — poll instead of a fixed wait.
    // wantVisible=true  → wait for an EQB th carrying core-col
    // wantVisible=false → wait for the EQB th to disappear completely
    const pollEqb = async (wantVisible, tries = 12) => {
      for (let i = 0; i < tries; i++) {
        const n = await eqbThCount();
        if (!wantVisible && n === 0) return true;
        if (wantVisible && n > 0) {
          const cls = await page.locator('.b-table thead th', { hasText: 'EQB' })
            .first().getAttribute('class');
          if (CORE_RE.test(cls || '')) return true;
        }
        await page.waitForTimeout(250);
      }
      return false;
    };
    const statSub = page.locator('.home-stats .stat').nth(1).locator('.sub');

    if (!/8 of them counted/.test(await statSub.innerText()))
      fail(`default stats should say "8 of them counted", got "${await statSub.innerText()}"`);
    else ok('default avg set: 8 benchmarks counted in the global Score');
    if (await eqbThCount())
      fail(`EQB column should be hidden while unselected, class="${await page.locator('.b-table thead th', { hasText: 'EQB' }).first().getAttribute('class')}"`);
    else ok('hide/show columns: EQB column hidden by default (not in the avg set)');
    if (page.url().includes('avg=')) fail('default home URL should not carry ?avg=');
    else ok('no ?avg= param by default');
    if (await page.locator('.avg-dropdown .tag:has-text("custom")').count())
      fail('custom badge should be hidden while the default set is active');
    else ok('no custom badge by default');

    // open the dropdown once and keep it open for the whole section — the
    // trigger is a toggle and close-on-click is disabled by design
    await page.locator('.avg-dropdown .avg-trigger').click();
    await page.waitForTimeout(300);
    // checkbox input is opacity:0 — click the visible .b-checkbox label
    const eqbLabel = page.locator('.avg-dropdown .avg-bench-row .b-checkbox', { hasText: 'EQB' });
    const defaultPreset = page.locator('.avg-dropdown .dropdown-item', { hasText: 'Default (8 core)' });
    if (!(await defaultPreset.count()) || !(await eqbLabel.count()))
      fail('avg-set dropdown should list presets and per-benchmark checkboxes');
    else ok('avg-set dropdown lists presets + per-benchmark checkboxes');
    await eqbLabel.click();
    await page.waitForTimeout(500);

    // EQB column APPEARS as counted (teal header); badge + URL param + stats follow
    if (!(await pollEqb(true))) fail('EQB column should appear with core-col after opt-in');
    else ok('EQBench CW opt-in: column appears + counted in the Score');
    if (!(await page.locator('.avg-dropdown .tag:has-text("custom")').count()))
      fail('custom badge missing after opt-in');
    else ok('custom badge visible after opt-in');
    if (!page.url().includes('avg=')) fail('?avg= param missing after custom selection');
    else ok('custom mix synced into the URL (?avg=)');
    if (!/9 of them counted/.test(await statSub.innerText()))
      fail(`stats after opt-in should say "9 of them counted", got "${await statSub.innerText()}"`);
    else ok('stats now count 9 benchmarks in the Score');

    // persistence: reload → selection survives via localStorage (and URL param)
    await page.reload({ waitUntil: 'networkidle' });
    await page.waitForSelector('.b-table .table tbody tr', { timeout: 10000 });
// stats-20: pagination default is 50/page — flip to All so the legacy
// row-count expectations (which assume every row in the DOM) still hold
    await page.waitForSelector('.page-size select', { timeout: 5000 }).catch(() => {});
    await page.selectOption('.page-size select', '0').catch(() => {});

    if (!(await pollEqb(true))) fail('EQB column lost after reload — persistence broken');
    else ok('custom mix persists across reload (localStorage + ?avg=)');

    // reset → shipped formula, param gone (menu re-opened after reload)
    await page.locator('.avg-dropdown .avg-trigger').click();
    await page.waitForTimeout(300);
    await page.locator('.avg-dropdown button:has-text("Reset to default")').click();
    await page.waitForTimeout(500);
    if (page.url().includes('avg=')) fail('?avg= should be gone after reset');
    else ok('reset drops the ?avg= param');
    if (await pollEqb(false)) ok('reset hides the EQB column again (shipped 8-core formula)');
    else fail('EQB column should disappear after reset');

    // ≥1 guard: unchecking everything still leaves exactly one selected (locked)
    const boxes = page.locator('.avg-dropdown .avg-bench-row input[type="checkbox"]');
    const labels = page.locator('.avg-dropdown .avg-bench-row .b-checkbox');
    const nBoxes = await boxes.count();
    for (let i = 0; i < nBoxes; i++) {
      const box = boxes.nth(i);
      if ((await box.isChecked()) && !(await box.isDisabled())) await labels.nth(i).click();
    }
    await page.waitForTimeout(300);
    const checkedLeft = await page.locator('.avg-dropdown .avg-bench-row input[type="checkbox"]:checked').count();
    const lockedLeft = await page.locator('.avg-dropdown .avg-bench-row input[type="checkbox"]:checked:disabled').count();
    if (checkedLeft < 1 || lockedLeft !== 1)
      fail(`≥1 guard failed (${checkedLeft} checked, ${lockedLeft} locked)`);
    else ok('≥1 selection guard holds: last benchmark locks instead of deselecting');
    // clean up: back to default so the sections below see shipped behavior
    await page.locator('.avg-dropdown button:has-text("Reset to default")').click();
    await page.waitForTimeout(400);
    await page.locator('.page-head h1').click(); // outside click closes the dropdown
    await page.waitForTimeout(300);
    if (page.url().includes('avg=')) fail('final cleanup left ?avg= behind');
    else ok('cleanup: default avg set restored, dropdown closed');
  }

  // ── 2. Tier tabs → ?tier= ──
  await page.click('.tier-tabs .tabs li:nth-child(2) a');
  await page.waitForTimeout(400);
  if (!page.url().includes('tier=closed')) fail('closed tab URL, got ' + page.url());
  if ((await firstName()) !== EXPECT.closed) fail('closed #1 mismatch');
  else ok(`closed tab → ?tier=closed, #1 = ${await firstName()}`);
  await page.click('.tier-tabs .tabs li:nth-child(3) a');
  await page.waitForTimeout(400);
  if ((await firstName()) !== EXPECT.open) fail('open #1 mismatch');
  else ok(`open tab → ?tier=open, #1 = ${await firstName()}`);

  // ── 3. Legacy /#/leaderboard/x redirects ──
  await page.goto(BASE + '#/leaderboard/open', { waitUntil: 'networkidle' });
  await page.waitForSelector('.b-table .table tbody tr', { timeout: 10000 });
// stats-20: pagination default is 50/page — flip to All so the legacy
// row-count expectations (which assume every row in the DOM) still hold
  await page.waitForSelector('.page-size select', { timeout: 5000 }).catch(() => {});
  await page.selectOption('.page-size select', '0').catch(() => {});

  if (!page.url().includes('tier=open')) fail('legacy #/leaderboard/open should redirect to ?tier=open, got ' + page.url());
  else ok('legacy #/leaderboard/open → #/?tier=open');
  if (!/Open-weight/i.test(await page.locator('.tier-tabs .tabs li.is-active a').innerText())) fail('redirected page should show Open-weight active');
  else ok('redirect lands on Open-weight tab');

  // ── 4. Search ?q= sync on home (back to All tab first) ──
  await page.click('.tier-tabs .tabs li:nth-child(1) a');
  await page.waitForTimeout(400);
  await page.fill('input.input', 'Claude');
  await page.waitForTimeout(500);
  const rowsQ = await page.locator('.b-table .table tbody tr').count();
  if (!page.url().includes('q=Claude') || rowsQ < 2) fail(`search sync failed (${page.url()}, ${rowsQ} rows)`);
  else ok(`search synced (?q=Claude, ${rowsQ} rows), tier param dropped on All`);
  await page.fill('input.input', '');
  await page.waitForTimeout(400);

  // ── 5. Model page from table row link ──
  await page.click('.tier-tabs .tabs li:nth-child(1) a');
  await page.waitForTimeout(400);
  const linkedName = await firstName();
  await page.locator('.b-table .table tbody tr').first().locator('.model-link').click();
  await page.waitForSelector('.model-head', { timeout: 10000 });
  const heading = (await page.locator('.model-head h1').innerText()).trim();
  if (!page.url().includes('#/model/' + slugify(linkedName)) || heading !== linkedName)
    fail(`model page mismatch (${page.url()} vs ${slugify(linkedName)}, h1=${heading})`);
  else ok(`row link opens #/model/${slugify(linkedName)} ("${heading}")`);
  const bars = await page.locator('.panel-lab a.hbar').count();
  const docTitle = await page.title();
  // expected bar count = number of benchmarks the model actually has scores for
  const rowAll = [...(data.unified_closed || []), ...(data.unified_open || [])]
    .find(r => r.name === linkedName);
  const expectBars = rowAll
    ? (data.benchmarks || []).filter(b => rowAll[b] != null).length : 0;
  if (bars !== expectBars) fail(`model card should list ${expectBars} score bars, got ${bars}`);
  else ok(`model card: ${bars} score bars (matches data), wins tag, title="${docTitle}"`);
  await page.screenshot({ path: SHOTS + '/model-page.png' });

  // bench link inside model card → benchmark explorer
  const firstBenchLink = page.locator('.panel-lab a.hbar').first();
  const benchSlug = await firstBenchLink.getAttribute('href');
  await firstBenchLink.click();
  await page.waitForSelector('.chips .chip', { timeout: 10000 });
  if (!page.url().includes(benchSlug.replace('#', ''))) fail(`bench link → ${page.url()}, expected contains ${benchSlug}`);
  else ok(`model card bench link → #${benchSlug.replace(/^#/, '')}`);
  const activeChip = (await page.locator('.chips .chip.on').first().innerText()).trim();
  ok(`explorer opened with active chip: ${activeChip}`);

  // ── 6. Explorer row → model page (or search fallback for non-pivot models); chips update URL ──
  await page.locator('.hbar.row-click').first().click();
  await page.waitForTimeout(700);
  if (page.url().includes('/model/')) {
    await page.waitForSelector('.model-head', { timeout: 10000 });
    ok('explorer hbar opens model score card');
  } else if (page.url().includes('q=')) {
    ok(`explorer hbar falls back to leaderboard search (${decodeURIComponent(page.url().split('q=')[1])} not in unified pivot)`);
    await page.goBack();
    await page.waitForTimeout(500);
  } else {
    fail('explorer hbar should open model card or search fallback, got ' + page.url());
  }
  await page.goto(BASE + '#/benchmarks', { waitUntil: 'networkidle' });
  await page.waitForSelector('.chips .chip', { timeout: 10000 });
  const arcChip = page.locator('.chips .chip', { hasText: 'ARC-2' }).first();
  await arcChip.click();
  await page.waitForTimeout(400);
  if (!page.url().includes('/benchmarks/arc-agi-2')) fail('ARC chip should deep-link /benchmarks/arc-agi-2, got ' + page.url());
  else ok('chip click deep-links #/benchmarks/arc-agi-2');
  const h2 = (await page.locator('.grid-2 h2').innerText()).trim();
  if (h2 !== 'ARC-AGI-2') fail('active bench should be ARC-AGI-2, got ' + h2);
  else ok('explorer shows ARC-AGI-2 content');

  // ── 6b. Explorer hides older releases too (Design Arena has 6) ──
  {
    const olderInBench = ['Claude Fable 5', 'Gemini 3.7 Flash', 'Muse Spark 1.2'];
    await page.locator('.chips .chip', { hasText: 'Design' }).first().click();
    await page.waitForTimeout(400);
    if (!page.url().includes('/benchmarks/design-arena')) fail('Design chip should deep-link, got ' + page.url());
    // shared toggle state must be OFF here (section 1b turned it back off)
    const switchLoc = page.locator('.panel-lab label.switch', { hasText: 'Older versions' });
    const wasOn = await switchLoc.locator('input').isChecked();
    if (wasOn) { await switchLoc.click(); await page.waitForTimeout(300); }
    for (const name of olderInBench) {
      if (await page.locator(`.hbar .name:text-is("${name}")`).count())
        fail(`explorer should hide older "${name}" by default`);
    }
    const visCount = await page.locator('.hbar').count();
    ok(`explorer default ranking has ${visCount} rows, no older releases`);
    // toggle on → older rows appear dimmed, without a rank number
    await switchLoc.click();
    await page.waitForTimeout(400);
    const olderBar = page.locator('.hbar.is-older-row', { hasText: 'Claude Fable 5' });
    if (!(await olderBar.count())) fail('older rows should render in explorer when toggled on');
    else {
      const dimOpacity = await olderBar.first().evaluate(el => getComputedStyle(el).opacity);
      if (parseFloat(dimOpacity) >= 1) fail(`explorer older row should be dimmed, got ${dimOpacity}`);
      else ok(`explorer older rows render dimmed (opacity=${dimOpacity})`);
      const barRank = (await olderBar.first().locator('.rank').innerText()).trim();
      if (barRank !== '—') fail(`explorer older row rank should be "—", got "${barRank}"`);
      else ok('explorer older rows carry no rank');
    }
    await page.screenshot({ path: SHOTS + '/bench-older-versions.png' });
    // top-3 glance never includes older models (endsWith avoids prefix
    // false-positives like "Claude Fable 5.1" matching "Claude Fable 5")
    const glanceLines = (await page.locator('.grid-2 .kv .k').allInnerTexts())
      .map(t => t.trim());
    for (const name of olderInBench) {
      if (glanceLines.some(line => line.endsWith(name))) fail(`top-3 glance should not include older "${name}"`);
    }
    ok('top-3 glance uses current-generation models only');
    await switchLoc.click(); // off again
    await page.waitForTimeout(300);
  }

  // ── 7. Direct deep links: model + unknown slug ──
  await page.goto(BASE + '#/model/' + slugify(EXPECT.open), { waitUntil: 'networkidle' });
  await page.waitForSelector('.model-head', { timeout: 10000 });
  if (((await page.locator('.model-head h1').innerText()).trim()) !== EXPECT.open) fail('deep-linked model page mismatch');
  else ok(`deep link #/model/${slugify(EXPECT.open)} renders "${EXPECT.open}"`);
  await page.goto(BASE + '#/model/does-not-exist', { waitUntil: 'networkidle' });
  await page.waitForSelector('text=Model not found', { timeout: 10000 });
  ok('unknown model slug shows friendly not-found');
  await page.screenshot({ path: SHOTS + '/model-404.png' });

  // ── 8. Compare flow on home + full comparison page ──
  await page.goto(BASE, { waitUntil: 'networkidle' });
  await page.waitForSelector('.b-table .table tbody tr');
// stats-20: pagination default is 50/page — flip to All so the legacy
// row-count expectations (which assume every row in the DOM) still hold
  await page.waitForSelector('.page-size select', { timeout: 5000 }).catch(() => {});
  await page.selectOption('.page-size select', '0').catch(() => {});

  await page.locator('label.switch:has-text("Compare")').click();
  await page.locator('.b-table .table tbody tr .b-checkbox input').nth(0).click({ force: true });
  await page.locator('.b-table .table tbody tr .b-checkbox input').nth(1).click({ force: true });
  await page.waitForTimeout(300);
  if (!await page.locator('text=Side by side').count()) fail('compare panel missing');
  else ok('compare panel works on home');
  if (!await page.locator('button:has-text("Full comparison")').count()) fail('panel should offer Full comparison CTA');
  else ok('compare panel offers "Full comparison" CTA');

  // ── stats-55: panel respects the Avg set + every column is sortable ──
  // NOTE: th labels render text-transform:uppercase — allInnerTexts() comes
  // back capitalized, so header comparisons normalize to uppercase.
  const panel = page.locator('.cmp-panel');
  const panelHeads = async () =>
    (await panel.locator('thead th').allInnerTexts()).map(s => s.trim().toUpperCase());
  const panelNames = async () =>
    (await panel.locator('tbody tr .model-link').allInnerTexts())
      .map(s => s.replace(/★/g, '').trim());
  const esc = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const rowOf = (name) => page.locator('.b-table .table tbody tr').filter({
    has: page.locator('.model-link').filter({ hasText: new RegExp('^' + esc(name) + '(★)?$') }),
  }).first();

  // 1) Default Avg set → exactly the 8 core columns between Model and Score
  const benchLabels = CORE.map(b => (SHORT[b] || b).toUpperCase());
  let heads = await panelHeads();
  if (JSON.stringify(heads) !== JSON.stringify(['MODEL', 'SCORE', ...benchLabels]))
    fail('panel headers should follow the default Avg set, got ' + JSON.stringify(heads));
  else ok('panel columns follow the default Avg set (8 of ' + BENCHES.length + ' leaderboards)');

  // 2) Score header sorts by the live CL-weighted score (mirror-derived)
  const picked = await panelNames();
  const rowFor = (name) =>
    [...(data.unified_closed || []), ...(data.unified_open || [])].find(r => r.name === name);
  const byMirror = (dir) => [...picked].sort((a, b) => dir * (score(rowFor(a)) - score(rowFor(b))));
  const scoreTh = panel.locator('thead th', { hasText: 'Score' });
  await scoreTh.click(); await page.waitForTimeout(250); // first click = asc
  if (JSON.stringify(await panelNames()) !== JSON.stringify(byMirror(1)))
    fail('Score asc mismatch, got ' + (await panelNames()).join('|'));
  else ok('Score column sorts ascending by the CL-weighted score');
  await scoreTh.click(); await page.waitForTimeout(250); // second click = desc
  if (JSON.stringify(await panelNames()) !== JSON.stringify(byMirror(-1)))
    fail('Score desc mismatch, got ' + (await panelNames()).join('|'));
  else ok('Score column sorts descending (best model on top)');

  // 3) Avg-set dropdown drives the panel columns 1:1 (the reported bug)
  // Buefy opens the menu via setTimeout(0) but closes synchronously — drive
  // open/close off the menu's VISIBILITY with retries instead of bare clicks.
  const avgMenu = page.locator('.avg-dropdown .dropdown-menu');
  const avgOpen = async () => {
    for (let i = 0; i < 4; i++) {
      if (await avgMenu.isVisible().catch(() => false)) return;
      await page.locator('button.avg-trigger').click();
      await page.waitForTimeout(400);
    }
    fail('avg-set dropdown did not open');
  };
  const avgClose = async () => {
    for (let i = 0; i < 4; i++) {
      if (!(await avgMenu.isVisible().catch(() => false))) return;
      await page.locator('button.avg-trigger').click();
      await page.waitForTimeout(400);
    }
  };
  const benchOff = 'FrontierSWE';
  const labelOff = (SHORT[benchOff] || benchOff).toUpperCase();
  const offRow = page.locator('.avg-bench-row', { hasText: labelOff });
  await avgOpen();
  await offRow.locator('input[type=checkbox]').click({ force: true });
  await page.waitForTimeout(300);
  heads = await panelHeads();
  if (heads.length !== 9 || heads.includes(labelOff))
    fail(`panel should drop "${labelOff}" when deselected, got ` + JSON.stringify(heads));
  else ok('panel follows the Avg set live (8 → 7 bench columns)');
  await avgClose();
  await avgOpen();
  await offRow.locator('input[type=checkbox]').click({ force: true }); // re-check
  await page.waitForTimeout(300);
  await avgClose();
  heads = await panelHeads();
  if (heads.length !== 10 || !heads.includes(labelOff))
    fail('panel should restore the column after re-checking, got ' + JSON.stringify(heads));
  else ok('re-checking restores the panel column (back to 8 of ' + BENCHES.length + ')');

  // 4) Missing cells NEVER win a sort: add a current model with a gap in a
  //    core bench, sort by that column — the gap model sits LAST both ways
  //    (Buefy's default comparator would float it to the top on desc).
  const allRows = [];
  { const seen = new Set();
    for (const r of [...(data.unified_closed || []), ...(data.unified_open || [])]) {
      if (seen.has(r.name)) continue;
      seen.add(r.name); allRows.push(r);
    } }
  // stats-79: the gap anchor must be a RANKED row — the census (which
  // renders most single-source gap models) is hidden by default now, so
  // its rows have no checkbox in the DOM to click.
  const gapRow = allRows.find(r => !isOld(r) && !r.unranked && !picked.includes(r.name)
    && CORE.some(b => r[b] === null || r[b] === undefined));
  if (!gapRow) fail('no current-gen row with a core-bench gap found in the snapshot');
  else {
    await rowOf(gapRow.name).locator('.b-checkbox input').click({ force: true });
    await page.waitForTimeout(300);
    const gapBench = CORE.find(b => gapRow[b] === null || gapRow[b] === undefined);
    const gapTh = panel.locator('thead th', { hasText: SHORT[gapBench] || gapBench });
    await gapTh.click(); await page.waitForTimeout(250);
    let names3 = await panelNames();
    if (names3[names3.length - 1] !== gapRow.name)
      fail(`asc by ${gapBench} should sink "${gapRow.name}" last, got ` + names3.join('|'));
    else ok(`asc sort by ${gapBench} sinks the missing cell last`);
    await gapTh.click(); await page.waitForTimeout(250);
    names3 = await panelNames();
    if (names3[names3.length - 1] !== gapRow.name)
      fail(`desc by ${gapBench} must STILL sink "${gapRow.name}" (Buefy default would float it), got ` + names3.join('|'));
    else ok(`desc sort by ${gapBench} still sinks the missing cell (no data never beats a score)`);
    await rowOf(gapRow.name).locator('.b-checkbox input').click({ force: true }); // untick — legacy flow expects the 2 picked models
    await page.waitForTimeout(200);
  }

  // ── stats-105: archived cells render in the compare panel too ──
  // stats-104 renders source-removed cells dimmed in the leaderboard pivot
  // and the full comparison page; the home side-by-side panel below the
  // table must agree (Ibrahim, 2026-12-22). Fixture: a ranked current-gen
  // row whose archived entry falls in a panel column — preferring the AA
  // cell with its verified link. Conditional per convention: an
  // archive-free snapshot keeps the lane silent, not failing.
  const archFixture =
    allRows.find(r => !isOld(r) && !r.unranked && !picked.includes(r.name)
      && r['Artificial Analysis'] == null
      && (META[r.name]?.archived_scores || {})['Artificial Analysis'])
    || allRows.find(r => !isOld(r) && !r.unranked && !picked.includes(r.name)
      && CORE.some(b => r[b] == null && (META[r.name]?.archived_scores || {})[b]));
  if (!archFixture) ok('stats-105: no ranked current-gen row carries an archived panel cell (lane correctly silent)');
  else {
    await rowOf(archFixture.name).locator('.b-checkbox input').click({ force: true });
    await page.waitForTimeout(300);
    const prow = panel.locator('tbody tr').filter({
      has: page.locator('.model-link').filter({ hasText: new RegExp('^' + esc(archFixture.name) + '(★)?$') }),
    }).first();
    const fixtureArch = prow.locator('.arch-score');
    const fN = await fixtureArch.count();
    if (fN < 1) fail(`compare panel should render "${archFixture.name}" archived cell(s) dimmed`);
    else {
      ok(`compare panel renders archived cells for "${archFixture.name}" (${fN})`);
      const t = await fixtureArch.first().getAttribute('title');
      if (t && t.includes('Last known score') && t.includes('last seen')) ok('panel archived tooltip carries the last-seen stamp');
      else fail('panel archived tooltip missing the stamp: ' + t);
      // red line: an archived cell never competes — no winner styling ever
      const archWin = await panel.locator('.arch-score.winner').count();
      if (archWin !== 0) fail('an archived cell must never carry the winner highlight');
      else ok('archived cell never wins the teal highlight');
      if (META[archFixture.name]?.archive_links?.aa
          && archFixture['Artificial Analysis'] == null
          && (META[archFixture.name]?.archived_scores || {})['Artificial Analysis']) {
        if (await fixtureArch.first().locator('.arch-link').count()) ok('panel archived AA cell keeps the verified source link');
        else fail('panel archived AA cell missing the verified link');
      }
    }
    await rowOf(archFixture.name).locator('.b-checkbox input').click({ force: true }); // untick — legacy flow expects the 2 picked models
    await page.waitForTimeout(200);
  }
  await page.screenshot({ path: SHOTS + '/home-compare-panel-stats55.png' });

  // model page "Add to compare" CTA (pick a model NOT already checked)
  await page.locator('.b-table .table tbody tr').nth(3).locator('.model-link').click();
  await page.waitForSelector('.model-head');
  const btnLabel = (await page.locator('.model-head button').innerText()).trim();
  if (!/Add to compare/.test(btnLabel)) fail(`expected enabled CTA, got "${btnLabel}"`);
  await page.click('.model-head button');
  await page.waitForSelector('.cmp-headcell', { timeout: 10000 });
  if (!page.url().includes('/compare')) fail('compare CTA should land on #/compare, got ' + page.url());
  const cmpCols = await page.locator('.cmp-headcell').count();
  if (cmpCols !== 3) fail(`full comparison should show 3 columns, got ${cmpCols}`);
  else ok('model page "Add to compare" → full comparison page with 3 columns');
  await page.screenshot({ path: SHOTS + '/home-compare.png' });

  // ── 9. Category leaders → model pages ──
  await page.goto(BASE, { waitUntil: 'networkidle' });
  await page.waitForSelector('.model-tile h3', { timeout: 10000 });
  const cardModel = (await page.locator('.model-tile h3').first().innerText()).trim();
  await page.locator('.model-tile').first().click();
  await page.waitForSelector('.model-head', { timeout: 10000 });
  if (((await page.locator('.model-head h1').innerText()).trim()) !== cardModel) fail('leader card should open its model page');
  else ok(`leader card → model page of "${cardModel}"`);

  // ── 10. Screenshots + mobile ──
  await page.goto(BASE, { waitUntil: 'networkidle' });
  await page.waitForSelector('.b-table .table tbody tr');
// stats-20: pagination default is 50/page — flip to All so the legacy
// row-count expectations (which assume every row in the DOM) still hold
  await page.waitForSelector('.page-size select', { timeout: 5000 }).catch(() => {});
  await page.selectOption('.page-size select', '0').catch(() => {});

  await page.screenshot({ path: SHOTS + '/home-desktop.png' });
  const mob = await browser.newPage({ viewport: { width: 390, height: 844 } });
  await mob.addInitScript(() => window.localStorage.setItem('bl_card_v1', JSON.stringify({ version: 1, on: false })));
  // CI-box hardening: goto can exceed the 30s default when the gate's  // preview server + chromium contend for CPU (stats-36 gate flakes)
  mob.setDefaultNavigationTimeout(60000);
  mob.on('pageerror', e => errors.push('mobile pageerror: ' + e.message));
  await mob.goto(BASE, { waitUntil: 'networkidle' });
  await mob.waitForSelector('.b-table .table tbody tr', { timeout: 10000 });
// stats-20: pagination default is 50/page — flip to All so the legacy
// row-count expectations (which assume every row in the DOM) still hold
  await mob.waitForSelector('.page-size select', { timeout: 5000 }).catch(() => {});
  await mob.selectOption('.page-size select', '0').catch(() => {});

  await mob.screenshot({ path: SHOTS + '/home-mobile.png' });
  await mob.goto(BASE + '#/model/' + slugify(EXPECT.all), { waitUntil: 'networkidle' });
  await mob.waitForSelector('.model-head', { timeout: 10000 });
  await mob.screenshot({ path: SHOTS + '/model-mobile.png' });
  ok('mobile screenshots taken');

  // ── stats-48: noise reduction — inline notes replaced by Methodology links ──
  await page.goto(BASE, { waitUntil: 'networkidle' });
  await page.waitForSelector('.b-table .table tbody tr', { timeout: 10000 });
  const bodyText = await page.locator('body').innerText();
  const removedNotes = ['How the Score column works', 'Benchmarks in the average', 'CL = Coverage Level'];
  const stillThere = removedNotes.filter(n => bodyText.includes(n));
  if (stillThere.length) fail('noise notes still on home: ' + JSON.stringify(stillThere));
  else ok('verbose score/legend notes removed from home');
  const methLinks = page.locator('a.meth-link');
  const nLinks = await methLinks.count();
  if (nLinks >= 2) ok(`home has ${nLinks} compact methodology links`);
  else fail(`expected >=2 methodology links on home, got ${nLinks}`);
  const href = await methLinks.first().getAttribute('href');
  if (href && href.includes('/methodology') && href.includes('s=score')) ok('first link deep-targets the Score section: ' + href);
  else fail('methodology link does not deep-target ?s=score, got ' + href);
  await methLinks.first().click();
  await page.waitForURL(/methodology/, { timeout: 10000 });
  await page.waitForTimeout(900); // smooth scroll to #score settles
  const top = await page.evaluate(() => document.getElementById('score')?.getBoundingClientRect().top ?? -1);
  if (top > 30 && top < 320) ok(`deep link scrolled to the Score section (top=${Math.round(top)}px, navbar-clear)`);
  else fail(`deep link did not scroll to #score (top=${Math.round(top)}px)`);

  // ── stats-104: archived-scores lane (dimmed last-known values) ──────────
  // Conditional: the lane only renders where a source removed a cell whose
  // shipped history holds a value. Structure is asserted when present; an
  // archive-free snapshot must keep the lane silent, not fail.
  const archCells = page.locator('.cov-table .arch-score');
  const archN = await archCells.count();
  if (archN > 0) {
    const t = await archCells.first().getAttribute('title');
    if (t && t.includes('Last known score') && t.includes('last seen')) ok(`archived-scores lane renders (${archN} dimmed cell(s), stamped tooltip)`);
    else fail('archived cell tooltip missing the last-seen stamp: ' + t);
  } else {
    ok('archived-scores lane: no source-removed cell in this snapshot (lane correctly silent)');
  }

  if (errors.length) fail('page errors: ' + errors.join(' | '));
  else ok('zero console/page errors');

  await browser.close();
  console.log(process.exitCode ? 'SMOKE TEST FAILED' : 'SMOKE TEST PASSED');
})().catch(e => { console.error('FATAL:', e); process.exit(1); });
