#!/usr/bin/env python3
"""stats-22: adopt a FULL fresh /bench scrape into public/.

Unlike merge_aa_into_public.py (meta-only overlay), a full scrape produces a
complete new document — fresh benchmark cells, unified tables, timestamp —
so the fresh download document is the BASE. The curated layers are then
reconciled:
  models_meta.available_at   restored on shared keys (hand-baked, db3ea19)
  public-only meta records   RETIRED — stats-43 oracle (Ibrahim, 2026-09-24):
                             "does anyone still sell it at a price?" beats
                             "did OpenRouter drop it?". OR keeps legacy
                             snapshots indefinitely (GPT-4o-Mini-2024-07-18
                             is still listed first-party + OR + Azure while
                             bench coverage moved on), and identity-only
                             models can live entirely off-OR (MiMo-V2-Flash
                             on Novita). So: a record whose cells vanished
                             from every fresh source is archived ONLY if no
                             gateway in the fresh providers.json still lists
                             it at a price (exact normKey join, no fuzzy
                             matching). Kept records are flagged
                             no_bench_coverage=true — meta-only registry
                             rows (no unified row => never render in the
                             leaderboard); they preserve curated pins
                             (available_at, created, hf id) so a future
                             re-adoption continues history instead of
                             forking a fresh record. Drops are printed so
                             the worklog archives them (nothing silently
                             lost).
Result written to BOTH copies so the deployed artifact and future
--meta-only bases agree.
"""
import json
import os
import re

from merge_duplicate_rows import merge_duplicate_rows

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DOWNLOAD_DIR = os.environ.get("BENCH_DOWNLOAD_DIR") or os.path.join(os.path.dirname(REPO_ROOT), "download")
PUB = os.path.join(REPO_ROOT, "public", "benchmark_results.json")
DL = os.path.join(DOWNLOAD_DIR, "benchmark_results.json")
PROV = os.path.join(REPO_ROOT, "public", "providers.json")


def _norm_key(raw):
    """Twin of src/lib/pivot.js normKey() / bench_scraper._prov_norm_key():
    lowercase -> drop the org prefix (last '/' segment) -> strip every
    non-alphanumeric char. Exact-match join discipline, never fuzzy."""
    if not raw:
        return None
    s = str(raw).lower().strip()
    i = s.rfind("/")
    if i != -1:
        s = s[i + 1:]
    s = re.sub(r"[^a-z0-9]", "", s)
    return s or None


def _priced_listing_index():
    """normKey -> human-readable evidence, for every fresh providers.json
    listing that carries a numeric price (in and/or out). $0 counts (:free
    twins are real purchase options); null-priced catalog stubs (NIM,
    OpenCode Zen bare rows) do not. Free twins also index their base id —
    the unsuffixed listing the join discipline prefers."""
    prov = json.load(open(PROV))
    idx = {}
    for p in prov.get("providers") or []:
        seller = p.get("name") or p.get("slug") or "?"
        for m in p.get("models") or []:
            inn, out = m.get("in"), m.get("out")
            if not (isinstance(inn, (int, float)) or isinstance(out, (int, float))):
                continue
            srcs = [m.get("id")]
            if m.get("free") and m.get("base"):
                srcs.append(m.get("base"))
            for src in srcs:
                k = _norm_key(src)
                if k and k not in idx:
                    idx[k] = f"{m.get('id')} @ {seller} (in={inn} out={out})"
    return idx


def _listed_evidence(rec, meta_key, idx):
    """Evidence string if this record is priced somewhere, else None.
    Join ladder (both exact): or_id normKey first (the canonical OpenRouter
    id), then the display-name normKey (identity-only rows)."""
    for cand in (_norm_key(rec.get("or_id")), _norm_key(meta_key)):
        if cand and cand in idx:
            return f"{cand} -> {idx[cand]}"
    return None


def carry_missing_benchmarks(pub, dl):
    """stats-77 (2026-11-11): a benchmark present in the shipped doc but
    missing from the fresh scrape is carried over, NEVER silently dropped.
    Trigger case: ARC-AGI-2's leaderboard briefly parses to an empty/failed
    grid — the fresh doc shipped 12 benchmarks and a 7-cell avg set, every
    baked cl/score shifted, and the client-mirror unit parity broke. The
    benchmark basis is load-bearing math, not freeform content: a source
    outage must keep the column (cells ride the KEEP path like rows) until
    removal is a conscious, logged decision. Returns the carried list for
    the caller's leak-contract print."""
    carried = []
    for key in ("benchmarks", "avg_benchmarks"):
        fresh = dl.get(key) or []
        missing = [b for b in (pub.get(key) or []) if b not in fresh]
        if missing:
            # stats-102 (2026-12-19): re-insert at the SHIPPED position,
            # never append — the client renders columns in list order and
            # the e2e header contracts (smoke avg-set panel, value table)
            # pin the shipped order. Appending SIMPLEB last broke both
            # headers rows on the outage day.
            _fresh_set = set(fresh)
            _ordered = [b for b in (pub.get(key) or [])
                        if b in _fresh_set or b in missing]
            _ordered += [b for b in fresh if b not in _ordered]
            dl[key] = _ordered
            carried.append((key, missing))
    return carried


def main():
    pub = json.load(open(PUB))
    dl = json.load(open(DL))
    mp, md = pub["models_meta"], dl["models_meta"]

    # stats-88 (2026-11-18): benchmark rename migration — 'Arena.ai Text'
    # -> 'Arena' on the PUBLIC base doc. The fresh scrape doc already ships
    # the merged 'Arena' column (Overall-primary + quantile-equated text
    # fill, see bench_scraper.merge_arena_columns); the public-only kept
    # rows (stats-62 registry) and the benchmarks lists still carry the old
    # key, and carry_missing_benchmarks would re-add a phantom 'Arena.ai
    # Text' column from the stale name. One-time idempotent migration; also
    # stamps the kept rows' provenance (their cells ARE legacy text values,
    # now governed by the same disclosure contract).
    _OLD_ARENA, _NEW_ARENA = "Arena.ai Text", "Arena"
    _mig = 0
    for _key in ("benchmarks", "avg_benchmarks"):
        _lst = pub.get(_key) or []
        if _OLD_ARENA in _lst:
            pub[_key] = [_NEW_ARENA if b == _OLD_ARENA else b for b in _lst]
            _mig += 1
    for _tbl in ("unified_closed", "unified_open"):
        for _r in pub.get(_tbl) or []:
            if not isinstance(_r, dict):
                continue
            if _OLD_ARENA not in _r and "Arena.ai Overall" not in _r:
                continue
            _v = _r.pop(_OLD_ARENA, None)
            _r.pop("Arena.ai Overall", None)  # null station stubs never ship
            if _NEW_ARENA not in _r and isinstance(_v, (int, float)):
                _r[_NEW_ARENA] = _v
                _mig += 1
                _rec = mp.get(_r.get("name") or "")
                if _rec is not None and isinstance(_v, (int, float)):
                    _rec.setdefault("arena_source", "text-calibrated")
                    _rec.setdefault(
                        "arena_raw",
                        round(900.0 + 6.5 * float(_v), 1))
    if _mig:
        print(f"stats-88: {_mig} 'Arena.ai Text' -> 'Arena' rename(s) "
              f"applied to the public base doc (+legacy text provenance on "
              f"kept rows)")

    _carried = carry_missing_benchmarks(pub, dl)
    for key, missing in _carried:
        print(f"stats-77 KEEP benchmark(s) missing from the fresh scrape, "
              f"carried over from the shipped doc: {missing} "
              f"(removal must be a conscious decision, never a scrape outage)")
    # stats-102 (2026-12-19): stats-77 carried the benchmark NAME, but the
    # fresh rows' cells for a carried column stayed None — so the
    # num_benchmarks/cl baked at scrape time kept shipping on the shrunken
    # outage basis (SimpleBench.com outage: 511 rows at cov/7, client-mirror
    # parity + CL-tag contract tests broke). The docstring always promised
    # "cells ride the KEEP path like rows": backfill the carried column's
    # cells from the shipped doc (exact normKey join, no fuzzy matching),
    # then re-derive num_benchmarks/cl over the restored basis (stats-102b,
    # end of main).
    _carried_benchmarks = sorted({b for _, ms in _carried for b in ms})
    # stats-102 (2026-12-19): the outage class has TWO shapes — the
    # benchmark NAME vanishes from the fresh lists (stats-77's carry
    # restores it), or the name stays but the whole column ships empty
    # (2026-12-19 SimpleBench.com: the scraper registers the key even when
    # the grid parses to nothing). Either way the shipped cells ride the
    # KEEP path — a column the board covered yesterday must not silently
    # go dark, and cl must not re-scale (the full-coverage/mirror-parity
    # contract tests need the shipped 8-core basis). Detection: name
    # missing from the fresh lists, OR present with ZERO non-null cells
    # while the shipped doc has cells for it. Partial columns (some fresh
    # cells) are NEVER touched; a consciously-removed benchmark is absent
    # from the shipped lists already, so it can never be detected here.
    _empty_in_fresh = []
    for _b in (pub.get("benchmarks") or []):
        if _b in _carried_benchmarks:
            continue
        _pub_has = any(_r.get(_b) is not None
                       for _t in ("unified_closed", "unified_open")
                       for _r in pub.get(_t) or [])
        if not _pub_has:
            continue
        _fresh_has = any(_r.get(_b) is not None
                         for _t in ("unified_closed", "unified_open")
                         for _r in dl.get(_t) or [])
        if not _fresh_has:
            _empty_in_fresh.append(_b)
    _backfill_targets = _carried_benchmarks + _empty_in_fresh
    if _backfill_targets:
        _pub_cells = {}
        for _t in ("unified_closed", "unified_open"):
            for _r in pub.get(_t) or []:
                _nk = _norm_key(_r.get("name") or "")
                if _nk:
                    _pub_cells.setdefault(_nk, _r)
        _backfilled = {}
        for _t in ("unified_closed", "unified_open"):
            for _r in dl.get(_t) or []:
                if _r.get("unranked"):
                    # stats-65 discipline (2026-12-19): the unranked flag is
                    # the scraper's single-source ADMISSION decision on
                    # fresh cells. Riding a stale cell onto such a row
                    # would give it two core cells under a flag that
                    # promises exactly one — the flag⇔cells symmetry test
                    # (and the admission's meaning) both break. An
                    # unranked row keeps its honest fresh single source.
                    continue
                _pr = _pub_cells.get(_norm_key(_r.get("name") or ""))
                if not _pr:
                    continue
                for _b in _backfill_targets:
                    if _r.get(_b) is None and _pr.get(_b) is not None:
                        _r[_b] = _pr[_b]
                        _backfilled[_b] = _backfilled.get(_b, 0) + 1
        for _b in _backfill_targets:
            _n = _backfilled.get(_b, 0)
            _why = "carried (name missing from the fresh scrape)" if _b in _carried_benchmarks \
                else "present but empty in the fresh scrape (source outage)"
            print(f"stats-102: column '{_b}' {_why} — {_n} cell(s) ridden from the "
                  f"shipped doc (cells ride the KEEP path, stats-77 contract); "
                  f"cl basis re-derived below")
    # stats-102 (2026-12-19): the per-benchmark explorer section is part of
    # the same contract — a benchmark whose grid outage wiped its
    # per_benchmark entry must not render a dead explorer page (the
    # leak-guard e2e walks the first four benchmarks' explorers).
    # Independent detection: the cell ride may legitimately no-op on a
    # re-merge while the section stays dark, so this cannot live inside
    # the cell-ride branch. Rides when the shipped doc has the section and
    # the fresh one lacks it or ships it row-less.
    _pb_pub = pub.get("per_benchmark") or {}
    _pb_dl = dl.setdefault("per_benchmark", {})
    _pb_ridden = []
    for _b in (pub.get("benchmarks") or []):
        if _b in _pb_dl:
            _cur = _pb_dl[_b]
            _has_rows = (isinstance(_cur, list) and len(_cur) > 0) or \
                        (isinstance(_cur, dict) and any(isinstance(v, list) and v for v in _cur.values()))
            if _has_rows:
                continue
        if _b in _pb_pub:
            _pb_dl[_b] = _pb_pub[_b]
            _pb_ridden.append(_b)
    if _pb_ridden:
        print(f"stats-102: per_benchmark section(s) ridden from the shipped "
              f"doc: {_pb_ridden}")

    # stats-69 (2026-11-01): formatting-only spelling stability. Sources
    # jitter separators — "DeepSeek V4 Flash" -> "DeepSeek-V4-Flash" arrived
    # with the 2026-11 Arena display names, and shortest-display tie-breaks
    # baked the fresh spelling into rows + meta keys, renaming anchored rows
    # out from under the unit tests; a second pair ("Qwen2.5 Coder 32B
    # Instruct" / "Qwen2.5-Coder-32B-Instruct") forked into two rows and
    # tripped stats-70's dedup contract test. A fresh name whose fold key
    # matches an established public name therefore adopts the ESTABLISHED
    # spelling here — rows and meta keys, before any join. The fold keeps
    # '+' (stats-70 discipline): "Command R" and "Command R+" are distinct
    # products even though _norm_key erases the plus. Real renames (different
    # words/numbers) still follow the fresh name through the normKey /
    # v-fold / token-sort tiers below (stats-61 policy). Case-only drift
    # adopts the published casing (stability first; the scraper's
    # display-casing canon still governs brand-new names).
    def _fmt_key(raw):
        if not raw:
            return None
        s = re.sub(r"[^a-z0-9+]", "", str(raw).lower())
        return s or None

    pub_by_fk = {}
    for k in mp:
        pub_by_fk.setdefault(_fmt_key(k), k)

    fmt_renames = {}

    def _establish(name):
        if not name:
            return name
        est = pub_by_fk.get(_fmt_key(name))
        if est and est != name:
            fmt_renames.setdefault(name, est)
            return est
        return name

    for tbl in ("unified_closed", "unified_open"):
        for r in dl.get(tbl) or []:
            r["name"] = _establish(r.get("name"))
    if fmt_renames:
        md2, src_key = {}, {}
        for k, v in md.items():
            nk = fmt_renames.get(k, k)
            # exact-spelling record wins over a folded variant; the variant
            # record survives under its own key only when no exact one exists
            if nk not in md2 or (src_key[nk] != nk and k == nk):
                md2[nk] = v
                src_key[nk] = k
        md = md2
        dl["models_meta"] = md
        print(f"stats-69: {len(fmt_renames)} formatting-only spelling(s) "
              f"adopted the established names: "
              f"{[f'{a!r} -> {b!r}' for a, b in sorted(fmt_renames.items())[:6]]}"
              + (" ..." if len(fmt_renames) > 6 else ""))


    # stats-30: case-insensitive key join. The scrape doc owns key casing now
    # (display-casing canon in bench_scraper.py), so casing-only drift between
    # the fresh doc and the public meta must not fork a record into two
    # (stale lowercase key + fresh canon key). available_at follows the record.
    def lower_index(d):
        idx = {}
        for k in d:
            idx.setdefault(k.lower(), []).append(k)
        return idx

    pub_l, dl_l = lower_index(mp), lower_index(md)

    # stats-61 (2026-10-07, Ibrahim): sources started emitting cosmetic
    # renames ("GPT-5.4 mini" -> "GPT 5.4 Mini", dashes->spaces). Lowercase
    # join misses those, forking records (stale key kept as a registry row
    # + fresh key without history) and leaving AA/TTFT joins + superseded_by
    # chains dangling. normKey (the app's own identity: lowercase, drop org
    # prefix, strip non-alphanumerics) folds every observed rename pair with
    # zero collisions. Same-record test: unique normKey on BOTH sides.
    def normkey_index(d):
        idx = {}
        for k in d:
            nk = _norm_key(k)
            if nk:
                idx.setdefault(nk, []).append(k)
        return idx

    pub_n, dl_n = normkey_index(mp), normkey_index(md)
    lower_shared = set(pub_l) & set(dl_l)
    norm_shared = (set(pub_n) & set(dl_n)) - {
        nk for nk in set(pub_n) & set(dl_n)
        if len(pub_n[nk]) > 1 or len(dl_n[nk]) > 1
    }
    # Renamed pairs = normKey-shared but NOT already lowercase-shared.
    renamed = []
    seen_pk = set()
    for nk in sorted(norm_shared):
        pk, dk = pub_n[nk][0], dl_n[nk][0]
        if pk.lower() in lower_shared and dk.lower() in lower_shared:
            continue  # already joined by the case-insensitive path
        renamed.append((pk, dk))
        seen_pk.add(pk)
    if renamed:
        print(f"meta keys: {len(renamed)} renamed record(s) re-joined via normKey "
              f"(stats-61) — history follows the fresh name:")
        for pk, dk in renamed[:10]:
            print(f"  RENAME {pk} -> {dk}")
        if len(renamed) > 10:
            print(f"  ... and {len(renamed) - 10} more")

    # stats-62 (2026-10-18): second cosmetic-drift class — an optional 'V'
    # before a version number ("Amazon Nova Pro V1.0" -> "Amazon Nova
    # Pro 1.0"). normKey keeps the V, so add a guarded v-fold tier: strip a
    # 'v' directly preceding a digit, and only re-join when BOTH sides map
    # uniquely and the pair is not already joined by the tiers above.
    joined_pub = {pk for pk, _ in renamed}
    joined_dl = {dk for _, dk in renamed}

    def _vfold(nk):
        return re.sub(r"v(\d)", r"\1", nk)

    pub_v, dl_v = {}, {}
    for nk_, ks in pub_n.items():
        pub_v.setdefault(_vfold(nk_), []).extend(ks)
    for nk_, ks in dl_n.items():
        dl_v.setdefault(_vfold(nk_), []).extend(ks)
    v_pairs = []
    for nk_ in sorted(set(pub_v) & set(dl_v)):
        if len(pub_v[nk_]) != 1 or len(dl_v[nk_]) != 1:
            continue
        pk, dk = pub_v[nk_][0], dl_v[nk_][0]
        if pk in joined_pub or dk in joined_dl:
            continue
        if pk.lower() in lower_shared and dk.lower() in lower_shared:
            continue
        v_pairs.append((pk, dk))
    if v_pairs:
        for pk, dk in v_pairs:
            renamed.append((pk, dk))
            joined_pub.add(pk)
            joined_dl.add(dk)
        print(f"meta keys: {len(v_pairs)} V-drift record(s) re-joined via v-fold "
              f"(stats-62): {[f'{p} -> {d}' for p, d in v_pairs[:5]]}")

    # stats-62: third drift class — word-order flips ("Claude 4 Sonnet" ->
    # "Claude Sonnet 4", AA display drift 2026-10-18). Token-multiset fold
    # over the ORIGINAL names (normKey erases token boundaries) with the
    # same uniqueness guards: both sides must fold uniquely, and the pair
    # must not already be joined by the tiers above. Distinct variants
    # ("…Terminus" vs "…Terminus Thinking") have different multisets and
    # can never collide.
    def _tsort(name):
        return "".join(sorted(re.findall(r"[a-z0-9]+", name.lower())))

    pub_t, dl_t = {}, {}
    for k in mp:
        pub_t.setdefault(_tsort(k), []).append(k)
    for k in md:
        dl_t.setdefault(_tsort(k), []).append(k)
    ts_pairs = []
    for tk in sorted(set(pub_t) & set(dl_t)):
        if len(pub_t[tk]) != 1 or len(dl_t[tk]) != 1:
            continue
        pk, dk = pub_t[tk][0], dl_t[tk][0]
        if pk in joined_pub or dk in joined_dl:
            continue
        if pk.lower() in lower_shared and dk.lower() in lower_shared:
            continue
        if _norm_key(pk) == _norm_key(dk):
            continue
        ts_pairs.append((pk, dk))
    if ts_pairs:
        for pk, dk in ts_pairs:
            renamed.append((pk, dk))
            joined_pub.add(pk)
            joined_dl.add(dk)
        print(f"meta keys: {len(ts_pairs)} word-order record(s) re-joined via "
              f"token-sort (stats-62): {[f'{p} -> {d}' for p, d in ts_pairs[:5]]}")

    shared_l = set(pub_l) & set(dl_l)
    dl_only = [k for k in md if k.lower() not in shared_l and _norm_key(k) not in norm_shared
               and k not in joined_dl]
    pub_only = [k for k in mp if k.lower() not in shared_l
                and _norm_key(k) not in norm_shared and k not in joined_pub]
    ambiguous = {kk for kk in shared_l if len(pub_l[kk]) > 1 or len(dl_l[kk]) > 1}
    recased = sum(1 for kk in shared_l - ambiguous
                  if dl_l[kk][0] != pub_l[kk][0])
    print(f"meta keys: shared={sum(len(dl_l[kk]) for kk in shared_l) + len(renamed)} "
          f"(case {sum(len(dl_l[kk]) for kk in shared_l)} + renamed {len(renamed)}) "
          f"new-from-scrape={len(dl_only)} public-only-kept={len(pub_only)} "
          f"recased-on-adopt={recased}")
    if dl_only:
        print("  adding:", ", ".join(sorted(dl_only)[:8]) + (" ..." if len(dl_only) > 8 else ""))
    if pub_only:
        print("  dropping (cells gone upstream):", ", ".join(sorted(pub_only)[:8]) + (" ..." if len(pub_only) > 8 else ""))
    if ambiguous:
        print(f"  WARNING: {len(ambiguous)} case-ambiguous key group(s) — exact-match only")

    restored = 0
    for kk in shared_l - ambiguous:
        pk, dk = pub_l[kk][0], dl_l[kk][0]
        old = mp[pk].get("available_at")
        if old:
            md[dk]["available_at"] = old
            restored += 1
    # stats-61: renamed records carry their history onto the fresh key too.
    for pk, dk in renamed:
        old = mp[pk].get("available_at")
        if old:
            md[dk]["available_at"] = old
            restored += 1

    # stats-62: no-catalog census records (OpenRouter retired the entry but
    # the row still has fresh cells) adopt the pub record's STATIC facts so
    # history is not erased — while every time-varying measurement the fresh
    # run did not re-derive is dropped, never carried forward (approved
    # honest-gap policy). A fresh non-empty field always wins over the
    # carried one (e.g. AA re-attached today's list price to a no-catalog
    # row). Marks or_catalog_retired so the UI/report can show why the OR
    # fields went dark.
    pub_lower = {}
    for k in mp:
        pub_lower.setdefault(k.lower(), k)
    renamed_src = {dk: pk for pk, dk in renamed}
    adopted = 0
    for dk, fresh in md.items():
        if fresh.get("match") != "no-catalog":
            continue
        pk = renamed_src.get(dk) or pub_lower.get(dk.lower())
        if not pk:
            continue
        old = mp.get(pk) or {}
        if not isinstance(old, dict) or not old:
            continue
        base = dict(old)
        for f in ("aa_ttft_seconds", "pricing_aa_usd_per_1m",
                  "pricing_usd_per_1m", "price_source", "no_bench_coverage",
                  # stats-64: successor_pending is a CURRENT-evaluation flag
                  # from the scraper's AA-deprecation branch, never a static
                  # fact — carrying it forward can contradict a freshly
                  # re-derived stale/superseded flag on the same record.
                  "successor_pending"):
            base.pop(f, None)
        for fk, fv in fresh.items():
            if fv is None or (isinstance(fv, list) and not fv):
                continue
            base[fk] = fv
        base["match"] = "no-catalog"
        base["or_catalog_retired"] = True
        md[dk] = base
        adopted += 1
    if adopted:
        print(f"stats-62: {adopted} no-catalog record(s) adopted pub history "
              f"(static facts kept; stale price/ttft dropped)")
    priced_idx = _priced_listing_index() if pub_only else {}
    # stats-78: names that still carry a LIVE unified row in the fresh doc.
    # The catalog retirement wave (AA/OR dropping records overnight) can
    # retire a record while benchmark sources keep scoring the model —
    # stamping registry-only no_bench_coverage on such a record trips the
    # cells-vs-registry guard (stats-62). Those adopt the no-catalog shape
    # instead (static facts kept, stale time-varying measurements dropped,
    # or_catalog_retired marks why the OR fields went dark).
    fresh_row_names = {r.get("name") for t in ("unified_closed", "unified_open")
                       for r in dl.get(t, [])}
    n_kept = 0
    for k in pub_only:
        rec = mp[k]
        evidence = _listed_evidence(rec, k, priced_idx)
        if k in fresh_row_names:
            for f in ("aa_ttft_seconds", "pricing_aa_usd_per_1m",
                      "pricing_usd_per_1m", "price_source", "no_bench_coverage",
                      "successor_pending"):
                rec.pop(f, None)
            rec["match"] = "no-catalog"
            rec["or_catalog_retired"] = True
            md[k] = rec
            n_kept += 1
            print(f"  KEEP {k}: catalog record gone upstream, but the row is "
                  f"still live"
                  + (f" and priced somewhere — no-catalog adoption:" if evidence
                     else " — no-catalog adoption (honest gaps):"))
            if evidence:
                print(f"    {evidence}")
        elif evidence:
            rec["no_bench_coverage"] = True
            md[k] = rec
            n_kept += 1
            print(f"  KEEP {k}: cells gone from every fresh source, but still "
                  f"priced somewhere — kept as no_bench_coverage registry row:")
            print(f"    {evidence}")
        else:
            print(f"  DROP {k}: cells gone from every fresh source and no priced "
                  f"listing anywhere — archiving:")
            print(f"    or_id={rec.get('or_id')} pricing={rec.get('pricing_usd_per_1m')} "
                  f"available_at={json.dumps(rec.get('available_at'))}")
    dl["models_meta"] = md

    # stats-61: re-point superseded_by chains that still name a pre-rename
    # variant. Identity = normKey; rewrite only when the target is NOT a
    # live unified row (the contract test resolves against rows) and the
    # normKey match is unique. Registry rows (kept above) are left alone
    # when no fresh twin exists — the monitor still sees them.
    # stats-70: fold rows that are one model under two spellings before the
    # chain rewrite, so superseded_by targets resolve against the final rows.
    merge_duplicate_rows(dl)

    row_names = {r.get("name") for r in dl.get("unified_closed", [])}
    row_names |= {r.get("name") for r in dl.get("unified_open", [])}
    row_nk = {}
    row_t = {}
    for nm in row_names:
        nk = _norm_key(nm)
        if nk:
            row_nk.setdefault(nk, []).append(nm)
        tk = _tsort(nm)
        if tk:
            row_t.setdefault(tk, []).append(nm)
    rewrites = 0
    cleared = 0
    for k, rec in md.items():
        tgt = rec.get("superseded_by")
        if not tgt or tgt in row_names:
            continue
        nk = _norm_key(tgt)
        cands = row_nk.get(nk) if nk else None
        if cands and len(cands) == 1:
            print(f"  CHAIN {k}: superseded_by {tgt} -> {cands[0]} (rename drift)")
            rec["superseded_by"] = cands[0]
            rewrites += 1
            continue
        tcands = row_t.get(_tsort(tgt)) if tgt else None
        if tcands and len(tcands) == 1 and tcands[0] != tgt:
            print(f"  CHAIN {k}: superseded_by {tgt} -> {tcands[0]} (word-order drift)")
            rec["superseded_by"] = tcands[0]
            rewrites += 1
            continue
        # stats-102 (2026-12-19): a pointer whose target is neither a live
        # row nor a rename/word-order twin is a dangling claim — the
        # successor row was archived upstream (cells gone from every fresh
        # source, no priced listing). The contract test resolves
        # superseded_by against live rows; ship the cleared chain with a
        # log line instead of a link to a model that no longer renders.
        del rec["superseded_by"]
        cleared += 1
        print(f"  CHAIN {k}: superseded_by {tgt} cleared — successor row "
              f"archived upstream (cells gone, no priced listing)")
    if rewrites:
        print(f"superseded_by chains re-pointed: {rewrites}")
    if cleared:
        print(f"superseded_by chains cleared (successor archived upstream): {cleared}")

    # stats-78: meta-only formatting-variant fold, LAST pass before the
    # writes. The row-bearing forks were already folded inside
    # merge_duplicate_rows (phase 1.5, with full meta visibility); this pass
    # catches meta-only census records — the same model admitted twice under
    # formatting-only spellings (OR catalog: display name + id-derived name,
    # "Qwen2.5 Coder 32B Instruct" vs "Qwen2.5-Coder-32B-Instruct", same
    # or_id, 2026-11-12). Identity = or_id, never name shape (stats-74
    # discipline): fold only when every member carrying an or_id agrees; a
    # group with conflicting or NO or_id is left unfolded with a warning.
    # Canonical key = the name already shipped in pub (history wins), else
    # sorted-first (deterministic). Folded members only fill fields the
    # canonical record lacks — never overwrite. Every fold is printed
    # (leak contract).
    nk_groups = {}
    for k in md:
        nk_groups.setdefault(_norm_key(k), []).append(k)
    folded = 0
    for nk_, ks in sorted(nk_groups.items()):
        if not nk_ or len(ks) < 2:
            continue
        orks = {_norm_key(md[k].get("or_id")) for k in ks if md[k].get("or_id")}
        if not orks or len(orks) > 1:
            print(f"  WARNING: formatting-collision group left unfolded "
                  f"(missing/conflicting or_id {sorted(orks)}): {sorted(ks)}")
            continue
        canon = next((k for k in ks if k in mp), sorted(ks)[0])
        base = dict(md[canon])
        for k in ks:
            if k == canon:
                continue
            for fk, fv in md[k].items():
                if fv is None or (isinstance(fv, list) and not fv):
                    continue
                # stats-78: control/triage fields describe the ABSORBED
                # record's own state — a registry-kept variant's
                # no_bench_coverage must never bless the keeper (live rows
                # flagged no_bench_coverage trip the stats-62 guard), and
                # match/or_catalog_retired/superseded_by describe the
                # variant's own catalog fate or chain, not the keeper's.
                if fk in ("no_bench_coverage", "match", "or_catalog_retired",
                          "superseded_by"):
                    continue
                if fk not in base:
                    base[fk] = fv
            del md[k]
            folded += 1
        md[canon] = base
    if folded:
        print(f"stats-78: {folded} meta-only formatting-variant record(s) folded "
              f"(identity = or_id normKey; canon = shipped name)")

    # stats-87: card_models retention — the section is scraper-derived, so a
    # fresh doc carries it verbatim; but a failed OR catalog fetch on the
    # fresh run must not silently erase the shipped census (same KEEP
    # philosophy as stats-77's benchmark carry).
    if not dl.get("card_models") and pub.get("card_models"):
        dl["card_models"] = pub["card_models"]
        print(f"stats-87 KEEP card_models: fresh doc lacks the section, carried "
              f"{len(pub['card_models'])} row(s) from the shipped doc")

    # stats-102b (2026-12-19): re-derive num_benchmarks/cl over the FINAL
    # avg basis for every row. The scraper bakes cl as cov/len(avg_set) at
    # scrape time; when a carried benchmark (stats-77/102) restores the
    # column, the baked values sit on the shrunken outage basis and the
    # client-mirror parity (cl = nb * 100/len over the shipped 8-core)
    # breaks. The client derives coverage from the shipped cells —
    # re-deriving the same way over the final avg list makes the contract
    # hold by construction (n/8*100 values are binary-exact, so the
    # store's toBe parity holds).
    _avg = dl.get("avg_benchmarks") or []
    if _avg:
        _shifted = 0
        for _t in ("unified_closed", "unified_open"):
            for _r in dl.get(_t) or []:
                _cov = sum(1 for _b in _avg if _r.get(_b) is not None)
                _cl = round(_cov / len(_avg) * 100, 1)
                if _r.get("num_benchmarks") != _cov or _r.get("cl") != _cl:
                    _shifted += 1
                _r["num_benchmarks"] = _cov
                _r["cl"] = _cl
        if _shifted:
            print(f"stats-102b: num_benchmarks/cl re-derived over the "
                  f"{len(_avg)}-bench avg basis: {_shifted} row(s) shifted")

    for path, obj in ((PUB, dl), (DL, dl)):
        with open(path, "w") as f:
            json.dump(obj, f, indent=2, ensure_ascii=False)
        print(f"wrote {path}")

    avail = sum(1 for v in md.values() if v.get("available_at"))
    aa = sum(1 for v in md.values() if v.get("pricing_aa_usd_per_1m"))
    orp = sum(1 for v in md.values() if (v.get("pricing_usd_per_1m") or {}).get("input") is not None)
    ttft = sum(1 for v in md.values() if v.get("aa_ttft_seconds") is not None)
    print(f"available_at restored on shared keys: {restored} (total records with sellers: {avail})")
    print(f"AA-priced: {aa} | OR-priced: {orp} | AA ttft stored: {ttft} | "
          f"meta total: {len(md)} (kept no-coverage registry rows: {n_kept})")
    print(f"timestamp: {dl.get('timestamp')} (was {pub.get('timestamp')})")


if __name__ == "__main__":
    main()
