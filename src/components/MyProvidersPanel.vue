<script setup>
// ── My Providers panel (stats-36 page → stats-37 tab) ─────────────────
// User-supplied AI providers, fully client-side: connect any
// OpenAI-compatible aggregator / private gateway, list its models via
// GET {base}/models (fetch mode) or a pasted response (paste mode —
// works around CORS and keeps the key out of the browser entirely).
//
// stats-37 re-home: this used to be the standalone /my-providers page;
// it now renders as the third tab of the Providers page. The shell
// changed, the contract did not:
//   • "On the arena" — models our staged conservative matcher links to
//     catalog rows. Scores / CL / reference prices are MIRRORED READ-ONLY
//     from the snapshot at render time (single source of truth — nothing
//     score-shaped is ever stored). Each row is labeled with HOW it
//     matched (exact / dated snapshot / thinking route) and its reseller
//     decorations ([1m] ctx tags, :free twins).
//   • "Unlisted" — reseller-only models, metadata + honest dashes.
//   • This tab is an ADDITIVE overlay: nothing here touches the catalog
//     arrays, so footer counts, the price-filter slider universe and the
//     Compare pivot stay catalog-only (tabs 1–2). It renders regardless
//     of the catalog fetch — its only catalog touchpoint is the read-only
//     mirror from benchmark_results.json via the data store.
//   • The page-level search box is shared across all three tabs; here it
//     scopes rows WITHIN each provider card (arena name or listing id),
//     with browse mode — a label / base-URL hit keeps every row of its
//     own. Pricing filters stay catalog-tabs-only: many user providers
//     publish no prices, so "free only" would blank this tab confusingly.
// Pure logic lives in lib/myProviders.js (unit-tested); persistence in
// stores/myProviders.js (versioned localStorage, export/import, clear-all
// — key ba.myproviders.v1 UNCHANGED by the move, zero data migration).

import { computed, onMounted, ref, watch } from 'vue';
import { parseModelListing, buildCatalogIndex, matchListing, normalizePriceKeys, previewPricingKeys } from '../lib/myProviders.js';
import { routedFetch } from '../lib/apiBackend.js';
import { buildMatchedRows, buildUnlistedRows, sortMatchedRows, numSort, textSort, passesMinePricing } from '../lib/myProviderRows.js';
import { fmtScore, fmtCtx, fmtUsd, scoreColor } from '../lib/format.js';
import { useData } from '../stores/data.js';
import {
  useMyProviders,
} from '../stores/myProviders.js';
// stats-108: the pricing filters join this tab — the SAME reusable widget
// and shared singleton state the two catalog tabs use (one state, all
// three tabs agree); the filter SUBJECT here is the gateway's own
// published price (lib/myProviderRows.js passesMinePricing).
import PriceFilterControls from './PriceFilterControls.vue';
import { usePriceFilter } from '../lib/priceFilter.js';

// Shared search from the Providers page toolbar (spans all three tabs).
const props = defineProps({
  search: { type: String, default: '' },
});

const {
  providers, ensureMyProvidersLoaded,
  addProvider, updateProvider, removeProvider, clearAll,
  setModels, setError, exportPayload, importPayload, hasAnyKey,
  moveProviderToTop, moveProvider, // stats-108: manual card ordering
  // stats-107: the shared fold state + bulk-sync flag (the page toolbar's
  // Expand/Collapse all and Refresh all drive this panel through them)
  mineFolded, toggleMineCard, mineSyncingAll, mineResyncSeq,
} = useMyProviders();
const { ensureLoaded, loading, rawData, pivotAll, modelsMeta, scoreForModel, clForModel, priceFor, isOlder, isUnranked, modelSlug } = useData();

onMounted(() => { ensureMyProvidersLoaded(); ensureLoaded(); });

// ── Catalog matching index (rebuilt when the snapshot loads) ──────────
// stats-65: unranked rows stay out of the matcher index (same rule as the
// matched-rows filter below — a model without a rating is not a pick).
const catalogIndex = computed(() =>
  (rawData.value ? buildCatalogIndex(pivotAll.value.filter(r => !r.unranked) || [], modelsMeta.value || {}) : null));
const rowByName = computed(() => {
  const m = new Map();
  for (const r of pivotAll.value || []) if (r?.name) m.set(r.name, r);
  return m;
});

// ── Add / edit modal ──────────────────────────────────────────────────
const modalOpen = ref(false);
const editingId = ref(null);      // null = adding a new provider
const formMode = ref('fetch');    // 'fetch' | 'paste'
const form = ref({ label: '', baseUrl: '', key: '', paste: '', keyIn: '', keyOut: '', unit: 'token' });
// Key + plain-http base URL (localhost exempt) → the key would travel in clear.
const insecureKeyUrl = computed(() => !!form.value.key
  && /^http:\/\//i.test(form.value.baseUrl.trim())
  && !/^http:\/\/(localhost|127\.0\.0\.1|\[::1\])(:|\/|$)/i.test(form.value.baseUrl.trim()));
const formError = ref('');
const busy = ref(false);

function keysFromProvider(p) {
  const pk = p && p.priceKeys;
  return { keyIn: pk?.input || '', keyOut: pk?.output || '', unit: pk?.unit === '1m' ? '1m' : 'token' };
}

function openAdd() {
  editingId.value = null;
  formMode.value = 'fetch';
  form.value = { label: '', baseUrl: '', key: '', paste: '', keyIn: '', keyOut: '', unit: 'token' };
  unitTouched.value = false;
  resetKeyTest();
  formError.value = '';
  modalOpen.value = true;
}
function openPasteImport(p) {
  editingId.value = p.id;
  formMode.value = 'paste';
  form.value = { label: p.label, baseUrl: p.baseUrl, key: p.key, paste: '', ...keysFromProvider(p) };
  unitTouched.value = false;
  resetKeyTest();
  formError.value = '';
  modalOpen.value = true;
}
function openEdit(p) {
  editingId.value = p.id;
  formMode.value = 'fetch';
  form.value = { label: p.label, baseUrl: p.baseUrl, key: p.key, paste: '', ...keysFromProvider(p) };
  unitTouched.value = false;
  resetKeyTest();
  formError.value = '';
  modalOpen.value = true;
}

function modelsUrl(base) {
  let b = String(base || '').trim().replace(/\/+$/, '');
  if (!/^https?:\/\//i.test(b)) b = 'https://' + b;
  if (/\/models$/i.test(b)) return b;
  if (/\/v\d+$/i.test(b)) return b + '/models';
  return b + '/v1/models';
}

async function fetchListing(p) {
  const url = modelsUrl(p.baseUrl);
  let res;
  try {
    res = await routedFetch(url, {
      headers: p.key ? { Authorization: 'Bearer ' + p.key } : {},
    });
  } catch (e) {
    // TypeError from the browser = request never completed. With the relay
    // that cannot be CORS — it is the backend or the provider being down.
    throw new Error(e?.arenaProxyDown
      ? 'The arena\u2019s server-side proxy could not reach the provider (backend or provider down). Try again later, or use Paste mode: run the curl yourself and paste the response here.'
      : 'The browser blocked the request before it reached the provider — most likely CORS (the provider does not allow browser calls). Use Paste mode instead: run the curl yourself and paste the response here. Your key never has to enter the app.');
  }
  if (res.status === 401 || res.status === 403) throw new Error('Provider rejected the key (HTTP ' + res.status + '). Check the API key — or leave it empty for public listings.');
  if (res.status === 404) throw new Error('HTTP 404 at ' + url + ' — check the base URL (e.g. https://api.unorouter.com/v1).');
  if (!res.ok) throw new Error('Provider returned HTTP ' + res.status + '.');
  const text = await res.text();
  const parsed = parseModelListing(text);
  if (!parsed.models.length) throw new Error('Response parsed but contained no models. If this is a login page or error HTML, check the URL — or use Paste mode.');
  return parsed;
}

async function submitModal() {
  formError.value = '';
  const f = form.value;
  if (!f.label.trim()) { formError.value = 'Give the provider a name.'; return; }
  // stats-51: custom pricing keys — validated BEFORE any fetch/commit so a
  // typo in a path can never half-save. Both empty -> null (feature off).
  const { priceKeys, error: keysError } = normalizePriceKeys({ input: f.keyIn, output: f.keyOut, unit: f.unit });
  if (keysError) { formError.value = keysError; return; }
  busy.value = true;
  try {
    if (editingId.value) {
      updateProvider(editingId.value, { label: f.label.trim(), baseUrl: f.baseUrl.trim(), key: f.key, priceKeys });
      if (formMode.value === 'paste') {
        const parsed = parseModelListing(f.paste);
        if (!parsed.models.length) throw new Error(parsed.warnings[0] || 'No models found in the pasted text.');
        setModels(editingId.value, parsed.models, { via: 'paste' });
      } else if (f.baseUrl.trim()) {
        const parsed = await fetchListing({ baseUrl: f.baseUrl.trim(), key: f.key });
        setModels(editingId.value, parsed.models, { via: 'fetch' });
      }
      modalOpen.value = false;
      return;
    }
    // adding a new provider — create only on success
    if (formMode.value === 'paste') {
      const parsed = parseModelListing(f.paste);
      if (!parsed.models.length) throw new Error(parsed.warnings[0] || 'No models found in the pasted text.');
      const p = addProvider({ label: f.label.trim(), baseUrl: f.baseUrl.trim(), mode: 'paste', priceKeys });
      setModels(p.id, parsed.models);
      modalOpen.value = false;
    } else {
      if (!f.baseUrl.trim()) { formError.value = 'Enter the provider base URL (e.g. https://api.unorouter.com/v1).'; return; }
      const parsed = await fetchListing({ baseUrl: f.baseUrl.trim(), key: f.key });
      const p = addProvider({ label: f.label.trim(), baseUrl: f.baseUrl.trim(), key: f.key, mode: 'fetch', priceKeys });
      setModels(p.id, parsed.models);
      modalOpen.value = false;
    }
  } catch (e) {
    formError.value = e.message || String(e);
  } finally {
    busy.value = false;
  }
}

async function resync(p) {
  if (p.mode === 'paste') { openPasteImport(p); return; }
  setError(p.id, null);
  busy.value = true;
  try {
    const parsed = await fetchListing(p);
    setModels(p.id, parsed.models);
  } catch (e) {
    setError(p.id, e.message || String(e));
  } finally {
    busy.value = false;
  }
}

// ── stats-107: bulk re-sync — the toolbar's Refresh all on this tab ───
// One click re-pours every fetch-mode listing through the SAME
// fetchListing/setModels/setError path the per-card button uses, then
// reports an honest summary. Paste-mode gateways stay manual by design
// (the key never enters the app unless the user pastes it) — they are
// counted in the status note, never silently skipped. The snapshot
// reload itself happens in the view; the two flags below keep BOTH
// spinners honest while the listings re-fetch.
async function resyncAll() {
  if (busy.value) return; // a resync (single or bulk) is already in flight
  const list = (providers.value || []).filter(p => p.mode !== 'paste');
  const pasteN = (providers.value || []).length - list.length;
  if (!list.length) {
    note(pasteN
      ? `${pasteN} paste-mode provider${pasteN === 1 ? '' : 's'} kept out of the bulk refresh — paste mode has nothing to re-fetch; use each card's "Paste fresh" button.`
      : 'No providers to refresh yet — add one first.');
    return;
  }
  busy.value = true;           // every card's refresh button spins along
  mineSyncingAll.value = true; // the page toolbar's Refresh all spinner
  let okN = 0, failN = 0;
  try {
    for (const p of list) {
      try {
        const parsed = await fetchListing(p);
        setModels(p.id, parsed.models);
        okN++;
      } catch (e) {
        setError(p.id, e.message || String(e));
        failN++;
      }
    }
  } finally {
    busy.value = false;
    mineSyncingAll.value = false;
  }
  note([
    `re-fetched ${okN} of ${list.length} listing${list.length === 1 ? '' : 's'}`,
    failN ? `${failN} failed — the red note on each failed card says why` : '',
    pasteN ? `${pasteN} paste-mode provider${pasteN === 1 ? '' : 's'} skipped (manual paste only)` : '',
  ].filter(Boolean).join(' · ') + '.');
}
// The toolbar's Refresh all signals through the store counter (stats-107) —
// it increments mineResyncSeq when this tab is active; run the bulk resync.
watch(mineResyncSeq, () => { resyncAll(); });

// ── stats-51: custom pricing keys — live preview + dry-run check ─────
// The preview is the honesty anchor: it shows EXACTLY what the parser
// will extract, before any commit (Ibrahim: check before Fetch & Add).
// Sources by context: paste text (add/paste-import, live per keystroke),
// the stored listing (edit — keys are a render-time lens, no re-sync),
// or a dry-run fetch (add-fetch 'Test keys', nothing persisted).
const unitTouched = ref(false);
const keyTestModels = ref(null);
const keyTestBusy = ref(false);
const keyTestError = ref('');

function resetKeyTest() {
  keyTestModels.value = null;
  keyTestError.value = '';
  keyTestBusy.value = false;
}

// stale-guard: any input the dry-run depended on invalidates its result
watch(() => [form.value.baseUrl, form.value.key, form.value.paste], resetKeyTest);

async function testKeys() {
  resetKeyTest();
  keyTestBusy.value = true;
  try {
    const parsed = await fetchListing({ baseUrl: form.value.baseUrl.trim(), key: form.value.key });
    keyTestModels.value = parsed.models;
  } catch (e) {
    keyTestError.value = e.message || String(e);
  } finally {
    keyTestBusy.value = false;
  }
}

// Light unit auto-suggest: a key path that names its unit (_per_1M_tokens /
// per_token) pre-selects the radio — EXPLICITLY visible, one click to
// override, and the preview still shows the final numbers either way.
watch(() => [form.value.keyIn, form.value.keyOut], ([a, b]) => {
  if (unitTouched.value) return;
  const s = `${a} ${b}`;
  if (/per.?1.?m/i.test(s)) form.value.unit = '1m';
  else if (/per.?token/i.test(s)) form.value.unit = 'token';
});

const previewModels = computed(() => {
  if (formMode.value === 'paste') {
    return form.value.paste.trim() ? parseModelListing(form.value.paste).models : null;
  }
  if (editingId.value) {
    const p = (providers.value || []).find(x => x.id === editingId.value);
    return p ? (p.models || []) : null;
  }
  return keyTestModels.value;
});

const keysPreview = computed(() => {
  const { priceKeys } = normalizePriceKeys({ input: form.value.keyIn, output: form.value.keyOut, unit: form.value.unit });
  if (!previewModels.value || !previewModels.value.length) return null;
  return { keys: priceKeys, summary: previewPricingKeys(previewModels.value, priceKeys) };
});

// Preview samples show EXACT extracted values — fmtUsd rounds >=10 to
// integers, which is right for table cells but wrong for a verification
// tool where $10.55 vs $11 is exactly the difference being checked.
const fmtSample = (v) => (v == null ? '—' : '$' + (Math.round(v * 1e6) / 1e6));

// ── Per-provider derived views ────────────────────────────────────────
// stats-67: the show/hide non-chat toggle is gone (Ibrahim — it read as
// broken and its purpose was unclear). Non-chat endpoints (image /
// embedding / other) are ALWAYS part of the Unlisted table now, carrying
// their "non-chat" chip — the provider's listing is shown as published.

function matchOf(p) {
  if (!catalogIndex.value) return { matched: [], unlisted: [], stats: { total: 0, matched: 0 } };
  const chat = (p.models || []).filter(m => m.chat);
  return matchListing(chat, catalogIndex.value);
}
function nonChatCount(p) { return (p.models || []).filter(m => !m.chat).length; }

// stats-66: row building lives in lib/myProviderRows.js now — one source of
// truth shared with the per-provider full page. The card keeps its stats-37
// contract: the focus intent decides the default order, unranked rows stay
// out of the picks, unlisted rows carry metadata + provider prices only.
function matchedRows(p) {
  return sortMatchedRows(
    buildMatchedRows(p, {
      catalogIndex: catalogIndex.value,
      rowByName: rowByName.value,
      scoreForModel, clForModel, priceFor, isOlder, isUnranked, slugOf: modelSlug,
    }),
    p.intent);
}
function unlistedRows(p) {
  return buildUnlistedRows(p, {
    catalogIndex: catalogIndex.value,
    includeNonChat: true, // stats-67: always listed, chip-marked
  });
}

// stats-51 note (kept for the record): the provider's own price is read
// from the row's precomputed key-aware `price` — never from the row
// wrapper — so custom pricing keys resolve exactly as previewed. stats-67:
// the blend helper is gone — cells render per-side (IN / OUT) directly.

// ── Shared-search scoping (stats-37) ──────────────────────────────────
// One card per stored provider with its rows pre-filtered by the page's
// shared search term. Row-level match = arena model name or listing id;
// browse mode (label / base URL hit) keeps every row of that provider —
// the same semantics tab 1 applies to a provider-name hit. Cards with no
// surviving rows drop off the tab; with no term everything renders as-is.
const lo = (s) => String(s || '').toLowerCase();
const searchTerm = computed(() => lo(props.search).trim());
// stats-108: the pricing filters join this tab — the SAME shared widget
// and singleton state the two catalog tabs use (one state, all three tabs
// agree). The filter SUBJECT here is the gateway's OWN published price
// (passesMinePricing), and a pricing-filtered card never drops off the
// tab: the user's gateways are data, not catalog rows — a card whose rows
// all hide stays visible with an honest note, so "free only" can never
// blank the tab confusingly (the original stats-37 concern, now answered
// instead of avoided).
const { freeOnly, maxPrice } = usePriceFilter();
const pricingArgs = computed(() => ({ freeOnly: freeOnly.value, maxPrice: maxPrice.value }));
const filtersActive = computed(() => freeOnly.value || maxPrice.value != null);
const pricingHidesAll = (rows) => filtersActive.value && rows.length > 0;
const cards = computed(() => {
  const term = searchTerm.value;
  const pricing = pricingArgs.value;
  const list = providers.value || [];
  return list
    .map((p, idx) => {
      // search scope first (stats-37 contract), pricing filter on top
      const browse = !!term && (lo(p.label).includes(term) || lo(p.baseUrl).includes(term));
      const sfM = (!term || browse)
        ? matchedRows(p)
        : matchedRows(p).filter(r => lo(r.name).includes(term) || lo(r.key).includes(term));
      const sfU = (!term || browse)
        ? unlistedRows(p)
        : unlistedRows(p).filter(r => lo(r.key).includes(term));
      return {
        p,
        idx,
        first: idx === 0,
        last: idx === list.length - 1,
        matched: sfM.filter(r => passesMinePricing(r, pricing)),
        matchedAll: sfM,
        unlisted: sfU.filter(r => passesMinePricing(r, pricing)),
        unlistedAll: sfU,
        // stats-107: header stats — the folded one-line index still carries
        // the match ratio (the same numbers the match banner shows unfolded)
        stats: catalogIndex.value ? matchOf(p).stats : null,
        nonChat: nonChatCount(p),
        browse,
      };
    })
    .filter(c => !term || c.browse || c.matched.length || c.unlisted.length);
});

// ── stats-107: per-card fold — header-only one-line index ─────────────
// The page toolbar's Expand/Collapse all drive this level too (shared
// store state, persisted per device). An active search force-expands so
// matches are never hidden — header clicks keep writing to the store, so
// the choice applies once the search clears (the tab-1 card contract).
const cardOpen = (id) => (searchTerm.value ? true : !mineFolded.value.has(id));

// ── Post-sync intent question (one optional nudge, never a gate) ─────
function setIntent(p, intent) { updateProvider(p.id, { intent }); }
function skipIntent(p) { updateProvider(p.id, { intentDismissed: true }); }
const INTENT_LABELS = { scores: 'Benchmark scores', prices: 'Price comparison', track: 'Just track models' };

// ── Danger zone / ownership ───────────────────────────────────────────
const msg = ref('');
let msgTimer = null;
function note(t) { msg.value = t; clearTimeout(msgTimer); msgTimer = setTimeout(() => { msg.value = ''; }, 5000); }

let armTimer = null;
const armedClear = ref(false);
const armedDelete = ref(null);
function disarm() { armedClear.value = false; armedDelete.value = null; }
function clearAllClicked() {
  if (!armedClear.value) {
    armedClear.value = true;
    armTimer = setTimeout(disarm, 4000);
    return;
  }
  clearTimeout(armTimer); disarm();
  clearAll();
  note('All My Providers data removed from this browser.');
}
function deleteClicked(p) {
  if (armedDelete.value !== p.id) {
    armedDelete.value = p.id;
    armTimer = setTimeout(disarm, 4000);
    return;
  }
  clearTimeout(armTimer); disarm();
  removeProvider(p.id);
  note('Provider removed.');
}

const exportKeys = ref(false);
function exportClicked() {
  const includeKeys = exportKeys.value && hasAnyKey.value;
  const blob = new Blob([exportPayload({ includeKeys })], { type: 'application/json' });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = 'benchmark-arena-my-providers.json';
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 2000);
  note(includeKeys
    ? 'Exported your providers JSON — it contains your API keys, keep it private.'
    : 'Exported your providers JSON (API keys left out).');
}
// stats-38 style pass: Import is a real button over a hidden file input
// (was a disguised <label class="chip">) — and it must stay enabled with
// zero providers, since importing is how a fresh browser gets its data back.
const fileInput = ref(null);
function importClicked(e) {
  const file = e.target.files?.[0];
  e.target.value = '';
  if (!file) return;
  const reader = new FileReader();
  reader.onload = () => {
    const r = importPayload(String(reader.result || ''));
    note(r.ok ? 'Imported ' + r.count + ' provider(s).' : 'Import failed: ' + r.error);
  };
  reader.readAsText(file);
}

function fmtSync(ts) {
  if (!ts) return 'never synced';
  try { return 'synced ' + ts.slice(0, 16).replace('T', ' '); } catch { return 'synced'; }
}
</script>

<template>
  <section class="mp-page">
    <p class="cell-sub mp-note">
      Your providers, stored only in this browser — keys are sent only to the
      base URL you set, arena scores are mirrored read-only, and
      <strong>Clear all</strong> wipes everything on demand.
    </p>

    <div class="mp-toolbar">
      <!-- stats-38 style pass: Buefy button vocabulary like every other page
           (primary CTA / default actions / outlined danger that fills when
           armed). Intent options below stay chips — they ARE selections. -->
      <b-button type="is-primary" size="is-small" icon-left="plus"
        aria-label="Add provider" @click="openAdd">Add provider</b-button>
      <span class="mp-spacer"></span>
      <b-button size="is-small" :disabled="!providers || !providers.length" @click="exportClicked">Export</b-button>
      <b-checkbox v-if="hasAnyKey" v-model="exportKeys" size="is-small" class="mp-export-keys"
        title="Off by default: anyone holding the exported file can use your keys">Include API keys</b-checkbox>
      <b-button size="is-small" @click="fileInput?.click()">Import</b-button>
      <input ref="fileInput" type="file" accept="application/json,.json"
        aria-label="Import providers JSON" style="display:none" @change="importClicked" />
      <b-button size="is-small" type="is-danger" :outlined="!armedClear"
        :disabled="!providers || !providers.length" @click="clearAllClicked">
        {{ armedClear ? 'Really clear everything?' : 'Clear all' }}
      </b-button>
    </div>

    <!-- stats-108: the pricing filters join this tab — the SAME widget and
         shared state the two catalog tabs use (one state, all three tabs
         agree). The subject here is the gateway's own published price:
         unpriced rows hide while a cap is on, free rows always survive,
         and a fully-hidden card says so honestly instead of vanishing. -->
    <div class="mp-filters" role="group" aria-label="Pricing filters">
      <PriceFilterControls />
    </div>

    <p v-if="msg" class="mp-msg" role="status">{{ msg }}</p>

    <div v-if="!loading && providers && !providers.length" class="panel-lab mp-empty">
      <h2>Nothing here yet</h2>
      <ol>
        <li><strong>Add a provider</strong> — a name, a base URL (e.g. <code>https://api.unorouter.com/v1</code>) and an optional API key.</li>
        <li><strong>Fetch or paste</strong> — we call <code>GET /models</code> from your browser when the provider allows it. If it blocks browser calls (CORS), paste the response of the same curl instead — with paste mode the key never enters the app at all.</li>
        <li><strong>See the split</strong> — models we recognize mirror their arena scores; the rest stay listed honestly with metadata only.</li>
      </ol>
    </div>

    <p v-else-if="searchTerm && !cards.length" class="mp-msg" role="status">
      No provider rows match the search — clear the box above to see everything again.
    </p>

    <div v-for="c in cards" :key="c.p.id" class="panel-lab mp-card" :class="{ 'is-folded': !cardOpen(c.p.id) }">
      <header class="mp-card-head">
        <!-- stats-107: the identity block folds the card — chevron + name +
             stat chips (models, matched ratio, sync, focus) — so the
             toolbar's Collapse all leaves a header-only index. The action
             buttons stay OUTSIDE the toggle; an active search force-expands
             (see cardOpen). -->
        <div class="mp-id mp-fold-head" role="button" tabindex="0"
          :aria-expanded="cardOpen(c.p.id)"
          :aria-label="(cardOpen(c.p.id) ? 'Collapse ' : 'Expand ') + c.p.label"
          @click="toggleMineCard(c.p.id)" @keydown.enter.prevent="toggleMineCard(c.p.id)">
          <i class="fas prov-chevron" :class="cardOpen(c.p.id) ? 'fa-chevron-down' : 'fa-chevron-right'"></i>
          <div class="mp-id-main">
            <h2 class="mp-name">{{ c.p.label }}</h2>
            <div class="mp-meta">
              <span v-if="c.p.baseUrl" class="mp-url">{{ c.p.baseUrl }}</span>
              <span class="chip chip-quiet">{{ (c.p.models || []).length }} models</span>
              <!-- stats-112: one-word auth chip — what a refresh sends. The
                   explanation lives in the tooltip, not the card. -->
              <span v-if="c.p.mode === 'fetch' && c.p.key" class="chip chip-key" data-test="mp-key-chip"
                :title="'Refresh and Playground calls send your API key (Authorization: Bearer) to ' + c.p.baseUrl">key</span>
              <span v-else-if="c.p.mode === 'fetch' && !c.p.key" class="chip chip-quiet" data-test="mp-anon-chip"
                :title="'Refresh calls ' + c.p.baseUrl + ' WITHOUT a key (public listing). On providers like OpenCode Zen anonymous calls count against your IP budget'">anon</span>
              <span v-if="c.stats" class="chip chip-quiet"
                :title="'Chat models matched the arena catalog — read-only mirror; the same numbers the match banner carries'">{{ c.stats.matched }}/{{ c.stats.total }} matched</span>
              <span class="chip chip-quiet">{{ fmtSync(c.p.lastSyncAt) }}</span>
              <span v-if="c.p.intent" class="chip chip-quiet">focus: {{ INTENT_LABELS[c.p.intent] || c.p.intent }}</span>
            </div>
          </div>
        </div>
        <div class="mp-actions-row">
          <!-- stats-108: refresh lives at the TOP of the card now (next to
               View all) — reachable without unfolding the listing. Fetch
               mode re-pours GET /models in place; paste mode reopens the
               paste dialog (the key never enters the app unless pasted). -->
          <b-button size="is-small" icon-left="rotate" :disabled="busy" :loading="busy"
            :aria-label="'Refresh listing for ' + c.p.label"
            :title="c.p.mode === 'paste'
              ? 'Paste mode — reopens the paste dialog; nothing is sent to the provider'
              : c.p.key
                ? 'GET ' + c.p.baseUrl + '/models with your key (Authorization: Bearer)'
                : 'GET ' + c.p.baseUrl + '/models without a key — public listing; anonymous calls count against your IP on some providers'"
            @click="resync(c.p)">
            {{ c.p.mode === 'paste' ? 'Paste fresh' : 'Refresh' }}
          </b-button>
          <!-- stats-66: full page for this provider — one sortable table with
               every listed model, paginated with the shared page size -->
          <b-button tag="router-link" size="is-small" type="is-primary"
            :to="{ name: 'provider-mine', params: { id: c.p.id } }"
            :aria-label="'View all ' + (c.p.models || []).length + ' listed models for ' + c.p.label">
            View all {{ (c.p.models || []).length }}
          </b-button>
          <!-- stats-108: manual ordering — top / up / down (Ibrahim: place
               the interesting gateways at the top so scrolling disappears);
               the providers array order IS the card order, persisted by the
               store, preserved by export/import. -->
          <b-button size="is-small" icon-left="angles-up" :disabled="c.first"
            :aria-label="'Move ' + c.p.label + ' to the top'"
            title="Move to the top of the list"
            @click="moveProviderToTop(c.p.id)" />
          <b-button size="is-small" icon-left="angle-up" :disabled="c.first"
            :aria-label="'Move ' + c.p.label + ' up'"
            title="Move up one position"
            @click="moveProvider(c.p.id, -1)" />
          <b-button size="is-small" icon-left="angle-down" :disabled="c.last"
            :aria-label="'Move ' + c.p.label + ' down'"
            title="Move down one position"
            @click="moveProvider(c.p.id, +1)" />
          <b-button size="is-small" :aria-label="'Edit ' + c.p.label" @click="openEdit(c.p)">Edit</b-button>
          <b-button size="is-small" type="is-danger" :outlined="armedDelete !== c.p.id"
            :aria-label="'Delete ' + c.p.label" @click="deleteClicked(c.p)">
            {{ armedDelete === c.p.id ? 'Really delete?' : 'Delete' }}
          </b-button>
        </div>
      </header>

      <!-- stats-107: everything below the header folds with the card -->
      <div v-show="cardOpen(c.p.id)" class="mp-card-body">
      <p v-if="c.p.lastError" class="mp-err" role="alert">{{ c.p.lastError }}</p>

      <div v-if="c.p.lastSyncAt && !c.p.intent && !c.p.intentDismissed" class="mp-intent"
        role="group" aria-label="What do you want this provider for?">
        <span class="mp-intent-q">What do you want this provider for?</span>
        <button v-for="(lbl, key) in INTENT_LABELS" :key="key" class="chip" type="button"
          :aria-label="'Focus ' + lbl" @click="setIntent(c.p, key)">{{ lbl }}</button>
        <button class="chip chip-quiet" type="button" aria-label="Skip focus question" @click="skipIntent(c.p)">Skip</button>
      </div>

      <div v-if="!(c.p.models || []).length" class="mp-noModels">
        No listing yet — <button class="linklike" type="button" @click="resync(c.p)">sync now</button>
        ({{ c.p.mode === 'paste' ? 'paste a response' : 'fetch from the base URL' }}).
      </div>

      <template v-else-if="catalogIndex">
        <div class="mp-banner-row">
          <p class="mp-banner" role="status">
            <strong>{{ c.stats.matched }} of {{ c.stats.total }}</strong> chat models matched the arena catalog
            <template v-if="c.nonChat">
              · {{ c.nonChat }} non-chat (image / embedding) models tagged in the Unlisted table
            </template>
          </p>
          <!-- stats-108: the per-card refresh moved UP to the header actions
               row (next to View all) — one click without unfolding; the
               banner row carries the sync-truth only. -->
        </div>

        <template v-if="c.matched.length">
          <h3 class="mp-sec">On the arena <span class="chip chip-quiet">{{ c.matched.length }}</span></h3>
          <b-table class="mp-table mp-matched" :data="c.matched" :hoverable="true" :paginated="c.matched.length > 12" per-page="12"
            :custom-is-checked="undefined">
          <!-- stats-67: ONE model column — arena name is primary, the exact
               listing id rides as a tag beneath it (Ibrahim: two columns for
               the same info wasted half the card). CL dropped (not useful
               here); prices split into honest IN / OUT columns. -->
          <b-table-column field="name" label="Model" width="300" sortable :custom-sort="textSort(r => r.name)">
            <template #default="props">
              <div class="model-cell">
                <router-link class="model-link" :to="{ name: 'model', params: { slug: props.row.slug } }">{{ props.row.name }}</router-link>
                <span v-if="props.row.older" class="chip chip-quiet" title="An older generation on the arena — hidden from the default leaderboard view.">older</span>
              </div>
              <div class="model-sub">
                <code class="mp-sku" :title="'The exact id this provider lists it under.'">{{ props.row.key }}</code>
                <span v-if="props.row.variant" class="chip chip-quiet" :title="'Reseller context/variant tag: [' + props.row.variant + ']'">[{{ props.row.variant }}]</span>
                <span v-if="props.row.free" class="chip chip-quiet" title="Free twin of the paid SKU at this provider.">:free</span>
                <span class="chip chip-match" :title="'Matched by the ' + props.row.pass + ' pass of the conservative matcher.'">{{ props.row.passLabel }}</span>
              </div>
            </template>
          </b-table-column>
          <b-table-column field="score" label="Score" width="90" centered numeric sortable :custom-sort="numSort(r => r.score)">
            <template #default="props">
              <span v-if="props.row.score !== null && props.row.score !== undefined" class="num"
                :style="{ color: scoreColor(props.row.score), fontWeight: 600 }">{{ fmtScore(props.row.score) }}</span>
              <span v-else class="mp-dash">—</span>
            </template>
          </b-table-column>
          <b-table-column field="priceIn" label="Arena IN $/1M" width="105" centered numeric sortable :custom-sort="numSort(r => (r.price && r.price.input != null) ? r.price.input : null)">
            <template #default="props">
              <span v-if="props.row.price && props.row.price.input != null" class="num"
                :title="'Input price per 1M tokens · arena reference (AA / OpenRouter list) — your provider may charge differently'">{{ fmtUsd(props.row.price.input) }}</span>
              <span v-else class="mp-dash" title="No input price on the arena reference.">—</span>
            </template>
          </b-table-column>
          <b-table-column field="priceOut" label="Arena OUT $/1M" width="105" centered numeric sortable :custom-sort="numSort(r => (r.price && r.price.output != null) ? r.price.output : null)">
            <template #default="props">
              <span v-if="props.row.price && props.row.price.output != null" class="num"
                :title="'Output price per 1M tokens · arena reference (AA / OpenRouter list) — your provider may charge differently'">{{ fmtUsd(props.row.price.output) }}</span>
              <span v-else class="mp-dash" title="No output price on the arena reference.">—</span>
            </template>
          </b-table-column>
        </b-table>
        </template>
        <!-- stats-108: honest note when the pricing filters hide every
             matched row — the card stays, the filter stays reachable, and
             nothing blanks silently -->
        <p v-else-if="pricingHidesAll(c.matchedAll)" class="mp-filter-note" role="note">
          The pricing filters above hide all {{ c.matchedAll.length }} matched row{{ c.matchedAll.length === 1 ? '' : 's' }} — this gateway publishes no free listing within the cap. Relax the filters to see them again.
        </p>
        <p v-if="c.browse && !c.matched.length && !c.unlisted.length" class="mp-msg">
          This provider is named in the search — showing its full listing.
        </p>

        <b-collapse v-if="c.unlisted.length" class="mp-unlisted" :open="c.unlisted.length <= 8">
          <template #trigger="props">
            <button class="chip mp-unlisted-toggle" type="button" :aria-expanded="props ? props.open : null">
              {{ props.open ? '▾' : '▸' }} Unlisted on the arena ({{ c.unlisted.length }})
              <span class="mp-unlisted-hint">— reseller-only models, metadata only, honest dashes</span>
            </button>
          </template>
          <!-- stats-67: Model (id primary) · Context · Provider IN/OUT — the
               constant-dash Score column and Endpoints are gone (Ibrahim:
               useless columns), prices split per side with $0 (free) vs —
               (unpublished) kept strictly apart. -->
          <b-table class="mp-table mp-unlisted-table" :data="c.unlisted" :hoverable="true" :paginated="c.unlisted.length > 14" per-page="14">
            <b-table-column field="key" label="Model" width="320" sortable>
              <template #default="props">
                <code class="mp-sku">{{ props.row.key }}</code>
                <span v-if="props.row.kind === 'non-chat'" class="chip chip-quiet" title="Non-chat endpoint (image / embedding / other).">non-chat</span>
                <span v-if="props.row.variant" class="chip chip-quiet">[{{ props.row.variant }}]</span>
                <span v-if="props.row.free" class="chip chip-quiet">:free</span>
              </template>
            </b-table-column>
            <b-table-column field="ctx" label="Context" width="110" centered numeric sortable :custom-sort="numSort(r => r.ctx ?? null)">
              <template #default="props">
                <span v-if="props.row.ctx">{{ fmtCtx(props.row.ctx) }}</span>
                <span v-else class="mp-dash">—</span>
              </template>
            </b-table-column>
            <b-table-column field="priceIn" label="Provider IN $/1M" width="110" centered numeric sortable :custom-sort="numSort(r => (r.price && r.price.in != null) ? r.price.in : null)">
              <template #default="props">
                <span v-if="props.row.price && props.row.price.in != null" class="num"
                  :title="'Input price per 1M tokens · as published by your provider' + (props.row.price.viaKeys ? ' · resolved via your custom pricing keys' : '')">{{ fmtUsd(props.row.price.in) }}</span>
                <span v-else class="mp-dash" title="No input price published for this listing id under the standard keys or your custom pricing keys.">—</span>
              </template>
            </b-table-column>
            <b-table-column field="priceOut" label="Provider OUT $/1M" width="110" centered numeric sortable :custom-sort="numSort(r => (r.price && r.price.out != null) ? r.price.out : null)">
              <template #default="props">
                <span v-if="props.row.price && props.row.price.out != null" class="num"
                  :title="'Output price per 1M tokens · as published by your provider' + (props.row.price.viaKeys ? ' · resolved via your custom pricing keys' : '')">{{ fmtUsd(props.row.price.out) }}</span>
                <span v-else class="mp-dash" title="No output price published for this listing id under the standard keys or your custom pricing keys.">—</span>
              </template>
            </b-table-column>
          </b-table>
        </b-collapse>
        <!-- stats-108: same honest accounting for the unlisted table -->
        <p v-else-if="pricingHidesAll(c.unlistedAll)" class="mp-filter-note" role="note">
          The pricing filters above hide all {{ c.unlistedAll.length }} unlisted row{{ c.unlistedAll.length === 1 ? '' : 's' }} — none is free and none publishes a price within the cap.
        </p>
      </template>
      </div>
    </div>

    <b-modal v-model="modalOpen" :width="560" aria-role="dialog" aria-label="Provider form">
      <div class="panel-lab mp-modal">
        <h3 class="mp-modal-title">
          {{ editingId ? (formMode === 'paste' ? 'Paste a fresh listing' : 'Edit provider') : 'Add a provider' }}
        </h3>
        <div v-if="!editingId" class="mp-modes" role="radiogroup" aria-label="Connection mode">
          <b-radio v-model="formMode" name="mp-mode" native-value="fetch" size="is-small">Fetch from URL</b-radio>
          <b-radio v-model="formMode" name="mp-mode" native-value="paste" size="is-small">Paste listing</b-radio>
        </div>
        <b-field label="Name">
          <b-input v-model="form.label" aria-label="Provider label" placeholder="UnoRouter, my gateway…" maxlength="60" />
        </b-field>
        <b-field v-if="formMode === 'fetch'" label="Base URL">
          <b-input v-model="form.baseUrl" aria-label="Provider base URL" placeholder="https://api.unorouter.com/v1" />
        </b-field>
        <b-field label="API key (optional)"
          :type="insecureKeyUrl ? 'is-warning' : ''"
          :message="insecureKeyUrl
            ? 'This base URL uses plain http:// — the key would travel unencrypted. Use https:// unless this is a local server.'
            : 'Stored only in this browser\'s localStorage; sent only to the base URL above. For private keys, prefer paste mode — the key never enters the app.'">
          <b-input v-model="form.key" type="password" aria-label="API key optional" password-reveal
            placeholder="Bearer key — stored only in this browser" autocomplete="off" />
        </b-field>
        <b-field v-if="formMode === 'paste'" label="Paste the /models response"
          message="Full JSON or just one model id per line.">
          <b-input v-model="form.paste" type="textarea" rows="8" aria-label="Paste listing"
            placeholder='curl -H "Authorization: Bearer sk-…" https://api.unorouter.com/v1/models  →  paste the output here' />
        </b-field>

        <!-- stats-51: custom pricing keys — two dot-paths into each model's
             raw listing entry + an explicit unit. Resolved at RENDER time
             (keys are a lens; editing them never needs a re-sync) with a
             live preview so the extraction is verifiable BEFORE saving. -->
        <div class="mp-keys" role="group" aria-label="Pricing keys">
          <p class="mp-keys-title">Pricing keys (optional)</p>
          <p class="mp-keys-hint">
            Provider publishes prices under non-standard keys? Point us at them —
            a dot path into each model entry, e.g. <code>pricing.input_per_1M_tokens</code>;
            array indexes work too (<code>tiers.0.input</code>). Sides without a hit fall
            back to the standard prompt/completion pricing.
          </p>
          <div class="mp-keys-row">
            <b-field label="Input price key" class="mp-key-field" custom-class="mp-key-label">
              <b-input v-model="form.keyIn" size="is-small" aria-label="Input price key path"
                placeholder="pricing.input_per_1M_tokens" />
            </b-field>
            <b-field label="Output price key" class="mp-key-field" custom-class="mp-key-label">
              <b-input v-model="form.keyOut" size="is-small" aria-label="Output price key path"
                placeholder="pricing.output_per_1M_tokens" />
            </b-field>
            <b-field label="Unit" class="mp-unit-field" custom-class="mp-key-label" @click="unitTouched = true">
              <div class="mp-unit-radios">
                <b-radio v-model="form.unit" name="mp-unit" native-value="token" size="is-small">per-token</b-radio>
                <b-radio v-model="form.unit" name="mp-unit" native-value="1m" size="is-small">per-1M</b-radio>
              </div>
            </b-field>
          </div>
          <div v-if="keysPreview" class="mp-keys-preview" :class="{ 'is-warn': keysPreview.keys && keysPreview.summary.viaKeys === 0 }" aria-live="polite">
            <template v-if="keysPreview.keys">
              <strong>{{ keysPreview.summary.viaKeys }} of {{ keysPreview.summary.total }}</strong> listed models priced via your keys
              <span v-if="keysPreview.summary.samples.length">
                · sample <code>{{ keysPreview.summary.samples[0].id }}</code> → in {{ fmtSample(keysPreview.summary.samples[0].in) }} /
                out {{ fmtSample(keysPreview.summary.samples[0].out) }} per 1M</span>
              <span v-if="keysPreview.summary.missCount"> · {{ keysPreview.summary.missCount }} entr{{ keysPreview.summary.missCount === 1 ? 'y falls' : 'ies fall' }} back to standard prompt/completion pricing</span>
              <span v-if="keysPreview.summary.badCount"> · {{ keysPreview.summary.badCount }} key hit{{ keysPreview.summary.badCount === 1 ? '' : 's' }} with a non-numeric value — left empty, never guessed</span>
              <span v-if="keysPreview.summary.legacy"> · some stored entries predate raw capture — re-sync this provider to apply keys to them</span>
            </template>
            <template v-else>Custom pricing keys off — standard OpenRouter prompt/completion pricing only.</template>
          </div>
          <div v-if="!editingId && formMode === 'fetch'" class="mp-keys-test">
            <b-button size="is-small" :disabled="!form.baseUrl.trim() || keyTestBusy" :loading="keyTestBusy"
              aria-label="Test pricing keys" @click="testKeys">Test keys on the live listing</b-button>
            <span v-if="keyTestError" class="mp-keys-test-err" role="alert">{{ keyTestError }}</span>
          </div>
        </div>

        <p v-if="formError" class="mp-err" role="alert">{{ formError }}</p>
        <footer class="mp-modal-foot">
          <b-button size="is-small" @click="modalOpen = false">Cancel</b-button>
          <b-button size="is-small" type="is-primary" :loading="busy"
            aria-label="Save provider" @click="submitModal">
            {{ editingId ? 'Save' : (formMode === 'paste' ? 'Import listing' : 'Fetch & add') }}
          </b-button>
        </footer>
      </div>
    </b-modal>
  </section>
</template>

<style scoped>
.mp-page { display: flex; flex-direction: column; gap: 16px; }
.mp-note { margin: 0; max-width: 88ch; }
.mp-toolbar { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.mp-spacer { flex: 1; }
.mp-msg { margin: 0; color: var(--ink-2, #556); font-size: 0.92em; }
/* stats-38 style pass: every other page pads its panel-lab cards inline
   (padding: 1.2rem) — these surfaces were the only ones without, which is
   exactly the "missing paddings" Ibrahim flagged. */
.mp-empty { padding: 1.4rem 1.2rem; }
.mp-empty h2 { margin: 0 0 10px; font-size: 1.1em; }
.mp-empty ol { margin: 0; padding-left: 20px; display: grid; gap: 8px; color: var(--ink-2, #556); }
.mp-card { display: flex; flex-direction: column; gap: 12px; padding: 1.2rem; }
.mp-card-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 12px; flex-wrap: wrap; }
/* stats-107: the identity block is the fold toggle — chevron + name + stat
   chips; hover/focus match the tab-1 card-head affordance (.prov-* family) */
.mp-fold-head {
  display: flex; align-items: flex-start; gap: .5rem;
  flex: 1 1 auto; min-width: 0;
  cursor: pointer; user-select: none;
  border-radius: 8px; padding: .2rem .5rem; margin: -.2rem -.5rem 0;
}
.mp-fold-head:hover { background: rgba(139, 156, 255, 0.06); }
.mp-fold-head:focus-visible { outline: 1px solid rgba(139, 156, 255, 0.55); }
.mp-fold-head .prov-chevron { margin-top: .35em; }
.mp-id-main { min-width: 0; }
.mp-card.is-folded { padding: .6rem 1.2rem; }
/* stats-108: the pricing-filter row + honest hidden-by-filters notes */
.mp-filters { display: flex; align-items: center; gap: .4rem; flex-wrap: wrap; }
.mp-filter-note { margin: 0; padding: 8px 10px; border-radius: 8px; background: rgba(127, 127, 127, 0.08); color: var(--ink-2, #556); font-size: 0.9em; }
/* stats-107: the body keeps the card's old flex rhythm (one 12px gap
   between siblings) so unfolding renders exactly as before the fold */
.mp-card-body { display: flex; flex-direction: column; gap: 12px; }
.mp-name { margin: 0; font-size: 1.05em; }
.mp-meta { display: flex; gap: 6px; align-items: center; flex-wrap: wrap; margin-top: 4px; }
.mp-url { font-family: ui-monospace, monospace; font-size: 0.86em; color: var(--ink-2, #556); }
.mp-actions-row { display: flex; gap: 8px; flex-wrap: wrap; }
.mp-err { margin: 0; padding: 8px 10px; border-radius: 8px; background: rgba(176, 67, 60, 0.1); color: #b0433c; font-size: 0.92em; }
.mp-intent { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; padding: 10px 12px; border-radius: 8px; background: rgba(75, 107, 251, 0.08); font-size: 0.92em; }
.mp-intent-q { font-weight: 600; }
.mp-noModels { color: var(--ink-2, #556); font-size: 0.94em; }
.linklike { background: none; border: none; padding: 0; color: var(--acc, #4b6bfb); cursor: pointer; text-decoration: underline; font: inherit; }
.mp-banner { margin: 0; color: var(--ink-2, #556); font-size: 0.94em; }
/* stats-66: the refresh button sits on the same line as the match banner —
   the tables it re-pours are directly below */
.mp-banner-row { display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap; margin: 0 0 2px; }
.mp-sec { margin: 6px 0 2px; font-size: 0.95em; display: flex; align-items: center; gap: 8px; }
.mp-table { width: 100%; }
.model-cell { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
.model-link { font-weight: 600; }
.mp-sku { font-family: ui-monospace, monospace; font-size: 0.86em; background: rgba(127, 127, 127, 0.12); border-radius: 5px; padding: 1px 5px; margin-right: 4px; }
.chip-match { border: 1px dashed currentColor; opacity: 0.85; }
.chip-quiet { opacity: 0.75; }
/* stats-112: the auth chip — keyed cards stand out from keyless ones */
.chip-key { border: 1px dashed var(--teal); color: var(--teal); opacity: 0.9; }
.mp-dash { opacity: 0.5; }
.model-sub { display: flex; align-items: center; gap: 4px; flex-wrap: wrap; margin-top: 3px; }
.model-sub .mp-sku { font-size: 0.8em; }
.mp-unlisted-toggle { background: none; }
.mp-unlisted-hint { opacity: 0.6; font-size: 0.9em; }
.mp-unlisted :deep(.collapse-content) { padding-top: 10px; }
.mp-modal { display: flex; flex-direction: column; gap: 14px; padding: 1.4rem 1.25rem; }
.mp-modal-title { margin: 0; font-size: 1.05em; }
.mp-modes { display: flex; gap: 16px; font-size: 0.94em; align-items: center; padding: 2px 0; }
.mp-modal-foot { display: flex; justify-content: flex-end; gap: 10px; margin-top: 4px; }
/* stats-51: pricing-keys section */
.mp-keys { display: flex; flex-direction: column; gap: 8px; padding: 10px 12px; border: 1px dashed rgba(127,127,127,.35); border-radius: 10px; }
.mp-keys-title { margin: 0; font-weight: 600; font-size: 0.94em; }
.mp-keys-hint { margin: 0; font-size: 0.86em; color: var(--ink-2, #556); }
.mp-keys-hint code { font-size: 0.95em; }
.mp-keys-row { display: flex; gap: 10px; align-items: flex-end; flex-wrap: wrap; }
.mp-key-field { flex: 1 1 170px; margin: 0; }
.mp-unit-field { flex: 0 0 auto; margin: 0; }
.mp-key-label { font-size: 0.85em; }
.mp-unit-radios { display: flex; gap: 10px; align-items: center; }
.mp-keys-preview { font-size: 0.88em; color: var(--ink-2, #556); padding: 8px 10px; border-radius: 8px; background: rgba(75, 107, 251, 0.07); }
.mp-keys-preview.is-warn { background: rgba(176, 67, 60, 0.08); color: #b0433c; }
.mp-keys-preview code { font-family: ui-monospace, monospace; }
.mp-keys-test { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.mp-keys-test-err { font-size: 0.86em; color: #b0433c; }
/* the b-table wrapper's own border sits INSIDE the padded card now — drop
   its shadow so the nesting doesn't read as a second floating card */
.mp-table :deep(.table-wrapper) { box-shadow: none; }
</style>
