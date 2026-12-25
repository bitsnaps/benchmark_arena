// ── Data store (module-level singleton) ───────────────────────────────
// Owns the benchmark snapshot and every derived list. Fetched once,
// shared by all views. Swap later for Pinia when the app outgrows this.

import { ref, computed } from 'vue';
import { SHORT, CORE_BENCHMARKS, LEADER_BENCHES, AVG_PRESETS, AVG_STORAGE_KEY } from '../lib/constants.js';
import { slugify } from '../lib/format.js';
import { computeBenchStats, harmonize } from '../lib/benchScale.js';
import { computeGradeMaps, speedTierFor, tiersMode, setTiersMode } from '../lib/tiers.js';
import { runtimeEntries, buildRuntimeRow, buildRuntimeMeta } from '../lib/runtimeHf.js';

const rawData = ref(null);
const loading = ref(true);
const error = ref(null);

let pending = null;

export function ensureLoaded() {
  if (rawData.value) return Promise.resolve();
  if (!pending) {
    pending = (async () => {
      try {
        const res = await fetch('benchmark_results.json');
        if (!res.ok) throw new Error(String(res.status));
        rawData.value = await res.json();
      } catch {
        error.value = 'Failed to load benchmark data.';
        pending = null; // allow a later call to retry
      } finally {
        loading.value = false;
      }
    })();
  }
  return pending;
}

// stats-106: explicit re-fetch for the providers page toolbar's Refresh-all
// button — cache:'reload' bypasses the browser cache so a freshly shipped
// snapshot replaces the module state in place; every derived computed
// (pivot, scores, TTFT joins) rebuilds from the new document. On failure the
// data already on screen is kept and the error surfaces via the store.
export async function reload() {
  pending = null;
  loading.value = true;
  error.value = null;
  try {
    const res = await fetch('benchmark_results.json', { cache: 'reload' });
    if (!res.ok) throw new Error(String(res.status));
    rawData.value = await res.json();
  } catch {
    error.value = 'Failed to load benchmark data.';
  } finally {
    loading.value = false;
  }
}

// ── Benchmarks ────────────────────────────────────────────────────────
const benchmarks = computed(() => rawData.value?.benchmarks ?? []);

// ── User-selectable average set (commit B) ────────────────────────────
// The global Score averages whatever the user picks here. `null` means the
// shipped default (CORE_BENCHMARKS) — zero behavior change until the user
// touches the "Avg set" dropdown. Custom sets persist to localStorage and
// sync with the ?avg= URL param (shareable views).
const avgSelection = ref(readStoredSelection());

function readStoredSelection() {
  try {
    if (typeof window === 'undefined' || !window.localStorage) return null;
    const raw = window.localStorage.getItem(AVG_STORAGE_KEY);
    if (!raw) return null;
    const arr = JSON.parse(raw);
    return Array.isArray(arr) && arr.length ? arr.map(String) : null;
  } catch { return null; }
}

function persistSelection() {
  try {
    if (typeof window === 'undefined' || !window.localStorage) return;
    if (avgSelection.value) window.localStorage.setItem(AVG_STORAGE_KEY, JSON.stringify(avgSelection.value));
    else window.localStorage.removeItem(AVG_STORAGE_KEY);
  } catch { /* storage unavailable (private mode) — session-only selection */ }
}

// The effective average set: the user's selection (or the default) filtered
// to benchmarks that actually exist in this snapshot. Unknown/stale names
// drop out; if nothing valid remains we silently fall back to the default.
const coreBenchmarks = computed(() => {
  const inData = benchmarks.value;
  const wanted = avgSelection.value ?? CORE_BENCHMARKS;
  const eff = inData.filter(b => wanted.includes(b));
  return eff.length ? eff : inData.filter(b => CORE_BENCHMARKS.includes(b));
});
const nonCoreBenchmarks = computed(() => benchmarks.value.filter(b => !coreBenchmarks.value.includes(b)));

// True when the effective set differs from the shipped default (drives the
// "custom" badge + ?avg= param; picking exactly the default set is not custom).
const isCustomAvg = computed(() => {
  if (!avgSelection.value) return false;
  const eff = coreBenchmarks.value;
  const def = benchmarks.value.filter(b => CORE_BENCHMARKS.includes(b));
  return eff.length !== def.length || eff.some(b => !def.includes(b));
});

// Which named preset (if any) the current selection matches — for the dropdown label
const avgPresetId = computed(() => {
  if (!isCustomAvg.value) return 'default';
  const eff = [...coreBenchmarks.value];
  for (const p of AVG_PRESETS) {
    if (p.id === 'default') continue;
    const benches = p.benches === null ? benchmarks.value : p.benches;
    const pb = benchmarks.value.filter(b => benches.includes(b));
    if (pb.length === eff.length && pb.every(b => eff.includes(b))) return p.id;
  }
  return null;
});

function setAvgSelection(list) {
  const clean = [...new Set(list ?? [])].filter(x => typeof x === 'string');
  // Empty selection = back to the shipped default (the ≥1 guard lives in
  // toggleAvgBench, which refuses to deselect the last remaining benchmark).
  avgSelection.value = clean.length ? clean : null;
  persistSelection();
}

function toggleAvgBench(bench) {
  const cur = new Set(avgSelection.value ?? CORE_BENCHMARKS);
  if (cur.has(bench)) {
    if (cur.size <= 1) return; // ≥1 selection guard — the Score needs evidence
    cur.delete(bench);
  } else {
    cur.add(bench);
  }
  setAvgSelection([...cur]);
}

function applyPreset(preset) {
  if (preset.id === 'default') { resetAvgSelection(); return; }
  const benches = preset.benches === null ? benchmarks.value : preset.benches;
  setAvgSelection(benchmarks.value.filter(b => benches.includes(b)));
}

function resetAvgSelection() {
  avgSelection.value = null;
  persistSelection();
}

// ?avg= deep link: comma-separated benchmark slugs (slugify of full names).
// Returns false for empty/unknown params — those never touch current state.
function applyAvgParam(param) {
  if (typeof param !== 'string' || !param.trim()) return false;
  const map = new Map(benchmarks.value.map(b => [slugify(b), b]));
  const resolved = param.split(',').map(s => map.get(s.trim())).filter(Boolean);
  if (!resolved.length) return false;
  setAvgSelection(resolved);
  return true;
}

const perBenchData = computed(() => rawData.value?.per_benchmark || {});

// ── Pivot lists ───────────────────────────────────────────────────────
const pivotClosed = computed(() => rawData.value?.unified_closed || []);
const pivotOpen = computed(() => rawData.value?.unified_open || []);

// ── stats-87: OpenRouter-only card models ───────────────────────────
// Open-weight models the OpenRouter catalog lists that NO tracked benchmark
// scores (scraper-baked doc section, `card: true` on every row). A
// display-only census: identity, pricing, context and HF identity render,
// every benchmark cell ships null, and card rows NEVER enter the ranked
// pivot lists below — no Score, no rank, no grade, no harmonization or
// avg-set impact. The Home view reveals them in their own section behind
// the "OpenRouter-only" toggle (?card=1).
// stats-94: the runtime HF lane joins the census client-side — entries the
// user added in THIS browser (src/lib/runtimeHf.js, localStorage-backed).
// Same red lines as the baked lane: rows are card+hf_only with every cell
// null, appended AFTER the baked section (slug registration order keeps
// existing deep links stable), and a baked row with the same name always
// wins — the runtime duplicate simply drops out of the merge.
const cardModels = computed(() => {
  const baked = rawData.value?.card_models || [];
  // belt-and-braces: a runtime entry must not collide with ANY board name
  // (add() already rejects these; this closes the stale-storage hole so a
  // ranked row can never gain a census twin even through hand-edited data)
  const ranked = [
    ...(rawData.value?.unified_closed || []),
    ...(rawData.value?.unified_open || []),
  ].map(r => r.name);
  const blocked = new Set([...baked.map(r => r.name), ...ranked]);
  const extra = runtimeEntries.value
    .filter(e => !blocked.has(e.name))
    .map(e => buildRuntimeRow(e, benchmarks.value));
  return extra.length ? [...baked, ...extra] : baked;
});
const isCardRow = (row) => !!row?.card;

// stats-91: creator-reported benchmark scores (the vendor lane) — baked ONLY
// on card_models rows by bake_vendor_scores.py, so a ranked row can never
// carry one (the leak detector + test_vendor_scores.py enforce that). The
// helper is the single read path: scores are display-only, they never touch
// the Score/rank/avg-set math.
const vendorScoresFor = (row) => (Array.isArray(row?.vendor_scores) ? row.vendor_scores : []);

// Merged list — every LLM in one ranking so the overall top model is
// immediately visible (deduped by name just in case a model appears in
// both source lists).
const pivotAll = computed(() => {
  const seen = new Set();
  const out = [];
  for (const r of [...pivotClosed.value, ...pivotOpen.value]) {
    if (seen.has(r.name)) continue;
    seen.add(r.name);
    out.push(r);
  }
  return out;
});

const pivotFor = (tier) =>
  tier === 'closed' ? pivotClosed.value : tier === 'open' ? pivotOpen.value : pivotAll.value;

const stats = computed(() => ({
  closed: pivotClosed.value.length,
  open: pivotOpen.value.length,
  totalBenchmarks: benchmarks.value.length,
  coreBenchmarks: coreBenchmarks.value.length,
  lastUpdated: rawData.value?.timestamp || '—',
}));

// stats-35: per-benchmark harmonization stats over EVERY shipped row
// (closed + open) and every benchmark column — the advisor subsets reach
// beyond the core set (VendingBench, CyberGem…), so the whole board is
// normalized. One stats table keeps the leaderboard and the advisor
// parity-equal (tests/unit/advisor.test.js).
const benchStats = computed(() =>
  // stats-65: unranked rows (single-source admissions) never feed the
  // harmonization scale — their one noisy cell must not move the median of
  // the ranked catalog, and ranked scores stay byte-identical to the
  // pre-unranked era. The test mirror (tests/helpers/snapshot.mjs) applies
  // the same filter, so app and expectations cannot drift.
  computeBenchStats(pivotAll.value.filter(r => !isUnranked(r)), benchmarks.value));

// ── Composite average over the selected benchmarks ────────────────────
// Raw sparse mean: plain average of the selected scores a model actually
// has. Kept for display ("Raw avg" tooltip, model page avg) — it is NOT
// the ranking metric; see scoreForModel.
function avgForModel(row) {
  const vals = coreBenchmarks.value
    .map(b => row[b])
    .filter(v => v !== null && v !== undefined);
  return vals.length ? vals.reduce((a, b) => a + b, 0) / vals.length : null;
}

// Coverage recomputed against the CURRENT selection (the baked row.cl only
// knows the shipped 8-core set). With the default selection this reproduces
// the baked value exactly — coverage counts are multiples of 100/n.
function clForModel(row) {
  if (!row) return 0;
  const sel = coreBenchmarks.value;
  if (!sel.length) return 0;
  const has = sel.filter(b => row[b] !== null && row[b] !== undefined).length;
  return (has / sel.length) * 100;
}

// How many of the selected benchmarks the model actually reports
function coveredCountForModel(row) {
  if (!row) return 0;
  return coreBenchmarks.value.filter(b => row[b] !== null && row[b] !== undefined).length;
}

// ── CL-weighted global score (the ranking metric) ─────────────────────
// stats-35: each covered cell is first mapped onto the per-benchmark
// harmonized scale (z = 50 + 15·(x−μ)/σ across every shipped row — see
// lib/benchScale.js), THEN blended toward the neutral 50 prior in
// proportion to the model's Coverage Level (CL = fraction of the SELECTED
// benchmarks covered):
//
//     score = w · mean(harmonized covered) + (1 − w) · 50,  w = cl / 100
//
// Algebraically the same blend as before — but on a comparable scale:
// 50 now means "median model on that benchmark", so uncovered cells are
// truly no-evidence and a 2-of-8 chat-only model can no longer outrank
// models that dominate it head-to-head. Recon: this plus the supersession/
// staleness fixes cut catalog-wide coverage-bias inversions from 72 to 29.
const SCORE_PRIOR = 50;
function scoreForModel(row) {
  const sel = coreBenchmarks.value;
  if (!sel.length) return null;
  let covered = 0;
  let tot = 0;
  for (const b of sel) {
    const v = row[b];
    if (v === null || v === undefined) { tot += SCORE_PRIOR; continue; }
    covered++;
    tot += harmonize(b, v, benchStats.value);
  }
  if (!covered) return null; // no evidence at all → no score
  return tot / sel.length;
}

const topOverall = computed(() =>
  [...pivotAll.value].filter(r => !isOlder(r) && !isUnranked(r))
    .sort((a, b) => (scoreForModel(b) ?? -1) - (scoreForModel(a) ?? -1))[0] || null);
const topClosed = computed(() =>
  [...pivotClosed.value].filter(r => !isOlder(r) && !isUnranked(r))
    .sort((a, b) => (scoreForModel(b) ?? -1) - (scoreForModel(a) ?? -1))[0] || null);
const topOpen = computed(() =>
  [...pivotOpen.value].filter(r => !isOlder(r) && !isUnranked(r))
    .sort((a, b) => (scoreForModel(b) ?? -1) - (scoreForModel(a) ?? -1))[0] || null);

// Per-benchmark leader cards for the overview (current-generation models only)
const leaders = computed(() => LEADER_BENCHES.map(bench => {
  const rows = [...pivotClosed.value, ...pivotOpen.value]
    .filter(r => !isOlder(r) && !isUnranked(r) && r[bench] !== null && r[bench] !== undefined);
  const top = rows.reduce((acc, r) =>
    acc === null || (r[bench] ?? -1) > (acc[bench] ?? -1) ? r : acc, null);
  return { bench, short: SHORT[bench] || bench, model: top?.name ?? '—', score: top?.[bench] ?? null, count: rows.length };
}));

// ── Ranking per tier (independent of current sort/search) ─────────────
// Ranks are positions among CURRENT-generation models: older releases —
// superseded versions of the same product line (models_meta.superseded_by)
// or stale generations 9+ months past the newest release (models_meta.stale)
// — are excluded so rank #1 is always the best current model.
const rankMaps = computed(() => {
  const build = (list) => [...list]
    // stats-65: unranked rows consume no rank numbers — rank #N is a claim
    // about ranked models only, and an unranked row renders '#' as '—'.
    .filter(r => !isOlder(r) && !isUnranked(r))
    .sort((a, b) => (scoreForModel(b) ?? -1) - (scoreForModel(a) ?? -1))
    .reduce((map, r, i) => map.set(r.name, i + 1), new Map());
  return { all: build(pivotAll.value), closed: build(pivotClosed.value), open: build(pivotOpen.value) };
});
const rankOf = (tier, row) => rankMaps.value[tier]?.get(row.name);
// Which tier a row belongs to (for the merged "all" table + license rows).
// Checked against the RAW source lists — superseded models are excluded from
// rankMaps, so they must not fall through to 'open'.
const tierOf = (row) =>
  (row && pivotClosed.value.some(r => r.name === row.name)) ? 'closed' : 'open';

const isCore = (b) => coreBenchmarks.value.includes(b);

// ── Slug indexes (deep links) ─────────────────────────────────────────
// Names that slugify identically ('Command R' / 'Command R+') get a numeric
// suffix in pivotAll order, so every row keeps its own reachable page and
// the first occurrence keeps the bare slug (existing links stay valid).
const modelSlugs = computed(() => {
  const bySlug = new Map();
  const byName = new Map();
  for (const r of pivotAll.value) {
    const base = slugify(r.name);
    let s = base;
    for (let n = 2; bySlug.has(s); n++) s = `${base}-${n}`;
    bySlug.set(s, r);
    byName.set(r.name, s);
  }
  // stats-87: card models get reachable score-card pages too (deep links
  // stay valid even while the reveal toggle is off). Registered AFTER the
  // ranked universe, so existing slugs never move onto a card row.
  for (const r of cardModels.value) {
    if (byName.has(r.name)) continue;
    const base = slugify(r.name);
    let s = base;
    for (let n = 2; bySlug.has(s); n++) s = `${base}-${n}`;
    bySlug.set(s, r);
    byName.set(r.name, s);
  }
  return { bySlug, byName };
});
const modelSlugIndex = computed(() => modelSlugs.value.bySlug);
// Model-page slug for a row name; unknown names fall back to plain slugify.
const modelSlug = (name) => modelSlugs.value.byName.get(name) ?? slugify(name);

const benchSlugIndex = computed(() => {
  const m = new Map();
  for (const b of benchmarks.value) m.set(slugify(b), b);
  return m;
});

// Per-benchmark ranking across ALL models (for model cards):
// { [bench]: { count, ranks: Map(name → 1-based rank), best } }
const benchRankIndex = computed(() => {
  const out = {};
  for (const b of benchmarks.value) {
    const rows = pivotAll.value
      .filter(r => r[b] !== null && r[b] !== undefined)
      .sort((x, y) => y[b] - x[b]);
    out[b] = {
      count: rows.length,
      ranks: rows.reduce((m, r, i) => m.set(r.name, i + 1), new Map()),
      best: rows[0]?.name ?? null,
    };
  }
  return out;
});

// ── Model metadata (OpenRouter catalog snapshot) ──────────────────────
// One entry per matched model: params, modalities, context, pricing…
// Models absent from the catalog simply resolve to null.
// stats-94: runtime meta records fill ONLY the gaps — a baked record (any
// row kind) is never shadowed by a runtime addition, so a ranked row's
// metadata stays byte-identical no matter what the user added.
const modelsMeta = computed(() => {
  const base = rawData.value?.models_meta || {};
  const extra = {};
  for (const e of runtimeEntries.value) {
    if (!(e.name in base)) extra[e.name] = buildRuntimeMeta(e);
  }
  return Object.keys(extra).length ? { ...base, ...extra } : base;
});
const metaFor = (row) => (row && row.name ? modelsMeta.value[row.name] || null : null);
// Supersession: this model is an older version of a product line and a
// newer release exists (scraper fills models_meta.superseded_by by ordering
// same-family+variant siblings by release date).
const supersededBy = (row) => metaFor(row)?.superseded_by || null;
const isSuperseded = (row) => !!supersededBy(row);
// "Older" = superseded by a successor OR a stale generation (no successor in
// the data, but released ≥ 9 months before the newest snapshot release).
// Both kinds hide behind the Older-versions toggle; neither is ever deleted.
const isOlder = (row) => isSuperseded(row) || !!metaFor(row)?.stale;
// stats-65: "unranked" = shipped with exactly ONE core benchmark source.
// The flag is baked on the row itself by the scraper (NOT meta — a
// launch-day row may have no meta record at all, e.g. no OpenRouter match
// yet). These rows show real cells but no computed rating; they graduate
// into the ranking automatically when a 2nd source lands.
const isUnranked = (row) => !!row?.unranked;
const releaseDateOf = (row) => metaFor(row)?.created || null;
// stats-49: archived-page link for empty benchmark cells. Sources archive
// models (dropped from their leaderboard table) but keep the model's OWN
// page up with score/price/latency. The scraper attaches a URL only after
// HTTP verification — no verified page, no link. v1: AA cells only.
const archiveLinkFor = (row, bench) =>
  bench === 'Artificial Analysis' ? metaFor(row)?.archive_links?.aa || null : null;
// stats-104 (2026-12-22): last-known score for a cell a source PERMANENTLY
// removed. bake_archived_scores.py derives it from shipped git history and
// parks it in models_meta.archived_scores[bench] = {value, last_seen} —
// never in row cells, so Score, CL, averages, the value lens and every
// guard/verify floor ignore it by construction (unit-tested). The UI
// renders it dimmed with a last-seen stamp next to the verified link.
const archivedScoreFor = (row, bench) =>
  (metaFor(row)?.archived_scores?.[bench]) || null;
const archivedScoreTip = (row, bench) => {
  const a = archivedScoreFor(row, bench);
  if (!a) return '';
  return `Last known score: ${a.value} (last seen ${a.last_seen}) — ${bench} no longer lists this model. Shown dimmed for reference only; excluded from Score, CL and every average.`;
};
const metaCoverage = computed(() => {
  const total = pivotAll.value.length;
  const withMeta = pivotAll.value.filter(r => !!modelsMeta.value[r.name]).length;
  return { total, withMeta };
});

// ── Pricing (price layer) ────────────────────────────────────────────────
// API list price per 1M tokens. Source ladder (stats-19, extended stats-59):
//   1. the AA list price (models_meta.pricing_aa_usd_per_1m — the lab's own
//      price, no routing margin)
//   2. the OpenRouter snapshot (pricing_usd_per_1m)
//   3. the cheapest SELLER listing in models_meta.available_at (stats-59:
//      a model absent from both lists above but carried by a seller that
//      publishes prices — e.g. Gemini 3 Pro @ Replicate — keeps a real
//      number instead of an avoidable dash)
//   4. a free listing resolves to $0 (stats-59: a model with no priced
//      source anywhere but a free=true listing shows $0.00, never a dash;
//      free ≠ unlimited — every surface carries the rate-limit caveat and
//      valueFor's blend<=0 guard keeps free rows out of the value ranking)
// `source` records which rung fed the row so the UI tooltips stay honest.
// Rows without any of the four resolve to null — never fabricated.
// `blend` is the 3:1 in:out mean used for sorting; `output`/`cache_read`
// may be null when the source lacks them.
const priceFor = (row) => {
  const meta = metaFor(row);
  const aa = meta?.pricing_aa_usd_per_1m;
  if (aa && typeof aa.input === 'number') {
    const out = typeof aa.output === 'number' ? aa.output : null;
    return {
      input: aa.input,
      output: out,
      cache_read: typeof aa.cache_read === 'number' ? aa.cache_read : null,
      source: 'aa',
      blend: out === null ? aa.input : (3 * aa.input + out) / 4,
    };
  }
  const pr = meta?.pricing_usd_per_1m;
  if (pr && typeof pr.input === 'number') {
    const out = typeof pr.output === 'number' ? pr.output : null;
    return {
      input: pr.input,
      output: out,
      cache_read: typeof pr.cache_read === 'number' ? pr.cache_read : null,
      source: 'openrouter',
      blend: out === null ? pr.input : (3 * pr.input + out) / 4,
    };
  }
  // stats-59 rung 3: cheapest seller listing with a published per-token price
  const sellers = (meta?.available_at ?? [])
    .filter(a => typeof a.in === 'number' && a.in >= 0)
    .map(a => ({
      input: a.in,
      output: typeof a.out === 'number' ? a.out : null,
      cache_read: null,
      source: 'seller',
      seller: a.n || a.p || null,
      blend: typeof a.out === 'number' ? (3 * a.in + a.out) / 4 : a.in,
    }));
  if (sellers.length) {
    sellers.sort((x, y) => x.blend - y.blend);
    return sellers[0];
  }
  // stats-59 rung 4: free listing with no priced source anywhere → $0
  if ((meta?.available_at ?? []).some(a => a.free)) {
    return { input: 0, output: 0, cache_read: null, source: 'free', blend: 0 };
  }
  return null;
};

// ── Value lens: Score per 1M blended tokens ──────────────────────────────
// The cost-efficiency view Ibrahim asked for: how much CL-weighted Score a
// model delivers per unit of blended API spend (Score ÷ 3:1-blended $/1M).
// Higher is better. Rules baked in:
//   · uses the CURRENT Score (follows the Avg-set selection like the table)
//   · rows with no score or no catalog price resolve to null — never
//     fabricated, rendered as an honest dash
//   · a zero blend (free tier) yields null, never Infinity — a free model
//     would otherwise poison the value ranking at the top
const valueFor = (row) => {
  const p = priceFor(row);
  const s = scoreForModel(row);
  if (!p || !Number.isFinite(p.blend) || p.blend <= 0) return null;
  if (s === null || s === undefined || !Number.isFinite(s)) return null;
  return s / p.blend;
};

// ── Hugging Face identity (open-weight models) ───────────────────────────
// models_meta.hugging_face_id — the model's HF repo ("org/repo"), sourced
// from the OpenRouter catalog plus curated verified overrides. null for
// closed models and open rows we could not verify — never guessed.
const hfIdFor = (row) => metaFor(row)?.hugging_face_id || null;
const hfUrlFor = (row) => {
  const id = hfIdFor(row);
  return id ? 'https://huggingface.co/' + id : null;
};

// ── Availability ("available at" cross-seller view) ──────────────────────
// models_meta.available_at — sellers whose catalogs list this model, baked
// by the scraper (exact normalized id matches + curated pins only; a seller
// whose catalog omits the model is never fabricated). Each entry:
//   { p, n, in?, out?, free? } — provider slug/name, its own list price
//   when stated, and free=true for a FREE LISTING at that seller.
// free ≠ unlimited: free tiers are rate-limited — the UI carries the caveat,
// the data never claims more than "free".
const availableAtFor = (row) => metaFor(row)?.available_at ?? [];
const hasFreeListingFor = (row) => availableAtFor(row).some(a => a.free);
const sellerCountFor = (row) => availableAtFor(row).length;

// Price the leaderboard filters key off: a free listing counts as $0 so the
// Free toggle and the max-price slider compose ("show me what I can run for
// ≤ $X" — a free listing always qualifies). Unpriced rows without a free
// listing resolve to null: no price on record, no claim — hidden once the
// slider is engaged, shown when it is not.
const filterPriceFor = (row) => {
  if (hasFreeListingFor(row)) return 0;
  const p = priceFor(row);
  return p ? p.blend : null;
};

// ── stats-60: model grades (S/A/B/C/D) ────────────────────────────────
// Grades derive from the SAME reactive metrics the site already ships —
// scoreForModel for Overall/Quality, valueFor for Value — so a grade can
// never contradict the number next to it, and both re-compute when the
// Avg-set selection changes. Speed reads metaFor(row).aa_ttft_seconds
// through the shipped latencyTier ladder (fast/ok/slow); no TTFT on
// record → no Speed chip (honest gap, same policy as the latency layer).
// Rows outside the rated maps (no score / under the 3-of-selected coverage
// gate) resolve to null → the UI renders "Unrated" (overall/Quality) or
// omits the chip (Value/Speed).
const gradeMaps = computed(() => computeGradeMaps({
  // stats-65: unranked rows get no grade — their score would be a
  // mostly-prior blend, exactly the number the unranked section refuses
  // to claim. The UI renders them Unrated via the null lookup.
  rows: pivotAll.value.filter(r => !isUnranked(r)),
  scoreOf: scoreForModel,
  valueOf: valueFor,
  coverageOf: coveredCountForModel,
}));
// Overall (and per-axis Quality) grade letter, or null when unrated.
const gradeFor = (row) => (row ? gradeMaps.value.overall.letters.get(row.name) ?? null : null);
// Value-lens grade letter, or null when the model has no value score.
const gradeValueFor = (row) => (row ? gradeMaps.value.value.letters.get(row.name) ?? null : null);
// Speed tier from the shipped TTFT ladder: 'fast' | 'ok' | 'slow' | null.
const gradeSpeedFor = (row) => speedTierFor(metaFor(row)?.aa_ttft_seconds);
const gradeBoundsOverall = computed(() => gradeMaps.value.overall.bounds);
const gradeBoundsValue = computed(() => gradeMaps.value.value.bounds);

// Full benchmark name as native tooltip on column headers
function benchThAttrs(column) {
  const b = column.field;
  if (!b || b === 'avg' || b === 'rank') return {};
  const core = coreBenchmarks.value.includes(b);
  if (b === 'Arena') {
    // stats-88: the merged column's provenance lives in the header itself
    return { title: 'Arena — LMArena Overall (agent task work) where the board lists the model; older models carry a † fill calibrated from the Text board (quantile-equated, disclosed per cell). See Methodology.' };
  }
  return { title: b + (core ? ' (core — counted in global Score)' : ' (not counted in global Score)') };
}

export function useData() {
  return {
    rawData, loading, error, ensureLoaded, reload,
    benchmarks, coreBenchmarks, nonCoreBenchmarks, perBenchData,
    avgSelection, isCustomAvg, avgPresetId, setAvgSelection, toggleAvgBench,
    applyPreset, resetAvgSelection, applyAvgParam,
    pivotClosed, pivotOpen, pivotAll, pivotFor, stats, cardModels, isCardRow, vendorScoresFor,
    avgForModel, clForModel, coveredCountForModel, scoreForModel, benchStats,
    topOverall, topClosed, topOpen, leaders,
    rankMaps, rankOf, tierOf, isCore, benchThAttrs,
    modelSlugIndex, modelSlug, benchSlugIndex, benchRankIndex,
    modelsMeta, metaFor, metaCoverage, supersededBy, isSuperseded, isOlder, isUnranked, releaseDateOf,
    archiveLinkFor,
    archivedScoreFor,
    archivedScoreTip,
    priceFor, valueFor, hfIdFor, hfUrlFor,
    availableAtFor, hasFreeListingFor, sellerCountFor, filterPriceFor,
    tiersMode, setTiersMode, gradeFor, gradeValueFor, gradeSpeedFor,
    gradeBoundsOverall, gradeBoundsValue,
  };
}
