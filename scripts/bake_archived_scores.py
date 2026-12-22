#!/usr/bin/env python3
"""stats-104: archive last-known benchmark scores for models a source removed.

Ibrahim's feature (2026-12-22): sources like ArtificialAnalysis drop old
models from their leaderboard tables; until now the doc just lost the cell
and the UI linked out to the model's own page (stats-49 archive_links).
This bake keeps the last SHIPPED score instead of presenting a bare gap:

    models_meta[name].archived_scores[<benchmark>] = {"value": <num>,
                                                      "last_seen": "<doc ts>"}

Design (approved on 2026-12-22):
  * Derived ENTIRELY from git history of public/benchmark_results.json —
    newest-shipped non-null cell per (row name, benchmark) wins. No
    incremental state, fully idempotent, converges on re-runs, and survives
    merge_full_scrape_into_public.py's fresh-cells adoption by construction
    (it re-derives everything after every merge, like the other bakes).
  * Presentation stays honest: the UI renders the value DIMMED with a
    "last seen" stamp + the verified stats-49 link. The value lives ONLY in
    models_meta — never in row cells — so Score, CL, num_benchmarks, the
    value lens and every guard/verify floor keep ignoring it (zero math
    changes, proven by the unit contract).
  * Source-up guard: if a benchmark's fresh coverage collapses (< 25% of its
    newest shipped coverage) the nulls are an OUTAGE, not removals — the
    bench is skipped this run (the stats-77 KEEP path owns outages).
  * Re-listed cells clean their archived entry automatically (full rebuild).

Usage:
    python3 scripts/bake_archived_scores.py             # dry-run report
    python3 scripts/bake_archived_scores.py --apply     # write the doc
    python3 scripts/bake_archived_scores.py --max-commits 200
"""
import argparse
import json
import subprocess
import sys
import os

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DOC_PATH = os.path.join(REPO, "public", "benchmark_results.json")

ROW_KEYS = ("unified_closed", "unified_open")
OUTAGE_FLOOR = 0.25  # fresh coverage >= 25% of newest shipped coverage = source up


def sh(*args):
    return subprocess.run(args, capture_output=True, check=True).stdout


def load_doc(path=DOC_PATH):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def doc_commits(max_commits):
    """Shipped-doc commits, newest first."""
    out = sh("git", "log", "--format=%H", "-n", str(max_commits), "--",
             "public/benchmark_results.json")
    return [line for line in out.decode().splitlines() if line.strip()]


def extract_nonnull(doc):
    """{(name, bench): value} for every non-null benchmark cell in a doc."""
    cells = {}
    benches = doc.get("benchmarks") or []
    for rk in ROW_KEYS:
        for row in doc.get(rk) or []:
            name = row.get("name")
            if not name:
                continue
            for b in benches:
                v = row.get(b)
                if v is not None:
                    cells[(name, b)] = v
    return cells


def build_history(max_commits, want_keys):
    """Newest-shipped value per wanted (name, bench). Walks newest -> oldest
    and records the FIRST (i.e. newest) non-null cell seen for each key."""
    last_seen = {}  # (name, bench) -> {"value", "last_seen"}
    newest_cov = {}  # bench -> non-null cell count in the newest shipped doc
    commits = doc_commits(max_commits)
    scanned = 0
    for sha in commits:
        try:
            raw = sh("git", "show", f"{sha}:public/benchmark_results.json")
            doc = json.loads(raw.decode("utf-8", "replace"))
        except Exception as e:  # noqa: BLE001 — a torn historical blob must not kill the walk
            print(f"  [archive-hist] skip {sha[:10]}: {e}")
            continue
        scanned += 1
        cells = extract_nonnull(doc)
        if scanned == 1:
            for b in (doc.get("benchmarks") or []):
                newest_cov[b] = sum(1 for (n, bb) in cells if bb == b)
        ts = doc.get("timestamp") or sha[:10]
        for key, v in cells.items():
            if key in want_keys and key not in last_seen:
                last_seen[key] = {"value": v, "last_seen": ts}
        if want_keys and all(k in last_seen for k in want_keys):
            break  # every currently-null wanted key has its newest value
    return last_seen, newest_cov, scanned


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="write the doc (default: dry run)")
    ap.add_argument("--max-commits", type=int, default=400)
    args = ap.parse_args()

    doc = load_doc()
    benches = doc.get("benchmarks") or []
    rows = [r for rk in ROW_KEYS for r in (doc.get(rk) or [])]
    meta = doc.get("models_meta") or {}

    # Currently-null (row, bench) pairs are the archiving targets.
    want = set()
    fresh_cov = {}
    for b in benches:
        cov = 0
        for r in rows:
            if r.get(b) is not None:
                cov += 1
            else:
                want.add((r["name"], b))
        fresh_cov[b] = cov

    hist, newest_cov, scanned = build_history(args.max_commits, want)
    print(f"[archived-scores] scanned {scanned} shipped doc commit(s) "
          f"(cap {args.max_commits}); rows={len(rows)} meta={len(meta)}")

    add, remove, skipped_outage = {}, set(), []
    for b in benches:
        base = newest_cov.get(b, 0)
        if base <= 0:
            continue
        if fresh_cov[b] < OUTAGE_FLOOR * base:
            skipped_outage.append(b)
    if skipped_outage:
        print(f"[archived-scores] OUTAGE-GUARD skip (coverage collapsed, stats-77 "
              f"owns outages): {skipped_outage}")

    # Compute the full desired archive per row name, then diff against the doc.
    desired = {}  # name -> {bench: {"value", "last_seen"}}
    for r in rows:
        name = r["name"]
        if name not in meta:
            continue  # metaFor join is exact-name; no record -> nowhere to attach
        entry = {}
        for b in benches:
            if b in skipped_outage:
                continue
            if r.get(b) is not None:
                continue  # live cell — never archived alongside it
            h = hist.get((name, b))
            if h:
                entry[b] = {"value": h["value"], "last_seen": h["last_seen"]}
        if entry:
            desired[name] = entry

    # Diff: additions / value-or-stamp changes / removals (cell back live).
    changed = 0
    for name, entry in desired.items():
        old = meta[name].get("archived_scores") or {}
        if old != entry:
            add[name] = {"new": entry, "old": old}
            changed += 1
    for name, rec in meta.items():
        old = rec.get("archived_scores")
        if old and name not in desired:
            remove.add(name)
            changed += 1

    per_bench = {}
    for name, e in desired.items():
        for b in e:
            per_bench[b] = per_bench.get(b, 0) + 1
    total_entries = sum(len(e) for e in desired.values())
    print(f"[archived-scores] archive: {len(desired)} model(s), {total_entries} "
          f"entry(ies): " + ", ".join(f"{b}={n}" for b, n in sorted(per_bench.items())))
    print(f"[archived-scores] vs current doc: {changed} record(s) to update, "
          f"{len(remove)} to clear")
    for name, d in list(add.items())[:8]:
        olds = list((d["old"] or {}).keys())
        print(f"  + {name}: " + ", ".join(
            f"{b}={e['value']} (last seen {e['last_seen']})"
            for b, e in d["new"].items())
            + (f"  [was: {','.join(olds)}]" if olds else ""))
    for name in list(remove)[:8]:
        print(f"  - {name}: cells back live, archive cleared")
    print(f"[archived-scores] summary add_or_change={changed} clear={len(remove)} "
          f"total={total_entries}")

    if not args.apply:
        print("[archived-scores] DRY RUN — nothing written (use --apply)")
        return 0

    for name in remove:
        meta[name].pop("archived_scores", None)
    for name, d in add.items():
        meta[name]["archived_scores"] = d["new"]
    doc["models_meta"] = meta
    with open(DOC_PATH, "w", encoding="utf-8") as f:
        json.dump(doc, f, indent=2, ensure_ascii=False)
    print(f"[archived-scores] APPLIED -> {DOC_PATH} "
          f"(doc timestamp untouched: {doc.get('timestamp')})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
