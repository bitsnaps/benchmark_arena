#!/usr/bin/env python3
# stats-93 B+C: adopt the census growth onto the shipped public doc — the
# PR-shipping twin of the daily refresh for exactly this section, so
# production carries new census rows the moment a change lands (the daily
# refresh owns them from the next run on).
#
# stats-98 (2026-11-29, Ibrahim approved): the MaxxBench column halves of
# this script (parts 1-2 of the former bake_maxxbench.py) were REMOVED with
# the whole benchmark — scraper station, guard lane, UI column, doc stamps
# and all shipped cells. What remains here is the independent census lane:
#
# Census additions (stats-93 B+C): :free-only OR listings now census-
# eligible (ERNIE-5.5-Flash-Preview class) + the curated HF-only lane
# (LongCat-2.5, Nex-N2.5-Max, Arete-27B, ...). Only rows NOT already in
# the shipped census are appended — existing census rows (including
# their baked vendor_scores fields) are never rebuilt or touched here;
# removals/dedup stay the daily refresh's honest business.
#
# RED LINES: no Score/rank/avg-set math is recomputed; ranked rows and the
# benchmarks lists are never touched. ADDITIVE ONLY. Dry-run by default —
# --apply writes.
import json
import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "scripts"))
import bench_scraper as bs  # noqa: E402

DOC = os.path.join(REPO, "public", "benchmark_results.json")


def main():
    apply = "--apply" in sys.argv
    doc = json.load(open(DOC))
    print(f"doc: {doc.get('timestamp')} | benchmarks={len(doc.get('benchmarks') or [])} "
          f"| card={len(doc.get('card_models') or [])}")

    # ── census additions (stats-93 B+C) — additive only ──────────────────
    census = doc.get("card_models") or []
    have = {bs.normalize_model_name(r.get("name") or "") for r in census}
    or_models = bs.fetch_openrouter_models(force=True)
    if not or_models:
        print("FAIL: OpenRouter catalog unavailable — census step aborted")
        return 1
    fresh, fresh_meta = bs.collect_card_models(
        doc["unified_closed"] + doc["unified_open"], doc["benchmarks"],
        or_models=or_models)
    added = []
    for r in fresh:
        norm = bs.normalize_model_name(r.get("name") or "")
        if norm in have:
            continue  # already shipped — existing row stays untouched
        census.append(r)
        have.add(norm)
        added.append(r["name"])
        m = fresh_meta.get(r["name"])
        if m:
            doc.setdefault("models_meta", {}).setdefault(r["name"], m)
    print(f"census: +{len(added)} row(s) {added}")
    print(f"census size: {len(census)}")
    doc["card_models"] = census

    if not apply:
        print(f"\ndry-run only ({len(added)} census additions) — rerun with --apply")
        return 0
    with open(DOC, "w") as f:
        json.dump(doc, f, indent=2, ensure_ascii=False)
    print(f"\napplied -> {DOC}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
