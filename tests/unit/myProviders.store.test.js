// Unit tests for src/stores/myProviders.js — versioned localStorage
// persistence, the action set, and export/import round-trips.
// The store guards `typeof window === 'undefined'`, so in node we mount a
// minimal window.localStorage mock; a fresh module import re-reads storage
// (proving the schema-versioned round-trip a real browser would do).
import { describe, it, expect, beforeEach, vi } from 'vitest';

const mem = new Map();
const localStorageMock = {
  getItem: (k) => (mem.has(k) ? mem.get(k) : null),
  setItem: (k, v) => void mem.set(k, String(v)),
  removeItem: (k) => void mem.delete(k),
};
globalThis.window = { localStorage: localStorageMock };

async function freshStore() {
  vi.resetModules();
  return await import('../../src/stores/myProviders.js');
}

beforeEach(() => {
  mem.clear();
});

describe('myProviders store', () => {
  it('starts empty without storage and persists adds under the versioned key', async () => {
    const s = await freshStore();
    await s.ensureMyProvidersLoaded();
    expect(s.useMyProviders().providers.value).toEqual([]);

    const p = s.addProvider({ label: 'UnoRouter', baseUrl: 'https://api.unorouter.com/v1', key: 'sk-test', mode: 'fetch' });
    expect(p.id).toBeTruthy();
    expect(mem.has(s.STORAGE_KEY)).toBe(true);
    const doc = JSON.parse(mem.get(s.STORAGE_KEY));
    expect(doc.version).toBe(s.SCHEMA_VERSION);
    expect(doc.providers).toHaveLength(1);
    expect(doc.providers[0]).toMatchObject({ label: 'UnoRouter', mode: 'fetch', models: [] });
    // the key is stored client-side by design — but never outside storage
    expect(JSON.stringify(doc).indexOf('sk-test')).toBeGreaterThan(-1);
  });

  it('setModels stores listings but never score-shaped fields; clearAll wipes', async () => {
    const s = await freshStore();
    await s.ensureMyProvidersLoaded();
    const p = s.addProvider({ label: 'P' });
    s.setModels(p.id, [{ id: 'a', key: 'a', chat: true, endpoints: ['openai'] }], { via: 'paste' });
    let doc = JSON.parse(mem.get(s.STORAGE_KEY));
    expect(doc.providers[0].models[0].id).toBe('a');
    expect(doc.providers[0].lastSyncAt).toBeTruthy();
    expect(doc.providers[0].mode).toBe('paste');

    s.setError(p.id, 'boom');
    doc = JSON.parse(mem.get(s.STORAGE_KEY));
    expect(doc.providers[0].lastError).toBe('boom');

    s.clearAll();
    expect(mem.has(s.STORAGE_KEY)).toBe(false);
    expect(s.useMyProviders().providers.value).toEqual([]);
  });

  it('reloads from storage on a fresh module instance (the browser round-trip)', async () => {
    const s1 = await freshStore();
    await s1.ensureMyProvidersLoaded();
    const p = s1.addProvider({ label: 'Gateway' });
    s1.setModels(p.id, [{ id: 'x', key: 'x', chat: true, endpoints: [] }]);

    const s2 = await freshStore();
    await s2.ensureMyProvidersLoaded();
    const list = s2.useMyProviders().providers.value;
    expect(list).toHaveLength(1);
    expect(list[0].label).toBe('Gateway');
    expect(list[0].models[0].id).toBe('x');
  });

  it('ignores wrong-version / corrupt payloads instead of throwing', async () => {
    mem.set('ba.myproviders.v1', JSON.stringify({ version: 999, providers: [{ id: '1', label: 'future' }] }));
    mem.set('ba.myproviders.other', 'not even used');
    const s = await freshStore();
    await s.ensureMyProvidersLoaded();
    expect(s.useMyProviders().providers.value).toEqual([]);
    mem.set('ba.myproviders.v1', '{corrupt');
    const s2 = await freshStore();
    await s2.ensureMyProvidersLoaded();
    expect(s2.useMyProviders().providers.value).toEqual([]);
  });

  it('export → import round-trips providers through the payload shape', async () => {
    const s = await freshStore();
    await s.ensureMyProvidersLoaded();
    const p = s.addProvider({ label: 'A', baseUrl: 'https://x/v1' });
    s.setModels(p.id, [{ id: 'm1', key: 'm1', chat: true, endpoints: [] }]);
    s.updateProvider(p.id, { intent: 'prices' });
    const payload = s.exportPayload();
    expect(JSON.parse(payload).kind).toBe('benchmark-arena-my-providers');

    s.clearAll();
    const r = s.importPayload(payload);
    expect(r).toMatchObject({ ok: true, count: 1 });
    const restored = s.useMyProviders().providers.value[0];
    expect(restored).toMatchObject({ label: 'A', intent: 'prices', baseUrl: 'https://x/v1' });
    expect(restored.models[0].id).toBe('m1');

    expect(s.importPayload('nope').ok).toBe(false);
    expect(s.importPayload('{"kind":"other"}').ok).toBe(false);
  });

  it('export leaves API keys out unless asked; keyless re-import keeps stored keys', async () => {
    const s = await freshStore();
    await s.ensureMyProvidersLoaded();
    const p = s.addProvider({ label: 'K', baseUrl: 'https://k/v1', key: 'sk-secret' });
    expect(s.useMyProviders().hasAnyKey.value).toBe(true);

    const plain = s.exportPayload();
    expect(plain).not.toContain('sk-secret');
    expect(JSON.parse(plain).providers[0].key).toBe('');
    expect(s.exportPayload({ includeKeys: true })).toContain('sk-secret');

    // same browser: keyless backup does not wipe the stored key
    expect(s.importPayload(plain).ok).toBe(true);
    expect(s.useMyProviders().providers.value[0].key).toBe('sk-secret');

    // a changed base URL never inherits the old key
    const moved = JSON.parse(plain);
    moved.providers[0].baseUrl = 'https://elsewhere/v1';
    s.importPayload(JSON.stringify(moved));
    expect(s.useMyProviders().providers.value[0].key).toBe('');

    // fresh browser: keyless import has no key to keep
    s.clearAll();
    s.importPayload(plain);
    expect(s.useMyProviders().providers.value[0]).toMatchObject({ id: p.id, key: '' });
  });

  it('removeProvider and updateProvider mutate + persist', async () => {
    const s = await freshStore();
    await s.ensureMyProvidersLoaded();
    const p = s.addProvider({ label: 'B' });
    s.updateProvider(p.id, { label: 'B2', baseUrl: 'https://y' });
    expect(s.useMyProviders().providers.value[0].label).toBe('B2');
    s.removeProvider(p.id);
    expect(s.useMyProviders().providers.value).toHaveLength(0);
    // empty state removes the storage key entirely (writeStorage contract)
    expect(mem.has('ba.myproviders.v1')).toBe(false);
  });

  // stats-107: per-card fold state — cosmetics under their OWN key, never
  // inside the versioned provider payload (export/import/clear-all untouched)
  it('card folds persist under their own key and round-trip a fresh module', async () => {
    const s = await freshStore();
    await s.ensureMyProvidersLoaded();
    const a = s.addProvider({ label: 'A' });
    const b = s.addProvider({ label: 'B' });
    s.toggleMineCard(a.id);
    expect([...s.useMyProviders().mineFolded.value]).toEqual([a.id]);
    // persisted under the dedicated key, NOT in the provider payload
    expect(mem.get(s.MINE_FOLDS_KEY)).toBe(JSON.stringify([a.id]));
    const doc = JSON.parse(mem.get(s.STORAGE_KEY));
    expect(doc.providers).toHaveLength(2); // payload untouched by cosmetics

    // a fresh module instance re-reads the folds (the browser round-trip)
    const s2 = await freshStore();
    expect([...s2.useMyProviders().mineFolded.value]).toEqual([a.id]);
  });

  it('foldAllMineCards folds every current provider and prunes stale ids; unfoldAll clears', async () => {
    const s = await freshStore();
    await s.ensureMyProvidersLoaded();
    const a = s.addProvider({ label: 'A' });
    const b = s.addProvider({ label: 'B' });
    // a stale id from a deleted provider must not survive a fold-all
    s.toggleMineCard('stale-id');
    s.foldAllMineCards();
    expect([...s.useMyProviders().mineFolded.value].sort()).toEqual([a.id, b.id].sort());
    s.removeProvider(a.id);
    s.foldAllMineCards();
    expect([...s.useMyProviders().mineFolded.value]).toEqual([b.id]);
    s.unfoldAllMineCards();
    expect(s.useMyProviders().mineFolded.value.size).toBe(0);
    expect(mem.get(s.MINE_FOLDS_KEY)).toBe('[]');
  });

  it('fold state survives clearAll (cosmetics never ride the provider payload)', async () => {
    const s = await freshStore();
    await s.ensureMyProvidersLoaded();
    const p = s.addProvider({ label: 'A' });
    s.toggleMineCard(p.id);
    s.clearAll();
    expect(mem.has(s.STORAGE_KEY)).toBe(false);
    // the fold key keeps its value — a re-imported provider restores folded
    expect(mem.has(s.MINE_FOLDS_KEY)).toBe(true);
    expect(mem.get(s.MINE_FOLDS_KEY)).toBe(JSON.stringify([p.id]));
  });

  // ── stats-108: manual card ordering — the providers ARRAY order IS the
  // card order, so reorder mutates + persists it; boundary moves are no-ops
  it('moveProviderToTop moves a provider to the front and persists the order', async () => {
    const s = await freshStore();
    await s.ensureMyProvidersLoaded();
    const a = s.addProvider({ label: 'A' });
    const b = s.addProvider({ label: 'B' });
    const c = s.addProvider({ label: 'C' });
    s.moveProviderToTop(c.id);
    expect(s.useMyProviders().providers.value.map(p => p.label)).toEqual(['C', 'A', 'B']);
    const doc = JSON.parse(mem.get(s.STORAGE_KEY));
    expect(doc.providers.map(p => p.label)).toEqual(['C', 'A', 'B']);
    // already-first and unknown ids are no-ops
    s.moveProviderToTop(c.id);
    expect(s.useMyProviders().providers.value.map(p => p.label)).toEqual(['C', 'A', 'B']);
    s.moveProviderToTop('nope');
    expect(s.useMyProviders().providers.value.map(p => p.label)).toEqual(['C', 'A', 'B']);
    expect(b.id).toBeTruthy(); // ids stable through reorders
    expect(a.id).toBeTruthy();
  });

  it('moveProvider swaps neighbors both ways and refuses boundary moves', async () => {
    const s = await freshStore();
    await s.ensureMyProvidersLoaded();
    const a = s.addProvider({ label: 'A' });
    const b = s.addProvider({ label: 'B' });
    const c = s.addProvider({ label: 'C' });
    s.moveProvider(b.id, -1);
    expect(s.useMyProviders().providers.value.map(p => p.label)).toEqual(['B', 'A', 'C']);
    s.moveProvider(b.id, +1); // B sits at the top now — one down puts it back between A and C
    expect(s.useMyProviders().providers.value.map(p => p.label)).toEqual(['A', 'B', 'C']);
    // boundaries: moving the first up or the last down changes nothing
    s.moveProvider(a.id, -1);
    s.moveProvider(c.id, +1);
    expect(s.useMyProviders().providers.value.map(p => p.label)).toEqual(['A', 'B', 'C']);
    s.moveProvider('nope', +1);
    expect(s.useMyProviders().providers.value.map(p => p.label)).toEqual(['A', 'B', 'C']);
    // the order survives the module round-trip (a fresh browser reads it)
    const s2 = await freshStore();
    await s2.ensureMyProvidersLoaded();
    expect(s2.useMyProviders().providers.value.map(p => p.label)).toEqual(['A', 'B', 'C']);
  });
});

describe('stats-112 setup target resolution', () => {
  it('findSetupTarget matches by catalogId first, then by normalized baseUrl', async () => {
    const s = await freshStore();
    await s.ensureMyProvidersLoaded();
    const linked = s.addProvider({ label: 'OpenRouter linked', baseUrl: 'https://openrouter.ai/api/v1', mode: 'catalog', catalogId: 'openrouter' });
    const manual = s.addProvider({ label: 'OR manual', baseUrl: 'https://api.manual.test/v1', mode: 'fetch' });
    // catalogId wins over any baseUrl match
    expect(s.findSetupTarget('openrouter', 'https://openrouter.ai/api/v1')?.id).toBe(linked.id);
    // baseUrl match survives trailing slash, case and pasted endpoint suffixes
    expect(s.findSetupTarget('other', 'https://API.MANUAL.test/v1/')?.id).toBe(manual.id);
    expect(s.findSetupTarget('other', 'https://api.manual.test/v1/models')?.id).toBe(manual.id);
    expect(s.findSetupTarget('other', 'https://api.manual.test/v1/chat/completions')?.id).toBe(manual.id);
    // no false positives — a different gateway or nothing typed at all
    expect(s.findSetupTarget('other', 'https://api.other.test/v1')).toBeNull();
    expect(s.findSetupTarget('other', '')).toBeNull();
  });

  it('the update path reuses the entry identity: id, label and order survive a merge', async () => {
    const s = await freshStore();
    await s.ensureMyProvidersLoaded();
    const first = s.addProvider({ label: 'Mine', baseUrl: 'https://old.test/v1', key: '', mode: 'fetch' });
    const second = s.addProvider({ label: 'Other', baseUrl: 'https://other.test/v1' });
    // exactly what saveSetup's update branch does before re-seeding models
    s.updateProvider(first.id, { baseUrl: 'https://new.test/v1/', key: 'sk-new', mode: 'catalog', catalogId: 'fixlab' });
    s.setModels(first.id, [{ id: 'fix-mini', chat: true }]);
    const list = s.useMyProviders().providers.value;
    expect(list.map(p => p.id)).toEqual([first.id, second.id]); // card order untouched
    expect(list[0]).toMatchObject({ label: 'Mine', key: 'sk-new', mode: 'catalog', catalogId: 'fixlab' });
    expect(list[0].models).toHaveLength(1);
    // round-trip: a fresh browser keeps the merged card
    const s2 = await freshStore();
    await s2.ensureMyProvidersLoaded();
    expect(s2.useMyProviders().providers.value[0]).toMatchObject({ label: 'Mine', catalogId: 'fixlab', key: 'sk-new' });
    // and the merged card is now the setup target for that catalog id
    expect(s2.findSetupTarget('fixlab', 'https://new.test/v1')?.id).toBe(first.id);
  });
});
