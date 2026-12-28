<script setup>
// Providers page — three tabs: two over the scraped catalog (providers.json)
// plus the user's own client-side overlay (stats-37 re-home of stats-36):
//   Tab 1 "By provider"  — the original per-provider cards ("who sells what").
//   Tab 2 "Compare"      — stats-18 pivot: one row per canonical model, one
//                          column per selected provider, so the same model's
//                          prices sit side by side and the cheapest seller is
//                          pickable at a glance. Rows are joined by
//                          src/lib/pivot.js (org-strip normalization + free-
//                          twin attach; see the lib header for discipline).
//   Tab 3 "My providers" — user-supplied gateways (localStorage overlay,
//                          MyProvidersPanel): matched models mirror arena
//                          scores read-only; unlisted stay honest dashes.
//                          Additive by construction — nothing user-stored
//                          enters the catalog arrays below, so the footer
//                          counts, slider universe and pivot stay catalog-
//                          only. This tab renders regardless of the catalog
//                          fetch state for the same reason.
// Tab 2 also carries an opt-in Score column (stats-40): one per-MODEL
// reference value — the unified CL-weighted aggregate or any single
// benchmark's raw cell — joined via the same staged matcher; '—' when
// the row's model is not on the board, never a fabricated score.
// The search box is shared across all three tabs (the panel scopes rows
// within each provider card, with browse mode on label/URL hits); the
// pricing filters (free-only toggle + max-price slider) are ONE reusable
// widget bound to a single shared state (lib/priceFilter.js, stats-23) —
// stats-108 extends it to the My providers tab too (one state, all three
// tabs agree), with the filter subject there being the gateway's OWN
// published price (lib/myProviderRows.js mineRowPricing). Free ≠
// unlimited — every free chip carries the rate-limit caveat, and unpriced
// catalogs (NVIDIA NIM rows, OpenCode Zen) render honest dashes, never
// fabricated prices.
// Filters compose on every tab: search is shared, and the pricing filters
// ride the one shared state so all three tabs agree. The Compare tab adds
// the provider picker and the batch-variants toggle. Free ≠ unlimited —
// every free chip carries the rate-limit caveat, and unpriced catalogs
// (NVIDIA NIM rows, OpenCode Zen) render honest dashes, never fabricated
// prices.
import { computed, onMounted, ref, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { fmtUsd, fmtCtx, fmtSec, fmtScore, scoreColor } from '../lib/format.js';
import { SHORT } from '../lib/constants.js';
import { passesPricing, priceUniverseBlend, usePriceFilter } from '../lib/priceFilter.js';
import { usePageSize } from '../lib/pager.js';
import { useData } from '../stores/data.js';
import AppPager from '../components/AppPager.vue';
import PriceFilterControls from '../components/PriceFilterControls.vue';
import NewWindowSelect from '../components/NewWindowSelect.vue';
import MyProvidersPanel from '../components/MyProvidersPanel.vue';
import { isNewModel, newBadgeTitle, createdIndexFromMeta } from '../lib/newFlag.js';
import {
  buildMatrix, sortMatrixRows, filterMatrix, cellBlend, cheapestPid,
  latencyClass, isBatchRow, normKey, rowBlend, DEFAULT_COLUMNS,
} from '../lib/pivot.js';
// stats-52: the picker chip-row collapse (selected ∪ top-weight floor) —
// the pure partition lives in lib (unit-tested), the view only feeds it.
import { pickVisibleChips, CHIP_FLOOR } from '../lib/chipRow.js';
import { useProviders } from '../stores/providers.js';
// stats-38: opt-in "my gateways" overlay columns — the pure rules live in
// lib/myProviders.js (unit-tested); the store singleton is shared with the
// My Providers panel (same module state, one localStorage source).
import {
  buildCatalogIndex, matchOne, buildMineOverlay, headlineSku, undercutsMine,
} from '../lib/myProviders.js';
import { useMyProviders } from '../stores/myProviders.js';

const { rawData, loading, error, ensureProvidersLoaded, reloadProviders } = useProviders();
onMounted(ensureProvidersLoaded);
// stats-24: AA TTFT lives in benchmark_results.json (models_meta), not in
// providers.json — pull the data store too (module singleton; the fetch is
// shared with the home view and happens once per session).
const { rawData: benchRaw, ensureLoaded, reload, pivotAll, scoreForModel, benchmarks } = useData();
onMounted(ensureLoaded);
// stats-38/107: the my-gateways store singleton — the SAME module state the
// My Providers panel uses (one localStorage source). Destructured up here
// because the toolbar's Expand/Collapse all now drive the mine-card fold
// level too (fold state + bulk-sync spinner come from this store).
const {
  providers: myProviders, ensureMyProvidersLoaded,
  mineFolded, foldAllMineCards, unfoldAllMineCards, mineSyncingAll, mineResyncSeq,
} = useMyProviders();
onMounted(ensureMyProvidersLoaded);
// stats-108: the My providers tab promotes to FIRST position while the
// user has at least one gateway (and stays last while empty, so the
// add-flow stays reachable).
const mineCount = computed(() => (myProviders.value || []).length);

const asOf = computed(() => rawData.value?.as_of || null);
const sources = computed(() => rawData.value?.sources || {});
const kinds = computed(() => rawData.value?.kinds || []);

const q = ref('');
const norm = (s) => String(s).toLowerCase();

// stats-37: deep-linkable tabs — #/providers?view=compare | ?view=mine.
// stats-108: tabs are keyed by VALUE ('catalog' | 'compare' | 'mine'), not
// index — the My providers tab promotes to FIRST position once the user
// has a gateway (Ibrahim), and a value-keyed model keeps the ?view= deep
// links stable through the promotion (identity follows the tab, not its
// position).
const route = useRoute();
const router = useRouter();
const VIEW_TO_TAB = { compare: 'compare', mine: 'mine' };
const TAB_TO_VIEW = { compare: 'compare', mine: 'mine' };
const tab = ref(VIEW_TO_TAB[route.query.view] ?? 'catalog');
watch(tab, (t) => {
  const next = { ...route.query };
  if (TAB_TO_VIEW[t]) next.view = TAB_TO_VIEW[t];
  else delete next.view;
  if ((next.view || undefined) !== (route.query.view || undefined))
    router.replace({ query: next });
});
watch(() => route.query.view, (v) => { tab.value = VIEW_TO_TAB[v] ?? 'catalog'; });

// ── stats-112: catalog presets that back a My providers card ───────
// The one-word 'mine' chip on the catalog card head is the visible link
// between the preset (arena snapshot data) and the user's own card —
// clicking it jumps to the My providers tab (the ?view= sync rides the
// existing tab watcher). Only catalogId-linked entries count: manual
// cards carry no catalogId, so a preset with no linked entry stays
// chip-free and the catalog row's meaning is untouched.
const linkedMineIds = computed(() =>
  new Set((myProviders.value || []).map(p => p.catalogId).filter(Boolean)));
function goMine() { tab.value = 'mine'; }

// ── Pricing filters (stats-23): one shared state for both tabs ────────
// The free-only toggle and the max-price slider are the SAME widget on
// both tabs (PriceFilterControls → lib/priceFilter.js singleton), so a
// cap set on either tab applies everywhere. The slider's $ scale spans
// the whole catalog — the superset both tabs draw from — so one slider
// position means the same cap on either tab.
const { freeOnly, sliderVal, maxPrice } = usePriceFilter();
// 3:1 in:out blend for one catalog row — the same cellBlend convention the
// Compare pivot uses (free → $0, unpriced → null, never fabricated).
const rowBlendOf = (m, p) => cellBlend({ in: m.in, out: m.out, free: isFreeRow(m, p) });
const catalogMaxBlend = computed(() => {
  let m = 1;
  for (const p of (rawData.value?.providers || []))
    for (const mod of p.models) {
      const b = rowBlendOf(mod, p);
      if (b != null && b > m) m = b;
    }
  return Math.max(1, Math.ceil(m));
});
watch(catalogMaxBlend, (v) => { priceUniverseBlend.value = v; }, { immediate: true });

// ── stats-106: view-scope filters shared by both catalog tabs ──────────
// Two consistency additions modeled on the other pages' filter bars:
//   "arena-ranked only" — keep rows matched to a RANKED board row through
//   the SAME staged matcher the Score column uses (matchOne over the board
//   index; stats-65 keeps unranked registry rows out of that index because
//   they claim no score). Catalog-only listings hide. Honest gap: until the
//   benchmark snapshot is loaded the index is null and the filter passes
//   everything (never a blank page from missing data).
//   "new releases only" — keep rows flagged NEW inside the shared badge
//   window (the same NewWindowSelect singleton the tabs already carry).
// Both persist per device like the other providers-page toggles.
const FILTERS_KEY = 'arena.providers.filters';
const scoredOnly = ref(false);
const newOnly = ref(false);
try {
  const savedFilters = JSON.parse(localStorage.getItem(FILTERS_KEY) || '{}');
  if (savedFilters.scoredOnly === true) scoredOnly.value = true;
  if (savedFilters.newOnly === true) newOnly.value = true;
} catch { /* fresh visit / private mode */ }
watch([scoredOnly, newOnly], ([sc, nw]) => {
  try { localStorage.setItem(FILTERS_KEY, JSON.stringify({ scoredOnly: sc, newOnly: nw })); }
  catch { /* private mode */ }
});

// ── Tab 1: per-provider cards ─────────────────────────────────────────
// Filter across all providers at once: a row survives when it passes the
// pricing filters AND — given a search term — the model id (or display
// name) matches; a provider survives while ≥1 of its rows does. A provider
// whose NAME matches keeps every surviving row of its own (browse mode).
// With no filter active the catalog returns untouched (fast path).
const filtered = computed(() => {
  const all = rawData.value?.providers || [];
  const term = norm(q.value).trim();
  const pricing = { freeOnly: freeOnly.value, maxPrice: maxPrice.value };
  const pass = (p, m) => passesPricing(m,
    { blend: rowBlendOf(m, p), free: isFreeRow(m, p) }, pricing)
    && (!newOnly.value || isFreshListing(m))
    && (!scoredOnly.value || onBoard(m));
  if (!term && !pricing.freeOnly && pricing.maxPrice == null &&
      !newOnly.value && !scoredOnly.value)
    return all.map(p => ({ ...p, shown: p.models }));
  return all
    .map(p => {
      const browse = !!term && norm(p.name).includes(term);
      const shown = p.models.filter(m => pass(p, m) &&
        (browse || !term || norm(m.id).includes(term) ||
          (m.name && norm(m.name).includes(term))));
      // a provider with no surviving rows drops off the page — pricing
      // filters can empty even a name-matched (browse mode) seller
      return shown.length ? { ...p, shown } : null;
    })
    .filter(Boolean);
});

// ── stats-22: labs vs providers regroup ──────────────────────────────
// The approved taxonomy split: third-party "Providers" (cloud / serverless /
// aggregator kinds, still sub-grouped) come first; first-party "Labs" — the
// lab's own API, the reference price for each model — sit in their own
// section below. Unknown kinds (a future catalog addition) land on the
// provider side under their raw label, so a fresh scrape can't break the
// page structure.
// stats-108: pinned sellers leave their kind groups and render as their own
// first section (pin order, no duplicates) — the sections feed from the
// UNPINNED slice of the filtered catalog, so every section count stays
// honest while the pinned shortlist sits at the top of the page.
const pinnedProviders = computed(() => {
  const map = new Map(filtered.value.map(p => [p.id, p]));
  return pinnedIds.value.map(id => map.get(id)).filter(Boolean);
});
const unpinnedProviders = computed(() => {
  const pinSet = new Set(pinnedIds.value);
  return filtered.value.filter(p => !pinSet.has(p.id));
});
const LAB_KIND = 'first-party';
const superGroups = computed(() => {
  const kindGroups = kinds.value
    .filter(k => k !== LAB_KIND)
    .map(kind => ({ kind, providers: unpinnedProviders.value.filter(p => p.kind === kind) }))
    .filter(g => g.providers.length);
  const labs = unpinnedProviders.value.filter(p => p.kind === LAB_KIND);
  const out = [];
  if (kindGroups.length) {
    const providers = kindGroups.flatMap(g => g.providers);
    out.push({
      id: 'providers', title: 'Providers',
      blurb: 'Third-party operators serving many labs\u2019 models',
      noun: 'providers', providers,
      rows: providers.reduce((a, p) => a + p.models.length, 0),
      free: providers.reduce((a, p) => a + freeCount(p), 0),
      groups: kindGroups.map(g => ({
        kind: g.kind, label: KIND_LABEL[g.kind] || g.kind,
        blurb: KIND_BLURB[g.kind] || '', providers: g.providers,
      })),
    });
  }
  if (labs.length) {
    out.push({
      id: 'labs', title: 'Labs',
      blurb: KIND_BLURB[LAB_KIND], noun: 'labs',
      providers: labs,
      rows: labs.reduce((a, p) => a + p.models.length, 0),
      free: labs.reduce((a, p) => a + freeCount(p), 0),
      groups: [{ kind: LAB_KIND, label: '', blurb: '', providers: labs }],
    });
  }
  return out;
});

// stats-108: the pinned shortlist as a synthetic FIRST section — same
// shape as the taxonomy sections (stats, cards, a fold toggle), rendered
// above them only while at least one seller is pinned.
const pinnedSection = computed(() => {
  const ps = pinnedProviders.value;
  if (!ps.length) return null;
  return {
    id: 'pinned', title: 'Pinned',
    blurb: 'Your shortlist — pinned sellers stay above every group',
    noun: 'providers', providers: ps,
    rows: ps.reduce((a, p) => a + p.models.length, 0),
    free: ps.reduce((a, p) => a + freeCount(p), 0),
    groups: [{ kind: 'pinned', label: '', blurb: '', providers: ps }],
  };
});
const sections = computed(() => [pinnedSection.value, ...superGroups.value].filter(Boolean));

// ── stats-22 (round 2): collapsible sections — Ibrahim: "place them
// (providers, labs...) in collapsible content with a brief summary stats at
// the header and expand/collapse all buttons". Each section folds to its
// header (which carries the stats); state persists per device; an active
// search force-expands so matches are never hidden.
const GROUPS_KEY = 'arena.providers.groups';
const collapsed = ref({ providers: false, labs: false });
try {
  const savedGroups = JSON.parse(localStorage.getItem(GROUPS_KEY) || '{}');
  // stats-108: any boolean key restores — the pinned section folds like
  // the taxonomy sections and appears/disappears with the pin list
  for (const [k, v] of Object.entries(savedGroups))
    if (typeof v === 'boolean') collapsed.value[k] = v;
} catch { /* fresh visit / private mode */ }
function persistGroups() {
  try { localStorage.setItem(GROUPS_KEY, JSON.stringify(collapsed.value)); } catch { /* private mode */ }
}
function toggleSection(key) {
  collapsed.value = { ...collapsed.value, [key]: !collapsed.value[key] };
  persistGroups();
}
// stats-106 → stats-107: the toolbar buttons now drive ALL THREE fold
// levels — the two super-sections, each catalog provider card AND every My
// providers card — so "collapse all" leaves a one-line index on every tab:
// unfold a section and scan slim seller headers, or open the My providers
// tab and scan gateway header-stats instead of scrolling full model tables.
const CARDS_KEY = 'arena.providers.cards';
const cardCollapsed = ref(new Set());
try {
  const savedCards = JSON.parse(localStorage.getItem(CARDS_KEY) || '[]');
  if (Array.isArray(savedCards)) cardCollapsed.value = new Set(savedCards.map(String));
} catch { /* fresh visit / private mode */ }
function persistCards() {
  try { localStorage.setItem(CARDS_KEY, JSON.stringify([...cardCollapsed.value])); }
  catch { /* private mode */ }
}
function toggleCard(id) {
  const next = new Set(cardCollapsed.value);
  if (next.has(id)) next.delete(id);
  else next.add(id);
  cardCollapsed.value = next;
  persistCards();
}
const isCardFolded = (id) => (!searching.value && cardCollapsed.value.has(id));
const allCardsFolded = computed(() => {
  const ids = (rawData.value?.providers || []).map(p => p.id);
  return ids.length > 0 && ids.every(id => cardCollapsed.value.has(id));
});
const expandAll = () => {
  // stats-108: dynamic over the section list — the pinned section folds
  // with everything else, and it only exists while pins do
  collapsed.value = Object.fromEntries(sections.value.map(s => [s.id, false]));
  cardCollapsed.value = new Set();
  unfoldAllMineCards(); // stats-107: the My providers cards unfold too
  persistGroups();
  persistCards();
};
const collapseAll = () => {
  collapsed.value = Object.fromEntries(sections.value.map(s => [s.id, true]));
  cardCollapsed.value = new Set((rawData.value?.providers || []).map(p => p.id));
  foldAllMineCards(); // stats-107: every gateway card folds to its header stats
  persistGroups();
  persistCards();
};
// stats-107: the mine-card fold level joins the all-expanded/all-collapsed
// checks — with zero stored gateways it is vacuously settled, so the
// buttons behave exactly as before on a fresh browser.
const allMineFolded = computed(() =>
  (myProviders.value || []).every(p => mineFolded.value.has(p.id)));
const allExpanded = computed(() =>
  sections.value.every(s => !collapsed.value[s.id]) &&
  cardCollapsed.value.size === 0 && mineFolded.value.size === 0);
const allCollapsed = computed(() =>
  sections.value.every(s => !!collapsed.value[s.id]) &&
  allCardsFolded.value && allMineFolded.value);
// Search overlay: while the term is non-empty the sections display as
// expanded regardless of the stored state (header clicks keep writing to
// the store, so the choice applies once the search is cleared).
const searching = computed(() => !!norm(q.value).trim());
const isCollapsed = (key) => (searching.value ? false : !!collapsed.value[key]);

// stats-106 → stats-107: toolbar Refresh-all — re-fetch providers.json AND
// the benchmark snapshot in place (no page reload), now on EVERY tab.
// Extends stats-66's catalog bust to the benchmark document too: AA TTFT,
// NEW windows, score columns and the arena-ranked filter all read from it.
// On the My providers tab the same click ALSO re-syncs every fetch-mode
// gateway listing: the panel watches the mineResyncSeq counter (a template
// ref across Buefy's tab-item slot proved unreliable) and runs its bulk
// re-sync through the SAME fetchListing path the per-card button uses —
// paste-mode gateways stay manual, and the panel reports the skip in its
// status line. mineSyncingAll keeps the spinner honest while listings
// re-fetch; every computed rebuilds from the fresh snapshots.
const refreshing = ref(false);
async function refreshAll() {
  refreshing.value = true;
  try { await Promise.all([reloadProviders(), reload()]); }
  finally { refreshing.value = false; }
  if (tab.value === 'mine') mineResyncSeq.value++;
}

// stats-108: the Compare tab has NO fold levels — a pivot table has no
// sections or cards to fold — so the Expand/Collapse all pair hides there
// instead of decorating a tab where it can do nothing (Ibrahim). Refresh
// all stays on every tab.
const foldControlsVisible = computed(() => tab.value !== 'compare');

// stats-108: pinned providers (tab 1) — Ibrahim: "the user can only be
// interested in some of them, so being able to place them at the top
// eliminates the necessary to scroll". Pin = move that seller to the top
// of the PAGE: pinned sellers render as their own section above
// Providers/Labs (newest pin first), out of their kind groups — no
// duplicates, so every section count stays honest. The pinned section
// folds like the others; ▲/▼ reorder inside it; unpin returns the card to
// its catalog place. Cosmetic state under its own key; stale ids are
// harmless (the id→row map lookup drops them, nothing to prune).
const PINS_KEY = 'arena.providers.pins';
const pinnedIds = ref([]);
try {
  const savedPins = JSON.parse(localStorage.getItem(PINS_KEY) || '[]');
  if (Array.isArray(savedPins)) pinnedIds.value = savedPins.map(String);
} catch { /* fresh visit / private mode */ }
function persistPins() {
  try { localStorage.setItem(PINS_KEY, JSON.stringify(pinnedIds.value)); }
  catch { /* private mode */ }
}
const pinTop = (id) => {
  pinnedIds.value = [id, ...pinnedIds.value.filter(x => x !== id)];
  persistPins();
};
const unpin = (id) => {
  pinnedIds.value = pinnedIds.value.filter(x => x !== id);
  persistPins();
};
const movePin = (id, delta) => {
  const i = pinnedIds.value.indexOf(id);
  if (i < 0) return;
  const list = pinnedIds.value.filter(x => x !== id);
  list.splice(Math.max(0, Math.min(list.length, i + delta)), 0, id);
  pinnedIds.value = list;
  persistPins();
};
const isPinned = (id) => pinnedIds.value.includes(id);
const pinnedIndex = (id) => pinnedIds.value.indexOf(id);

// Compare picker: chips clustered Providers / Labs in the same order.
const pickerProviders = computed(() => allProviders.value.filter(p => p.kind !== LAB_KIND));
const pickerLabs = computed(() => allProviders.value.filter(p => p.kind === LAB_KIND));

const totalShown = computed(() => filtered.value.reduce((a, p) => a + p.shown.length, 0));
const totalRows = computed(() => (rawData.value?.providers || []).reduce((a, p) => a + p.models.length, 0));
const totalFree = computed(() => (rawData.value?.providers || [])
  .reduce((a, p) => a + p.models.filter(m => isFreeRow(m, p)).length, 0));

// A row is a free listing when the catalog marked it ('-free'/':free' suffix
// or zero price) or the PROVIDER is a free tier (NVIDIA NIM — whole catalog
// free, rate-limited). Free ≠ unlimited — the tooltip carries the caveat.
function isFreeRow(m, p) {
  return !!m.free || !!p?.free_tier || (m.in === 0 && (m.out ?? 0) === 0);
}
function freeCount(p) {
  return p.shown.filter(m => isFreeRow(m, p)).length;
}
function freeTitle(mOrCell) {
  const base = mOrCell.base || mOrCell.freeBase;
  return `Free tier — rate limits apply, not unlimited${base ? ` — free listing of ${base}` : ''}`;
}

// stats-106: ranked-board presence for the "arena-ranked only" filter — the
// SAME staged matcher the Score column uses (matchOne over the board index;
// stats-65 keeps unranked registry rows out of that index). Catalog-only
// listings fail; a not-yet-loaded snapshot passes everything (inert filter).
function onBoard(m) {
  const idx = mineCatalogIndex.value;
  if (!idx) return true;
  if (m.name && matchOne(normKey(m.name), idx)) return true;
  return !!matchOne(normKey(m.id), idx);
}

// ── stats-27: NEW badge — release-date flag (models_meta.created) ──────
// Catalog rows (tab 1) join the meta date index by normalized API id;
// Compare rows carry r.created, stamped by buildMatrix's meta pass. The
// window is the shared singleton — the badge reacts to the "New badge"
// selector without touching the data. No date on record → no badge.
const createdIdx = computed(() => createdIndexFromMeta(modelsMeta.value));
const isFreshListing = (m) => isNewModel(createdIdx.value.get(normKey(m.id)) || null);

const KIND_LABEL = {
  'first-party': 'First-party labs',
  'cloud': 'Cloud platforms',
  'serverless': 'Serverless hosts',
  'aggregator': 'Aggregators & gateways',
};
const KIND_BLURB = {
  'first-party': 'The lab\u2019s own API — the reference price for each model.',
  'cloud': 'Enterprise platforms hosting many labs\u2019 models behind enterprise terms.',
  'serverless': 'Specialist GPU hosts competing on price and speed for open-weight models.',
  'aggregator': 'One API over many sellers — convenient, usually with a routing margin on top.',
};

// ── Tab 2: Compare pivot (models × providers) ─────────────────────────
const PICKER_KEY = 'providers-compare-columns';
const allProviders = computed(() => rawData.value?.providers || []);
const byId = computed(() => Object.fromEntries(allProviders.value.map(p => [p.id, p])));
// stats-24: AA median TTFT lives in models_meta (bench_scraper.py mining);
// fed into the pivot join so the pre-built latency color ladder activates.
const modelsMeta = computed(() => benchRaw.value?.models_meta || {});

const selected = ref(null); // Set<providerId>
const initSelected = () => {
  let saved = [];
  try { saved = JSON.parse(localStorage.getItem(PICKER_KEY) || '[]'); } catch { /* fresh */ }
  const valid = saved.filter(id => byId.value[id]);
  selected.value = new Set(valid.length ? valid : DEFAULT_COLUMNS.filter(id => byId.value[id]));
};
watch(rawData, (v) => { if (v && !selected.value) initSelected(); }, { immediate: true });

function toggleProvider(id) {
  const next = new Set(selected.value);
  if (next.has(id)) {
    if (next.size <= 1) return; // keep at least one column
    next.delete(id);
  } else {
    next.add(id);
  }
  selected.value = next;
  try { localStorage.setItem(PICKER_KEY, JSON.stringify([...next])); } catch { /* private mode */ }
}
function resetColumns() {
  selected.value = new Set(DEFAULT_COLUMNS.filter(id => byId.value[id]));
  mineOff.value = new Set(); // stats-52: the gateway trim resets too — every gateway back on
  try {
    localStorage.removeItem(PICKER_KEY);
    localStorage.removeItem(MINE_OFF_KEY);
  } catch { /* private mode */ }
}

// ── stats-52: chip-row collapse — selected ∪ top-weight floor ─────────
// The picker row rendered all 65 catalog chips and crowded the pivot.
// Each cluster now shows the selected chips (live columns — always
// toggleable) padded with the biggest unselected sellers up to a floor of
// 6; everything else hides behind a "+N more" chip that expands inline.
// Expansion is session-only: the persisted state is the selection, not
// the cosmetics. Order never jumps — the visible set renders in registry
// order (pickVisibleChips guarantees it).
const showAllProviders = ref(false);
const showAllLabs = ref(false);
const visibleProviderChips = computed(() =>
  pickVisibleChips(pickerProviders.value, selected.value, CHIP_FLOOR, p => p.models.length));
const visibleLabChips = computed(() =>
  pickVisibleChips(pickerLabs.value, selected.value, CHIP_FLOOR, p => p.models.length));
const shownProviderChips = computed(() =>
  showAllProviders.value ? pickerProviders.value : visibleProviderChips.value);
const shownLabChips = computed(() =>
  showAllLabs.value ? pickerLabs.value : visibleLabChips.value);
const hiddenProvidersN = computed(() => pickerProviders.value.length - visibleProviderChips.value.length);
const hiddenLabsN = computed(() => pickerLabs.value.length - visibleLabChips.value.length);
const moreTitle = (all, hidden) =>
  `Show all ${all} — ${hidden} hidden behind the top-${CHIP_FLOOR} floor (selected columns always stay visible)`;

// stats-19: pricing-mode variants (OpenRouter ':batch' ids — async endpoints
// of the SAME model at a discount) are hidden by default so the default view
// compares standard endpoints; the toggle reveals them. (The pricing filters
// themselves live once, above — freeOnly/sliderVal/maxPrice are shared.)
const showBatch = ref(false);

const matrix = computed(() => {
  if (!rawData.value || !selected.value) return null;
  const built = buildMatrix(allProviders.value, [...selected.value], modelsMeta.value);
  return { ...built, rows: sortMatrixRows(built.rows) };
});

const visibleRows = computed(() => {
  if (!matrix.value) return [];
  let rows = filterMatrix(matrix.value.rows,
    { q: q.value, freeOnly: freeOnly.value, maxPrice: maxPrice.value });
  if (!showBatch.value) rows = rows.filter(r => !isBatchRow(r));
  // stats-106: the shared view filters reach the pivot too — batch rows
  // carry no created date, so "new releases only" hides them by design
  if (newOnly.value) rows = rows.filter(r => isNewModel(r.created));
  if (scoredOnly.value) {
    const idx = mineCatalogIndex.value;
    if (idx) rows = rows.filter(r => !!matchOne(r.key, idx));
  }
  return rows;
});
// Batch rows currently hidden by the default (toggle off) — surfaced in the
// coverage line so the hidden rows stay accounted for.
const batchHidden = computed(() => matrix.value
  ? matrix.value.rows.filter(r => isBatchRow(r)).length : 0);

const selProviders = computed(() =>
  (selected.value ? [...selected.value].map(id => byId.value[id]).filter(Boolean) : []));

// rows carried per selected column (header tooltips)
const colCounts = computed(() => {
  const counts = {};
  if (!matrix.value) return counts;
  for (const r of matrix.value.rows)
    for (const pid of Object.keys(r.cells)) counts[pid] = (counts[pid] || 0) + 1;
  return counts;
});

// ── stats-38: opt-in "my gateways" overlay columns (v2) ──────────────
// Extra Compare columns fed from the user's connected gateways (the My
// providers tab's store — same module singleton, one localStorage source).
// DISCIPLINE (docs/spec-my-providers-v2.md): the overlay never touches
// row.cells — it lives in a per-row `mine` map attached AFTER filtering,
// so cheapest-cell highlighting, the pricing filters, coverage counts and
// the slider universe stay catalog-only by construction. Honest gaps: a
// gateway that doesn't publish prices renders dashes, one that doesn't
// serve a model renders the absent dot — never fabricated prices.
const MINE_COL_KEY = 'arena.providers.mine-col';
const showMine = ref(false);
try { showMine.value = JSON.parse(localStorage.getItem(MINE_COL_KEY) || 'false') === true; }
catch { /* fresh visit / private mode */ }
watch(showMine, (v) => { try { localStorage.setItem(MINE_COL_KEY, JSON.stringify(v)); } catch { /* private mode */ } });

// (the my-gateways store singleton is destructured at the top — stats-107
// moved it up so the toolbar's Expand/Collapse all can drive the mine-card
// folds; same module state, one localStorage source)

// One column per gateway that carries at least one chat-capable listing.
// pid namespaces the column for sorting/comparator use ('mine:' prefix —
// it can never collide with a catalog provider id); id is the raw store id
// that buildMineOverlay's per-provider maps are keyed by.
const mineCols = computed(() => (myProviders.value || [])
  .filter(p => (p.models || []).some(m => m.chat))
  .map(p => ({ pid: 'mine:' + p.id, id: p.id, label: p.label })));

// The matching index — built exactly like the My Providers panel's (same
// pure fn over the same snapshot pieces), so both tabs can never disagree.
// stats-65: unranked rows stay out of the matcher index — they claim no
// score (the leaderboard renders '—'), so joining them here would leak
// diluted single-source numbers into the price matrix, and the 2.8x bigger
// index OOM-crashes the score-column render on modest devices.
const mineCatalogIndex = computed(() =>
  benchRaw.value ? buildCatalogIndex(pivotAll.value.filter(r => !r.unranked) || [], modelsMeta.value || {}) : null);

// arena name → provider id → matched SKUs (prices only as published)
const mineOverlay = computed(() =>
  mineCatalogIndex.value ? buildMineOverlay(myProviders.value || [], mineCatalogIndex.value) : null);

// ── stats-52: per-gateway chips — the overlay, one toggle at a time ───
// The master switch below keeps its exact semantics (OFF = no overlay at
// all); when it is ON, each connected gateway also gets a chip in the
// picker row so its column can be trimmed individually. Persisted as the
// DESELECTED ids (a trim): an empty trim means "all gateways on", so a
// gateway added later shows up by default (the pre-stats-52 behavior)
// and a deselect-all survives a reload. Stale ids of deleted gateways
// are harmless (uid() ids never repeat) — nothing to prune.
const MINE_OFF_KEY = 'providers-compare-mine-off';
const mineOff = ref(new Set());
try {
  const savedOff = JSON.parse(localStorage.getItem(MINE_OFF_KEY) || '[]');
  if (Array.isArray(savedOff)) mineOff.value = new Set(savedOff.map(String));
} catch { /* fresh visit / private mode */ }
watch(mineOff, (v) => { try { localStorage.setItem(MINE_OFF_KEY, JSON.stringify([...v])); } catch { /* private mode */ } });

function toggleMineCol(id) {
  const next = new Set(mineOff.value);
  if (next.has(id)) next.delete(id);
  else next.add(id);
  mineOff.value = next;
}

// The columns that actually render: master switch gates the whole
// overlay, the trim picks which gateways participate.
const mineColsOn = computed(() => mineCols.value.filter(mc => !mineOff.value.has(mc.id)));

// Honest chip badge: how many arena models this gateway's overlay can
// price (matched names in the overlay index — view-filter-independent,
// unlike the post-filter mineCounts the column header tooltip uses).
const mineMatchN = computed(() => {
  const counts = {};
  if (!mineOverlay.value) return counts;
  for (const perProvider of mineOverlay.value.values())
    for (const pid of perProvider.keys()) counts[pid] = (counts[pid] || 0) + 1;
  return counts;
});

const showAllMine = ref(false);
const mineChipList = computed(() =>
  mineCols.value.map(mc => ({ ...mc, n: mineMatchN.value[mc.id] || 0 })));
const mineOnSet = computed(() =>
  new Set(mineCols.value.filter(mc => !mineOff.value.has(mc.id)).map(mc => mc.id)));
const visibleMineChips = computed(() =>
  pickVisibleChips(mineChipList.value, mineOnSet.value, CHIP_FLOOR, c => c.n));
const shownMineChips = computed(() =>
  showAllMine.value ? mineChipList.value : visibleMineChips.value);
const hiddenMineN = computed(() => mineChipList.value.length - visibleMineChips.value.length);

const mineChipTitle = (mc) => {
  const n = mineMatchN.value[mc.id] || 0;
  if (!n) return `${mc.label} — your gateway (stored only in this browser) · no arena models matched yet — check the matcher on the My providers tab`;
  return `${mc.label} — your gateway (stored only in this browser) · ${n} arena models matched · click to ${mineOff.value.has(mc.id) ? 'add back' : 'remove'} its column`;
};

// Resolve each pivot row's arena model with the SAME staged matcher the
// panel uses (matchOne over r.key), then headline that provider's SKUs.
// One SKU can surface on a base row and a dated-snapshot twin row — both
// rows ARE the same arena model; the cell tooltip enumerates every SKU.
const attachMine = (rows) => {
  if (!showMine.value || !mineOverlay.value || !mineCatalogIndex.value) return rows;
  return rows.map(r => {
    const hit = matchOne(r.key, mineCatalogIndex.value);
    if (!hit) return r;
    const perProvider = mineOverlay.value.get(hit.name);
    if (!perProvider) return r;
    const mine = {};
    for (const mc of mineColsOn.value) {
      const skus = perProvider.get(mc.id);
      if (!skus || !skus.length) continue;
      const head = headlineSku(skus);
      const blend = head.kind === 'paid' || head.kind === 'free' ? head.blend : null;
      mine[mc.pid] = {
        kind: head.kind,
        blend,
        in: head.sku.in,
        out: head.sku.out,
        free: head.kind === 'free',
        skus,
        under: undercutsMine(blend, rowBlend(r)),
      };
    }
    return Object.keys(mine).length ? { ...r, mine } : r;
  });
};

const mineHeaderTitle = (mc) =>
  `${mc.label} — your gateway (stored only in this browser) · ` +
  `${mineCounts.value[mc.pid] || 0} models in view served · ` +
  'prices only when the gateway publishes them — hover a cell for every SKU';

function mineCellTitle(r, mc) {
  const c = r.mine?.[mc.pid];
  if (!c) return '';
  const list = c.skus.map(s => {
    const free = s.free || (s.in === 0 && (s.out ?? 0) === 0);
    const pr = free ? 'free (rate-limited)'
      : (s.in != null || s.out != null)
        ? `${s.in == null ? '?' : fmtUsd(s.in)} in / ${s.out == null ? '?' : fmtUsd(s.out)} out per 1M`
        : 'no price published';
    return `${s.key}${s.variant ? ' [' + s.variant + ']' : ''}${free ? ' :free' : ''} — ${pr}`;
  }).join(' · ');
  const cat = rowBlend(r);
  const catBit = cat != null ? ` · catalog cheapest ${fmtUsd(cat)} (3:1 blend)` : '';
  const viaBit = c.skus.some(s => s.viaKeys) ? ' · prices resolved via your custom pricing keys' : '';
  if (c.under) return `${mc.label} — ${list}${viaBit}${catBit} · YOUR GATEWAY UNDERCUTS every catalog seller`;
  if (c.kind === 'paid') return `${mc.label} — ${list}${viaBit} · blended ${fmtUsd(c.blend)} (3:1 in:out)${catBit}`;
  if (c.kind === 'free') return `${mc.label} — ${list}${viaBit} · free twin — rate limits apply, not unlimited`;
  if (c.in != null || c.out != null) return `${mc.label} — ${list}${viaBit} · partial pricing — the blend needs both sides (3:1 in:out)`;
  return `${mc.label} — ${list} · listed but no price published`;
}

// ── stats-40: optional score column (unified or one benchmark) ────────
// One reference column between Model and the seller columns. A score is a
// per-MODEL property (same discipline as latency/created, stats-24/27) —
// never per seller — so the column carries ONE value per row however many
// selected sellers list the model. Source: 'unified' (the store's
// CL-weighted aggregate via scoreForModel — the exact number the
// leaderboard ranks by, parity by construction) or any raw benchmark cell
// (its own 0-100 scale — NOT cross-comparable; the header tooltip says
// so). The join reuses the my-gateways staged matcher (buildCatalogIndex
// + matchOne over r.key), so both opt-in layers agree on WHAT a row is.
// Honest gaps: off-board models render '—', never fabricated scores.
// State persists locally; deep-links as ?score=1&src=<bench> (URL beats
// stored state when present, same contract as ?view=).
const SCORE_COL_KEY = 'arena.providers.score-col';
const scoreOn = ref(false);
const scoreSrc = ref('unified');
try {
  const saved = JSON.parse(localStorage.getItem(SCORE_COL_KEY) || '{}');
  if (saved.on === true) scoreOn.value = true;
  if (saved.src) scoreSrc.value = String(saved.src);
} catch { /* fresh visit / private mode */ }
if (route.query.score === '1') scoreOn.value = true;
else if (route.query.score === '0') scoreOn.value = false;
if (typeof route.query.src === 'string' && route.query.src) scoreSrc.value = route.query.src;
watch([scoreOn, scoreSrc], ([on, src]) => {
  try { localStorage.setItem(SCORE_COL_KEY, JSON.stringify({ on, src })); } catch { /* private mode */ }
  if (!on && sortPid.value === 'score') { sortPid.value = null; sortAsc.value = true; }
  const next = { ...route.query };
  if (on) next.score = '1'; else delete next.score;
  if (on && src && src !== 'unified') next.src = src; else delete next.src;
  if ((next.score || undefined) !== (route.query.score || undefined) ||
      (next.src || undefined) !== (route.query.src || undefined))
    router.replace({ query: next });
});
const scoreOptions = computed(() => [
  { value: 'unified', label: 'Unified (CL)' },
  ...(benchmarks.value || []).map((b) => ({ value: b, label: SHORT[b] || b })),
]);
watch(scoreOptions, (opts) => {
  if (scoreSrc.value !== 'unified' && !opts.some((o) => o.value === scoreSrc.value))
    scoreSrc.value = 'unified';
});
const boardByName = computed(() => {
  const m = new Map();
  // stats-65: unranked rows have no unified score to join
  for (const r of pivotAll.value || []) if (r && r.name && !r.unranked && !m.has(r.name)) m.set(r.name, r);
  return m;
});
// per-MODEL resolution: staged matcher (same join as the my-gateways
// overlay) → arena name → unified board row → aggregate or raw cell.
// null = the row's model is not on the board / has no cell there.
const scoreCellFor = (r) => {
  if (!scoreOn.value || !mineCatalogIndex.value) return null;
  const hit = matchOne(r.key, mineCatalogIndex.value);
  if (!hit) return null;
  const brow = boardByName.value.get(hit.name);
  if (!brow) return null;
  if (scoreSrc.value === 'unified') {
    const s = scoreForModel(brow);
    return s == null || s < 0 ? null : s;
  }
  const v = brow[scoreSrc.value];
  return v == null ? null : Number(v);
};
const scoreHeaderTitle = computed(() => scoreSrc.value === 'unified'
  ? 'Unified score — the CL-weighted aggregate the leaderboard ranks by (50 = median model). Joined per model by normalized API id; a dash = not on the board.'
  : scoreSrc.value + ' — raw leaderboard score on its own 0-100 scale. Benchmark columns are NOT cross-comparable — use Unified for that. A dash = not on the board / no cell there.');

// column sorting: default = coverage desc (sortMatrixRows); clicking a
// provider header sorts by that column's blend (cheapest first), again to
// flip, a third time back to the default. Mine columns sort by their own
// blend via the same comparator (cells[pid] ?? mine[pid] fallback).
const sortPid = ref(null);
const sortAsc = ref(true);
function sortBy(pid) {
  // stats-40: scores read best high→low — first click sorts descending
  if (pid === 'score' && sortPid.value !== pid) {
    sortPid.value = pid; sortAsc.value = false; page.value = 1; return;
  }
  if (sortPid.value === pid) {
    if (sortAsc.value) sortAsc.value = false;
    else { sortPid.value = null; sortAsc.value = true; }
  } else {
    sortPid.value = pid;
    sortAsc.value = true;
  }
  page.value = 1; // sorted order changes — start from the top
}
const sortedRows = computed(() => {
  const rows = attachMine(visibleRows.value); // stats-38: overlay added post-filter
  if (!sortPid.value) return rows;
  const pid = sortPid.value;
  const cellVal = (r) => {
    if (pid === 'score') return scoreCellFor(r);
    if (r.cells[pid]) return cellBlend(r.cells[pid]);
    const m = r.mine?.[pid];
    return m ? m.blend : null;
  };
  return [...rows].sort((a, b) => {
    const av = cellVal(a);
    const bv = cellVal(b);
    if (av == null && bv == null) return 0;
    if (av == null) return 1;
    if (bv == null) return -1;
    return sortAsc.value ? av - bv : bv - av;
  });
});

// header tooltip counts for mine columns (post-filter view, like colCounts)
const mineCounts = computed(() => {
  const counts = {};
  if (!showMine.value) return counts;
  for (const r of sortedRows.value)
    for (const pid of Object.keys(r.mine || {})) counts[pid] = (counts[pid] || 0) + 1;
  return counts;
});

// ── Pagination (stats-20, unified in stats-21) ────────────────────────────────────────
// Manual client-side paging over the sorted pivot rows (plain table, no
// b-table here). The page size is the app-wide shared setting from
// lib/pager.js; 0 = All (the pre-pagination full scroll). Any
// filter/search/sort change lands back on page 1.
const pageSize = usePageSize();
const page = ref(1);
const pagedRows = computed(() => (pageSize.value === 0
  ? sortedRows.value
  : sortedRows.value.slice((page.value - 1) * pageSize.value, page.value * pageSize.value)));
watch([q, freeOnly, showBatch, sliderVal, selected, scoredOnly, newOnly], () => { page.value = 1; });

// Per-provider cards (tab 1) page their own model tables with the same
// pager and the same app-wide page size; cards that fit on one page stay
// quiet. Each card owns its page pointer; any search/size change wipes them
// so nobody lands on an empty page.
const cardPages = ref({});
const pageOf = (p) => cardPages.value[p.id] || 1;
const setCardPage = (p, n) => { cardPages.value = { ...cardPages.value, [p.id]: n }; };
const pagedShown = (p) => (pageSize.value === 0
  ? p.shown
  : p.shown.slice((pageOf(p) - 1) * pageSize.value, pageOf(p) * pageSize.value));
const needsPager = (p) => pageSize.value !== 0 && p.shown.length > pageSize.value;
// filter changes (search, size, pricing) wipe card page pointers so
// nobody lands on an empty page after the list reshapes
watch([q, pageSize, freeOnly, sliderVal, scoredOnly, newOnly], () => { cardPages.value = {} });

function cellTitle(r, pid) {
  const c = r.cells[pid];
  if (!c) return '';
  const who = byId.value[pid]?.name || pid;
  // stats-24: AA median TTFT (per-model — the same value on every seller cell)
  const lat = c.latency != null ? ` · AA TTFT ${fmtSec(c.latency)} (median, Artificial Analysis)` : '';
  if (c.in != null) {
    const ctx = c.ctx ? ` · ctx ${fmtCtx(c.ctx)}` : '';
    const fr = c.free ? ' · free tier available (rate-limited)' : '';
    return `${who} — ${fmtUsd(c.in)} in / ${fmtUsd(c.out)} out per 1M tokens${ctx}${fr}${lat}`;
  }
  if (c.free) return `${who} — free tier, rate limits apply (not unlimited); the API exposes no price${lat}`;
  return `${who} — listed; the API exposes no price${lat}`;
}
// Row hover tooltip: the full name is the only displayed format (stats-19);
// the raw API id(s) behind this canonical row surface here instead.
function rowTitle(r) {
  const ids = (r.ids || []).filter(Boolean);
  const idBit = ids.length ? `API id: ${ids.join(', ')}` : `Row key: ${r.key}`;
  const batch = isBatchRow(r) ? ' (batch pricing variant)' : '';
  return `${r.name || r.key}${batch} — ${idBit}`;
}
const isCheapest = (r, pid) => {
  const cp = cheapestPid(r);
  return cp !== null && cp === pid && Object.keys(r.cells).length > 1;
};
const colHeaderTitle = (p) => {
  const bits = [`${p.name} — ${colCounts.value[p.id] || 0} matched models in view`];
  if (p.free_tier) bits.push('whole catalog free, rate-limited');
  if (p.edge_rtt_ms != null)
    bits.push(`edge RTT ${p.edge_rtt_ms} ms from scrape node (network round-trip, NOT model latency)`);
  return bits.join(' · ');
};
// stats-26: column-picker chip hover (kind + catalog size + free-tier note)
const pickerTitle = (p) =>
  `${p.kind} · ${p.models.length} catalog rows${p.free_tier ? ' · whole catalog free, rate-limited' : ''}`;
</script>

<template>
  <section>
    <div class="crumbs">
      <router-link class="crumb" :to="{ name: 'home' }"><i class="fas fa-arrow-left"></i> Leaderboard</router-link>
      <span class="crumb-sep">/</span>
      <span class="crumb current">Providers</span>
    </div>

    <div class="row" style="justify-content:space-between;align-items:flex-end">
      <h1 class="section-title" style="margin:0">AI Providers &amp; Pricing</h1>
      <!-- stats-106: the long intro paragraph moved to the bottom "About"
           disclosure — the tables now start one toolbar row below the title -->
      <span v-if="asOf" class="tag-lab">prices as of {{ asOf }}</span>
    </div>

    <div class="row mt" style="gap:.6rem;align-items:center">
      <b-input v-model="q" placeholder="Filter models or providers — e.g. opus, qwen, fireworks"
        icon="magnifying-glass" size="is-small" style="max-width:380px" />
      <span class="cell-sub">{{ totalShown }} of {{ totalRows }} catalog rows · {{ totalFree }} free listings</span>
      <span class="is-flex-grow-1"></span>
      <!-- stats-66 → stats-106/107: hard refresh upgraded to BOTH snapshots —
           the catalog AND the benchmark document (AA TTFT, NEW windows, score
           columns, the arena-ranked filter all read from it) — and extended
           to the My providers tab: there the same click also re-syncs every
           fetch-mode gateway listing in place (paste-mode gateways stay
           manual — the panel reports the skip), so one button refreshes the
           whole page on any tab. -->
      <b-tooltip multilined type="is-dark" :delay="100"
        label="Re-fetches the shipped catalog + benchmark snapshot from the repo, and on the My providers tab also live-calls every fetch-mode gateway — with its stored key where set (the 'key' chip), anonymously for keyless ones ('anon' — on providers like OpenCode Zen anonymous calls count against your IP budget)">
        <b-button size="is-small" icon-left="rotate"
          :loading="refreshing || loading || mineSyncingAll"
          aria-label="Refresh all data" @click="refreshAll">Refresh all</b-button>
      </b-tooltip>
      <!-- stats-106 → stats-107/108: Expand/Collapse all live in the page toolbar
           — visible without scrolling and on every tab that HAS foldable
           content — and drive ALL fold levels: the two super-sections, every
           catalog provider card and every My providers card (folded to its
           header stats, tables hidden). The Compare tab carries no fold
           levels, so the pair hides there (stats-108). -->
      <template v-if="foldControlsVisible">
        <b-tooltip label="Unfold the sections, every provider card and every My providers card" type="is-dark" :delay="100">
          <button type="button" class="prov-expbtn" :disabled="allExpanded" @click="expandAll">Expand all</button>
        </b-tooltip>
        <b-tooltip label="Fold the sections and every provider card to a one-line seller index — and every My providers card to its header stats"
          type="is-dark" :delay="100">
          <button type="button" class="prov-expbtn" :disabled="allCollapsed" @click="collapseAll">Collapse all</button>
        </b-tooltip>
      </template>
      <!-- stats-21: one app-wide page size — this view inherits it; the
           cards below render their own pagers without repeating the control -->
      <div class="prov-size" style="display:flex;align-items:center;gap:.45rem">
        <span class="cell-sub">rows per page</span>
        <b-select v-model.number="pageSize" size="is-small" aria-label="rows per page">
          <option :value="20">20</option>
          <option :value="50">50</option>
          <option :value="100">100</option>
          <option :value="0">All</option>
        </b-select>
      </div>
    </div>

    <b-message v-if="error" type="is-danger" has-icon icon="triangle-exclamation" title="Error">
      {{ error }}
    </b-message>
    <b-loading :model-value="loading" :is-full-page="false" />

    <b-tabs v-model="tab" class="mt" size="is-small">

      <!-- ── stats-108: the My providers tab renders FIRST once the user
           has a gateway (Ibrahim: "move 'My providers' tab to the first
           item if it's not empty") and LAST while it is empty, so the
           add-flow stays reachable. Items are keyed by value, so the
           ?view= deep links survive the promotion. -->
      <template v-if="mineCount">
        <b-tab-item value="mine" label="My providers">
          <MyProvidersPanel :search="q" />
        </b-tab-item>
      </template>

      <!-- ── Tab 1: the original per-provider listing ─────────────────── -->
      <b-tab-item value="catalog" label="By provider">
        <template v-if="!loading && !error">
          <!-- stats-23: the pricing filters — the SAME reusable widget as the
               Compare tab (PriceFilterControls → lib/priceFilter.js), one
               shared state, so both tabs always agree -->
          <!-- stats-23 + stats-106: the pricing filters and the shared view
               filters — the SAME widgets as the Compare tab (one shared state,
               the tabs can never disagree). Rendered whenever the catalog is
               up, even when the current filters empty every section — a
               filter you can no longer reach is a filter you cannot turn off. -->
          <div class="row pv-controls mt-sm">
            <PriceFilterControls />
            <!-- stats-27: NEW-badge window — the shared singleton control -->
            <NewWindowSelect />
            <b-tooltip label="Keep only models ranked on the arena leaderboard — matched by display name / API id through the same staged matcher the Score column uses (unranked registry rows don't count — they claim no score); catalog-only listings hide. While the benchmark snapshot is still loading nothing is filtered."
              type="is-dark" multilined :delay="100">
              <b-switch v-model="scoredOnly" size="is-small">arena-ranked only</b-switch>
            </b-tooltip>
            <b-tooltip label="Keep only models flagged NEW — releases inside the window set by the NEW-badge selector (shared with the leaderboard)"
              type="is-dark" multilined :delay="100">
              <b-switch v-model="newOnly" size="is-small">new releases only</b-switch>
            </b-tooltip>
          </div>

          <!-- stats-22 round 2 → stats-106: the expand/collapse-all buttons
               moved up into the page toolbar (visible without scrolling and
               on every tab); they now drive the per-card folds too -->
          <!-- stats-22: labs vs providers regroup — collapsible sections,
              each header carries brief summary stats. stats-108: the pinned
              shortlist renders as the synthetic FIRST section (only while
              pins exist) and pinned sellers leave their kind groups. -->
          <div v-for="sg in sections" :key="sg.id" class="prov-super mt">
            <button type="button" class="prov-section-head" @click="toggleSection(sg.id)"
              :aria-expanded="!isCollapsed(sg.id)">
              <i class="fas prov-chevron" :class="isCollapsed(sg.id) ? 'fa-chevron-right' : 'fa-chevron-down'"></i>
              <i v-if="sg.id === 'pinned'" class="fas fa-thumbtack prov-pin-ic" title="Your pinned sellers"></i>
              <h2 class="prov-super-title">{{ sg.title }}</h2>
              <span class="prov-sec-n">{{ sg.providers.length }}</span>
              <span class="cell-sub prov-sec-stats">{{ sg.rows }} models · {{ sg.free }} free</span>
              <span class="prov-sec-desc">{{ sg.blurb }}</span>
            </button>

            <div v-show="!isCollapsed(sg.id)" class="prov-section-body">
              <template v-for="g in sg.groups" :key="sg.id + ':' + g.kind">
                <div v-if="g.label" class="row mt" style="gap:.6rem;align-items:baseline">
                  <h3 class="prov-kind-title">{{ g.label }}</h3>
                  <span class="cell-sub">{{ g.blurb }} · {{ g.providers.length }} providers</span>
                </div>

                <div v-for="p in g.providers" :key="p.id" class="panel-lab prov-card" :class="{ 'is-folded': isCardFolded(p.id) }">
                  <!-- stats-106: every provider card folds to its header —
                       click (or Enter) to expand the model table; an active
                       search force-expands so matches are never hidden -->
                  <div class="prov-card-head" role="button" tabindex="0"
                    :aria-expanded="!isCardFolded(p.id)"
                    @click="toggleCard(p.id)" @keydown.enter.prevent="toggleCard(p.id)">
                    <i class="fas prov-chevron" :class="isCardFolded(p.id) ? 'fa-chevron-right' : 'fa-chevron-down'"></i>
                    <h3 class="prov-name">{{ p.name }}</h3>
                    <span class="cell-sub">{{ p.shown.length }} model{{ p.shown.length === 1 ? '' : 's' }}<template v-if="freeCount(p)"> · {{ freeCount(p) }} free</template></span>
                    <!-- stats-108: pin = move this seller to the top of the page
                         (the Pinned section above); pinned cards get ▲/▼ reorder
                         + unpin. The tools sit OUTSIDE the fold toggle — click.stop
                         keeps a pin from folding the card. -->
                    <span class="prov-card-tools">
                      <!-- stats-112: this preset backs a card in My providers
                           — one word on the card, the explanation on hover;
                           click.stop keeps it from folding the card -->
                      <button v-if="linkedMineIds.has(p.id)" type="button" class="chip prov-minebtn"
                        data-test="prov-mine-chip"
                        :aria-label="'Open your own card for ' + p.name + ' in My providers'"
                        :title="'You have your own card for ' + p.name + ' under My providers — click to open it'"
                        @click.stop="goMine" @keydown.enter.stop>mine</button>
                      <template v-if="isPinned(p.id)">
                        <button type="button" class="prov-toolbtn" :disabled="pinnedIndex(p.id) === 0"
                          :aria-label="'Move ' + p.name + ' up among the pinned providers'"
                          title="Move up among the pinned sellers"
                          @click.stop="movePin(p.id, -1)" @keydown.enter.stop>
                          <i class="fas fa-angle-up"></i>
                        </button>
                        <button type="button" class="prov-toolbtn" :disabled="pinnedIndex(p.id) === pinnedProviders.length - 1"
                          :aria-label="'Move ' + p.name + ' down among the pinned providers'"
                          title="Move down among the pinned sellers"
                          @click.stop="movePin(p.id, +1)" @keydown.enter.stop>
                          <i class="fas fa-angle-down"></i>
                        </button>
                        <button type="button" class="prov-toolbtn is-on"
                          :aria-label="'Unpin ' + p.name"
                          :title="'Unpin — ' + p.name + ' returns to its group below'"
                          @click.stop="unpin(p.id)" @keydown.enter.stop>
                          <i class="fas fa-thumbtack"></i>
                        </button>
                      </template>
                      <button v-else type="button" class="prov-toolbtn"
                        :aria-label="'Pin ' + p.name + ' to the top'"
                        :title="'Pin to the top — ' + p.name + ' moves above every group, no scrolling needed'"
                        @click.stop="pinTop(p.id)" @keydown.enter.stop>
                        <i class="fas fa-thumbtack"></i>
                      </button>
                    </span>
                  </div>
                  <div v-show="!isCardFolded(p.id)" class="prov-card-body">
                  <table class="prov-table">
                    <thead>
                      <tr>
                        <th class="left">Model</th>
                        <th>$/1M in</th>
                        <th>$/1M out</th>
                        <th>Context</th>
                      </tr>
                    </thead>
                    <tbody>
                      <tr v-for="m in pagedShown(p)" :key="p.id + m.id">
                        <td class="left">
                          <span class="prov-model">{{ m.name || m.id }}</span>
                          <span v-if="m.name && m.id !== m.name" class="prov-id">{{ m.id }}</span>
                          <!-- stats-27: NEW badge — released within the shared window -->
                          <b-tooltip v-if="isFreshListing(m)" :label="newBadgeTitle(createdIdx.get(normKey(m.id)))"
                            type="is-dark" :delay="100" append-to-body>
                            <span class="new-chip">NEW</span>
                          </b-tooltip>
                          <b-tooltip v-if="isFreeRow(m, p)" :label="freeTitle(m)" type="is-dark" :delay="100">
                            <span class="free-chip">free</span>
                          </b-tooltip>
                        </td>
                        <td class="num">{{ fmtUsd(m.in) }}</td>
                        <td class="num">{{ fmtUsd(m.out) }}</td>
                        <td class="num cell-sub">{{ fmtCtx(m.ctx) }}</td>
                      </tr>
                    </tbody>
                  </table>

                  <!-- stats-21: oversized cards page their model table with the
                       one pager (bottom-right, numbers between the arrows); the
                       rows-per-page control lives once, at the top of this tab -->
                  <AppPager v-if="needsPager(p)" :show-size="false"
                    :total="p.shown.length" :page="pageOf(p)" @update:page="setCardPage(p, $event)"
                    :aria-label="p.name + ' pagination'" />
                  </div>
                </div>
              </template>
            </div>
          </div>

          <!-- stats-106: honest empty state — when the filters empty every
               section the controls above stay reachable (and the page says
               why it is empty instead of silently showing nothing) -->
          <div v-if="!sections.length" class="cell-sub" style="text-align:center;padding:1.2rem">
            No providers match the current filters — relax the search, the pricing filters or the view switches above.
          </div>
        </template>
      </b-tab-item>

      <!-- ── Tab 2: Compare pivot — models × providers ────────────────── -->
      <b-tab-item value="compare" label="Compare">
        <template v-if="!loading && !error && selected">
          <!-- stats-22: chips clustered Providers / Labs, same order as tab 1.
               stats-52: each cluster collapses to the selected chips plus the
               biggest unselected sellers up to a 6-chip floor — a "+N more"
               chip expands the full list inline (session-only). The user's
               gateways join as a third cluster (dashed mine chips) once the
               master switch is on — each chip toggles its own overlay column. -->
          <div class="row pm-controls mt">
            <span class="cell-sub">Columns:</span>
            <span class="pm-chip-group">Providers</span>
            <b-tooltip v-for="p in shownProviderChips" :key="p.id" :label="pickerTitle(p)"
              type="is-dark" multilined :delay="100">
              <button type="button" class="pm-chip" :class="{ 'is-on': selected.has(p.id) }"
                :aria-pressed="selected.has(p.id)" @click="toggleProvider(p.id)">
                {{ p.name }}<span class="pm-chip-n">{{ p.models.length }}</span>
              </button>
            </b-tooltip>
            <b-tooltip v-if="hiddenProvidersN > 0 || showAllProviders" :label="moreTitle(pickerProviders.length, hiddenProvidersN)"
              type="is-dark" multilined :delay="100">
              <button type="button" class="pm-chip pm-chip-more" :aria-expanded="showAllProviders"
                @click="showAllProviders = !showAllProviders">
                {{ showAllProviders ? 'less' : '+' + hiddenProvidersN + ' more' }}
              </button>
            </b-tooltip>
            <span class="pm-chip-group">Labs</span>
            <b-tooltip v-for="p in shownLabChips" :key="p.id" :label="pickerTitle(p)"
              type="is-dark" multilined :delay="100">
              <button type="button" class="pm-chip" :class="{ 'is-on': selected.has(p.id) }"
                :aria-pressed="selected.has(p.id)" @click="toggleProvider(p.id)">
                {{ p.name }}<span class="pm-chip-n">{{ p.models.length }}</span>
              </button>
            </b-tooltip>
            <b-tooltip v-if="hiddenLabsN > 0 || showAllLabs" :label="moreTitle(pickerLabs.length, hiddenLabsN)"
              type="is-dark" multilined :delay="100">
              <button type="button" class="pm-chip pm-chip-more" :aria-expanded="showAllLabs"
                @click="showAllLabs = !showAllLabs">
                {{ showAllLabs ? 'less' : '+' + hiddenLabsN + ' more' }}
              </button>
            </b-tooltip>
            <!-- stats-52: the user's gateways, same chip row — the master
                 switch below stays the all-on/all-off control; the chips trim
                 which gateway's column renders. Badge = arena models matched
                 (honest 0 → dimmed chip, never a fabricated count). -->
            <template v-if="showMine && mineCols.length">
              <span class="pm-chip-group">My gateways</span>
              <b-tooltip v-for="mc in shownMineChips" :key="mc.pid" :label="mineChipTitle(mc)"
                type="is-dark" multilined :delay="100">
                <button type="button" class="pm-chip pm-chip-mine"
                  :class="{ 'is-on': !mineOff.has(mc.id), 'is-dim': !(mineMatchN[mc.id] || 0) }"
                  :aria-pressed="!mineOff.has(mc.id)" @click="toggleMineCol(mc.id)">
                  {{ mc.label }}<span class="pm-chip-n">{{ mineMatchN[mc.id] || 0 }}</span>
                </button>
              </b-tooltip>
              <b-tooltip v-if="hiddenMineN > 0 || showAllMine" :label="moreTitle(mineCols.length, hiddenMineN)"
                type="is-dark" multilined :delay="100">
                <button type="button" class="pm-chip pm-chip-more" :aria-expanded="showAllMine"
                  @click="showAllMine = !showAllMine">
                  {{ showAllMine ? 'less' : '+' + hiddenMineN + ' more' }}
                </button>
              </b-tooltip>
            </template>
            <b-tooltip label="Restore the default shortlist — catalog columns back to defaults, every gateway back on" type="is-dark" :delay="100">
              <button type="button" class="pm-chip" @click="resetColumns">reset</button>
            </b-tooltip>
          </div>

          <div class="row pm-controls mt-sm" style="align-items:center">
            <!-- stats-23: the same pricing widget as the By-provider tab —
                 one shared state, the tabs always agree -->
            <PriceFilterControls />
            <!-- stats-27: NEW-badge window — the shared singleton control;
                 the same setting the By-provider tab and the home toolbar use -->
            <NewWindowSelect />
            <b-tooltip label="Show ':batch' pricing variants — async endpoints of the same model at a discounted price"
              type="is-dark" multilined :delay="100">
              <b-switch v-model="showBatch" size="is-small">batch variants</b-switch>
            </b-tooltip>
            <!-- stats-40: optional score reference column — the unified
                 CL-weighted aggregate or any single benchmark, joined per
                 model; seller columns and their highlighting are never
                 affected -->
            <b-tooltip label="Add a score column — the unified CL-weighted aggregate the leaderboard ranks by, or any single benchmark's raw scores"
              type="is-dark" multilined :delay="100">
              <b-switch v-model="scoreOn" size="is-small">score</b-switch>
            </b-tooltip>
            <b-select v-if="scoreOn" v-model="scoreSrc" size="is-small" aria-label="score source">
              <option v-for="o in scoreOptions" :key="o.value" :value="o.value">{{ o.label }}</option>
            </b-select>
            <!-- stats-38: the v2 overlay — one column per connected gateway.
                 Hidden entirely while no gateway carries a chat listing; the
                 column itself is honest about unpriced/unserved cells. -->
            <b-tooltip v-if="mineCols.length" label="Overlay your connected gateways (the My providers tab) as extra columns — prices only when the gateway publishes them; catalog highlighting, filters and counts are never affected"
              type="is-dark" multilined :delay="100">
              <b-switch v-model="showMine" size="is-small">my gateways</b-switch>
            </b-tooltip>
            <!-- stats-106: the shared view filters (same switches as the
                 By-provider tab, one state) -->
            <b-tooltip label="Keep only models ranked on the arena leaderboard — matched by display name / API id through the same staged matcher the Score column uses (unranked registry rows don't count — they claim no score); catalog-only listings hide. While the benchmark snapshot is still loading nothing is filtered."
              type="is-dark" multilined :delay="100">
              <b-switch v-model="scoredOnly" size="is-small">arena-ranked only</b-switch>
            </b-tooltip>
            <b-tooltip label="Keep only models flagged NEW — releases inside the window set by the NEW-badge selector (shared with the leaderboard)"
              type="is-dark" multilined :delay="100">
              <b-switch v-model="newOnly" size="is-small">new releases only</b-switch>
            </b-tooltip>
            <span class="is-flex-grow-1"></span>
            <span class="cell-sub pm-coverage">
              {{ matrix ? matrix.coverage.models : 0 }} canonical models ·
              {{ selProviders.length }} columns ·
              {{ matrix ? matrix.coverage.collapsed : 0 }} duplicate ids collapsed ·
              {{ visibleRows.length }} shown<span v-if="!showBatch && batchHidden"> · {{ batchHidden }} batch variants hidden</span><span v-if="showMine && mineColsOn.length"> · +{{ mineColsOn.length }} my gateway{{ mineColsOn.length === 1 ? '' : 's' }}</span>
            </span>
          </div>

          <div class="pm-wrap">
            <table class="prov-table pm-table">
              <thead>
                <tr>
                  <th class="left pm-model-col">Model</th>
                  <!-- stats-40: per-model score reference — unified
                       aggregate or one benchmark; sorts like a seller column -->
                  <th v-if="scoreOn" class="pm-h score-col"
                    :class="{ 'is-sorted': sortPid === 'score' }"
                    @click="sortBy('score')">
                    <b-tooltip :label="scoreHeaderTitle" type="is-dark" multilined :delay="100">
                      Score<span v-if="sortPid === 'score'" class="pm-sort-arrow">{{ sortAsc ? ' ↑' : ' ↓' }}</span>
                    </b-tooltip>
                  </th>
                  <th v-for="p in selProviders" :key="p.id" class="pm-h"
                    :class="{ 'is-sorted': sortPid === p.id }"
                    @click="sortBy(p.id)">
                    <!-- stats-26: inline tooltip (no append-to-body — is-auto
                         opens it downward INSIDE the scroll wrap, and every
                         teleported instance is quadratic-cost at "All" size) -->
                    <b-tooltip :label="colHeaderTitle(p)" type="is-dark" multilined :delay="100">
                      {{ p.name }}<span v-if="sortPid === p.id" class="pm-sort-arrow">{{ sortAsc ? ' ↑' : ' ↓' }}</span>
                    </b-tooltip>
                  </th>
                  <!-- stats-38: the user's gateways, appended after the catalog
                       columns with a dashed accent + 'mine' marker so the
                       overlay is identifiable at a glance. stats-52: only the
                       gateways whose picker chip is still on render here. -->
                  <template v-if="showMine">
                    <th v-for="mc in mineColsOn" :key="mc.pid" class="pm-h pm-h-mine"
                      :class="{ 'is-sorted': sortPid === mc.pid }"
                      @click="sortBy(mc.pid)">
                      <b-tooltip :label="mineHeaderTitle(mc)" type="is-dark" multilined :delay="100">
                        {{ mc.label }}<span class="pm-mine-tag">mine</span><span v-if="sortPid === mc.pid" class="pm-sort-arrow">{{ sortAsc ? ' ↑' : ' ↓' }}</span>
                      </b-tooltip>
                    </th>
                  </template>
                </tr>
              </thead>
              <tbody>
                <tr v-for="r in pagedRows" :key="r.key">
                  <td class="left pm-model-col">
                    <!-- one name format: the full model name; the raw API id
                         lives in the hover tooltip (stats-19) -->
                    <!-- stats-26: inline tooltip — see the header note on the
                         append-to-body cost tradeoff -->
                    <b-tooltip :label="rowTitle(r)" type="is-dark" multilined :delay="100">
                      <span class="prov-model">{{ r.name || r.key }}</span>
                    </b-tooltip>
                    <!-- stats-27: NEW badge — sibling of the name tooltip (a
                         nested tooltip would fire together with it); only a
                         handful of rows badge, so the append-to-body budget
                         stays trivial -->
                    <b-tooltip v-if="isNewModel(r.created)" :label="newBadgeTitle(r.created)"
                      type="is-dark" :delay="100" append-to-body>
                      <span class="new-chip">NEW</span>
                    </b-tooltip>
                  </td>
                  <!-- stats-40: one per-MODEL score (unified or the picked
                       benchmark); '—' = not on the board, never fabricated -->
                  <td v-if="scoreOn" class="num pm-cell score-cell">
                    <b-tooltip v-if="scoreCellFor(r) != null" :label="scoreHeaderTitle"
                      type="is-dark" multilined :delay="100" append-to-body>
                      <span class="score-val" :style="{ color: scoreColor(scoreCellFor(r)) }">{{ fmtScore(scoreCellFor(r)) }}</span>
                    </b-tooltip>
                    <span v-else class="cell-sub">—</span>
                  </td>
                  <td v-for="p in selProviders" :key="p.id" class="num pm-cell"
                    :class="[latencyClass(r.cells[p.id] && r.cells[p.id].latency), { 'is-cheapest': isCheapest(r, p.id) }]">
                    <template v-if="r.cells[p.id]">
                      <!-- stats-25/26: EVERY cell hover is a Buefy tooltip —
                           native titles need a ~1s OS hover and never show on
                           touch; append-to-body escapes the scroll wrapper,
                           is-auto picks the safest side near viewport edges.
                           Priced cells, dashes, chips, row names and column
                           headers all share the same recipe. -->
                      <b-tooltip v-if="r.cells[p.id].in != null"
                        :label="cellTitle(r, p.id)" type="is-dark" multilined
                        :delay="100" append-to-body>
                        <span class="price-cell">
                          {{ fmtUsd(r.cells[p.id].in) }}<span class="price-sep">/</span>{{ fmtUsd(r.cells[p.id].out) }}
                        </span>
                      </b-tooltip>
                      <b-tooltip v-else :label="cellTitle(r, p.id)" type="is-dark" multilined
                        :delay="100" append-to-body>
                        <span class="cell-sub">—</span>
                      </b-tooltip>
                      <b-tooltip v-if="r.cells[p.id].free" :label="freeTitle(r.cells[p.id])"
                        type="is-dark" :delay="100" append-to-body>
                        <span class="free-chip">free</span>
                      </b-tooltip>
                    </template>
                    <!-- stats-26 tradeoff: the absent dot is the one marker that
                         KEEPS its native title — at "All" page size the Compare
                         grid would mount ~4.5k extra append-to-body tooltip
                         instances (each with its own ResizeObserver + teleported
                         node) and Buefy's appendToBody machinery deadlocks the
                         renderer at that scale; a dot tooltip is not worth it -->
                    <span v-else class="pm-absent" :title="`${p.name} — not carried`">·</span>
                  </td>
                  <!-- stats-38/51: the gateway columns — cells now show the
                      SAME $in/$out side-by-side format as catalog cells
                      (stats-51, Ibrahim: "show them side by side"); the
                      3:1 blend that drives sorting/undercut stays in the
                      tooltip. Partial pricing renders what's known ($—/6),
                      honest dashes for unpriced listings, absent dots for
                      models the gateway doesn't serve, a free chip for
                      :free twins and the ▼ undercut marker. -->
                  <template v-if="showMine">
                    <td v-for="mc in mineColsOn" :key="mc.pid" class="num pm-cell pm-cell-mine">
                      <template v-if="r.mine && r.mine[mc.pid]">
                        <b-tooltip v-if="r.mine[mc.pid].blend != null || r.mine[mc.pid].in != null || r.mine[mc.pid].out != null"
                          :label="mineCellTitle(r, mc)" type="is-dark" multilined
                          :delay="100" append-to-body>
                          <span class="price-cell pm-mine-price">{{ fmtUsd(r.mine[mc.pid].in) }}<span class="price-sep">/</span>{{ fmtUsd(r.mine[mc.pid].out) }}</span>
                        </b-tooltip>
                        <b-tooltip v-else :label="mineCellTitle(r, mc)" type="is-dark" multilined
                          :delay="100" append-to-body>
                          <span class="cell-sub">—</span>
                        </b-tooltip>
                        <b-tooltip v-if="r.mine[mc.pid].kind === 'free'"
                          label="Free twin at your gateway — rate limits apply, not unlimited"
                          type="is-dark" :delay="100" append-to-body>
                          <span class="free-chip">free</span>
                        </b-tooltip>
                        <b-tooltip v-if="r.mine[mc.pid].under"
                          :label="'Blended ' + fmtUsd(r.mine[mc.pid].blend) + ' — undercuts the cheapest catalog seller (' + fmtUsd(rowBlend(r)) + ') — 3:1 in:out blends'"
                          type="is-dark" :delay="100" append-to-body>
                          <span class="mine-under">▼ cheaper</span>
                        </b-tooltip>
                      </template>
                      <span v-else class="pm-absent" :title="`${mc.label} — not carried by this gateway`">·</span>
                    </td>
                  </template>
                </tr>
                <tr v-if="!pagedRows.length">
                  <td :colspan="selProviders.length + 1 + (showMine ? mineColsOn.length : 0)" class="cell-sub" style="text-align:center;padding:1.2rem">
                    No models match the current filters — relax the search, price cap or column set.
                  </td>
                </tr>
              </tbody>
            </table>
          </div>

          <!-- stats-21: unified bottom-right pager — totals stay in the
               coverage line above -->
          <div class="pm-pager mt-sm" v-if="sortedRows.length">
            <AppPager v-model:page="page" :total="sortedRows.length" aria-label="Compare pagination" />
          </div>

          <p class="cell-sub mt-sm" style="max-width:88ch">
            Rows are canonical models joined across sellers by normalized id — org prefix and
            punctuation stripped; <code>-free</code>/<code>:free</code> twins attach to their
            base model as a free tier. The highlighted cell is the cheapest known blend (3:1
            in:out) per row. <code>:batch</code> pricing variants (async endpoints of the same
            model at a discount) are hidden behind the <b>batch variants</b> toggle. NVIDIA NIM
            is a free tier (rate-limited); OpenCode Zen lists without prices.
            <b>Latency tint</b> (stats-24): price cells are colored by AA's median
            time-to-first-token — measured by Artificial Analysis, 60 models —
            <span class="lat-fast legend-chip">&lt; 1.5 s</span>
            <span class="lat-ok legend-chip">1.5–3.5 s</span>
            <span class="lat-slow legend-chip">≥ 3.5 s</span>;
            hover any cell for the exact value. Unmeasured models stay gray.
            <b>My gateways</b> (stats-38): the optional <b>my gateways</b> switch appends
            a column per provider connected on the "My providers" tab — and since stats-52
            each connected gateway also gets its own dashed chip in the column picker, so
            you can keep some gateways out of the table while the switch stays on (the
            switch remains the master on/off; the reset button brings every gateway back).
            Cells show your
            input/output price side by side per 1M tokens (the 3:1 blend that drives sorting
            and comparison stays in the tooltip), <code>:free</code> twins are flagged with
            the rate-limit caveat, gateways that publish no prices stay dashes, and a
            <span class="mine-under">▼ cheaper</span> marker fires when your blend
            undercuts every catalog seller. If a gateway prices models under non-standard
            JSON keys, set custom <b>pricing keys</b> on the provider (stats-51) — resolved
            against each listing entry at render time, provenance-marked in the tooltip,
            never guessed. Your columns never affect catalog
            highlighting, filters or counts, and nothing leaves this browser.
            The picker itself stays short (stats-52): your columns plus the biggest
            sellers, with <b>+N more</b> expanding the full list inline.
          </p>
        </template>
      </b-tab-item>

      <!-- ── My providers (empty-browser position: last, so the add-flow
           stays one click away). No catalog guards on purpose: the panel
           is a self-contained localStorage overlay whose only catalog
           touchpoint is the read-only score mirror from
           benchmark_results.json, so it must keep working even if the
           providers.json fetch fails. stats-107: the toolbar's Refresh all
           reaches the panel's bulk listing re-sync through the store's
           mineResyncSeq counter. -->
      <b-tab-item v-if="!mineCount" value="mine" label="My providers">
        <MyProvidersPanel :search="q" />
      </b-tab-item>
    </b-tabs>

    <!-- stats-106: the page intro moved here from the top — the header
         stays lean and the tables start one toolbar row below the title -->
    <details class="prov-about">
      <summary>About this page — grouping, price blending, the compare pivot, your gateways</summary>
      <div class="prov-about-body">
        Who sells which model, at what price — USD per 1M tokens, input / output.
        Sellers are grouped into third-party <b>Providers</b> (cloud, serverless,
        aggregators) and first-party <b>Labs</b> — the reference price for each
        model — and any seller you <b>pin</b> (the thumbtack on its card) moves
        to a Pinned section at the very top of the page. The free-only and
        max-price filters sit on all three tabs and stay in sync — on My
        providers they read the gateway's own published prices (unpriced rows
        hide while a cap is on, free rows always survive) — joined by the
        arena-ranked / new-releases view filters; the toolbar adds
        <b>Refresh all</b> (re-fetches the catalog and the benchmark snapshot
        in place — and on the My providers tab also re-syncs every fetch-mode
        gateway's listing; paste-mode gateways stay manual, so the key never
        enters the app) and <b>Expand/Collapse all</b> (sections, provider
        cards and My providers cards, so a collapsed page reads as a one-line
        index with the stats on each header; hidden on Compare, which has
        nothing to fold). Or switch to "Compare"
        for the pivot view: one row per model, one column per seller, cheapest
        cell highlighted. "My providers" connects your own gateway — its models
        are matched against the arena read-only, and with the Compare tab's
        "my gateways" switch you can overlay your own prices beside every
        seller; your gateways' cards can be reordered (top / up / down) so the
        ones you care about never need scrolling. Everything stays in this
        browser.
      </div>
    </details>

    <p class="cell-sub mt" style="text-align:center">
      Catalog: {{ sources.catalog }} · Aggregator section: {{ sources.aggregator }}<template v-if="sources.apis"> · {{ sources.apis }}</template>.
      Prices move often — refresh the snapshot before budgeting anything serious.
      Free listings are rate-limited, not unlimited.
    </p>
  </section>
</template>
