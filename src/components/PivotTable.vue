<script setup>
// The global pivot table — one row per model, one column per benchmark.
// Reused by every leaderboard tier tab (all / closed / open). Older models
// (superseded / stale) render INLINE when the Older-versions toggle is on:
// they interleave at their natural score position, dimmed (is-older-row),
// with no rank number and a small "older" chip on the name.
import { SHORT } from '../lib/constants.js';
import { fmtScore, fmtUsd, fmtValue, scoreColor, barWidth, clTag, covClass, rankClass, providerColor, initials } from '../lib/format.js';
import { isNewModel, newBadgeTitle } from '../lib/newFlag.js';
import { GRADE_UNRATED, gradeTitle, valueGradeTitle, SPEED_TIER_TITLE } from '../lib/tiers.js';
import { useData } from '../stores/data.js';
import { useLeaderboard } from '../stores/leaderboard.js';
import { usePageSize } from '../lib/pager.js';
import AppPager from './AppPager.vue';
import { computed, ref, watch } from 'vue';

const props = defineProps({
  rows: { type: Array, required: true },
  tier: { type: String, default: 'all' },
  // stats-90: unranked-mode retired — the "New & unranked" census no longer
  // renders as a separate section; its rows merge INLINE into this same
  // table (stats-89 card-row pattern). stats-65 already made every branch
  // key off isUnranked/isCardRow (isPlainRow), so the census treatment is
  // shared: dimmed, honest dashes, real cells as-is, no computed rating.
});

// ── Pagination (stats-20, unified in stats-21) ────────────────────────────────────────────
// Client-side paging over the already-filtered leaderboard rows. The page
// size is the app-wide shared setting (lib/pager.js — same options, same
// default and the same value on every table); 0 = All (full scroll).
const pageSize = usePageSize();
const page = ref(1);
const perPage = computed(() => (pageSize.value === 0
  ? Math.max(props.rows.length, 1) : pageSize.value));
// filter/tab changes reshape the list — land back on the first page
watch(() => props.rows.length, () => { page.value = 1; });

const { stats, coreBenchmarks, scoreForModel, avgForModel, clForModel, coveredCountForModel, rankOf, tierOf, benchThAttrs, isOlder, isUnranked, isCardRow, supersededBy, metaFor, releaseDateOf, priceFor, valueFor, hfIdFor, hfUrlFor, availableAtFor, hasFreeListingFor, archiveLinkFor, archivedScoreFor, archivedScoreTip, tiersMode, gradeFor, gradeValueFor, gradeSpeedFor, gradeBoundsOverall, gradeBoundsValue, modelSlug, vendorScoresFor } = useData();
const { compareMode, compareRows, isSameModel, canCheck, showEci } = useLeaderboard();

// Opacity bands from benchmark coverage + extra dimming for older versions
// and unranked rows (stats-65).
const rowCls = (row) =>
  [covClass(clForModel(row)),
    isOlder(row) ? 'is-older-row' : '',
    isUnranked(row) ? 'is-unranked-row' : '',
    isCardRow(row) ? 'is-card-row' : ''].join(' ').trim();

// stats-87/89: tooltip for the "OR-only" chip — why this row carries no scores
// at all (the card-model contract, mirrored on the toggle tooltip)
const cardTitle = () =>
  'OpenRouter-only — listed on OpenRouter but scored by none of the benchmarks we track yet. Identity, pricing and context info only; no scores to claim, never in the global Score. It joins the ranked board automatically when a benchmark covers it.';

// stats-93 (C): tooltip for the "HF-only" chip — the curated Hugging-Face lane
// (open-weight releases with no OpenRouter catalog presence at all)
const hfOnlyTitle = () =>
  'HF-only — released on Hugging Face with no OpenRouter listing (curated allowlist). Identity and repo info only; no scores to claim, never in the global Score. It joins the board automatically once OpenRouter lists it.';

// stats-94: runtime additions carry the same chip — the tooltip discloses
// that THIS entry came from the user (localStorage, this browser only)
const hfRuntimeTitle = () =>
  'HF-only — added by you from a Hugging Face repo id at runtime (stored in this browser, not part of our census). Identity and repo info only; no scores to claim, never in the global Score. Remove it from the model page.';

const cardChipLabel = (row) => (row && row.hf_only ? 'HF-only' : 'OR-only');
const cardChipTitle = (row) => {
  if (row && row.hf_only) return row.runtime ? hfRuntimeTitle() : hfOnlyTitle();
  return cardTitle();
};

// stats-91: creator-reported score count for a card row — the row link is
// count-only (no numbers in the table): a vendor number sitting beside our
// measured cells WILL be misread as comparable, so the detail lives on the
// model page panel behind this link.
const vendorCountOf = (row) => vendorScoresFor(row).length;

// stats-65/stats-87: census rows (the unranked section + inline card rows)
// render the trimmed plain-cell layout — every branch below keys off this
// predicate so a card row gets exactly the unranked treatment (no tooltip
// layer, no computed rating).
const isPlainRow = (row) => isUnranked(row) || isCardRow(row);

// stats-65: tooltip for the "unranked" chip — why this row carries no rating
const unrankedTitle = (row) =>
  `Unranked — ${coveredCountForModel(row)} of ${coreBenchmarks.value.length} core benchmarks covered so far. Real scores show as-is; no computed rating and no rank until a 2nd source arrives. The row joins the ranking automatically then.`;

// Tooltip for the inline "older" chip — why this row sits outside the ranking
const olderTitle = (row) =>
  supersededBy(row)
    ? `superseded by ${supersededBy(row)} — hidden by default, excluded from the ranking`
    : 'stale generation (9+ months old, no successor in the data) — hidden by default, excluded from the ranking';

// stats-49: tooltip for the archived-page link rendered in an empty AA cell.
// The URL is HTTP-verified at scrape time (2xx + page marker) before it ships.
const archTip = 'No current AA leaderboard entry — the model was archived by the source; its own page still carries score, pricing and latency';

// ★ footnote: source sites list this model under a different (e.g. HF repo) name
const aliasNote = (row) => metaFor(row)?.alias_note || null;

// stats-88: Arena fill disclosure — a † on cells the Overall (agent) board
// did not measure; the native title carries the raw Elo input + calibration
// note. Measured Overall cells carry no mark, so provenance is visible at
// a glance and the number stays clean for sort/compare parsing.
const isArenaFill = (row, b) =>
  b === 'Arena' && metaFor(row)?.arena_source === 'text-calibrated';
const arenaFillTip = (row) => {
  const raw = metaFor(row)?.arena_raw;
  const elo = raw ? Math.round(raw) : null;
  return 'No Overall (agent-board) listing yet — calibrated from the Text board'
    + (elo ? ` (Elo ${elo} → quantile-equated onto the Overall scale)` : '')
    + '. Cells without a mark are measured Overall results.';
};

// stats-27: NEW badge — release date (models_meta.created) within the
// user-adjustable window (lib/newFlag.js singleton, default 7 days). No
// date on record → no badge, honest gap.
const isNewRow = (row) => isNewModel(releaseDateOf(row));

// ── stats-60: grade chips ──────────────────────────────────────────────
// overall mode → one chip: S/A/B/C/D or Unrated (no score / under the
// 3-of-selected coverage gate). axis mode → Quality + Value chips (Value
// omitted when the model has no value score — priced+scored only) and a
// Speed chip reusing the TTFT fast/ok/slow ladder (omitted without TTFT).
// off mode → nothing. Wording comes from lib/tiers.js so tests lock it.
const showGrades = computed(() => tiersMode.value !== 'off');
const isAxisMode = computed(() => tiersMode.value === 'axis');
const gradeChipClass = (letter) =>
  `grade-chip grade-${letter === GRADE_UNRATED ? 'unrated' : letter.toLowerCase()}`;
const speedChipClass = (t) => `grade-chip grade-speed-${t}`;
const overallTip = (row) => {
  const letter = gradeFor(row);
  return gradeTitle(letter ?? GRADE_UNRATED, gradeBoundsOverall.value);
};
const valueTip = (row) => valueGradeTitle(gradeValueFor(row), gradeBoundsValue.value);

// The model's short API id (org/model) — stats-19: listings present only the
// full name; the id lives on the model card and in hover tooltips.
const apiIdOf = (row) => metaFor(row)?.or_id || null;
const modelLinkTitle = (row) =>
  `Open ${row.name}'s score card${apiIdOf(row) ? ' · API id: ' + apiIdOf(row) : ''}`;
// stats-26: the ★ alias note merges into the link's Buefy tooltip — a nested
// tooltip on the star would open two tooltips at once when hovered
const linkTip = (row) =>
  modelLinkTitle(row) + (aliasNote(row) ? ' · ★ ' + aliasNote(row) : '');
// stats-26: full benchmark name as the header tooltip (same text benchThAttrs
// produced, reused so the wording lives in exactly one place)
const benchThLabel = (b) => benchThAttrs({ field: b }).title || b;

// ── Availability chips ("available at" layer, stats-18) ────────────────
// free chip: the row has a FREE LISTING at some seller — free ≠ unlimited,
// the tooltip carries the rate-limit caveat and names the free sellers.
// sellers chip: shown when the model reaches ≥2 catalogs, or sits in exactly
// one catalog that is NOT OpenRouter (available despite no router match) —
// OpenRouter-only rows stay chip-free so the default table stays quiet.
const FREE_CAVEAT = 'free tier — rate limits apply, not unlimited';
function freeTitle(row) {
  const sellers = availableAtFor(row).filter(a => a.free).map(a => a.n);
  return `Free listing at ${sellers.join(' · ')} — ${FREE_CAVEAT}`;
}
function availCount(row) {
  const n = availableAtFor(row).length;
  if (n < 2) {
    const orOnly = n === 1 && availableAtFor(row)[0].p === 'openrouter';
    return orOnly ? null : (n === 1 ? 1 : null);
  }
  return n;
}
function availTitle(row) {
  const list = availableAtFor(row)
    .map(a => (a.free ? `${a.n} (free listing)` : a.n));
  return `Available at ${list.length} seller${list.length === 1 ? '' : 's'}: ${list.join(' · ')}. Full per-seller view on the model page.`;
}

// stats-82: ECI column helpers — Epoch Capabilities Index (CC-BY 4.0).
// Raw latent-index value ships on the row; the 90% credible interval and
// the fit vintage ride models_meta. Interval renders as a small hover tag;
// color scale deliberately NOT applied — scoreColor is calibrated to 0-100
// benchmark scores and would mislead on a 130-180 index.
const eciOf = (row) => row['Epoch ECI'];
const eciCi = (row) => {
  const ci = metaFor(row)?.eci_ci;
  if (!Array.isArray(ci) || ci.length !== 2) return null;
  const lo = Math.round(ci[0]);
  const hi = Math.round(ci[1]);
  return lo >= hi ? null : `${lo}–${hi}`;
};
const eciCiTip = (row) => {
  const m = metaFor(row) || {};
  const ci = Array.isArray(m.eci_ci) ? m.eci_ci : null;
  const v = m.eci_vintage ? `Epoch fit ${m.eci_vintage}. ` : '';
  return `${v}90% credible interval: ${ci ? `${ci[0]}–${ci[1]}` : 'n/a'}. ECI is Epoch AI's single latent capability scale fitted across 50+ benchmarks — an abstract index, comparable between models only, never a 0-100 score.`;
};
// half-width of the 90% CI for the compact ± badge
const eciCiHalf = (row) => {
  const ci = metaFor(row)?.eci_ci;
  if (!Array.isArray(ci) || ci.length !== 2) return null;
  const half = Math.round((ci[1] - ci[0]) / 2);
  return half > 0 ? half : null;
};
const eciThLabel = 'Epoch Capabilities Index (ECI) — one latent “general capability” scale fitted across 50+ benchmarks by Epoch AI (CC-BY 4.0). Raw index values, never rescaled; excluded from the Score blend by design. First-class per Ibrahim (2026-11-16): ECI leads, AA calibrates right beside the station columns. stats-85: display-only reference — show/hide it from the Avg-set panel; hiding changes nothing else.';

// Sorter for the ECI column (nulls always sink to the bottom)
function byECI(a, b, isAsc) {
  const av = eciOf(a);
  const bv = eciOf(b);
  if ((av === null || av === undefined) && (bv === null || bv === undefined)) return 0;
  if (av === null || av === undefined) return 1;
  if (bv === null || bv === undefined) return -1;
  return isAsc ? av - bv : bv - av;
}

// Sorter for the global Score column (nulls always sink to the bottom)
// stats-90: census rows (unranked + card) claim no rating — the UI shows
// them an honest dash, so they must SORT as scoreless too. A single-source
// row still yields a mostly-neutral prior blend from scoreForModel; letting
// it drive the sort would interleave dash-Score rows mid-table and turn the
// census into a ghost ranking. Parked under the ranking instead.
const censusScoreKey = (r) => (isUnranked(r) || isCardRow(r)) ? null : scoreForModel(r);
function byScore(a, b, isAsc) {
  const av = censusScoreKey(a);
  const bv = censusScoreKey(b);
  if (av === null && bv === null) return 0;
  if (av === null) return 1;
  if (bv === null) return -1;
  return isAsc ? av - bv : bv - av;
}

// Sorter for the Price column — 3:1 in:out blend; no-catalog rows sink last
function byPrice(a, b, isAsc) {
  const av = priceFor(a)?.blend ?? null;
  const bv = priceFor(b)?.blend ?? null;
  if (av === null && bv === null) return 0;
  if (av === null) return 1;
  if (bv === null) return -1;
  return isAsc ? av - bv : bv - av;
}

// Sorter for the Value column — score per 1M blended tokens; rows without a
// value (no score or no price, free tiers) sink last in BOTH directions.
// stats-90: census rows claim no rating, so no value either — a Value number
// on a dash-Score row would be a rating through the back door.
function byValue(a, b, isAsc) {
  const key = (r) => (isUnranked(r) || isCardRow(r)) ? null : valueFor(r);
  const av = key(a);
  const bv = key(b);
  if (av === null && bv === null) return 0;
  if (av === null) return 1;
  if (bv === null) return -1;
  return isAsc ? av - bv : bv - av;
}

// Tooltip for the Price cell: which rung of the source ladder fed the row
// (stats-19 ladder, extended stats-59: AA list → OpenRouter → cheapest
// seller → free listing) + the full in / out / cache breakdown
function priceTitle(row) {
  const p = priceFor(row);
  if (!p) return 'No API price on record for this row';
  const src = p.source === 'aa'
    ? 'Artificial Analysis list price — the lab\u2019s own price, no routing margin'
    : p.source === 'openrouter'
      ? 'OpenRouter snapshot — router list price'
      : p.source === 'seller'
        ? `Cheapest seller listing${p.seller ? ' — ' + p.seller : ''} — shown because no AA/OpenRouter list price is on record`
        : 'Free listing — shown as $0; free tiers are rate-limited, not unlimited';
  const cache = p.cache_read != null ? ` · cache read ${fmtUsd(p.cache_read)}` : '';
  return `API list price — input ${fmtUsd(p.input)} · output ${fmtUsd(p.output)}${cache} per 1M tokens (${src}; sorted by a 3:1 in:out blend). Compare sellers on the Providers page.`;
}

// Tooltip for the Value cell: the exact division behind the number
function valueTitle(row) {
  const p = priceFor(row);
  if (!p || !p.blend || p.blend <= 0) return 'No API price for this row — value needs a blended cost (free tiers are excluded)';
  const s = scoreForModel(row);
  if (s === null || s === undefined) return 'No score in the selected avg set — value needs a Score';
  return `Value lens — Score ${s.toFixed(1)} ÷ blended ${fmtUsd(p.blend)}/1M tokens (3:1 in:out) = ${fmtValue(valueFor(row))} score points per 1M blended tokens. Higher = more benchmark score per dollar. Free tiers are excluded (infinite value is meaningless).`;
}

// Tooltip: harmonized coverage behind the CL-weighted score (stats-35).
// Every covered cell is z-mapped onto the shared per-benchmark scale
// (50 = median model on that benchmark, lib/benchScale.js) BEFORE the CL
// blend, so "raw avg" and "harmonized avg" are two different numbers.
function scoreTitle(row) {
  const raw = avgForModel(row);
  const w = scoreForModel(row);
  const cl = clForModel(row);
  if (raw === null || raw === undefined) return 'No scores in the selected avg set';
  return `Raw avg ${raw.toFixed(1)} · CL ${Math.round(cl)}% (${coveredCountForModel(row)} of ${coreBenchmarks.value.length} selected) → CL-weighted ${w !== null && w !== undefined ? w.toFixed(1) : '—'}. Covered cells are first re-scaled to the catalog (50 = median model on that benchmark), then uncovered selected benches count as neutral 50 — sparse averages no longer ride benchmark-specific score inflation.`;
}

// stats-35 "Limited data" badge — Ibrahim-approved. The score of a row
// covering fewer than half of the SELECTED benchmarks (with the shipped
// 8-bench default: fewer than 4) leans mostly on the neutral prior, so
// the number deserves an explicit caveat. Mirrors the advisor's
// coverageTag philosophy; hidden entirely once coverage is sufficient.
const isLimited = (row) => {
  const n = coreBenchmarks.value.length;
  return n > 0 && coveredCountForModel(row) * 2 < n;
};
const limitedTitle = (row) =>
  `Limited data — this score averages only ${coveredCountForModel(row)} of ${coreBenchmarks.value.length} selected benchmarks, so most of the blend is the neutral prior. Treat the number as a floor, not a ranking; the model may be untested on the harder evals.`;
</script>

<template>
  <div class="cov-table">
  <b-table
    :data="rows"
    narrowed
    hoverable
    scrollable
    :mobile-cards="false"
    :row-class="rowCls"
    :checkable="compareMode"
    v-model:checked-rows="compareRows"
    :header-checkable="false"
    :is-row-checkable="canCheck"
    :custom-is-checked="isSameModel"
    checkbox-position="left"
    :default-sort="['avg', 'desc']"
    paginated
    :per-page="perPage"
    v-model:current-page="page"
    pagination-position="bottom"
    aria-next-label="Next page"
    aria-previous-label="Previous page"
    aria-page-label="Page"
    aria-current-label="Current page"
  >
    <b-table-column field="rank" label="#" width="56" centered v-slot="props">
      <div class="rank" :class="rankClass(rankOf(tier, props.row))">{{ rankOf(tier, props.row) ?? '—' }}</div>
    </b-table-column>

    <b-table-column field="name" label="Model" sticky width="240" sortable>
      <template #default="props">
      <div class="model-cell">
        <span class="av" :style="{ background: providerColor(props.row.name).color }">
          {{ initials(props.row.name) }}
        </span>
        <div>
          <!-- stats-26: Buefy tooltip — link info + the ★ alias note merged
               into one label (nested tooltips would fire together).
               stats-65: unranked rows skip the per-row tooltip layer — the
               section renders hundreds of dimmed census rows and every
               b-tooltip is an appended floating node; without the trim a
               page-size=All render OOM-crashes the tab. -->
          <b-tooltip v-if="!isPlainRow(props.row)" :label="linkTip(props.row)" type="is-dark" multilined :delay="100" append-to-body>
            <router-link
              class="model-link has-text-weight-semibold"
              :to="{ name: 'model', params: { slug: modelSlug(props.row.name) } }"
            >{{ props.row.name }}<span v-if="aliasNote(props.row)" class="alias-star">★</span></router-link>
          </b-tooltip>
          <router-link v-else
            class="model-link has-text-weight-semibold"
            :to="{ name: 'model', params: { slug: modelSlug(props.row.name) } }"
            :title="modelLinkTitle(props.row)"
          >{{ props.row.name }}</router-link>
          <div class="cell-sub">
            {{ providerColor(props.row.name).name }}
            <span v-if="tier === 'all'" class="tier-chip" :class="tierOf(props.row)">{{ tierOf(props.row) === 'closed' ? 'closed' : 'open' }}</span>
            <!-- stats-60: grade chips — overall mode shows one chip (letter or
                 Unrated); per-axis mode shows Q/V/S; off shows nothing -->
            <template v-if="showGrades && !isPlainRow(props.row)">
              <b-tooltip v-if="!isAxisMode" :label="overallTip(props.row)" type="is-dark" multilined :delay="100" append-to-body><span :class="gradeChipClass(gradeFor(props.row) ?? 'Unrated')">{{ gradeFor(props.row) ?? 'Unrated' }}</span></b-tooltip>
              <template v-else>
                <b-tooltip :label="overallTip(props.row)" type="is-dark" multilined :delay="100" append-to-body><span :class="gradeChipClass(gradeFor(props.row) ?? 'Unrated')"><span class="grade-axis">Q</span>{{ gradeFor(props.row) ?? 'U' }}</span></b-tooltip>
                <b-tooltip v-if="gradeValueFor(props.row)" :label="valueTip(props.row)" type="is-dark" multilined :delay="100" append-to-body><span :class="gradeChipClass(gradeValueFor(props.row))"><span class="grade-axis">V</span>{{ gradeValueFor(props.row) }}</span></b-tooltip>
                <b-tooltip v-if="gradeSpeedFor(props.row)" :label="SPEED_TIER_TITLE" type="is-dark" multilined :delay="100" append-to-body><span :class="speedChipClass(gradeSpeedFor(props.row))"><span class="grade-axis">S</span>{{ gradeSpeedFor(props.row) }}</span></b-tooltip>
              </template>
            </template>
            <b-tooltip v-if="isNewRow(props.row)" :label="newBadgeTitle(releaseDateOf(props.row))" type="is-dark" multilined :delay="100" append-to-body><span class="new-chip">NEW</span></b-tooltip>
            <b-tooltip v-if="isOlder(props.row)" :label="olderTitle(props.row)" type="is-dark" multilined :delay="100" append-to-body><span class="older-chip">older</span></b-tooltip>
            <b-tooltip v-if="isUnranked(props.row)" :label="unrankedTitle(props.row)" type="is-dark" multilined :delay="100" append-to-body><span class="older-chip unranked-chip">unranked</span></b-tooltip>
            <b-tooltip v-if="isCardRow(props.row)" :label="cardChipTitle(props.row)" type="is-dark" multilined :delay="100" append-to-body><span class="older-chip oronly-chip">{{ cardChipLabel(props.row) }}</span></b-tooltip>
            <!-- stats-91: creator-reported lane — count-only link to the model
                 page panel (never vendor numbers inside the table) -->
            <router-link
              v-if="vendorCountOf(props.row)"
              class="vendor-link"
              :to="{ name: 'model', params: { slug: modelSlug(props.row.name) } }"
              :title="vendorCountOf(props.row) + ' creator-reported benchmarks — details on the model page (self-reported, never in the Score)'"
              @click.stop
            >{{ vendorCountOf(props.row) }} creator scores <i class="fas fa-arrow-up-right-from-square"></i></router-link>
            <b-tooltip v-if="!isOlder(props.row) && !isUnranked(props.row) && !isCardRow(props.row) && isLimited(props.row)" :label="limitedTitle(props.row)" type="is-dark" multilined :delay="100" append-to-body><span class="limited-chip">limited data</span></b-tooltip>
            <b-tooltip v-if="!isUnranked(props.row) && hfUrlFor(props.row)" :label="'Hugging Face: ' + hfIdFor(props.row)" type="is-dark" :delay="100" append-to-body><a class="hf-chip" :href="hfUrlFor(props.row)" target="_blank" rel="noopener noreferrer" @click.stop>HF</a></b-tooltip>
            <b-tooltip v-if="!isUnranked(props.row) && !isCardRow(props.row) && hasFreeListingFor(props.row)" :label="freeTitle(props.row)" type="is-dark" multilined :delay="100" append-to-body><span class="free-chip">free</span></b-tooltip>
            <b-tooltip v-if="!isUnranked(props.row) && availCount(props.row)" :label="availTitle(props.row)" type="is-dark" multilined :delay="100" append-to-body><span class="avail-chip">{{ availCount(props.row) }} sellers</span></b-tooltip>
          </div>
        </div>
      </div>
      </template>
    </b-table-column>

    <b-table-column field="avg" label="Score" width="120" centered numeric sortable :custom-sort="byScore">
      <template #header>
        <!-- stats-26: header hint as Buefy tooltip (native th title retired) -->
        <b-tooltip label="CL-weighted global score — each covered benchmark is first re-scaled to the catalog (50 = median model on that benchmark), then averaged and blended toward the neutral 50 in proportion to coverage (CL). Harmonized so sparse rows can't ride benchmark-specific score inflation." type="is-dark" multilined :delay="100" append-to-body>Score</b-tooltip>
      </template>
      <template #default="props">
        <!-- stats-65/stats-87: unranked + card rows show no computed rating —
             the Score blend would lean mostly on the neutral prior, and card
             rows have no evidence at all -->
        <template v-if="isPlainRow(props.row)">
          <div class="num cell-sub" style="font-weight:600">—</div>
        </template>
        <template v-else>
          <div class="num" :style="{ color: scoreColor(scoreForModel(props.row)), fontWeight: 600 }">
            <b-tooltip :label="scoreTitle(props.row)" type="is-dark" multilined :delay="100" append-to-body>{{ fmtScore(scoreForModel(props.row)) }}</b-tooltip>
          </div>
          <div class="bar" style="margin-top:.3rem"><i :style="{ width: barWidth(scoreForModel(props.row)) }"></i></div>
        </template>
      </template>
    </b-table-column>

    <!-- Price: per-model API metadata (not a benchmark), always visible.
         Source ladder (stats-19, extended stats-59): AA list price when
         available (the lab's own, no routing margin), else the OpenRouter
         snapshot, else the cheapest seller listing, else a free listing as
         $0; models with no price source at all show an honest dash. -->
    <b-table-column field="price" label="Price" width="115" centered sortable :custom-sort="byPrice">
      <template #header>
        <b-tooltip label="API list price, USD per 1M tokens — input / output. AA list price when available (no routing margin); OpenRouter snapshot otherwise; failing those, the cheapest seller listing; a free listing shows $0. Sorted by a 3:1 in:out blend. — = no price source at all." type="is-dark" multilined :delay="100" append-to-body>Price</b-tooltip>
      </template>
      <template #default="props">
        <template v-if="isPlainRow(props.row)">
          <!-- stats-65/stats-87: plain cells for census rows — raw price,
               no tooltip layer (the sections render hundreds of rows) -->
          <span v-if="priceFor(props.row)" class="price-cell">{{ fmtUsd(priceFor(props.row).input) }}<span class="price-sep">/</span>{{ fmtUsd(priceFor(props.row).output) }}</span>
          <span v-else class="cell-sub">—</span>
        </template>
        <template v-else>
          <b-tooltip v-if="priceFor(props.row)" :label="priceTitle(props.row)" type="is-dark" multilined :delay="100" append-to-body><span class="price-cell">{{ fmtUsd(priceFor(props.row).input) }}<span class="price-sep">/</span>{{ fmtUsd(priceFor(props.row).output) }}</span></b-tooltip>
          <b-tooltip v-else :label="priceTitle(props.row)" type="is-dark" multilined :delay="100" append-to-body><span class="cell-sub">—</span></b-tooltip>
        </template>
      </template>
    </b-table-column>

    <!-- Value lens: Score per 1M blended tokens (Score ÷ 3:1-blended $/1M).
         Higher = more benchmark score per dollar. Always-visible identity
         metadata, like Price — not a benchmark, never feeds the Score.
         Rows with no score / no price (and free tiers) show an honest dash. -->
    <b-table-column field="value" label="Value" width="90" centered numeric sortable :custom-sort="byValue">
      <template #header>
        <b-tooltip label="Value lens — Score per 1M blended tokens (Score ÷ blended $/1M, 3:1 in:out). Higher = more benchmark score per dollar. — = no Score or no API price; free tiers excluded." type="is-dark" multilined :delay="100" append-to-body>Value</b-tooltip>
      </template>
      <template #default="props">
        <template v-if="isPlainRow(props.row)">
          <!-- stats-90: unranked rows claim no value (no rating → no Score÷price
               quotient — same honesty rule as the dash Score above) -->
          <span v-if="!isUnranked(props.row) && valueFor(props.row) !== null" class="num value-cell" style="font-weight:600">{{ fmtValue(valueFor(props.row)) }}</span>
          <span v-else class="cell-sub value-cell">—</span>
        </template>
        <template v-else>
          <b-tooltip v-if="valueFor(props.row) !== null" :label="valueTitle(props.row)" type="is-dark" multilined :delay="100" append-to-body><span class="num value-cell" style="font-weight:600">{{ fmtValue(valueFor(props.row)) }}</span></b-tooltip>
          <b-tooltip v-else :label="valueTitle(props.row)" type="is-dark" multilined :delay="100" append-to-body><span class="cell-sub value-cell">—</span></b-tooltip>
        </template>
      </template>
    </b-table-column>

    <!-- stats-82: ECI — first-class external composite (Epoch Capabilities
         Index, CC-BY 4.0). Dedicated fixed column OUTSIDE the Avg-set loop
         (Ibrahim 2026-11-16: ECI leads, AA shifts right): raw index values
         never rescaled, never blended into Score, sortable, nulls sink.
         Intervals from models_meta.eci_ci, vintage from eci_vintage.
         stats-85: the Avg-set panel's ECI checkbox toggles this column's
         visibility only (display-only reference, default on) — deselecting
         it never touches the Score blend, unlike the benchmark columns
         below which follow the Avg-set selection 1:1. Buefy's `visible`
         prop (NOT v-if) keeps the column registered, so hide/show cycles
         never reorder it relative to AA. -->
    <b-table-column field="Epoch ECI" label="ECI" width="96" centered numeric sortable :custom-sort="byECI" :visible="showEci">
      <template #header>
        <b-tooltip :label="eciThLabel" type="is-dark" multilined :delay="100" append-to-body>ECI</b-tooltip>
      </template>
      <template #default="props">
        <span v-if="eciOf(props.row) !== null && eciOf(props.row) !== undefined" :style="{ fontWeight: 500 }">
          {{ Math.round(eciOf(props.row)) }}
          <b-tooltip v-if="eciCi(props.row)" :label="eciCiTip(props.row)" type="is-dark" multilined :delay="100" append-to-body>
            <span class="eci-ci cell-sub">±{{ eciCiHalf(props.row) }}</span>
          </b-tooltip>
        </span>
        <span v-else class="cell-sub">—</span>
      </template>
    </b-table-column>

    <!-- Hide/Show columns: benchmark columns follow the Avg-set selection 1:1.
         Identity columns (# / Model / Score / CL) are always visible. Hidden
         benchmarks stay fully available on the Benchmarks page, model cards
         and the full comparison page — hiding is purely display, nothing is
         deleted. (stats-55: the home side-by-side panel follows the Avg set
         1:1 like this table, so it is no longer the escape hatch showing
         deselected columns.) -->
    <b-table-column
      v-for="b in coreBenchmarks"
      :key="b"
      :field="b"
      :label="SHORT[b] || b"
      width="85"
      centered
      numeric
      sortable
      header-class="core-col"
    >
      <template #header>
        <!-- stats-26: full benchmark name as a Buefy header tooltip -->
        <b-tooltip :label="benchThLabel(b)" type="is-dark" multilined :delay="100" append-to-body>{{ SHORT[b] || b }}</b-tooltip>
      </template>
      <template #default="props">
        <!-- stats-49: an empty AA cell can carry a small icon link to the
             model's own (archived) page on the source — verified URL only;
             any other gap keeps the plain dash. Icon-only per Ibrahim:
             the words live in the tooltip + aria-label -->
        <span v-if="props.row[b] !== null && props.row[b] !== undefined" :style="{ color: scoreColor(props.row[b]), fontWeight: 500 }" :title="isArenaFill(props.row, b) ? arenaFillTip(props.row) : undefined">{{ fmtScore(props.row[b]) }}<sup v-if="isArenaFill(props.row, b)" class="arena-fill-mark">†</sup></span>
        <!-- stats-104: a source-removed cell with a shipped-history value
             renders that last-known score DIMMED with a last-seen stamp
             (plus the verified stats-49 link when one exists). The value is
             never written into row cells, so it cannot enter Score, CL or
             any aggregate — presentation only. Unranked rows keep the
             stats-65 trim: plain title attr, no appended tooltip node. -->
        <span v-else-if="archivedScoreFor(props.row, b)" class="arch-score" :title="archivedScoreTip(props.row, b)" :aria-label="archivedScoreTip(props.row, b)" @click.stop><span class="num" style="opacity:.5">{{ fmtScore(archivedScoreFor(props.row, b).value) }}</span><a v-if="archiveLinkFor(props.row, b)" class="arch-link" :href="archiveLinkFor(props.row, b)" target="_blank" rel="noopener noreferrer" aria-label="Verified archived page on the source" style="margin-left:.25rem" @click.stop><i class="fas fa-arrow-up-right-from-square" style="font-size:.62rem"></i></a></span>
        <!-- stats-49/stats-65: unranked rows keep the archived-page link as a
             PLAIN anchor (title attr, no appended tooltip node) — same href
             set, a fraction of the render weight -->
        <a v-else-if="isUnranked(props.row) && archiveLinkFor(props.row, b)" class="arch-link" :href="archiveLinkFor(props.row, b)" target="_blank" rel="noopener noreferrer" :title="archTip" :aria-label="archTip" @click.stop><i class="fas fa-arrow-up-right-from-square"></i></a>
        <b-tooltip v-else-if="archiveLinkFor(props.row, b)" :label="archTip" type="is-dark" multilined :delay="100" append-to-body>
          <a class="arch-link" :href="archiveLinkFor(props.row, b)" target="_blank" rel="noopener noreferrer" :aria-label="archTip" @click.stop><i class="fas fa-arrow-up-right-from-square"></i></a>
        </b-tooltip>
        <span v-else class="cell-sub">—</span>
      </template>
    </b-table-column>

    <b-table-column field="cl" label="CL" width="80" centered sortable v-slot="props">
      <b-tag
        v-if="props.row.cl !== null && props.row.cl !== undefined"
        size="is-small"
        :type="clTag(clForModel(props.row))"
      >{{ Math.round(clForModel(props.row)) }}%</b-tag>
      <span v-else class="cell-sub">—</span>
    </b-table-column>

    <template #empty>
      <div class="has-text-centered has-text-grey py-5">
        <b-icon icon="magnifying-glass" size="is-medium" />
        <p class="mt-2">No models match your filter.</p>
      </div>
    </template>

    <!-- stats-21: the one pager — bottom-right, page numbers between the
         arrows, shared app-wide page size -->
    <template #pagination>
      <AppPager v-model:page="page" :total="rows.length" aria-label="Leaderboard pagination" />
    </template>
  </b-table>
  </div>
</template>
