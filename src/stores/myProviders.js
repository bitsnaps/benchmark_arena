// ── My Providers store (module-level singleton, mirrors data.js) ──────
// Owns the user's self-supplied AI providers: configs + fetched/pasted
// model listings, persisted to localStorage under a VERSIONED key so a
// future backend/SaaS sync can migrate the same payload shape (stats-36).
//
// Hard rules (agreed design):
//   • Client-side only — the API key, if given, lives here and is sent
//     exclusively to the provider's own base URL. There is no server.
//   • We persist provider CONFIG + raw model listings only. Scores,
//     ranks and prices are mirrored read-only from the arena snapshot at
//     render time — never stored, never stale.
//   • clearAll() wipes everything (Ibrahim's clean-up requirement);
//     exportPayload()/importPayload() give the user ownership of the data.

import { ref, computed } from 'vue';
import { normalizePriceKeys } from '../lib/myProviders.js';

export const STORAGE_KEY = 'ba.myproviders.v1';
export const SCHEMA_VERSION = 1;

const INTENTS = ['', 'scores', 'prices', 'track'];

const providers = ref(null); // null = not loaded yet; [] = loaded, empty
let pendingLoad = null;

function uid() {
  return Math.random().toString(36).slice(2, 10) + Date.now().toString(36);
}

function readStorage() {
  try {
    if (typeof window === 'undefined' || !window.localStorage) return [];
    const raw = window.localStorage.getItem(STORAGE_KEY);
    if (!raw) return [];
    const doc = JSON.parse(raw);
    if (doc?.version !== SCHEMA_VERSION || !Array.isArray(doc.providers)) return [];
    return doc.providers.filter(p => p && p.id && p.label);
  } catch {
    return []; // corrupt or unavailable storage → start clean, never throw
  }
}

function writeStorage(list) {
  try {
    if (typeof window === 'undefined' || !window.localStorage) return;
    if (!list.length) window.localStorage.removeItem(STORAGE_KEY);
    else window.localStorage.setItem(STORAGE_KEY, JSON.stringify({ version: SCHEMA_VERSION, providers: list }));
  } catch { /* private mode / quota — session-only */ }
}

export function ensureMyProvidersLoaded() {
  if (providers.value !== null) return Promise.resolve();
  if (!pendingLoad) {
    pendingLoad = Promise.resolve().then(() => { providers.value = readStorage(); });
  }
  return pendingLoad;
}

function commit() {
  writeStorage(providers.value || []);
}

// ── Actions ───────────────────────────────────────────────────────────
export function addProvider({ label, baseUrl = '', key = '', mode = 'fetch', priceKeys = null, catalogId = '' }) {
  const p = {
    id: uid(),
    label: String(label || 'Untitled provider').slice(0, 80),
    baseUrl: String(baseUrl || '').trim(),
    key: String(key || ''),
    mode, // 'fetch' | 'paste' | 'catalog' (created by the Playground setup modal)
    // Playground catalog link: the providers.json id this entry was created
    // from (setup modal). '' for user-added entries. Additive optional
    // field — storage schema stays v1, older records keep loading.
    catalogId: String(catalogId || '').slice(0, 64),
    intent: '', // '' | 'scores' | 'prices' | 'track' (post-sync question)
    // stats-51: custom pricing key paths (validated; null = feature off).
    // Additive optional field — storage schema stays v1, older records
    // without it keep loading untouched.
    priceKeys: normalizePriceKeys(priceKeys).priceKeys ?? null,
    addedAt: new Date().toISOString(),
    lastSyncAt: null,
    lastError: null,
    models: [], // parsed listings from lib/myProviders.js (never scores)
  };
  providers.value = [...(providers.value || []), p];
  commit();
  return p;
}

export function updateProvider(id, patch) {
  providers.value = (providers.value || []).map(p =>
    p.id === id ? { ...p, ...patch, id: p.id } : p);
  commit();
}

// ── stats-112: setup-target resolution (merge vs keep-both) ───────────
// The Playground setup modal calls this before saving a catalog setup.
// The SAME gateway can already live in My providers two ways: as a
// previous setup's entry (catalogId match) or as a manually-added card
// whose base URL is the same endpoint (baseUrl match after light
// normalization — trailing slashes, a /models or /chat/completions
// suffix, case). Either way the modal offers updating THAT entry in
// place instead of silently spawning a duplicate card (Ibrahim: the
// user decides; updating is the recommended default). null = no match,
// save creates a fresh entry exactly as before.
export function findSetupTarget(catalogId, baseUrl) {
  const list = providers.value || [];
  const hit = list.find(p => p.catalogId && p.catalogId === String(catalogId || ''));
  if (hit) return hit;
  const norm = (u) => String(u || '').trim().replace(/\/+$/, '')
    .replace(/\/(models|chat\/completions)$/i, '').toLowerCase();
  const want = norm(baseUrl);
  return want ? (list.find(p => norm(p.baseUrl) === want) || null) : null;
}

export function removeProvider(id) {
  providers.value = (providers.value || []).filter(p => p.id !== id);
  commit();
}

// ── stats-108: manual card ordering (Ibrahim: "re-order list (move to
// top/down) … being able to place them at the top eliminates the scroll")
// — the providers ARRAY order IS the card order (and the Compare mine-chip
// order), so reordering mutates the array itself: persisted by the same
// storage commit, preserved by export/import, no new payload field.
// Boundary moves are no-ops (already first/last, unknown id).
export function moveProviderToTop(id) {
  const list = providers.value || [];
  const i = list.findIndex(p => p.id === id);
  if (i <= 0) return;
  providers.value = [list[i], ...list.slice(0, i), ...list.slice(i + 1)];
  commit();
}

export function moveProvider(id, delta) {
  const list = [...(providers.value || [])];
  const i = list.findIndex(p => p.id === id);
  const j = i + delta;
  if (i < 0 || j < 0 || j >= list.length) return;
  [list[i], list[j]] = [list[j], list[i]];
  providers.value = list;
  commit();
}

export function clearAll() {
  providers.value = [];
  commit();
}

// Store a fresh listing for a provider (fetch success or paste import).
// Models arrive already parsed by lib/myProviders.js — config + listing
// fields only, NO created dates, NO scores.
export function setModels(id, models, { via } = {}) {
  providers.value = (providers.value || []).map(p => p.id === id
    ? { ...p, models: models || [], lastSyncAt: new Date().toISOString(), lastError: null, ...(via ? { mode: via } : {}) }
    : p);
  commit();
}

export function setError(id, message) {
  providers.value = (providers.value || []).map(p => p.id === id ? { ...p, lastError: message } : p);
  commit();
}

// ── Export / import (backup + future SaaS migration shape) ───────────
// API keys are left out unless explicitly requested: backups get shared,
// and a key in a JSON file is a leaked key.
export function exportPayload({ includeKeys = false } = {}) {
  const list = (providers.value || []).map(p => (includeKeys ? p : { ...p, key: '' }));
  return JSON.stringify({
    kind: 'benchmark-arena-my-providers',
    version: SCHEMA_VERSION,
    exportedAt: new Date().toISOString(),
    providers: list,
  }, null, 2);
}

export const hasAnyKey = computed(() => (providers.value || []).some(p => !!p.key));

export function importPayload(text) {
  let doc;
  try { doc = JSON.parse(String(text || '')); } catch { return { ok: false, error: 'Not valid JSON.' }; }
  if (!doc || doc.kind !== 'benchmark-arena-my-providers' || !Array.isArray(doc.providers)) {
    return { ok: false, error: 'Not a My Providers export file.' };
  }
  // A keyless backup re-imported into the same browser keeps the keys
  // already stored for those providers (matched by id + base URL).
  const existing = new Map((providers.value || []).map(p => [p.id, p]));
  const clean = doc.providers
    .filter(p => p && p.id && p.label)
    .map(p => ({
      id: String(p.id),
      label: String(p.label).slice(0, 80),
      baseUrl: String(p.baseUrl || ''),
      key: String(p.key || '') || keptKey(existing.get(String(p.id)), p),
      mode: p.mode === 'paste' ? 'paste' : 'fetch',
      intent: INTENTS.includes(p.intent) ? p.intent : '',
      // stats-51: defensive mapping — a hand-edited export with garbage
      // keys imports as null (feature off) instead of poisoning the store.
      priceKeys: normalizePriceKeys(p.priceKeys).priceKeys ?? null,
      catalogId: String(p.catalogId || '').slice(0, 64),
      addedAt: p.addedAt || null,
      lastSyncAt: p.lastSyncAt || null,
      lastError: null,
      models: Array.isArray(p.models) ? p.models : [],
    }));
  providers.value = clean;
  commit();
  return { ok: true, count: clean.length };
}

function keptKey(prev, p) {
  return prev && prev.baseUrl === String(p.baseUrl || '') ? prev.key || '' : '';
}

// ── Derived ───────────────────────────────────────────────────────────
const hasAny = computed(() => (providers.value || []).length > 0);

// ── stats-107: per-card fold state (UI cosmetics, NOT provider data) ──
// Lives beside the store because BOTH renderers need the same state: the
// My Providers panel (the card headers) and the Providers page toolbar
// (Expand/Collapse all drive this level too — Ibrahim: collapse should
// leave "only providers name with some stats"). Persisted under its OWN
// key — cosmetics never enter the versioned provider payload, so
// export/import/clear-all stay untouched by them.
export const MINE_FOLDS_KEY = 'arena.providers.mine-cards';
const mineFolded = ref(new Set());
try {
  const savedFolds = JSON.parse((typeof window !== 'undefined' && window.localStorage)
    ? (window.localStorage.getItem(MINE_FOLDS_KEY) || '[]') : '[]');
  if (Array.isArray(savedFolds)) mineFolded.value = new Set(savedFolds.map(String));
} catch { /* corrupt storage → start expanded, never throw */ }

function persistFolds() {
  try {
    if (typeof window !== 'undefined' && window.localStorage)
      window.localStorage.setItem(MINE_FOLDS_KEY, JSON.stringify([...mineFolded.value]));
  } catch { /* private mode / quota — session-only */ }
}

export function toggleMineCard(id) {
  const next = new Set(mineFolded.value);
  if (next.has(id)) next.delete(id);
  else next.add(id);
  mineFolded.value = next;
  persistFolds();
}

// Fold every CURRENT provider (also prunes stale ids of deleted ones) —
// the toolbar's Collapse all. Zero providers → an empty set, so the
// all-collapsed state stays vacuously true on a fresh browser and the
// button's disabled logic never changes shape for existing users.
export function foldAllMineCards() {
  mineFolded.value = new Set((providers.value || []).map(p => p.id));
  persistFolds();
}

export function unfoldAllMineCards() {
  mineFolded.value = new Set();
  persistFolds();
}

// stats-107: bulk re-sync in-flight flag — the panel's resyncAll() sets it
// so the page toolbar's Refresh all spinner covers the listing re-fetches
// too (the snapshots reload in the view; the listings reload here).
const mineSyncingAll = ref(false);

// stats-107: toolbar → panel signal. The view's Refresh all increments this
// counter when the My providers tab is active; the panel watches it and runs
// its bulk re-sync. (A template ref across Buefy's tab-item slot proved
// unreliable — the counter rides the same module singleton instead.)
const mineResyncSeq = ref(0);

export function useMyProviders() {
  return {
    providers, hasAny, hasAnyKey, ensureMyProvidersLoaded,
    addProvider, updateProvider, removeProvider, clearAll,
    setModels, setError, exportPayload, importPayload,
    moveProviderToTop, moveProvider, // stats-108: manual card ordering
    mineFolded, toggleMineCard, foldAllMineCards, unfoldAllMineCards,
    mineSyncingAll, mineResyncSeq,
  };
}
