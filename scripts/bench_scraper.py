#!/usr/bin/env python3
"""
LLM Benchmark Aggregator v1.3
Scrapes 11 major LLM benchmark leaderboards using agent-browser (headless Chrome)
and web-reader, then synthesizes a unified comparison table with overall average scores.
Additionally enriches every unified model with catalog metadata from OpenRouter's
public API (params, active params, modalities, context, pricing, reasoning config)
so models can later be compared side-by-side in depth.

Usage: python3 bench_scraper.py            # full fresh scrape + metadata
       python3 bench_scraper.py --meta-only  # refresh metadata on last saved results

Benchmarks covered:
  1. Artificial Analysis  - https://artificialanalysis.ai/leaderboards/models
  2. BenchLM.ai           - https://benchlm.ai/
  3. Arena.ai Text        - https://arena.ai/leaderboard/chat/text
       (primary since 2026-11-02: the official leaderboard dataset
       lmarena-ai/leaderboard-dataset on HuggingFace, CC-BY-4.0 — same
       style-controlled ratings the site renders, no Cloudflare wall)
  4. SimpleBench.com      - https://simple-bench.com/
  5. ARC-AGI-2           - https://arcprize.org/leaderboard (ARC-AGI-2 scores)
  6. Design Arena         - https://www.designarena.ai/leaderboard
  7. DeepSWE              - https://deepswe.datacurve.ai/
  8. VendingBench 2       - https://andonlabs.com/evals/vending-bench-2
  9. SWE-Marathon         - https://swe-marathon.org/
 10. FrontierSWE          - https://frontierswe.com/
 11. CyberGem             - https://www.cybergym.io/cybergym/
"""

import subprocess
import re
import json
import sys
import time
import os
import shutil
import urllib.request
import urllib.error
import urllib.parse
from collections import defaultdict
from datetime import date, datetime, timezone

# ── Configuration ──────────────────────────────────────────────────────────
TMP_DIR = "/tmp"
# Paths derive from the repo location; the download/ snapshot area defaults to
# a sibling of the repo (override with BENCH_DOWNLOAD_DIR).
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PUBLIC_DIR = os.path.join(REPO_ROOT, "public")
DOWNLOAD_DIR = os.environ.get("BENCH_DOWNLOAD_DIR") or os.path.join(os.path.dirname(REPO_ROOT), "download")
BENCHMARKS = {
    "Artificial Analysis": {
        "url": "https://artificialanalysis.ai/leaderboards/models",
        # stats-83 (2026-11-16): AA's page got heavier — at 4000ms the
        # agent-browser eval caught only 48 mounted rows and a partially
        # streamed flight payload (rows 202->48, priced models ->0,
        # guard correctly refused). 12000ms renders the full 202-row
        # table and the complete model-record stream (probe-verified:
        # 202 rows, ~290 records carrying price1m*/timeToFirstToken).
        "wait_after_load": 12000,
        "snapshot_depth": 5,
        "type": "general",
        "closed_url": "https://artificialanalysis.ai/leaderboards/models?weights=closed",
        "open_url": "https://artificialanalysis.ai/leaderboards/models?weights=open",
    },
    "BenchLM.ai": {
        "url": "https://benchlm.ai/",
        "wait_after_load": 5000,
        "snapshot_depth": 5,
        "type": "general",
    },
    "Arena.ai Text": {
        "url": "https://arena.ai/leaderboard/chat/text",
        "wait_after_load": 12000,
        "snapshot_depth": 6,
        "type": "general",
    },
    "SimpleBench.com": {
        "url": "https://simple-bench.com/",
        "wait_after_load": 8000,
        "snapshot_depth": 6,
        "type": "coding",
    },
    "ARC-AGI-2": {
        "url": "https://arcprize.org/leaderboard",
        "wait_after_load": 8000,
        "snapshot_depth": 8,
        "type": "reasoning",
    },
    "Design Arena": {
        "url": "https://www.designarena.ai/leaderboard",
        "type": "coding",
        "scale": "0-10",
    },
    "DeepSWE": {
        "url": "https://deepswe.datacurve.ai/",
        "type": "coding",
    },
    # stats-93: MaxxBench — unLAP's anti-memorization DeepSWE mutations;
    # fetched as BenchLM's public markdown mirror (plain HTTP, no browser)
    "MaxxBench": {
        "url": "https://benchlm.ai/benchmarks/maxxbench",
        "type": "coding",
    },
    "VendingBench": {
        "url": "https://andonlabs.com/evals/vending-bench-2",
        "type": "agentic",
    },
    "SWE-Marathon": {
        "url": "https://swe-marathon.org/",
        "type": "coding",
    },
    "FrontierSWE": {
        "url": "https://frontierswe.com/",
        "type": "coding",
    },
    "CyberGem": {
        "url": "https://www.cybergym.io/cybergym/",
        "type": "security",
    },
}

SNAPSHOT_MAX_CHARS = 120000  # Truncate snapshots to avoid overwhelming the parser (raised: deeper per-source tables)
TOP_N = 25  # Number of top models to extract per category (raised from 10 for coverage)
MIN_CL_PERCENT = 25  # Min CL% to qualify for unified ranking (≥2/8 core benchmarks)

# ── Known Sub-Benchmark Overlap ────────────────────────────────────────────
# Tracks overlapping sub-benchmarks between sites that could inflate the
# unified average. Each entry: (site_a, site_b, [shared sub-benchmarks],
#   est_weight_a, est_weight_b) where est_weight is the approximate fraction
# that shared sub-benchmarks contribute to each site's aggregate score.
OVERLAP_PAIRS = [
    {
        "sites": ("Artificial Analysis", "BenchLM.ai"),
        "shared": ["Terminal-Bench", "SciCode", "HLE", "GPQA"],
        "weight_a": 0.33,   # ~3/9 components in AA's Intelligence Index
        "weight_b": 0.10,   # ~3/30 weighted benchmarks in BenchLM
    },
]
# Threshold: if Pearson correlation between a pair's scores exceeds this,
# flag a warning (suggesting overlap may be distorting the average).
OVERLAP_CORRELATION_THRESHOLD = 0.90
OVERLAP_MIN_SAMPLES_FOR_FLAG = 5  # Don't flag with fewer shared models (unreliable r)


# ── Browser Helpers ────────────────────────────────────────────────────────
def run_browser(*args, timeout=60):
    """Run an agent-browser command and return stdout."""
    cmd = ["agent-browser"] + list(args)
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout
        )
        if result.returncode != 0 and result.stderr:
            print(f"  [WARN] browser stderr: {result.stderr[:200]}")
        return result.stdout
    except subprocess.TimeoutExpired:
        # Timeout is not fatal — the browser may still be in a usable state
        if args and args[0] == "close":
            return ""  # close timeout is harmless
        print(f"  [TIMEOUT] Browser command timed out: {args[:2]}")
        return ""
    except Exception as e:
        print(f"  [ERROR] {e}")
        return ""


def load_and_snapshot(url, wait_ms=4000, depth=5):
    """Open a URL, wait for it to render, and return an accessibility snapshot."""
    run_browser("close", timeout=5)
    time.sleep(0.5)

    print(f"  Opening: {url}")
    run_browser("open", url, timeout=45)
    time.sleep(1)

    # Use 'load' instead of 'networkidle' — many sites never reach networkidle
    print(f"  Waiting for load event...")
    run_browser("wait", "--load", "load", timeout=30)
    time.sleep(1)

    print(f"  Additional wait: {wait_ms}ms")
    time.sleep(wait_ms / 1000)

    print(f"  Taking snapshot (depth={depth})...")
    snap = run_browser("snapshot", "-c", "-d", str(depth), timeout=30)

    if not snap or len(snap) < 100:
        print("  [WARN] Snapshot seems too short, retrying with longer wait...")
        time.sleep(3)
        snap = run_browser("snapshot", "-c", "-d", str(depth), timeout=30)

    run_browser("close", timeout=5)
    return snap[:SNAPSHOT_MAX_CHARS] if snap else ""


def load_and_eval(url, js_code, wait_ms=8000, timeouts=None):
    """
    Open a URL, wait for it to render, and evaluate JS to extract data.
    Returns parsed JSON or None.
    timeouts: dict with keys 'open', 'wait', 'eval', 'close' to override defaults.
    """
    t = {
        'open': 90,
        'wait': 60,
        'eval': 60,
        'close': 10,
    }
    if timeouts:
        t.update(timeouts)

    run_browser("close", timeout=t['close'])
    time.sleep(0.5)

    print(f"  Opening: {url}")
    run_browser("open", url, timeout=t['open'])
    time.sleep(1)

    print(f"  Waiting for load event...")
    run_browser("wait", "--load", "load", timeout=t['wait'])
    time.sleep(1)

    print(f"  Waiting {wait_ms}ms for JS rendering...")
    time.sleep(wait_ms / 1000)

    print(f"  Evaluating JavaScript...")
    raw = run_browser("eval", js_code, timeout=t['eval'])

    run_browser("close", timeout=t['close'])

    if not raw:
        return None
    # The output may have a checkmark line at the top from agent-browser
    # Also, agent-browser wraps eval results in outer quotes
    lines = raw.strip().split("\n")
    json_str = ""
    for line in lines:
        stripped = line.strip()
        # Strip outer quotes if present
        if stripped.startswith('"') and stripped.endswith('"'):
            stripped = stripped[1:-1]
        if stripped.startswith("[") or stripped.startswith("{"):
            json_str = stripped
            break
    if not json_str:
        for line in reversed(lines):
            stripped = line.strip()
            if stripped.startswith('"') and stripped.endswith('"'):
                stripped = stripped[1:-1]
            if stripped.startswith("[") or stripped.startswith("{"):
                json_str = stripped
                break
    if not json_str:
        return None

    try:
        # agent-browser eval returns the result as a JSON string wrapping the actual JSON.
        # e.g. '"[{\"name\":\"Claude\"},...]"' → parse once to get the string, parse again to get the array.
        parsed = json.loads(raw.strip())
        if isinstance(parsed, str):
            return json.loads(parsed)
        return parsed
    except json.JSONDecodeError as e:
        print(f"  [WARN] JSON parse error: {e}")
        print(f"  [WARN] Raw (first 200): {json_str[:200]}")
        return None


def load_and_eval_text(url, js_code, wait_ms=8000, timeouts=None):
    """
    Open a URL, wait for it to render, and evaluate JS to extract a string.
    Returns the raw string, or None on failure.
    Unlike load_and_eval, this returns the raw string (not parsed JSON).
    timeouts: dict with keys 'open', 'wait', 'eval', 'close' to override defaults.
    """
    t = {
        'open': 90,
        'wait': 60,
        'eval': 60,
        'close': 10,
    }
    if timeouts:
        t.update(timeouts)

    run_browser("close", timeout=t['close'])
    time.sleep(0.5)

    print(f"  Opening: {url}")
    run_browser("open", url, timeout=t['open'])
    time.sleep(1)

    print(f"  Waiting for load event...")
    run_browser("wait", "--load", "load", timeout=t['wait'])
    time.sleep(1)

    print(f"  Waiting {wait_ms}ms for JS rendering...")
    time.sleep(wait_ms / 1000)

    print(f"  Evaluating JavaScript...")
    raw = run_browser("eval", js_code, timeout=t['eval'])

    run_browser("close", timeout=t['close'])

    if not raw:
        return None
    # agent-browser wraps eval results in outer quotes for strings.
    # e.g. '"some text"' → parse once to get the actual string.
    # IMPORTANT: the raw output may contain literal newlines inside the JSON string,
    # so we must try parsing the FULL output before splitting by lines.
    cleaned = raw.strip()
    # Remove agent-browser status lines (lines starting with ✓)
    # But we need to be careful not to remove ✓ inside JSON strings.
    # Strategy 1: Try parsing the full cleaned output as JSON
    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, str):
            return parsed
    except json.JSONDecodeError:
        pass

    # Strategy 2: Join all non-status lines and try parsing
    lines = cleaned.split("\n")
    non_status = []
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("✓") or not stripped:
            continue
        non_status.append(stripped)
    joined = "\n".join(non_status)
    try:
        parsed = json.loads(joined)
        if isinstance(parsed, str):
            return parsed
    except json.JSONDecodeError:
        pass

    # Strategy 3: Try each line individually (for single-line JSON)
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("✓") or not stripped:
            continue
        try:
            parsed = json.loads(stripped)
            if isinstance(parsed, str):
                return parsed
        except json.JSONDecodeError:
            pass

    return None


# ── Universal cell-table parser ───────────────────────────────────────────
def parse_cell_table(snap, model_col, score_col, skip_header=True, score_pct=True):
    """
    Parse an accessibility-tree snapshot containing a <table> with cell elements.

    Args:
        snap:          The snapshot text (one line per accessibility node).
        model_col:     0-based column index for the model name.
        score_col:     0-based column index for the score.
        skip_header:   Whether to skip the first row (column headers).
        score_pct:     If True, strip trailing '%' from score strings.
    """
    models = []
    lines = snap.split("\n")
    current_row_cells = []
    row_started = False

    for line in lines:
        stripped = line.strip()
        # Detect start of a new row
        if stripped.startswith("- row"):
            # Process previous row
            if row_started and len(current_row_cells) >= max(model_col, score_col) + 1:
                name = current_row_cells[model_col]
                score_str = current_row_cells[score_col]
                # Parse score
                if score_pct:
                    # '95.0%, $1.12/task' → '95.0' (percentage before first %)
                    score_str = score_str.split('%')[0].strip()
                try:
                    score = float(score_str)
                    if 0 < score <= 100 and name and not name.startswith('-'):
                        models.append((name, score))
                except (ValueError, IndexError):
                    pass
            current_row_cells = []
            row_started = True
            continue

        # Collect cell text within current row
        if row_started:
            cell_match = re.search(r'cell "([^"]+)"', stripped)
            if cell_match:
                current_row_cells.append(cell_match.group(1))
            # Stop collecting if we hit a non-row, non-cell element at same level
            elif stripped.startswith("- ") and not stripped.startswith("- row"):
                # New element at same level — row is done
                if current_row_cells:
                    pass  # Don't reset yet, some tables nest elements

    # Process last row
    if row_started and len(current_row_cells) >= max(model_col, score_col) + 1:
        name = current_row_cells[model_col]
        score_str = current_row_cells[score_col]
        if score_pct:
            score_str = score_str.replace('%', '')
        try:
            score = float(score_str)
            if 0 < score <= 100 and name and not name.startswith('-'):
                models.append((name, score))
        except (ValueError, IndexError):
            pass

    if skip_header and models:
        first = models[0][0]
        # Heuristic: if first entry looks like a header, drop it
        if first.lower() in ('model', 'ai system', 'name', 'rank', 'score'):
            models = models[1:]

    return models


# ── Site-specific parsers ─────────────────────────────────────────────────

def scrape_artificial_analysis():
    """
    AA uses a virtual table — data is in the DOM but not in the a11y tree.
    The ?weights= query param no longer works, so we load all models
    and classify them ourselves.
    JS eval: col 0 = model name, col 3 = intelligence score.

    stats-19: the SAME page load also mines the Next.js flight payload
    embedded in <script> tags for per-model AA list prices. The visible
    Price column shows only a blended "Cost per Task" number, while the
    payload carries price1mInputTokens / price1mOutputTokens /
    cacheHitPrice per model record — the labs' own list prices, no routing
    margin. They ride the module stash + AA_PRICING_CACHE into
    apply_aa_pricing() (models_meta), and the full payloads also carry
    medianTimeToFirstTokenSeconds (per-model latency — stats-24 layer).

    stats-28 (2026-09-09): AA reordered the flight payload — model records
    now open with "slug":"…","shortName":"…" and the display name moved
    from "name" to "shortName"; the old name→shortName→slug anchor matched
    nothing, which darkened BOTH the pricing and the TTFT layers.

    stats-73 (2026-11-06): AA renamed the latency field —
    medianTimeToFirstTokenSeconds is now timeToFirstToken (same unit:
    seconds; timeToFirstAnswerToken mirrors it, outputSpeed sits nearby).
    Prices kept their keys, so only the TTFT layer went dark (guard:
    coverage 65 -> 0, Hy4 refresh blocked). Grab the new key first, keep
    the old one as fallback in case the payload reverts.
    """
    url = "https://artificialanalysis.ai/leaderboards/models"
    print(f"  Scraping all models via JS eval (table + flight-payload pricing)...")
    # AA table: Intelligence Index column resolved from the header row.
    # stats-83 (2026-11-16): AA reordered the table — Intelligence moved to
    # column 1 (header now ["", "Intelligence", "Price", "Speed", "Latency",
    # "Features", ""]); the old c[3] slot holds Speed (tok/s), which both
    # starved the model list (rows with non-numeric speed were dropped:
    # 202 -> 48) and poisoned the survivors' scores with speed values.
    # Header-derived index with fallback to 1. The index is ~1-63 range,
    # rescaled later via _benchmark_scale. Fetch up to 300 rows.
    #
    # Flight-payload mining: model records look like
    #   "slug":"glm-4-5v","shortName":"GLM-4.5V (Non-reasoning)",
    #   ...,"price1mInputTokens":0.6,"price1mOutputTokens":1.8,"cacheHitPrice":…
    # anchored on the slug→shortName adjacency unique to model records
    # (stats-28 layout; shortName IS the display name the table uses).
    # The forward scan stops at the NEXT record boundary ("slug":,
    # "shortName":, "name":" or the stats-83 "{\"id\":" opener) so a
    # record without price keys can never steal its neighbour's numbers.
    # Duplicate arrays in the payload dedupe by name — first valued record
    # wins, conflicts counted.
    js = r"""(function(){
  var scoreCol = 1;
  var ths = document.querySelectorAll('table thead tr th, table thead tr td');
  for (var h = 0; h < ths.length; h++) {
    if ((ths[h].textContent || '').toLowerCase().indexOf('intelligence') >= 0) { scoreCol = h; break; }
  }
  var models = Array.from(document.querySelectorAll('table tbody tr')).slice(0,300).map(function(tr){
    var c = tr.querySelectorAll('td');
    return {name: c[0] ? c[0].textContent.trim() : '', score: c[scoreCol] ? c[scoreCol].textContent.trim().replace('*','') : ''};
  });
  var parts = [];
  var scripts = document.querySelectorAll('script');
  for (var i = 0; i < scripts.length; i++) {
    var t = scripts[i].textContent || '';
    if (t.length >= 10) parts.push(t);
  }
  var s = parts.join('\n');
  // stats-73: the latency key was renamed — timeToFirstToken (seconds) is
  // the new medianTimeToFirstTokenSeconds; grabbed with fallback below.
  var pricing = {}, slugs = {}, deprecation = {}, payloadModels = [], conflicts = 0;
  // stats-35: AA inserted a 'name' field between slug and shortName in the
  // 2026-09-13 payload (breaks the old slug->shortName adjacency). Anchor
  // on the full slug->name->shortName record shape, falling back to the
  // older two-field shape when the payload reverts. The same records carry
  // a per-model 'deprecated' flag (+ deprecatedTo on detail pages) —
  // vendor ground truth for the older-model ladder.
  // stats-83 (2026-11-16): model records now nest the slug inside a
  // 'release' object and open with an id field —
  //   {"id":"…","release":{"slug":"claude-fable-5-2","name":"Claude Fable 5.2"},
  //    "name":"Claude Fable 5.2 (Medium, Default Fallback)",
  //    "shortName":"Claude Fable 5.2 (medium)","suffix":"…",
  //    "deprecated":false,…,"intelligenceIndex":56.4,…,"price1mInputTokens":…}
  // The flat anchors now match only provider/chatbot entities, which
  // starved payloadModels/pricing (0 priced records) while the slugs map
  // filled with 540 non-model entities. Anchor the release shape first;
  // keep the flat shapes as fallback (provider entities + any reverts).
  // The record window grows to 6500 chars — the per-model scores dict now
  // sits between intelligenceIndex and the price keys.
  var reRel = /\\"release\\":{\\"slug\\":\\"([^"\\]*)\\",\\"name\\":\\"([^"\\]{2,150})\\"},\\"name\\":\\"([^"\\]{2,150})\\",\\"shortName\\":\\"([^"\\]{2,150})\\"/g;
  var reNew = /\\"slug\\":\\"([^"\\]*)\\",\\"name\\":\\"([^"\\]{2,150})\\",\\"shortName\\":\\"([^"\\]{2,150})\\"/g;
  var reOld = /\\"slug\\":\\"([^"\\]*)\\",\\"shortName\\":\\"([^"\\]{2,150})\\"/g;
  var re, keyIdx, nameIdx, baseIdx;
  if (reRel.test(s)) { re = reRel; keyIdx = 4; nameIdx = 3; baseIdx = 2; }
  else if (reNew.test(s)) { re = reNew; keyIdx = 3; nameIdx = 2; }
  else { re = reOld; keyIdx = 2; nameIdx = keyIdx; }
  re.lastIndex = 0;
  var m;
  while ((m = re.exec(s)) !== null) {
    var slug = m[1];
    var name = m[keyIdx];
    var recName = m[nameIdx];
    slugs[name] = slug;
    if (baseIdx !== undefined) {
      var baseNm = m[baseIdx];
      if (baseNm && baseNm.length >= 3 && !slugs[baseNm]) slugs[baseNm] = slug;
    }
    var seg = s.slice(m.index + m[0].length, m.index + m[0].length + 6500);
    var stopA = seg.indexOf('\\"slug\\":');
    var stopB = seg.indexOf('\\"shortName\\":');
    var stopC = seg.indexOf('\\"name\\":\\"');
    var stopD = seg.indexOf('{\\"id\\":');
    var stops = [stopA, stopB, stopC].filter(function(x){ return x >= 0; });
    if (stops.length) seg = seg.slice(0, Math.min.apply(null, stops));
    var grab = function(key) {
      var needle = '\\"' + key + '\\":';
      var at = seg.indexOf(needle);
      if (at === -1) return null;
      var rest = seg.slice(at + needle.length);
      var mm = rest.match(/^-?[0-9][0-9.eE+]*/);
      if (!mm) return null;
      var v = parseFloat(mm[0]);
      return isNaN(v) ? null : v;
    };
    var grabBool = function(key) {
      var needle = '\\"' + key + '\\":';
      var at = seg.indexOf(needle);
      if (at === -1) return null;
      var rest = seg.slice(at + needle.length);
      if (rest.lastIndexOf('true', 0) === 0) return 1;
      if (rest.lastIndexOf('false', 0) === 0) return 0;
      return null;
    };
    var grabStr = function(key) {
      var needle = '\\"' + key + '\\":\\"';
      var at = seg.indexOf(needle);
      if (at === -1) return null;
      var rest = seg.slice(at + needle.length);
      var end = rest.indexOf('\\"');
      return end === -1 ? null : rest.slice(0, end);
    };
    var dep = grabBool('deprecated');
    if (dep !== null && slug) {
      var prevDep = deprecation[slug];
      if (!prevDep) {
        deprecation[slug] = { deprecated: dep, deprecatedTo: grabStr('deprecatedTo') };
      } else if (dep === 1 && prevDep.deprecated !== 1) {
        deprecation[slug] = { deprecated: dep, deprecatedTo: grabStr('deprecatedTo') };
      }
    }
    var intel = grab('intelligenceIndex');
    if (intel !== null && recName && recName.length >= 3 && !/^\d+$/.test(recName)) {
      payloadModels.push({ name: recName, score: intel });
    }
    var inp = grab('price1mInputTokens');
    var outp = grab('price1mOutputTokens');
    if (inp === null && outp === null) continue;
    var prev = pricing[name];
    if (prev) {
      if (prev.input === inp && prev.output === outp) continue;
      conflicts++;
      if (prev.input !== null) continue;
    }
    var tt = grab('timeToFirstToken');
    if (tt === null) tt = grab('medianTimeToFirstTokenSeconds');
    pricing[name] = {
      input: inp, output: outp,
      cache_read: grab('cacheHitPrice'),
      ttft_seconds: tt
    };
  }
  // stats-62 (2026-10-18): AA retired deprecated models' rich records into a
  // stub-only census (slug->name->deprecated/releaseDate/creator — no price,
  // no ttft). The rich-record scan above never sees those, so the deprecation
  // census reported "0 flagged" while ~510 stubs carry flags (the 2026-10-18
  // TTFT 104->54 incident). Scan the stub shape separately: slug-keyed
  // deprecation entries (rich records keep precedence) + slug-map fill for
  // models that no longer have a rich record.
  var reStub = /\\"slug\\":\\"([^"\\]*)\\",\\"name\\":\\"([^"\\]{2,150})\\",\\"deprecated\\":(true|false)/g;
  var sm;
  while ((sm = reStub.exec(s)) !== null) {
    var stSlug = sm[1], stName = sm[2], stDep = sm[3] === 'true' ? 1 : 0;
    if (!deprecation[stSlug]) {
      var stTo = null;
      var stWin = s.slice(sm.index + sm[0].length, sm.index + sm[0].length + 700);
      var stStop = stWin.indexOf('\\"slug\\":');
      if (stStop >= 0) stWin = stWin.slice(0, stStop);
      var stAt = stWin.indexOf('\\"deprecatedTo\\":\\"');
      if (stAt >= 0) {
        var stRest = stWin.slice(stAt + 18);
        var stEnd = stRest.indexOf('\\"');
        if (stEnd >= 0) stTo = stRest.slice(0, stEnd);
      }
      deprecation[stSlug] = { deprecated: stDep, deprecatedTo: stTo, stub: 1 };
    }
    if (!slugs[stName]) slugs[stName] = stSlug;
  }
  return JSON.stringify({models: models, pricing: pricing, slugs: slugs,
                         deprecation: deprecation, payloadModels: payloadModels,
                         conflicts: conflicts});
})()"""
    # stats-28: the flight payload now streams late — at 8s the script tags
    # hold ~3KB (no model records); the full ~1.5MB payload lands by ~20s.
    # stats-68: the TABLE render is also late-variable on cold loads (83 vs
    # 274 rows observed across two loads on 2026-10-30) — wait past the
    # payload window so the virtual table has painted its rows; the payload
    # merge above covers any residual shortfall.
    data = load_and_eval(url, js, wait_ms=28000)
    models = []
    pricing = {}
    slugs = {}
    conflicts = 0
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except ValueError:
            data = None
    if isinstance(data, dict):
        models_raw = data.get("models") or []
        pricing = data.get("pricing") or {}
        slugs = data.get("slugs") or {}
        conflicts = int(data.get("conflicts") or 0)
        # stats-35: AA deprecation flags ride the same records; payload
        # records double as a models-list fallback when the table eval
        # comes back empty (upstream layout drift protection).
        payload_dep = data.get("deprecation") or {}
        payload_models = data.get("payloadModels") or []
        for item in models_raw:
            if not isinstance(item, dict):
                continue
            name = item.get("name", "")
            score_str = item.get("score", "")
            # Skip rank-only entries, empty names, or non-model rows
            if not name or len(name) < 3 or name.isdigit():
                continue
            if name == "No results.":
                continue
            try:
                score = float(score_str)
                if score > 0:
                    models.append((name, score))
            except (ValueError, TypeError):
                pass
        # stats-68 (2026-10-30): the visible table now virtualizes — it
        # rendered only 83 rows (was ~300 on 10-25) while the flight payload
        # carries intelligenceIndex for EVERY record. Payload records merge
        # into the table set (table wins on name conflicts) so leaderboard
        # depth tracks the data, not the viewport. The old <5 fallback stays
        # covered by the same merge.
        have = {n.lower() for n, _ in models}
        added = 0
        for item in payload_models or []:
            nm, sc = item.get("name"), item.get("score")
            if (not nm or len(nm) < 3 or nm.lower() in have
                    or not isinstance(sc, (int, float)) or sc <= 0):
                continue
            models.append((nm, float(sc)))
            have.add(nm.lower())
            added += 1
        if len(models_raw) < 5 and payload_models:
            print(f"    [WARN] table eval thin ({len(models_raw)} rows) — "
                  f"payload records used as the model list")
        if added:
            print(f"    [AA] +{added} payload-only models merged "
                  f"(table virtualized at {len(models_raw)} rows)")
        if pricing or slugs or payload_dep:
            global _AA_PRICING_LAST, _AA_SLUGS_LAST, _AA_DEPRECATED_LAST
            _AA_PRICING_LAST = pricing
            _AA_SLUGS_LAST = slugs
            _AA_DEPRECATED_LAST = payload_dep
            try:
                with open(AA_PRICING_CACHE, "w") as f:
                    json.dump({"mined_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                               "models": pricing, "slugs": slugs,
                               "deprecation": payload_dep}, f, ensure_ascii=False)
            except OSError as e:
                print(f"    [WARN] AA pricing cache write failed: {e}")
        if pricing:
            print(f"    Mined AA list prices for {len(pricing)} models")
            if conflicts:
                print(f"    [AA pricing] {conflicts} conflicting duplicate record(s) — first valued wins")
        else:
            print(f"    [WARN] No AA pricing records mined (payload layout changed?)")
        if slugs:
            print(f"    Captured {len(slugs)} AA model slugs (stats-34 modality ladder)")
        if payload_dep:
            n_dep = sum(1 for v in payload_dep.values() if v.get("deprecated") == 1)
            n_stub = sum(1 for v in payload_dep.values() if v.get("stub"))
            n_stub_dep = sum(1 for v in payload_dep.values()
                             if v.get("stub") and v.get("deprecated") == 1)
            print(f"    [AA deprecation] {len(payload_dep)} slugs, {n_dep} flagged "
                  f"deprecated (stats-35; {n_stub_dep} of them stub-census-only, "
                  f"stats-62)")
        print(f"    Extracted {len(models)} models")
    else:
        print(f"    [WARN] No data from AA")
    return models


# stats-19: AA list-price layer. The cache + module stash let --meta-only
# rebuilds attach AA prices without re-running the browser scrape.
AA_PRICING_CACHE = os.path.join(TMP_DIR, "aa_model_pricing.json")
_AA_PRICING_LAST = None  # set by scrape_artificial_analysis on each full load
_AA_SLUGS_LAST = None  # stats-34: slug per AA shortName, same payload
_AA_DEPRECATED_LAST = None  # stats-35: slug -> {deprecated, deprecatedTo}


def _load_aa_pricing_cache():
    """Load the AA pricing map mined by the last Artificial Analysis scrape."""
    if not os.path.exists(AA_PRICING_CACHE):
        return None
    try:
        with open(AA_PRICING_CACHE) as f:
            payload = json.load(f)
        age_h = (time.time() - os.path.getmtime(AA_PRICING_CACHE)) / 3600
        print(f"  [AA pricing] cache mined {payload.get('mined_at', '?')} "
              f"({age_h:.1f}h old, {len(payload.get('models') or {})} models)")
        return payload.get("models") or {}
    except (OSError, ValueError) as e:
        print(f"  [AA pricing] cache unreadable, skipping: {e}")
        return None

_AA_PAREN_TAIL_RE = re.compile(r"\s*\([^()]*\)\s*$")


def _aa_base_name(name):
    """Strip trailing parenthesized variant markers from an AA record name:
    'GPT-6 Astra (max)' -> 'GPT-6 Astra'; 'Claude Fable 5.1 (Adaptive
    Reasoning, Max Effort, Default Fallback)' -> 'Claude Fable 5.1'.
    AA's effort/fallback/fallback-config variants all bill the SAME per-token
    list price (verified live 2026-09-07) — only latency differs — so the
    family base is the right join key for our canonical (base) row names."""
    s = str(name).strip()
    while True:
        s2 = _AA_PAREN_TAIL_RE.sub("", s)
        if s2 == s:
            return s.strip()
        s = s2


def apply_aa_pricing(models_meta, aa_pricing=None):
    """stats-19: attach Artificial Analysis list prices to models_meta.

    AA prices are the labs' own list prices — no routing margin — so the UI
    prefers them over the OpenRouter snapshot. Join ladder (both exact):
      1. AA record name == canonical row name.
      2. AA record name minus its trailing '(variant)' marker == canonical
         name, AND every variant record in that family agrees on the
         in/out price. Disagreeing families are skipped — never guessed.
    The OpenRouter record stays in pricing_usd_per_1m for provenance; the
    frontend prefers pricing_aa_usd_per_1m when it carries a numeric input
    price (price_source='artificialanalysis').

    Also persists aa_ttft_seconds (AA's median time-to-first-token) — raw
    data for the latency layer wired in stats-18, still unrendered.

    Returns (n_attached, n_moves): n_moves counts models where AA and the
    OpenRouter snapshot disagree on any priced field by >0.5% (catalog
    churn / router margin signal for the report).
    """
    if aa_pricing is None:
        aa_pricing = _AA_PRICING_LAST or _load_aa_pricing_cache()
    if not aa_pricing or not models_meta:
        return (0, 0)

    exact = {}
    families = defaultdict(list)
    for name, p in aa_pricing.items():
        if not isinstance(p, dict):
            continue
        exact[name] = p
        base = _aa_base_name(name)
        if base and base != name:
            families[base].append(p)

    def _resolve(name):
        p = exact.get(name)
        if isinstance(p, dict) and isinstance(p.get("input"), (int, float)):
            return p, "exact"
        cands = [c for c in families.get(name, [])
                 if isinstance(c.get("input"), (int, float)) and c["input"] >= 0]
        if not cands:
            return None, "miss"
        prices = {(round(c["input"], 4),
                   round(c["output"], 4) if isinstance(c.get("output"), (int, float)) else None)
                  for c in cands}
        if len(prices) != 1:
            return ("CONFLICT", sorted(prices)), "conflict"
        return cands[0], "family"

    n_attached = n_family = n_conflict = n_moves = 0
    for name, rec in models_meta.items():
        p, how = _resolve(name)
        if how == "conflict":
            n_conflict += 1
            print(f"    [AA pricing] {name}: variant family disagrees on price "
                  f"{p[1]} — skipped (OpenRouter snapshot kept)")
            continue
        if p is None:
            continue
        inp = p["input"]
        outp = p.get("output")
        cache = p.get("cache_read")
        aa_rec = {
            "input": round(inp, 4),
            "output": round(outp, 4) if isinstance(outp, (int, float)) and outp >= 0 else None,
            "cache_read": round(cache, 4) if isinstance(cache, (int, float)) and cache >= 0 else None,
        }
        rec["pricing_aa_usd_per_1m"] = aa_rec
        rec["price_source"] = "artificialanalysis"
        n_attached += 1
        if how == "family":
            n_family += 1
        ttft = p.get("ttft_seconds")
        if isinstance(ttft, (int, float)) and ttft > 0:
            rec["aa_ttft_seconds"] = round(ttft, 3)
        orp = rec.get("pricing_usd_per_1m") or {}
        if (aa_rec["output"] is not None
                and isinstance(orp.get("input"), (int, float))
                and isinstance(orp.get("output"), (int, float))
                and (abs(orp["input"] - aa_rec["input"]) > 0.005 * max(orp["input"], 1e-9)
                     or abs(orp["output"] - aa_rec["output"]) > 0.005 * max(orp["output"], 1e-9))):
            n_moves += 1
    print(f"  [AA pricing] attached to {n_attached}/{len(models_meta)} meta records "
          f"({n_family} via variant-family join, {n_conflict} conflicted families skipped; "
          f"{n_moves} differ from the OpenRouter snapshot)")
    return (n_attached, n_moves)


# ══ stats-34: modality enrichment (input/output modalities beyond OR) ════
# OpenRouter is the only modality source today (89/108); the gaps are exactly
# the models not listed on OR. Fill-gaps-only policy (Ibrahim, 2026-09-13):
# OR values are NEVER overwritten — secondary sources only fill empty rows
# and stamp where the data came from (modalities_source).

# HF pipeline_tag -> (input, output) token lists — pinned mapping (spec §5).
HF_PIPELINE_MODALITIES = {
    "text-generation":     (["text"], ["text"]),
    "image-text-to-text":  (["text", "image"], ["text"]),
    "audio-text-to-text":  (["text", "audio"], ["text"]),
    "video-text-to-text":  (["text", "video"], ["text"]),
    "image-text-to-image": (["text", "image"], ["text", "image"]),
    "audio-text-to-audio": (["text", "audio"], ["text", "audio"]),
    "any-to-any":          (["text", "image", "audio", "video"],
                            ["text", "image", "audio", "video"]),
}

# Last-resort map for first-party rows with no HF/AA footprint. Only
# vendor-documented, stable facts belong here; anything uncertain stays
# honestly unknown (e.g. Command A+).
CURATED_MODALITIES = {
    "Gemini 3 Pro":     (["text", "image", "audio", "video"], ["text"]),
    "Qwen3.5 Plus":     (["text", "image"], ["text"]),
    "Grok 4 Fast Chat": (["text", "image"], ["text"]),
}

# Canonical token order — mirrors OR's compact "text+image+file->text"
MODALITY_ORDER = ("text", "image", "file", "audio", "video")
# Secondary sources never synthesize 'file' (OR-only vocabulary, spec §4)
SECONDARY_TOKENS = ("text", "image", "audio", "video")

AA_MODALITIES_CACHE = os.path.join(TMP_DIR, "aa_modalities.json")
AA_MODALITIES_TTL_S = 7 * 24 * 3600  # vendor specs are stable; refresh weekly


def _load_aa_slug_map():
    """Slug-per-shortName map mined alongside AA pricing (stats-34)."""
    if _AA_SLUGS_LAST:
        return _AA_SLUGS_LAST
    if not os.path.exists(AA_PRICING_CACHE):
        return {}
    try:
        with open(AA_PRICING_CACHE) as f:
            payload = json.load(f)
        return payload.get("slugs") or {}
    except (OSError, ValueError):
        return {}


def hf_modalities_for(hf_id):
    """(input, output) token lists from the HF repo's pipeline_tag, or
    (None, None) when the tag is unmapped / repo gated / API unreachable."""
    url = f"https://huggingface.co/api/models/{hf_id}"
    req = urllib.request.Request(url, headers={"User-Agent": "benchmark-arena-scraper"})
    with urllib.request.urlopen(req, timeout=20) as r:
        info = json.load(r)
    return HF_PIPELINE_MODALITIES.get(info.get("pipeline_tag"), (None, None))


def parse_aa_modality_answer(text, side):
    """AA FAQ answer -> canonical token list. Answers look like
    'X supports text and image input.' The first 'supports … {side}'
    sentence segment is scanned for known tokens in canonical order.
    'file' is never synthesized from AA (OR-only vocabulary)."""
    t = (text or "").lower()
    m = re.search(rf"supports\s+([^.]*?)\s+{side}\b", t)
    if not m:
        return []
    seg = m.group(1)
    return [tok for tok in SECONDARY_TOKENS if re.search(rf"\b{tok}\b", seg)]


_AA_LDJSON_ANSWER_RES = {
    "input": re.compile(
        r'"name":"What input modalities[^"]*","acceptedAnswer":\s*'
        r'\{"@type":"Answer","text":"((?:[^"\\]|\\.)*)"'),
    "output": re.compile(
        r'"name":"What output modalities[^"]*","acceptedAnswer":\s*'
        r'\{"@type":"Answer","text":"((?:[^"\\]|\\.)*)"'),
}

_AA_PAGE_JS = r"""(function(){
  var parts = [];
  var scripts = document.querySelectorAll('script[type="application/ld+json"]');
  for (var i = 0; i < scripts.length; i++) {
    var t = scripts[i].textContent || '';
    if (t.indexOf('modalit') >= 0) parts.push(t);
  }
  // stats-76: return a JSON array of script texts. load_and_eval JSON-parses
  // the eval result; the old joined-string return was parsed into a single
  // FAQPage DICT when the page had one script, and aa_page_modalities
  // demanded a str — every probe went (None, None) and tombstoned the cache.
  return JSON.stringify(parts);
})()"""


def _load_aa_modalities_cache():
    if not os.path.exists(AA_MODALITIES_CACHE):
        return {}
    try:
        with open(AA_MODALITIES_CACHE) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _save_aa_modalities_cache(cache):
    try:
        with open(AA_MODALITIES_CACHE, "w") as f:
            json.dump(cache, f, ensure_ascii=False)
    except OSError as e:
        print(f"    [WARN] AA modalities cache write failed: {e}")


def _faqpage_probe_text(data):
    """stats-76: normalize whatever load_and_eval returned into regex-ready
    text — one line per Question, shaped like the raw JSON-LD the classic
    regexes were built on. Handles every shape the eval plumbing produces:
      - str  legacy raw script text (regex straight over it)
      - list JSON.stringify(_AA_PAGE_JS) -> list of script texts
      - dict a single FAQPage object load_and_eval fully parsed — walk
             mainEntity and re-serialize the Questions (regex over the
             original dict shape returned (None, None) for EVERY probe:
             tombstoned the whole modality cache, guard floor caught it)
    Returns '' when nothing usable came back (keeps the negative-cache
    semantics: a real 404 / FAQ-less page still mines to (None, None))."""
    if isinstance(data, str):
        chunks = [data]
    elif isinstance(data, list):
        chunks = [p for p in data if isinstance(p, str)]
    elif isinstance(data, dict):
        ents = data.get("mainEntity") or []
        if not isinstance(ents, list):
            ents = []
        chunks = []
        for q in ents:
            if not isinstance(q, dict):
                continue
            name = q.get("name") or ""
            ans = q.get("acceptedAnswer") or {}
            text = ans.get("text") if isinstance(ans, dict) else None
            if not name and not text:
                continue
            chunks.append(
                '{"name":%s,"acceptedAnswer":{"@type":"Answer","text":%s}}'
                % (json.dumps(name, ensure_ascii=False),
                   json.dumps(text or "", ensure_ascii=False)))
    else:
        chunks = []
    return "\n".join(c for c in chunks if c)


def aa_page_modalities(slug):
    """Mine one AA model page's JSON-LD FAQ for modality answers.
    Returns (input_tokens, output_tokens); either may be None = no answer
    (page 404 / layout change / FAQ missing)."""
    data = load_and_eval(f"https://artificialanalysis.ai/models/{slug}",
                         _AA_PAGE_JS, wait_ms=10000)
    text = _faqpage_probe_text(data)
    if not text:
        return (None, None)
    inp = out = None
    m = _AA_LDJSON_ANSWER_RES["input"].search(text)
    if m:
        inp = parse_aa_modality_answer(m.group(1).replace('\\"', '"'), "input")
    m = _AA_LDJSON_ANSWER_RES["output"].search(text)
    if m:
        out = parse_aa_modality_answer(m.group(1).replace('\\"', '"'), "output")
    return (inp or None, out or None)


def _aa_slug_for(name, slug_map):
    """Join a canonical row name to an AA slug: exact shortName (case-
    insensitive — the casing canon runs AFTER enrichment, so fresh rows may
    still be all-lowercase here), else the paren-stripped variant family —
    only when the whole family agrees on one slug (same never-guess
    discipline as the pricing family join)."""
    if name in slug_map:
        return slug_map[name]
    lower = {}
    for n in slug_map:
        lower.setdefault(n.lower(), []).append(n)
    hits = lower.get(name.lower())
    if hits and len(hits) == 1:
        return slug_map[hits[0]]
    base = _aa_base_name(name).lower()
    fam = {s for n, s in slug_map.items() if _aa_base_name(n).lower() == base}
    if len(fam) == 1:
        return next(iter(fam))
    return None


def enrich_modalities(models_meta):
    """stats-34: fill input/output modalities for rows OpenRouter doesn't
    cover. Ladder per spec §5: HuggingFace pipeline_tag -> AA model page
    (7-day negative+positive cache) -> curated map. OR-covered rows are
    only stamped modalities_source='openrouter'. Non-fatal per source."""
    if not models_meta:
        return
    slug_map = _load_aa_slug_map()
    # curated lookup is case-insensitive: the display-casing canon runs
    # AFTER enrichment, so a fresh row's key can still be all-lowercase
    cur_lower = {k.lower(): v for k, v in CURATED_MODALITIES.items()}
    page_cache = _load_aa_modalities_cache()
    now = time.time()
    cache_dirty = False
    n_or = n_hf = n_aa = n_cur = 0
    for name, rec in models_meta.items():
        if rec.get("input_modalities"):
            rec["modalities_source"] = "openrouter"
            n_or += 1
            continue
        inp = out = None
        src = None
        hf_id = rec.get("hugging_face_id")
        if hf_id:
            try:
                inp, out = hf_modalities_for(hf_id)
            except Exception:
                inp = None
            if inp:
                src = "huggingface"
        if not inp and slug_map:
            slug = _aa_slug_for(name, slug_map)
            if slug:
                cached = page_cache.get(slug)
                if cached and (now - cached.get("mined_at", 0)) < AA_MODALITIES_TTL_S:
                    ain, aout = cached.get("in"), cached.get("out")
                else:
                    ain, aout = aa_page_modalities(slug)
                    page_cache[slug] = {"in": ain, "out": aout, "mined_at": now}
                    cache_dirty = True
                    # stats-65: save every fresh probe — killed windows used
                    # to lose the whole batch (save only ran at loop end), so
                    # retries re-probed the same prefix forever.
                    _save_aa_modalities_cache(page_cache)
                    cache_dirty = False
                if ain:
                    inp, out, src = ain, aout, "artificialanalysis"
        if not inp:
            hit = cur_lower.get(name.lower())
            if hit:
                inp, out = hit
                src = "curated"
        if inp:
            inp = [t for t in MODALITY_ORDER if t in inp]
            out = [t for t in MODALITY_ORDER if t in (out or ["text"])]
            rec["input_modalities"] = inp
            rec["output_modalities"] = out
            rec["modality"] = "+".join(inp) + "->" + "+".join(out)
            rec["modalities_source"] = src
            if src == "huggingface":
                n_hf += 1
            elif src == "artificialanalysis":
                n_aa += 1
            else:
                n_cur += 1
    if cache_dirty:
        _save_aa_modalities_cache(page_cache)
    unknown = sum(1 for r in models_meta.values() if not r.get("input_modalities"))
    print(f"  [Modalities] openrouter={n_or} hf={n_hf} aa={n_aa} curated={n_cur} "
          f"unknown={unknown} (meta={len(models_meta)})")


# ── stats-49: archived-page links for empty AA cells ─────────────────────
# Ibrahim (2026-09-27): sources archive models — dropped from the public
# leaderboard table, but the model's OWN page stays up with score, price and
# latency (e.g. GPT-5.6 Luna -> artificialanalysis.ai/models/gpt-5-6-luna).
# For every row whose AA cell is empty we verify that page over HTTP and
# ship the URL as models_meta.archive_links.aa; the UI renders a small
# "archived" link in the empty cell. Discipline:
#   - never guess: a URL ships only after verification (2xx + content marker)
#   - derivation-only slugs that 404 ship nothing (no alternate-ladder
#     guessing — a near-miss slug is a DIFFERENT model page)
#   - 7-day positive AND negative cache (same TTL discipline as modalities)
#   - links are presentational metadata only: no score, CL or value math
#     ever reads them; cells stay "—" (dashes over guesses, Methodology §5)

AA_ARCHIVE_CACHE = os.path.join(TMP_DIR, "aa_archive_links.json")
AA_ARCHIVE_TTL_S = 7 * 86400
_AA_ARCHIVE_MARKER = "intelligence index"  # model-page vocabulary, lowercase


def _load_aa_archive_cache():
    if not os.path.exists(AA_ARCHIVE_CACHE):
        return {}
    try:
        with open(AA_ARCHIVE_CACHE) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _save_aa_archive_cache(cache):
    try:
        with open(AA_ARCHIVE_CACHE, "w") as f:
            json.dump(cache, f, ensure_ascii=False)
    except OSError as e:
        print(f"    [WARN] AA archive cache write failed: {e}")


def _aa_slug_candidate(name):
    """Display name -> AA URL slug candidate (lowercase, dots -> dash,
    non-alnum runs -> dash). Candidate only — never shipped unverified.
    e.g. 'GPT-5.6 Luna' -> 'gpt-5-6-luna'."""
    s = (name or "").lower().strip().replace(".", "-")
    s = re.sub(r"[^a-z0-9]+", "-", s)
    return re.sub(r"-{2,}", "-", s).strip("-")


def aa_archive_page_verified(slug, timeout=25):
    """True iff /models/<slug> answers 2xx AND carries the Intelligence
    Index marker in the first 128KB (guards against future soft-redirects
    to a generic page). Ranged GET keeps the probe cheap. Fail-closed:
    any HTTP error / marker miss / network error -> False."""
    url = f"https://artificialanalysis.ai/models/{slug}"
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                      "(benchmark-arena archive-link verification)",
        "Range": "bytes=0-131071",
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read(140000).decode("utf-8", errors="ignore")
            return _AA_ARCHIVE_MARKER in body.lower()
    except (urllib.error.HTTPError, urllib.error.URLError, OSError, ValueError):
        return False


def enrich_archive_links(models_meta, rows):
    """stats-49: attach models_meta[name].archive_links = {"aa": url} for
    every leaderboard row whose 'Artificial Analysis' cell is empty AND
    whose derived AA model page verifies. Cached 7 days both ways; prints
    a per-run census for the report. Non-fatal by contract (callers wrap)."""
    if not models_meta or not rows:
        return
    targets = [r.get("name") for r in rows
               if r.get("name") and r.get("Artificial Analysis") is None
               and r.get("name") in models_meta
               # stats-62: no-catalog records (OR-retired rows kept in the
               # census) are excluded — probing every retired model's AA
               # detail page added minutes to the run for a nice-to-have on
               # deprecated models. They can join via the 7-day cache if a
               # later run matches them to the catalog again.
               and models_meta[r.get("name")].get("match") != "no-catalog"]
    if not targets:
        return
    cache = _load_aa_archive_cache()
    now = time.time()
    cache_dirty = False
    n_new = n_cached = 0
    for name in targets:
        slug = _aa_slug_candidate(name)
        if not slug:
            continue
        url = f"https://artificialanalysis.ai/models/{slug}"
        hit = cache.get(slug)
        if hit and (now - hit.get("at", 0)) < AA_ARCHIVE_TTL_S:
            ok = bool(hit.get("ok"))
            n_cached += 1
        else:
            ok = aa_archive_page_verified(slug)
            cache[slug] = {"ok": ok, "at": now}
            cache_dirty = True
            n_new += 1
            # stats-65: persist EVERY fresh probe — a killed run (10-min
            # front-of-house cap) used to lose the whole window of probes
            # because the cache only saved after the loop, so every retry
            # re-probed the same prefix. Incremental saves make repeated
            # windows converge on the full target set.
            _save_aa_archive_cache(cache)
            cache_dirty = False
            # be polite to the source: small gap between fresh probes
            time.sleep(0.4)
        if ok:
            models_meta[name]["archive_links"] = {"aa": url}
    if cache_dirty:
        _save_aa_archive_cache(cache)
    linked = sum(1 for name in targets if models_meta[name].get("archive_links"))
    print(f"  [AA archive links] {linked}/{len(targets)} AA-gap rows linked "
          f"(fresh probes {n_new}, cache hits {n_cached}; unverified slugs "
          f"ship no link)")


_BENCHLM_EXPECTED_RANKED = None  # stats-84: rankedCount from the payload summary


def _benchlm_parse_next_payload(d):
    """stats-84: PURE read of the __NEXT_DATA__ dict — no browser access.

    2026-11-16 layout (live-verified): leaderboard.rows ships only the FIRST
    PAGE of the census (25 rows of summary.rowCount=1034; the rest pages in
    on 'Load 25 more'), while summary.rowCount/rankedCount carry the true
    totals. Column indexes are UNCHANGED from the 2026-10-07 verified layout:
    [1] display name, [7] status, [10]/[11] price in/out, [15] Elo,
    [26] score 0-100 (rows widened to 43 slots but everything past 27 is
    sub-scores/metadata we don't read).

    Returns (items, scored, census, rows_n):
      items  — the payload slice in the shared item-dict shape
      scored — items carrying a 0-100 score
      census — {'rowCount': int, 'rankedCount': int} when the summary block
               has them ({} otherwise)
      rows_n — raw rows list length (None when rows is not a list)
    """
    lb = ((((d or {}).get("props") or {}).get("pageProps") or {})
          .get("homepageData") or {}).get("leaderboard") or {}
    rows = lb.get("rows") if isinstance(lb, dict) else None
    rows_n = len(rows) if isinstance(rows, list) else None
    census = {}
    if isinstance(lb, dict) and isinstance(lb.get("summary"), dict):
        for k in ("rowCount", "rankedCount"):
            v = lb["summary"].get(k)
            if isinstance(v, int) and v >= 0:
                census[k] = v
    items = []
    scored = 0
    for r in rows or []:
        if not isinstance(r, list) or len(r) < 27:
            continue
        name = str(r[1] or "").strip()
        if not name:
            continue
        score_v = r[26]
        score = f"{score_v}" if isinstance(score_v, (int, float)) and 0 < score_v <= 100 else ""
        if score:
            scored += 1
        elo_v, pin_v, pout_v = r[15], r[10], r[11]
        elo = f"{elo_v}" if isinstance(elo_v, (int, float)) else ""
        if isinstance(pin_v, (int, float)) and isinstance(pout_v, (int, float)):
            price = f"${pin_v} / ${pout_v}"
        else:
            price = ""
        items.append({"model": name, "score": score, "status": str(r[7] or ""),
                      "elo": elo, "price": price})
    return items, scored, census, rows_n


def _benchlm_next_verdict(rows_n, scored, census):
    """stats-84: PURE census decision for the __NEXT_DATA__ slice.
    Returns (ok, reason) — ok=True means the slice IS the full census and
    the DOM harvest may be skipped. A slice SHORTER than the site's own
    summary.rowCount is a partial payload, never the leaderboard.

    reasons: 'no-rows' | 'partial' | 'too-small' | 'low-scored'
    """
    total = census.get("rowCount")
    if rows_n is None:
        return False, "no-rows"
    if total and rows_n < total:
        return False, "partial"
    if rows_n < 50:
        return False, "too-small"
    if scored < 30:
        return False, "low-scored"
    return True, None


def _benchlm_from_next_data():
    """stats-61: primary BenchLM source — the page's __NEXT_DATA__ JSON.

    The 2026-10 leaderboard is a VIRTUAL table (only a ~25-row window is
    mounted in the DOM; the window slides with scroll), so DOM scraping at a
    single scroll position sees an arbitrary slice. The Next.js payload
    carries the full census (882 rows on 2026-10-07) with verified positional
    indexes, cross-validated 25/25 against the live DOM table (Ibrahim's
    snapshot):
      [1] display name   [7] status ('Current'/'Superseded'/...)
      [10]/[11] price in/out   [15] Elo   [26] Score 0-100
    Rows without a score (mostly status 'Tracked') are skipped for the
    benchmark feed but keep feeding the sidecar census/extra.
    Returns (data, scored_count) in the SAME item-dict shape the DOM path
    produces, so the shared sidecar tail is reused. (None, 0) on any failure
    so the caller falls back to the DOM harvest.

    stats-84 (2026-11-16): the payload began SHIPPING ONLY THE FIRST PAGE
    (25 rows of rowCount=1034, rankedCount=215) — accepting the slice as the
    census silently dropped BenchLM's whole open-weight section (193 cells
    -> 46 in the fresh doc). The slice is now compared against the payload's
    own summary.rowCount; anything short of the site's declared census goes
    to the DOM harvest, which clicks through the full pagination.
    """
    global _BENCHLM_EXPECTED_RANKED
    js = ("(function(){var el=document.querySelector('#__NEXT_DATA__');"
          "return el ? el.textContent : '';})()")
    try:
        raw = run_browser("eval", js, timeout=45)
        s = (raw or "").strip()
        if not s:
            return None, 0
        if s.startswith('"'):
            s = json.loads(s)  # unwrap quote-wrapped eval output
        d = json.loads(s)
        items, scored, census, rows_n = _benchlm_parse_next_payload(d)
        expected = census.get("rankedCount")
        if expected:
            _BENCHLM_EXPECTED_RANKED = expected
        ok, reason = _benchlm_next_verdict(rows_n, scored, census)
        if not ok:
            if reason == "partial":
                print(f"    __NEXT_DATA__: payload PARTIAL — {rows_n} of "
                      f"{census.get('rowCount')} rows (site now pages the census, "
                      f"stats-84); rankedCount={census.get('rankedCount')} — "
                      f"DOM harvest takes over")
            else:
                print(f"    __NEXT_DATA__: rows={rows_n if rows_n is not None else 'n/a'} "
                      f"scored={scored} — {reason}, falling back to DOM harvest")
            return None, 0
        print(f"    __NEXT_DATA__: {rows_n} rows, {scored} scored (full census, no DOM needed)")
        return items, scored
    except Exception as e:
        print(f"    [WARN] __NEXT_DATA__ parse failed: {str(e)[:120]}")
        return None, 0


def _benchlm_dom_harvest():
    """FALLBACK (stats-61): scroll-aware DOM harvest for the virtual table.

    The 2026-10 leaderboard mounts only a ~25-row window (the window slides
    with scroll), so a single end-of-pagination extraction reads an arbitrary
    slice. This harvest extracts at EVERY pagination position and merges by
    model name; it stops when 'Load 25 more' disappears or 4 consecutive
    rounds add no new name. Returns item dicts for the shared tail, or None.

    2026-10 layout (verified live, Ibrahim + snapshot): 20 columns —
      Model | Score | Parameters (B) | Context | Price | Elo | Open/closed |
      AG CO RE MM KN ML IF MA | Tok/s | Latency | License | Status | Reasoning
    The row-header <th> (Model) is NOT a <td>, so tbody cells are
    [th, ...tds] and align 1:1 with thead th indexes (the 2026-09 code
    indexed tds directly and read Parameters as Score / Context as Status —
    650 rows → 0 scored). Cells are therefore read via 'th, td' in document
    order, every column index derives from thead labels, and the leaderboard
    table is picked by its 'Model'+'Score' thead instead of document position
    (the exit-intent popup may inject its own).
    """
    js_extract = ("(function() {"
                  "  var table = null, heads = [];"
                  "  var tables = Array.from(document.querySelectorAll('table'));"
                  "  for (var t = 0; t < tables.length; t++) {"
                  "    var h = Array.from(tables[t].querySelectorAll('thead th'))"
                  "      .map(function(th) { return th.textContent.trim(); });"
                  "    if (h.indexOf('Model') >= 0 && h.indexOf('Score') >= 0) {"
                  "      table = tables[t]; heads = h; break;"
                  "    }"
                  "  }"
                  "  if (!table) return '[]';"
                  "  function col(name) { return heads.indexOf(name); }"
                  "  var scoreIdx = col('Score'), statusIdx = col('Status');"
                  "  var eloIdx = col('Elo'), priceIdx = col('Price');"
                  "  return JSON.stringify(Array.from(table.querySelectorAll('tbody tr'))"
                  "    .map(function(tr) {"
                  "      var cells = tr.querySelectorAll('th, td');"
                  "      var th = tr.querySelector('th');"
                  "      var btn = th ? th.querySelector('button[aria-label]') : null;"
                  "      var model = '';"
                  "      if (btn) {"
                  "        var al = btn.getAttribute('aria-label') || '';"
                  "        var m = al.match(/^(?:Add|Remove) (.+?) (?:to|from) compare$/);"
                  "        model = m ? m[1] : '';"
                  "      }"
                  "      if (!model && th) {"
                  "        var t = th.textContent.trim().replace(/^\\s*#\\d+\\s*/, '');"
                  "        model = t;"
                  "      }"
                  "      function cellText(i) {"
                  "        return (i >= 0 && cells[i]) ? cells[i].textContent.trim() : '';"
                  "      }"
                  "      return {model: model, score: cellText(scoreIdx),"
                  "              status: cellText(statusIdx), elo: cellText(eloIdx),"
                  "              price: cellText(priceIdx)};"
                  "    }));"
                  "})()")

    # stats-84: dismiss ONLY inside a real open modal. The 2026-10 blanket
    # "click anything Close-ish + Escape" was broken by the 2026-11-16
    # redesign into a pagination killer: three visible non-dialog controls
    # (aria-label contains 'lose') got clicked EVERY round and the
    # leaderboard's 'Load 25 more' stopped advancing — A/B-probed live
    # (2026-11-16): dismiss-each-round stalls at 120 rows / 46 scored, no
    # dismiss paginates the full census (1025 rows / 215 scored = the
    # payload's own rankedCount). DOM reads never needed the dismiss (they
    # work under any overlay), so it is now a no-op unless an aria-modal
    # dialog is actually on screen — the old exit-intent popup still gets
    # closed if it ever returns as a modal.
    js_dismiss = ("(function() {"
                  "  var modal = document.querySelector("
                  "        '[role=\\'dialog\\'][aria-modal=\\'true\\']');"
                  "  if (!modal) {"
                  "    var d = document.querySelector('dialog[open]');"
                  "    modal = (d && d.offsetParent !== null) ? d : null;"
                  "  }"
                  "  if (!modal) return 0;"
                  "  var clicked = 0;"
                  "  var btns = modal.querySelectorAll('button');"
                  "  for (var e = 0; e < btns.length; e++) {"
                  "    var b = btns[e];"
                  "    var al = (b.getAttribute('aria-label') || '').toLowerCase();"
                  "    var txt = (b.textContent || '').toLowerCase().trim();"
                  "    if (b.offsetParent !== null && !b.disabled"
                  "        && (al.indexOf('close') >= 0 || al.indexOf('dismiss') >= 0"
                  "            || txt === 'close' || txt === '×' || txt === 'x')) {"
                  "      b.click(); clicked++;"
                  "    }"
                  "  }"
                  "  ['keydown', 'keyup'].forEach(function(typ) {"
                  "    document.body.dispatchEvent(new KeyboardEvent(typ,"
                  "      {key: 'Escape', code: 'Escape', bubbles: true}));"
                  "  });"
                  "  return clicked;"
                  "})()")

    def dismiss_popup():
        try:
            run_browser("eval", js_dismiss, timeout=10)
        except Exception:
            pass  # best-effort only

    # JS: click the FIRST VISIBLE+ENABLED "Load 25 more" button. stats-84
    # (2026-11-16 live A/B): the page carries two clones (sticky footer +
    # table footer) and only the FIRST still paginates — clicking the LAST
    # (the 2026-10 choice) returned true every round while the table never
    # advanced, stalling the harvest at the first window (120 rows / 46
    # scored vs rankedCount 215). The stale-x4 detector turned that into a
    # loud WARN; the click order is now the live-verified one. If the site
    # flips the live clone again, the WARN catches it — never silent.
    js_click_load = ("(function() {"
                     "  var btns = Array.from(document.querySelectorAll('button'))"
                     "    .filter(function(b) {"
                     "      return /load 25 more/i.test(b.textContent)"
                     "        && !b.disabled && b.offsetParent !== null;"
                     "    });"
                     "  if (btns.length > 0) { btns[0].click(); return true; }"
                     "  return false;"
                     "})()")

    def extract_once():
        """One extraction attempt-triplet; returns parsed item list or None."""
        for attempt in range(3):
            print(f"  Evaluating JS (attempt {attempt+1})...")
            raw = run_browser("eval", js_extract, timeout=45)
            data = None
            if raw:
                # Try double-parse: agent-browser wraps eval in quotes
                try:
                    parsed = json.loads(raw.strip())
                    if isinstance(parsed, str):
                        data = json.loads(parsed)
                    else:
                        data = parsed
                except (json.JSONDecodeError, ValueError):
                    # Fallback: try stripping quotes manually
                    lines_out = raw.strip().split("\n")
                    json_str = ""
                    for ln in lines_out:
                        s = ln.strip()
                        if s.startswith('"') and s.endswith('"'):
                            s = s[1:-1]
                        if s.startswith("["):
                            json_str = s
                            break
                    if not json_str:
                        for ln in reversed(lines_out):
                            s = ln.strip()
                            if s.startswith('"') and s.endswith('"'):
                                s = s[1:-1]
                            if s.startswith("["):
                                json_str = s
                                break
                    try:
                        data = json.loads(json_str)
                        if isinstance(data, str):
                            data = json.loads(data)
                    except (json.JSONDecodeError, ValueError):
                        data = None
                if data and len(data) > 0:
                    return data
                print("    Empty or parse error, retrying...")
            else:
                print("    No output, retrying...")
            time.sleep(5)
        return None

    harvested = {}
    # stats-84: 1034-row census paginates at 25/round -> 41+ clicks; 40
    # truncated the FINAL page. 60 leaves headroom for a growing census
    # (button-gone and stale-x4 stop earlier whenever the census is done).
    MAX_LOAD_CLICKS = 60
    stale = 0
    prev_n = -1
    for click_round in range(MAX_LOAD_CLICKS):
        dismiss_popup()  # popup can re-open between rounds (Ibrahim 2026-10-07)
        items = extract_once()
        if items:
            new = 0
            for it in items:
                nm = (it.get("model") or "").strip()
                if nm and nm not in harvested:
                    harvested[nm] = it
                    new += 1
            print(f"  Round {click_round+1}: +{new} new → {len(harvested)} unique rows")
        if len(harvested) == prev_n:
            stale += 1
            if stale >= 4:
                print("  No new names for 4 consecutive rounds; harvest complete")
                break
        else:
            stale = 0
            prev_n = len(harvested)
        result = run_browser("eval", js_click_load, timeout=15)
        if not (result and "true" in result.strip()):
            print("  'Load 25 more' gone; pagination complete")
            break
        time.sleep(3)  # wait for the next virtual window to mount

    if not harvested:
        print("    [WARN] DOM harvest found nothing")
        return None
    print(f"  DOM harvest total: {len(harvested)} unique rows")
    return list(harvested.values())


def scrape_benchlm():
    """
    BenchLM.ai leaderboard (2026-10: VIRTUAL table + __NEXT_DATA__ payload).

    2026-10-07 verified layout (Ibrahim + live snapshot), 20 columns:
      Model | Score | Parameters (B) | Context | Price | Elo | Open/closed |
      AG CO RE MM KN ML IF MA | Tok/s | Latency | License | Status | Reasoning
    - Row header is a <th scope="row">; tbody cells are [th, ...tds] and align
      1:1 with thead th indexes.
    - An exit-intent subscribe popup can appear "each turn" (dismissed
      best-effort before every pagination click).
    - 'Load 25 more' pages the DATA, but only a ~25-row DOM window stays
      mounted (virtualization) — row-count growth checks are meaningless.

    Strategy (stats-61):
      1. PRIMARY: read the page's __NEXT_DATA__ JSON (full census, verified
         indexes) — no scrolling, no popup exposure. _benchlm_from_next_data().
      2. FALLBACK: DOM harvest — click 'Load 25 more' until gone, harvesting
         rows at EVERY scroll position and de-duplicating by model name;
         terminate on button-gone or 4 consecutive no-new-name rounds.
    Rows without a score (unranked 'Tracked' models) are skipped for the
    benchmark feed. Requires 1920x1080 viewport for hydration.
    """
    url = "https://benchlm.ai/"
    print(f"  Opening {url}...")
    run_browser("close", timeout=5)
    time.sleep(0.5)
    run_browser("set", "viewport", "1920", "1080", timeout=10)
    run_browser("open", url, timeout=45)
    time.sleep(1)
    run_browser("wait", "--load", "load", timeout=30)
    time.sleep(10)  # BenchLM is slow to hydrate

    all_models = []

    # PRIMARY: full-census JSON payload (stats-61) — no scrolling, no popup
    # exposure. FALLBACK (in _benchlm_dom_harvest): scroll-aware DOM harvest
    # for the virtual table.
    data, n_scored = _benchlm_from_next_data()
    if data is None:
        print("  Falling back to DOM harvest...")
        data = _benchlm_dom_harvest()

    if data:
        status_counts = {}
        superseded_names = []
        skipped_no_score = 0
        extra_by_name = {}  # Elo + raw "$/ $" price, monitoring only (stats-61)
        for item in data:
            status = (item.get("status") or "").strip()
            if status:
                status_counts[status] = status_counts.get(status, 0) + 1
            name = clean_model_name(item.get("model", ""))
            elo_raw = (item.get("elo") or "").strip()
            price_raw = (item.get("price") or "").strip()
            if name and (elo_raw or price_raw):
                try:
                    key = normalize_model_name(name)
                except Exception:
                    key = name.lower()
                if key not in extra_by_name:
                    extra_by_name[key] = {"display": name}
                    if elo_raw:
                        extra_by_name[key]["elo"] = elo_raw
                    if price_raw:
                        extra_by_name[key]["price_raw"] = price_raw
            score_str = (item.get("score") or "").strip()
            if not score_str:
                skipped_no_score += 1  # unranked "Tracked" rows have no score
                continue
            try:
                score = float(score_str.replace("~", ""))  # ~89 → 89
                if 0 < score <= 100 and name:
                    all_models.append((name, score))
                    if status == "Superseded":
                        superseded_names.append(name)
            except (ValueError, TypeError):
                pass
        print(f"    Got {len(data)} table rows → {len(all_models)} scored models "
              f"({skipped_no_score} skipped: no score)")
        # stats-84: the payload's rankedCount is the site's own census — a
        # harvest landing far short of it means the click-loop stopped early
        # (popup interference, layout drift). WARN only: a monitoring signal,
        # the sidecar diff is the alarm channel; never fail the feed here.
        if _BENCHLM_EXPECTED_RANKED and len(all_models) < int(_BENCHLM_EXPECTED_RANKED * 0.9):
            print(f"    [WARN] BenchLM scored {len(all_models)} vs site census "
                  f"{_BENCHLM_EXPECTED_RANKED} (rankedCount) — harvest fell short; "
                  f"sidecar will diff")
        print(f"    BenchLM status column: {status_counts}")
        if superseded_names:
            print(f"    BenchLM marks {len(superseded_names)} model(s) 'Superseded' "
                  f"(monitoring signal only — see _monitor_benchlm_status): "
                  f"{superseded_names[:10]}")
        # Persist the status column as a monitoring sidecar (2026-09 dry run:
        # BenchLM 'Superseded' is a per-row lifecycle tag, NOT a model-line
        # death — GPT-5.6 Sol is tagged Superseded while being a current
        # flagship. So: saved + diffed for alerts, NEVER auto-wired into
        # supersession). Previous sidecar rotates to .prev for demotion diff.
        prio = {"Current": 0, "Established": 1, "Superseded": 2, "Tracked": 3}
        status_by_name = {}
        for item in data:
            name = clean_model_name(item.get("model", ""))
            status = (item.get("status") or "").strip()
            if not name or not status:
                continue
            try:
                key = normalize_model_name(name)
            except Exception:
                key = name.lower()
            old = status_by_name.get(key)
            # Aggregate variants: the MOST-current status wins (a model line
            # with any Current row is not superseded — matches the dry run).
            if old is None or prio.get(status, 4) < prio.get(old, 4):
                status_by_name[key] = status
        _save_benchlm_status(status_counts, status_by_name, extra_by_name)
    else:
        print("    [WARN] BenchLM extraction failed after retries")

    run_browser("close", timeout=5)
    return all_models


def _kebab_to_model_name(kebab):
    """
    Convert Arena.ai text leaderboard kebab-case name to standard model name.
    Wraps effort levels in parentheses so the normalizer strips them for matching.

    Examples:
      'claude-opus-4-6-high'  -> 'claude opus 4.6 (High)'
      'gpt-5.6-sol-xhigh'    -> 'gpt 5.6 sol (xHigh)'
      'kimi-k3-max'          -> 'kimi k3 max'  (max stripped by normalizer)
      'muse-spark-1.2 (xHigh)' -> 'muse spark 1.2  (xHigh)'  (already has parens)
    """
    ARENA_EFFORT_LEVELS = {'high', 'xhigh', 'medium', 'low', 'minimal', 'adaptive'}
    EFFORT_DISPLAY = {'xhigh': 'xHigh', 'medium': 'Medium', 'low': 'Low',
                       'minimal': 'Minimal', 'adaptive': 'Adaptive'}

    # Handle existing parenthesized suffixes: "muse-spark-1.2 (xHigh)"
    parens = ''
    base = kebab
    if '(' in kebab:
        idx = kebab.index('(')
        parens = ' ' + kebab[idx:]
        base = kebab[:idx].rstrip('-')

    parts = base.split('-')

    # If last part is a known effort level, wrap in parens
    if parts and parts[-1].lower() in ARENA_EFFORT_LEVELS:
        effort = parts[-1].lower()
        effort_disp = EFFORT_DISPLAY.get(effort, effort.title())
        parts = parts[:-1]
        parens = f' ({effort_disp})' + parens

    # Merge consecutive digit-only parts: ["4", "6"] -> "4.6"
    merged = []
    i = 0
    while i < len(parts):
        if (i + 1 < len(parts)
                and parts[i].isdigit()
                and parts[i + 1].isdigit()):
            merged.append(f'{parts[i]}.{parts[i + 1]}')
            i += 2
        else:
            merged.append(parts[i])
            i += 1

    return ' '.join(merged) + parens


def _arena_fetch_html(url, attempts=3):
    """
    Fetch a page's full HTML via the z-ai page_reader function (CLI).

    2026-10-14: arena.ai put its whole zone behind a Cloudflare managed
    challenge ("Just a moment...") that the local agent-browser CANNOT pass
    (verified: challenge never clears in 96s of polling; /api/* also 403;
    lmarena.ai 301-redirects into the same wall). The z-ai page_reader
    service fetches it fine (HTTP 200, server-rendered table with all rows).

    Returns the largest 'html' string in the response payload, or None.
    Non-fatal on any error — caller falls back to the browser-eval path.
    """
    tmp_out = f"{TMP_DIR}/arena_page_reader.json"
    for attempt in range(attempts):
        try:
            result = subprocess.run(
                ["z-ai", "function", "-n", "page_reader",
                 "-a", json.dumps({"url": url}),
                 "-o", tmp_out],
                capture_output=True, text=True, timeout=180,
            )
            if result.returncode != 0:
                raise RuntimeError(
                    f"z-ai page_reader rc={result.returncode} "
                    f"{(result.stderr or '')[:200]}")
            with open(tmp_out) as f:
                payload = json.load(f)

            best = ""
            def _dig(obj):
                nonlocal best
                if isinstance(obj, dict):
                    h = obj.get("html")
                    if isinstance(h, str) and len(h) > len(best):
                        best = h
                    for v in obj.values():
                        _dig(v)
                elif isinstance(obj, list):
                    for v in obj:
                        _dig(v)
            _dig(payload)
            if best:
                print(f"    [page_reader] fetched {len(best)} bytes of HTML")
                return best
            print(f"    [page_reader] attempt {attempt+1}: no html in payload")
        except Exception as e:  # noqa: BLE001
            print(f"    [page_reader] attempt {attempt+1} failed: {e}")
        time.sleep(5)
    return None


def _parse_arena_text_html(page_html):
    """
    Parse the Arena.ai text-leaderboard HTML (2026-10/11 table layouts).

    2026-10 layout: 7 columns (Rank | Rank Spread | Model | Score | Votes |
    Price $/M | Context), model cell = kebab name span ('claude-opus-5.5-high')
    + org/license span; Score cell = Elo span + CI span ('1513' + '±13').
    2026-11 layout (stats-69): 8 columns — a Cost/Task P50 column was
    inserted before Price $/M, and the model name is now a DISPLAY name
    ("Claude Opus 5.5 (High)") whose full string lives in the span[title]
    attr. Model/Score kept cells 2/3 in the rebuild, so both layouts parse
    with the same cell indices.

    stats-68: the leaderboard table is NOT always the first <table> in the
    document — the Wayback Machine (mirror probe, 2026-10-30) injects its own
    chrome tables (calendar widget) ahead of the archived content. Scan every
    <table>; stats-69: a table whose header carries Model + Score outranks a
    bigger chrome table, most rows wins otherwise.
    Returns [{model: name, score: int}] — same shape as the browser eval.
    """
    from html import unescape as _u

    candidates = []  # (header_match, rows) per table
    for table in re.findall(r"<table.*?</table>", page_html, re.S):
        head_ok = False
        head = re.search(r"<thead.*?</thead>", table, re.S)
        if head:
            head_text = _u(re.sub(r"<[^>]+>", " ", head.group(0)))
            head_ok = "Model" in head_text and "Score" in head_text
        out = []
        for row in re.findall(r"<tr[^>]*>(.*?)</tr>", table, re.S):
            cells = re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", row, re.S)
            if len(cells) < 4:
                continue
            # model: span[title] first (2026-11 display-name layout — the
            # full string survives CSS truncation in the attr), then the
            # first span (2026-10 kebab layout; span[1] is org/license)
            tm = re.search(r'<span[^>]*\btitle="([^"]+)"', cells[2])
            if tm:
                model = _u(tm.group(1)).strip()
            else:
                spans = re.findall(r"<span[^>]*>(.*?)</span>", cells[2], re.S)
                model = _u(re.sub(r"<[^>]+>", "", spans[0])).strip() if spans else ""
            if not model or model.lower() == "model":
                continue  # header-duplicate row inside tbody
            # score: leading integer of the Score cell's first span
            s_spans = re.findall(r"<span[^>]*>(.*?)</span>", cells[3], re.S)
            s_text = _u(re.sub(r"<[^>]+>", "", s_spans[0])).strip() if s_spans \
                else re.sub(r"<[^>]+>", "", cells[3]).strip()
            sm = re.match(r"^(\d+)", s_text)
            if not sm:
                continue
            out.append({"model": model, "score": int(sm.group(1))})
        candidates.append((head_ok, out))
    best = None
    for head_ok, out in candidates:
        if not out:
            continue
        if best is None or (head_ok, len(out)) > (best[0], len(best[1])):
            best = (head_ok, out)
    return best[1] if best else []


# stats-68: vintage stamp for the doc — set ONLY by the prior-public
# recovery (the published doc's own timestamp). Field absent = arena cells
# are live-fresh (same vintage as the doc timestamp).
ARENA_TEXT_ASOF = None

# stats-80: the leaderboard publish date carried by the HF dataset rows
# (leaderboard_publish_date). Surfaced into the doc as
# arena_text_publish_date so a lagging/missed upstream publish is visible
# in the shipped artifact instead of silently freezing the column
# (2026-11-12: text configs were 2 publishes behind while agent_* updated —
# 'Claude Fable 5.2' had no Arena cell and nothing in the doc said why).
ARENA_TEXT_PUBLISH_DATE = None

# stats-88: the agent config's leaderboard_publish_date — the Overall board's
# own vintage stamp, surfaced into the doc as `arena_overall_asof` so the
# measured half of the merged Arena column is auditable exactly like the
# text half (stats-80 pattern).
ARENA_OVERALL_PUBLISH_DATE = None

# stats-82: Epoch Capabilities Index (ECI) — first-class composite column.
# Source CSV (CC-BY 4.0, Epoch AI): https://epoch.ai/data/eci_scores.csv —
# one row per model: eci estimate, 90% credible-interval bounds, release
# date. ECI is a latent capability index (~130-175 at the frontier), NOT a
# 0-100 benchmark score: cells ship RAW (never rescaled, never in the
# Overall blend, never in the avg-set machinery), intervals ride models_meta
# and the doc gets `eci_asof` + `eci_source` so the vintage is auditable.
# Refits shift historical values — expected per Epoch's own FAQ; our
# per-refresh snapshot is the audit trail.
ECI_CSV_URL = "https://epoch.ai/data/eci_scores.csv"
ECI_ASOF = None

# stats-68: last-resort arena mirror = our own last published document.
RESULTS_PUBLIC_PATH = os.path.join(PUBLIC_DIR, "benchmark_results.json")


def _arena_recover_from_public():
    """
    stats-68 (2026-10-30, Ibrahim): last-resort Arena.ai Text source.

    2026-10-29: Cloudflare extended the managed challenge to the z-ai
    page_reader service too (28,840-byte "Just a moment…" wall on both fetch
    paths, deterministic across 7 attempts; re-probed 2026-10-30). Probing
    the Wayback Machine showed its closest capture of /leaderboard/text is
    2026-10-08 — OLDER than our own last published doc. So the freshest
    honest arena mirror left is the previous public/benchmark_results.json
    itself (arena vintage = its `timestamp`).

    Cells are stored rescaled to 0-100 ((elo-900)/650 per _benchmark_scale);
    this rebuilds the raw Elo so the normal rescale round-trips the
    published cell exactly (93.7 -> 1509.05 -> 93.7). No guard checks cell
    values, and the doc gets `arena_text_asof` so the vintage is auditable.
    Live re-scraping resumes automatically (and re-stamps the doc) as soon
    as the wall lifts — the live paths always run first.

    Returns [(name, raw_elo)] — same shape as the live paths.
    """
    global ARENA_TEXT_ASOF
    try:
        with open(RESULTS_PUBLIC_PATH) as f:
            pub = json.load(f)
        asof = pub.get("timestamp") or "unknown"
        rows = (pub.get("unified_closed") or []) + (pub.get("unified_open") or [])
        out = []
        for r in rows:
            v = (r or {}).get("Arena.ai Text")
            if isinstance(v, (int, float)) and 0 < v <= 100 and r.get("name"):
                out.append((r["name"], round(v / 100.0 * 650.0 + 900.0, 1)))
        if len(out) >= 200:
            ARENA_TEXT_ASOF = asof
            print(f"    [prior-public recovery] {len(out)} arena cells adopted "
                  f"from the published doc (vintage {asof}) — Cloudflare wall "
                  f"active; live re-scrape resumes when it lifts")
            # same dict shape as the live paths (model/score keys);
            # display=True marks names that are ALREADY canonical —
            # they must bypass _kebab_to_model_name (it mangles display
            # dashes: 'GPT-6 Astra' -> 'GPT 6 Astra')
            return [{"model": n, "score": s, "display": True} for n, s in out]
        print(f"    [prior-public recovery] only {len(out)} usable cells — refusing")
    except Exception as e:  # noqa: BLE001
        print(f"    [prior-public recovery] failed: {e}")
    return []


ECI_CACHE = os.path.join(TMP_DIR, "bench_Epoch_ECI.json")


def _eci_parse_csv(csv_text):
    """stats-82: parse the ECI model-scores CSV body into
    {norm_key: {eci, lo, hi, vintage}}. Ambiguity rule: two upstream rows
    that collapse onto one normKey with DIFFERENT values drop the key
    entirely — a wrong join ships wrong numbers silently (stats-81 lesson),
    so we never guess."""
    import csv as _csv
    import io as _io
    out = {}
    for r in _csv.DictReader(_io.StringIO(csv_text)):
        name = (r.get("Model") or "").strip()
        try:
            eci = float(r["eci"])
            lo = float(r["eci_ci_low"])
            hi = float(r["eci_ci_high"])
        except (KeyError, TypeError, ValueError):
            continue
        if not name:
            continue
        k = normalize_model_name(name)
        if k in out and out[k]["eci"] != eci:
            print(f"    [ECI] ambiguous key {k!r} — skipped")
            out.pop(k)
            continue
        out[k] = {"eci": eci, "lo": lo, "hi": hi,
                  "vintage": (r.get("date") or "").strip()[:10]}
    return out


def fetch_eci_scores(attempts=3):
    """
    stats-82 (2026-11-16, Ibrahim approved): fetch the Epoch Capabilities
    Index model-scores CSV (CC-BY 4.0, epoch.ai/data/eci_scores.csv).

    Plain HTTPS GET, no auth, no JS — csv module already in the stdlib.
    Rows: Model, Display name, eci, eci_ci_low, eci_ci_high, date, ….
    The 1-column cache mirrors the bench_<station>.json pattern so combine
    runs (BENCH_CACHE_TTL) reuse a fetch made minutes earlier and a flaky
    epoch.ai response cannot regress the doc: on failure we fall back to a
    cache of ANY age (ECI moves slowly — a stale honest cell beats a
    dropped column) and stamp the cell vintage in models_meta.eci_vintage.

    Returns {norm_key: {"eci": float, "lo": float, "hi": float,
                        "vintage": "YYYY-MM-DD"}} and sets ECI_ASOF
    (fetch date). Empty dict on total failure — the column ships as
    honest gaps (cells retained from the prior doc by the attach step).
    """
    global ECI_ASOF

    today = time.strftime("%Y-%m-%d")
    for attempt in range(1, attempts + 1):
        try:
            req = urllib.request.Request(ECI_CSV_URL,
                                         headers={"User-Agent": "benchmark-arena-scraper"})
            with urllib.request.urlopen(req, timeout=60) as resp:
                text = resp.read().decode("utf-8")
            out = _eci_parse_csv(text)
            if out:
                try:
                    with open(ECI_CACHE, "w") as f:
                        json.dump({"asof": today, "rows": out}, f)
                except OSError:
                    pass
                ECI_ASOF = today
                print(f"    [ECI] fetched {len(out)} model scores "
                      f"(epoch.ai/data/eci_scores.csv, CC-BY 4.0)")
                return out
            print(f"    [ECI] attempt {attempt}: 0 usable rows")
        except Exception as e:  # noqa: BLE001
            print(f"    [ECI] attempt {attempt} failed: {e}")
        time.sleep(8)
    # ladder: stale cache of ANY age (archive-over-remove beats a gap)
    try:
        with open(ECI_CACHE) as f:
            payload = json.load(f)
        out = payload.get("rows") or {}
        if out:
            ECI_ASOF = payload.get("asof") or today
            print(f"    [ECI] live fetch failed — stale cache adopted "
                  f"({len(out)} rows, asof {ECI_ASOF})")
            return out
    except (OSError, ValueError):
        pass
    print("    [ECI] no live data and no cache — column ships as prior-doc retention only")
    return {}


def attach_eci_cells(closed_table, open_table, models_meta=None, eci_map=None):
    """
    stats-82: write ECI cells onto EXISTING unified rows (never create rows
    — ECI-only models stay out of the leaderboard; admission remains with
    the benchmark stations). Strict join: normalize_model_name equality
    ONLY — no fuzzy, no alias guessing (stats-81 lesson: wrong joins ship
    wrong numbers silently). Cells are RAW ECI values, never rescaled, and
    the doc-level EXCLUDE_FROM_AVG machinery never sees them because they
    attach after build_unified_table.

    Archive-over-remove (Ibrahim principle, 2026-11-16): a row whose ECI
    vanished from the fresh CSV keeps its previous published cell with its
    old vintage — we archive, we never erase. models_meta[name] carries
    eci_ci=[lo,hi] + eci_vintage for the UI badge/tooltip.
    """
    rows = [r for r in (closed_table + open_table) if r.get("name")]
    if eci_map is None:
        eci_map = fetch_eci_scores()
    matched = 0
    meta = models_meta if models_meta is not None else {}
    for r in rows:
        k = normalize_model_name(r["name"])
        hit = eci_map.get(k)
        if hit is None:
            continue
        r["Epoch ECI"] = hit["eci"]
        rec = meta.setdefault(r["name"], {})
        rec["eci_ci"] = [hit["lo"], hit["hi"]]
        rec["eci_vintage"] = hit["vintage"]
        matched += 1
    # retention: prior published cells survive where the fresh CSV lacks them
    adopted = 0
    if matched < len(rows):
        try:
            with open(RESULTS_PUBLIC_PATH) as f:
                pub = json.load(f)
            prior_rows = {}
            for rr in (pub.get("unified_closed") or []) + (pub.get("unified_open") or []):
                if isinstance(rr, dict) and rr.get("name") and rr.get("Epoch ECI") is not None:
                    prior_rows[rr["name"]] = rr
            prior_meta = pub.get("models_meta") or {}
            for r in rows:
                if r.get("Epoch ECI") is not None or r["name"] not in prior_rows:
                    continue
                pr = prior_rows[r["name"]]
                r["Epoch ECI"] = pr["Epoch ECI"]
                rec = meta.setdefault(r["name"], {})
                pm = prior_meta.get(r["name"]) or {}
                if pm.get("eci_ci"):
                    rec["eci_ci"] = pm["eci_ci"]
                if pm.get("eci_vintage"):
                    rec["eci_vintage"] = pm["eci_vintage"]
                adopted += 1
        except (OSError, ValueError):
            pass
    # curation report: ECI models our rows do not cover (frontier feed for
    # "new models to evaluate"; NEVER auto-joined)
    covered_keys = {normalize_model_name(r["name"]) for r in rows}
    unmatched = [k for k in eci_map if k not in covered_keys]
    print(f"    [ECI] attached {matched} cells "
          f"(+{adopted} retained from the prior doc); "
          f"{len(unmatched)} ECI-only models not in our catalog (not joined)")
    if unmatched:
        sample = sorted(unmatched)[:12]
        print(f"    [ECI] unmatched sample: {', '.join(sample)}")
    return matched, adopted


def _arena_fetch_dataset(attempts=4):
    """
    stats-70 (2026-11-02): PRIMARY Arena.ai Text source — the official
    leaderboard dataset Arena's own org publishes on HuggingFace:
    lmarena-ai/leaderboard-dataset (CC-BY-4.0; "updated each day we do a
    leaderboard update" per the Arena org in HF discussions #80/#85).

    Config 'text_style_control' + category 'overall' is the exact pair the
    site's chat/text table renders — verified 2026-11-02: rank 1
    'Gemini 4 Carbon (High)' = 1528 with 4,403 votes, identical to the live
    page (the plain 'text' config carries unadjusted ratings, 1540 — do NOT
    mix them; the style-controlled scale is what our Arena column always
    carried).

    Fetched via the datasets-server /filter API: plain JSON over HTTPS, no
    auth, no Cloudflare wall, no new dependencies (urllib already in use),
    100 rows/page — 419 rows -> 5 calls. Names arrive as DISPLAY names
    ("Claude Opus 5.5 (High)") and are flagged display=True so they bypass
    _kebab_to_model_name (same contract as the stats-68 recovery, whose
    names are canonical too).

    Returns [] on any failure — the ladder (manual drop / page_reader /
    eval / prior-public) stays in charge.
    """
    for attempt in range(attempts):
        out = []
        pub_dates = set()
        try:
            offset, total = 0, 0
            while True:
                params = {
                    "dataset": "lmarena-ai/leaderboard-dataset",
                    "config": "text_style_control",
                    "split": "latest",
                    "where": '"category"=\'overall\'',
                    "offset": offset,
                    "length": 100,
                }
                api = ("https://datasets-server.huggingface.co/filter?"
                       + urllib.parse.urlencode(params))
                req = urllib.request.Request(
                    api, headers={"User-Agent": "benchmark-arena-scraper"})
                # datasets-server is erratic under load (observed 2026-11-02:
                # 0.4s / 0.4s / 42s on identical calls, plus 502s) — the
                # generous read timeout + retries absorb the slow tail.
                with urllib.request.urlopen(req, timeout=60) as resp:
                    payload = json.load(resp)
                rows = payload.get("rows") or []
                total = payload.get("num_rows_total") or 0
                for wrap in rows:
                    r = wrap.get("row") or {}
                    name = r.get("model_name")
                    rating = r.get("rating")
                    pd = r.get("leaderboard_publish_date")
                    if isinstance(pd, str) and pd[:10]:
                        pub_dates.add(pd[:10])
                    if isinstance(name, str) and isinstance(rating, (int, float)):
                        # site renders the rounded integer (1527.5 -> 1528)
                        out.append({"model": name.strip(),
                                    "score": int(rating + 0.5),
                                    "display": True})
                offset += len(rows)
                if not rows or offset >= total or len(out) > 2000:
                    break
            if out:
                # stats-80: surface the dataset's own leaderboard publish
                # date - a lagging upstream publish otherwise freezes the
                # Arena column silently (2026-11-12: text configs sat 2
                # publishes behind agent_* and fresh models had no Arena
                # cell with nothing in the refresh output saying why).
                global ARENA_TEXT_PUBLISH_DATE
                if pub_dates:
                    ARENA_TEXT_PUBLISH_DATE = sorted(pub_dates)[-1]
                    try:
                        from datetime import date as _date
                        behind = (_date.today()
                                  - _date.fromisoformat(ARENA_TEXT_PUBLISH_DATE)).days
                    except ValueError:
                        behind = -1
                    print(f"    [hf dataset] leaderboard publish date: "
                          f"{ARENA_TEXT_PUBLISH_DATE}")
                    if behind > 3:
                        print(f"    [WARN] dataset publish date is {behind}d "
                              f"old - fresh arena rows will not appear until "
                              f"Arena's next text-table publish lands")
                print(f"    [hf dataset] {len(out)} rows "
                      f"(lmarena-ai/leaderboard-dataset, style-control overall)")
                return out
            print(f"    [hf dataset] attempt {attempt+1}: 0 rows")
        except Exception as e:  # noqa: BLE001
            print(f"    [hf dataset] attempt {attempt+1} failed: {e}")
        time.sleep(8)
    return []


def _arena_fetch_agent_dataset(attempts=4):
    """
    stats-88: PRIMARY Arena Overall source — the same official HF dataset
    (lmarena-ai/leaderboard-dataset, CC-BY-4.0), config 'agent',
    category 'overall'. This is the board the site's Overall tab renders:
    task-outcome deltas from agent work (Ibrahim, 2026-11-18: "the overall
    score is calculated from agent work on tasks, which is more
    representative"), 65 rows, published ~weekly (2026-11-15 vintage at
    implementation time — FRESHER than the text configs, which is the whole
    point: fresh flagships like Claude Fable 5.2 appear here long before
    the text table catches up).

    Scores are task-outcome deltas in [-1, 1] fraction; multiplied by 100
    into delta POINTS here (raw station unit, e.g. Fable 5.2 (Max) +28.6,
    Solar Pro 4 -23.9). The (lo, hi) delta ladder lives in
    _benchmark_scale('Arena.ai Overall') — one ladder shared by the station
    rescale AND the text-fill calibration (merge_arena_columns).

    Same fetch discipline as _arena_fetch_dataset: datasets-server /filter
    API, plain JSON, urllib only, generous timeout + retries (the service
    is erratic under load). Returns [] on any failure.
    """
    global ARENA_OVERALL_PUBLISH_DATE
    for attempt in range(attempts):
        out = []
        pub_dates = set()
        try:
            offset, total = 0, 0
            while True:
                params = {
                    "dataset": "lmarena-ai/leaderboard-dataset",
                    "config": "agent",
                    "split": "latest",
                    "where": "\"category\"='overall'",
                    "offset": offset,
                    "length": 100,
                }
                api = ("https://datasets-server.huggingface.co/filter?"
                       + urllib.parse.urlencode(params))
                req = urllib.request.Request(
                    api, headers={"User-Agent": "benchmark-arena-scraper"})
                with urllib.request.urlopen(req, timeout=60) as resp:
                    payload = json.load(resp)
                rows = payload.get("rows") or []
                total = payload.get("num_rows_total") or 0
                for wrap in rows:
                    r = wrap.get("row") or {}
                    name = r.get("model_name")
                    score = r.get("score")
                    pd = r.get("leaderboard_publish_date")
                    if isinstance(pd, str) and pd[:10]:
                        pub_dates.add(pd[:10])
                    if isinstance(name, str) and isinstance(score, (int, float)):
                        out.append({"model": name.strip(),
                                    "score": float(score) * 100.0,
                                    "display": True})
                offset += len(rows)
                if not rows or offset >= total or len(out) > 500:
                    break
            if out:
                if pub_dates:
                    ARENA_OVERALL_PUBLISH_DATE = sorted(pub_dates)[-1]
                    print(f"    [hf dataset] agent board publish date: "
                          f"{ARENA_OVERALL_PUBLISH_DATE}")
                deltas = [o["score"] for o in out]
                print(f"    [hf dataset] {len(out)} rows (lmarena-ai/"
                      f"leaderboard-dataset, agent overall; deltas "
                      f"{min(deltas):+.1f}..{max(deltas):+.1f})")
                return out
            print(f"    [hf dataset] attempt {attempt+1}: 0 agent rows")
        except Exception as e:  # noqa: BLE001
            print(f"    [hf dataset] attempt {attempt+1} failed: {e}")
        time.sleep(8)
    return []


def _arena_overall_recover_from_public():
    """
    stats-88 last-resort: rebuild the agent station from the previous
    published doc. models_meta[name].arena_source == 'overall' rows carry
    `arena_raw` — the exact raw delta the cell was built from — so the
    round-trip is lossless for the measured half of the column (the
    stats-68 pattern, but raw-delta keyed). Refusing under 20 rows: a
    partial recovery would silently shrink the Overall coverage.
    """
    global ARENA_OVERALL_PUBLISH_DATE
    try:
        with open(RESULTS_PUBLIC_PATH) as f:
            pub = json.load(f)
        meta = pub.get("models_meta") or {}
        rows = (pub.get("unified_closed") or []) + (pub.get("unified_open") or [])
        out = []
        for r in rows:
            m = meta.get(r.get("name") or "") or {}
            if m.get("arena_source") != "overall":
                continue
            raw = m.get("arena_raw")
            if isinstance(raw, (int, float)) and -60 < raw < 60:
                out.append({"model": r["name"], "score": float(raw),
                            "display": True})
        if len(out) >= 20:
            ARENA_OVERALL_PUBLISH_DATE = pub.get("arena_overall_asof")
            print(f"    [prior-public recovery] {len(out)} Overall cells "
                  f"adopted from the published doc (vintage "
                  f"{ARENA_OVERALL_PUBLISH_DATE})")
            return out
        print(f"    [prior-public recovery] only {len(out)} usable Overall "
              f"cells — refusing")
    except Exception as e:  # noqa: BLE001
        print(f"    [prior-public recovery] failed: {e}")
    return []


def scrape_arena_overall():
    """
    Arena Overall leaderboard (agent task-outcome deltas, ~-24..+29 points).
    stats-88 (Ibrahim, 2026-11-18 "add, don't replace" review): the Arena
    column becomes Overall-primary — this station feeds the measured half;
    models the Overall board does not list yet keep an Arena presence via
    the calibrated text fill (see merge_arena_columns). Ladder: HF
    datasets-server /filter (no wall, no auth, display names) -> prior-
    public recovery (raw deltas from meta.arena_raw). Returns
    [(name, raw_delta_points)].
    """
    data = _arena_fetch_agent_dataset()

    if not data:
        data = _arena_overall_recover_from_public()
        if data:
            print(f"    [recovery] adopted {len(data)} Overall models from "
                  f"the prior doc")

    if not data or not isinstance(data, list):
        print("    [WARN] No data for Arena Overall (HF dataset + prior-"
              "public recovery both failed)")
        return []

    models = []
    for item in data:
        if not isinstance(item, dict):
            continue
        raw_name = item.get("model", "")
        delta = item.get("score", 0)
        if not raw_name or not isinstance(delta, (int, float)) \
                or not (-60 < delta < 60):
            continue
        # Agent board names are display names with variant suffixes
        # ("Claude Fable 5.2 (Max)") — same convention the text board's
        # display names use; the unified-table normalizer folds the
        # parenthesized effort levels exactly as it does for text rows.
        models.append((raw_name, float(delta)))

    if not models:
        print("    [WARN] Arena Overall parsed but no valid delta rows")
        return []

    print(f"    Got {len(models)} models "
          f"(deltas {min(m[1] for m in models):+.1f}.."
          f"{max(m[1] for m in models):+.1f})")
    return models


def scrape_arena_text():
    """
    Arena.ai text leaderboard (Elo-based, ~953-1528 range).
    2026-11-02 (stats-70): PRIMARY source is now the official leaderboard
    dataset Arena's org publishes on HuggingFace (CC-BY-4.0,
    lmarena-ai/leaderboard-dataset) via the datasets-server /filter API —
    the same style-controlled ratings the site renders, no wall, no auth.
    It updates with every leaderboard publish, so the manual drop is only
    a mid-day refresh rung now.
    2026-10-14: arena.ai is behind a Cloudflare managed challenge the local
    headless browser cannot pass — primary path is now the z-ai page_reader
    service (server-rendered HTML, all ~415 rows), parsed by
    _parse_arena_text_html. The old agent-browser JS eval is kept as a
    fallback in case the wall is lifted (it would need span-based
    extraction now: model = Model-cell span[0], score = Score-cell span[0];
    the old <a>-link markup is gone).
    2026-10-29: the wall reached the page_reader service as well (stats-68):
    both live paths now return the 28,840-byte challenge page. Final layer
    is the prior-public recovery (_arena_recover_from_public) — the previous
    published doc is the freshest honest arena mirror (its 2026-10-25
    vintage beats the Wayback Machine's 2026-10-08 closest capture), and
    the doc is stamped `arena_text_asof` so the vintage is auditable.
    2026-11-01 (stats-69): arena.ai rebuilt the leaderboard — the table
    moved to /leaderboard/chat/text, names are now display names, and the
    wall held against every fetcher we have (page_reader challenge, local
    browser incl. a Turnstile click, curl_cffi Chrome TLS 403). New first
    source: data/arena_manual.html (gitignored) — a browser export of the
    table Ibrahim drops in, used only if younger than 36h. Live paths stay
    first in line for the day the wall lifts; prior-public recovery remains
    the last resort.
    Names: 2026-11 display names (HF dataset + manual drop + page_reader
    title attr) are used as-is; strict kebab slugs ('claude-opus-4-6-high',
    2026-10 layout) go through _kebab_to_model_name. Rows without a usable
    Elo (<900) are skipped.
    """
    url = "https://arena.ai/leaderboard/chat/text"
    drop_file = os.path.normpath(
        os.path.join(os.path.dirname(os.path.abspath(__file__)),
                     "..", "data", "arena_manual.html"))

    # stats-70 source -1: the official HF dataset (no wall, no auth). The
    # freshest honest Arena feed since 2026-11-02 — it updates with every
    # leaderboard publish and carries the exact style-controlled ratings
    # the site table renders. The manual drop below (when present and
    # <36h old) still overwrites it — a fresh browser export is by
    # definition newer than any published dataset snapshot.
    ds_data = _arena_fetch_dataset()
    data = ds_data

    # stats-69 source 0: manual drop file (fresh browser export — bypasses
    # the Cloudflare wall entirely)
    try:
        age_h = (time.time() - os.path.getmtime(drop_file)) / 3600.0
        if age_h < 36:
            with open(drop_file, encoding="utf-8") as f:
                data = _parse_arena_text_html(f.read())
            print(f"    [manual drop] {drop_file} ({age_h:.1f}h old) "
                  f"-> {len(data)} rows")
            if not data:
                data = ds_data  # unparsable drop — keep the dataset rows
        else:
            print(f"    [manual drop] {drop_file} is {age_h:.1f}h old "
                  f"(>36h) — skipped")
    except OSError:
        pass  # no drop file — the normal case while the wall is down

    # Primary: page_reader service (bypassed the Cloudflare challenge until
    # 2026-10-29; retried anyway — walls lift)
    if not data:
        page_html = _arena_fetch_html(url)
        if page_html:
            data = _parse_arena_text_html(page_html)
            print(f"    [page_reader] parsed {len(data)} rows from HTML table")

    # Fallback: local browser JS eval (pre-Cloudflare path; likely blocked)
    if not data:
        js = ("JSON.stringify(Array.from(document.querySelectorAll('table tbody tr'))"
              ".slice(0,500).map(tr => {"
              "  var c = tr.children;"
              "  var mc = c[2] ? c[2].querySelector('span') : null;"
              "  var model = mc ? mc.textContent.trim() : '';"
              "  var sc = c[3] ? c[3].querySelector('span') : null;"
              "  var scoreText = (sc ? sc.textContent : (c[3] ? c[3].textContent : '')).trim();"
              "  var scoreMatch = scoreText.match(/^(\\d+)/);"
              "  return {model: model, score: scoreMatch ? parseInt(scoreMatch[1]) : 0};"
              "}).filter(r => r.model && r.model.length > 3 && r.score > 0))")
        data = load_and_eval(url, js, wait_ms=12000)
        if data:
            print(f"    [browser eval] got {len(data)} rows")

    # stats-68: prior-public recovery (fresher than any archive mirror)
    if not data:
        data = _arena_recover_from_public()
        if data:
            print(f"    [recovery] adopted {len(data)} models from the prior doc")

    if not data or not isinstance(data, list):
        print(f"    [WARN] No data from Arena.ai text (HF dataset + "
              f"manual drop + page_reader + eval + "
              f"prior-public recovery all failed)")
        return []

    models = []
    for item in data:
        if not isinstance(item, dict):
            continue
        raw_name = item.get("model", "")
        elo = item.get("score", 0)
        if not raw_name or elo < 900:
            continue
        # stats-69: 2026-11 layout serves display names; prior-public
        # recovery names are canonical (stats-68 display flag). Only strict
        # kebab slugs ('claude-opus-4-6-high', 2026-10 layout) need the
        # conversion — the normalizer folds hyphen/space/case, so display
        # and kebab spellings join the same canonical row either way.
        if item.get("display"):
            name = raw_name
        elif re.fullmatch(r"[a-z0-9.]+(?:-[a-z0-9.]+)+", raw_name):
            name = _kebab_to_model_name(raw_name)
        else:
            name = raw_name
        if name and len(name) > 3:
            models.append((name, float(elo)))

    if not models:
        print("    [WARN] Arena.ai table parsed but no valid Elo rows")
        return []

    print(f"    Got {len(models)} models (Elo {min(m[1] for m in models):.0f}-{max(m[1] for m in models):.0f})")
    return models


def scrape_simplebench():
    """
    Scrape SimpleBench.com leaderboard via browser JS eval.
    Table has columns: Rank, Model, Score (AVG@5), Organization.
    Col 1 = model name, Col 2 = score percentage.

    stats-50: the legacy .slice(0,35) cap (pre-repo era, f40549d) silently
    dropped ~2/3 of the leaderboard (106 rows live) — every model ranked
    below #34 never reached the merge, e.g. Kimi K3. The cap is gone; the
    join layer + the >=2-benchmark row filter handle the extra rows.
    """
    url = "https://simple-bench.com/"
    js = (
        "Array.from(document.querySelectorAll('#leaderboardTable tr')).map(function(r){"
        "  var c=r.querySelectorAll('td');"
        "  if(c.length<3) return null;"
        "  return {model:c[1]?c[1].textContent.trim():'',"
        "          score:c[2]?c[2].textContent.trim():''};"
        "}).filter(Boolean)"
    )
    data = load_and_eval(url, js, wait_ms=10000)

    # stats-50: CURATED aliases only (house rule — no fuzzy matching; a wrong
    # alias is worse than an honest dash). Source label -> our canonical row.
    # Each entry verified against the source's own page context:
    #  - date-stamped labels are the FINAL point release aggregators track
    #    under the bare name (R1 05/28, V3 03-24, Gemini 2.5 Pro 06-05;
    #    the older (03-25) 2.5 Pro entry intentionally stays unmatched)
    #  - 'o3 (high)': o3 exists only as the 04-16 snapshot; (high) is its
    #    reasoning-effort label, not a variant
    #  - bare 'Claude Fable': the source lists 'Claude Fable 5.1' separately,
    #    so the bare label is the predecessor Fable 5 (81.9 < 86.6 ordering)
    SB_NAME_ALIASES = {
        "DeepSeek R1 05/28": "DeepSeek R1",
        "DeepSeek V3 03-24": "DeepSeek V3",
        "Gemini 2.5 Pro (06-05)": "Gemini 2.5 Pro",
        "o3 (high)": "o3 2025.04 16",
        "Claude Fable": "Claude Fable 5",
        # same model per the EQB user-approved equivalence (HF repo name
        # qwen/qwen3.8-2.4t-a95b)
        "Qwen 3.8 2.4T A95B": "Qwen3.8-Max",
        # stats-50: the space-form "max" strip + the truncated-family pass
        # would drop these flagship scores onto the PLUS rows (mid-tier).
        # Hyphenated targets keep "max" through normalize, so they form
        # their own (untracked, 1-bench) keys instead of polluting Plus.
        # Root fix in stats-51.
        "Qwen 3.7 Max": "Qwen3.7-Max",
        "Qwen 3.6 Max Preview": "Qwen3.6-Max",
    }

    # stats-50: entries whose identity is ambiguous under the current
    # normalize conventions — shipping them would put a score on the WRONG
    # row, and a wrong cell is worse than an honest dash. stats-51 revisits
    # with the normalize rework.
    SB_SKIP = {
        # the size-strip collapses every Llama 3.1 size onto one key; this
        # 405B score would land on the mixed row displayed as "8B"
        "Llama 3.1 405b instruct",
        # plain "V3.1" — we only track the Terminus Thinking edition; the
        # truncated-family pass would merge this onto that row
        "DeepSeek V3.1",
        # plain "Grok 4" (flagship) — we only track the Fast Chat variant;
        # the truncated-family pass would hang this score on that row
        "Grok 4",
        # GPT-5.2 base vs Pro vs Codex is a cross-source naming tangle (the
        # shipped row carries base-GPT-5.2 cells under a variant display);
        # both SimpleBench labels would add a variant score onto the wrong
        # identity — skip until the stats-51 normalize/variant rework
        "GPT-5.2 (high)",
        "GPT-5.2 Pro (xhigh)",
    }

    models = []
    skip = {'highest human score*', 'human baseline*'}
    if data and isinstance(data, list):
        for item in data:
            if not isinstance(item, dict):
                continue
            name = item.get("model", "").strip()
            score_str = item.get("score", "").strip().replace('%', '')
            if name.lower() in skip or name in SB_SKIP:
                continue
            name = SB_NAME_ALIASES.get(name, name)
            try:
                score = float(score_str)
                if 0 < score <= 100 and name:
                    models.append((name, score))
            except (ValueError, TypeError):
                pass
        print(f"    Got {len(models)} models")
    else:
        print(f"    [WARN] No data from SimpleBench JS eval, trying snapshot fallback...")
        snap = load_and_snapshot(url, 8000, depth=6)
        models = parse_simplebench(snap)
    return models


def parse_simplebench(snap):
    """Parse SimpleBench.com snapshot — cell table, col 1=model, col 2=score%."""
    models = parse_cell_table(snap, model_col=1, score_col=2, score_pct=True)
    # Filter out non-model rows (Human Baseline, etc.)
    skip = {'highest human score*', 'human baseline*'}
    models = [(n, s) for n, s in models if n.lower() not in skip]
    return models


def parse_arc_models(data):
    """stats-77: shared parse for scrape_arcprize — both layouts deliver a
    list of {model, score} dicts; scores arrive as '94.2%',
    '95.0%, $1.12/task' or '—' (no data). Percentage split + 0<s<=100 bound,
    same contract as every other station parser."""
    models = []
    if not data or not isinstance(data, list):
        return models
    for item in data:
        if not isinstance(item, dict):
            continue
        name = item.get("model", "").strip()
        # '95.0%, $1.12/task' → '95.0' (percentage before the first %)
        score_str = item.get("score", "").strip().split('%')[0].strip()
        try:
            score = float(score_str)
            if 0 < score <= 100 and name:
                models.append((name, score))
        except (ValueError, TypeError):
            pass
    return models


def scrape_arcprize():
    """
    Scrape ARC-AGI-2 from arcprize.org leaderboard via browser JS eval.

    2026-09 layout change (verified live): columns shrank to
      AI System | ARC-AGI-1 | ARC-AGI-2 | ARC-AGI-3
    (Author/Date/System Type columns removed) and each score cell now reads
    '95.0%, $1.12/task' — the percentage must be split off before float().
    The ARC-AGI-2 column index is derived from thead at runtime (fallback 2).
    All effort variants (None/Low/Medium/High/XHigh/Max) are extracted; the
    normalization pipeline strips config-level parentheticals and keeps the
    highest score per model.

    2026-11 layout change (verified live, stats-77): the leaderboard became
    ONE TABLE PER MODEL CARD inside DIV.leaderboard-model-card — model name
    in <caption>, one tbody row of best-per-benchmark scores, data-table
    headers clean ('ARC-AGI-2'), plus a sticky HEADER-CLONE table at index 0
    whose headers carry version suffixes ('ARC-AGI-2v2') and which has ZERO
    body rows. The old querySelector('table') grabbed the clone: 0 rows, and
    indexOf('ARC-AGI-2') missed ('ARC-AGI-2v2') — the benchmark silently
    vanished from the doc and the score basis reshaped (guard/unit parity
    caught it; merge hardening now carries missing benchmarks over).
    Card layout first (caption + prefix header match), legacy single-table
    layout kept as fallback.
    """
    url = "https://arcprize.org/leaderboard"
    js = (
        "(function() {"
        "  function headsOf(t) {"
        "    return Array.from(t.querySelectorAll('thead th'))"
        "      .map(function(th) { return th.textContent.trim(); });"
        "  }"
        "  function arc2Idx(heads) {"
        "    var i = heads.indexOf('ARC-AGI-2');"
        "    if (i >= 0) return i;"
        "    for (var j = 0; j < heads.length; j++) {"
        "      if (heads[j].indexOf('ARC-AGI-2') === 0) return j;"
        "    }"
        "    return -1;"
        "  }"
        "  var results = [];"
        "  var sawCard = false;"
        "  var tables = document.querySelectorAll('table');"
        "  for (var i = 0; i < tables.length; i++) {"
        "    var t = tables[i];"
        "    var cap = t.querySelector('caption');"
        "    var body = t.querySelector('tbody tr');"
        "    if (!cap || !body) continue;"
        "    sawCard = true;"
        "    var heads = headsOf(t);"
        "    var scoreIdx = arc2Idx(heads);"
        "    if (scoreIdx < 0) continue;"
        "    var c = body.querySelectorAll('td,th');"
        "    if (c.length <= scoreIdx) continue;"
        "    var name = cap.textContent.trim();"
        "    var score = c[scoreIdx] ? c[scoreIdx].textContent.trim() : '';"
        "    if (!name) continue;"
        "    results.push({model: name, score: score});"
        "  }"
        "  if (sawCard) return JSON.stringify(results);"
        "  var table = document.querySelector('table');"
        "  if (!table) return '[]';"
        "  var heads2 = headsOf(table);"
        "  var scoreIdx2 = arc2Idx(heads2);"
        "  if (scoreIdx2 < 0) scoreIdx2 = 2;"
        "  var rows = Array.from(table.querySelectorAll('tbody tr'));"
        "  for (var k = 0; k < rows.length; k++) {"
        "    var cc = rows[k].querySelectorAll('td');"
        "    if (cc.length <= scoreIdx2) continue;"
        "    var n = cc[0] ? cc[0].textContent.trim() : '';"
        "    var s = cc[scoreIdx2] ? cc[scoreIdx2].textContent.trim() : '';"
        "    if (!n || n.toUpperCase() === 'AI SYSTEM' || n.charAt(0) === '-') continue;"
        "    results.push({model: n, score: s});"
        "  }"
        "  return JSON.stringify(results);"
        "})()"
    )
    data = load_and_eval(url, js, wait_ms=8000)

    models = parse_arc_models(data)
    if data and isinstance(data, list):
        print(f"    Got {len(models)} entries (all variants, ARC-AGI-2)")
    else:
        print(f"    [WARN] No data from ARC-AGI-2")
    if data and isinstance(data, list) and not models:
        # stats-77: a parsed-but-empty ARC leaderboard used to wipe the
        # benchmark silently (valid empty dataset overwrote the basis).
        # Loud signal here; merge_full_scrape_into_public carries the
        # benchmark over from HEAD regardless.
        print("    [WARN] ARC-AGI-2 parsed to ZERO entries — treating as suspect,"
              " benchmark will be carried over from the shipped doc")
    return models


def parse_arcprize(snap):
    """Parse ARC-AGI-2 snapshot — 2026-09 layout: col 0=model, ARC-AGI-2 is
    the 3rd column (score cell '95.0%, $1.12/task' → percentage before %)."""
    models = parse_cell_table(snap, model_col=0, score_col=2, score_pct=True)
    models = [(n, s) for n, s in models if n.upper() != 'AI SYSTEM' and not n.startswith('-')]
    return models


_DA_RANK_RE = re.compile(r"^\d{1,3}\.$")
_DA_BAD_NAME_WORDS = ("preference", "quadrant", "task-specific", "win rate",
                      "elo rating", "show ", "more models", "sign in")


def _da_elo(line):
    """Parse an Elo token: bare 3-4 digit number (comma tolerated), 700-2000."""
    s = (line or "").replace(",", "").strip()
    if re.match(r"^\d{3,4}$", s):
        v = int(s)
        if 700 <= v <= 2000:
            return v
    return None


def _da_valid_name(name):
    """Plausible Design Arena model-name line."""
    if not (2 <= len(name) <= 60):
        return False
    if not re.match(r"^[A-Za-z(]", name):
        return False  # rejects concatenated numeric blobs / rank remnants
    if re.search(r"\d{5,}", name):
        return False  # belt & braces: no long digit runs in real model names
    if re.search(r"\d+(?:\.\d+)?s\s*#\d+", name):
        return False  # speed-table rows ("... 62.1s #106 ...") are NOT names
    low = name.lower()
    return not any(w in low for w in _DA_BAD_NAME_WORDS)


_DA_BADGE_LINES = ("moe", "new")


def _da_harvest_table(models, body):
    """
    PRIMARY harvest: the full leaderboard table rendered on the expanded page
    ("The Leaderboard | ... | Rank | Model | Elo Rating | ... | Time"), whose
    rows serialize as:  #N <NL> model name <NL> elo <NL> W/L <NL> win% <NL>
    +/- <NL> battles <NL> org <NL> time <NL> #N+1 ...
    We jump rank-token to rank-token: name = lines right after '#N' until the
    first Elo token; everything else (W/L, %, battles, org, time) is skipped.
    Returns the number of rows harvested.
    """
    start = body.find("The Leaderboard")
    region = body[start:] if start >= 0 else body
    lines = [ln.strip() for ln in region.split("\n") if ln.strip()]
    rank_re = re.compile(r"^#\d{1,3}$")
    i, n, count = 0, len(lines), 0
    while i < n:
        if rank_re.match(lines[i]):
            j = i + 1
            nm = []
            while (j < n and not rank_re.match(lines[j]) and _da_elo(lines[j]) is None):
                if lines[j].lower() not in _DA_BADGE_LINES:
                    nm.append(lines[j])
                j += 1
            if j < n and _da_elo(lines[j]) is not None and nm:
                name = " ".join(nm).strip()
                if _da_valid_name(name):
                    models.setdefault(name.lower(), (name, float(_da_elo(lines[j]))))
                    count += 1
                i = j + 1
                continue
        i += 1
    return count


def _da_parse_json_loose(raw):
    """Loose JSON parse of an agent-browser eval result (array or quoted string)."""
    if not raw:
        return None
    cleaned = raw.strip()
    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, str):
            return json.loads(parsed)
        return parsed
    except (json.JSONDecodeError, ValueError):
        pass
    lines = cleaned.split("\n")
    non_status = [ln.strip() for ln in lines
                  if ln.strip() and not ln.strip().startswith("✓")]
    for candidate in ("\n".join(non_status), *[ln for ln in reversed(non_status)]):
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, str):
                parsed = json.loads(parsed)
            if isinstance(parsed, (list, dict)):
                return parsed
        except (json.JSONDecodeError, ValueError):
            continue
    return None


def _da_body_text(raw):
    """Decode an agent-browser string eval result (multi-line body innerText)."""
    if not raw:
        return ""
    cleaned = raw.strip()
    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, str):
            return parsed
    except json.JSONDecodeError:
        pass
    lines = cleaned.split("\n")
    non_status = [ln.strip() for ln in lines
                  if ln.strip() and not ln.strip().startswith("✓")]
    try:
        parsed = json.loads("\n".join(non_status))
        if isinstance(parsed, str):
            return parsed
    except json.JSONDecodeError:
        pass
    return "\n".join(non_status)


def _da_parse_json_loose(raw):
    """Loose JSON parse of an agent-browser eval result (array or quoted string)."""
    if not raw:
        return None
    cleaned = raw.strip()
    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, str):
            return json.loads(parsed)
        return parsed
    except (json.JSONDecodeError, ValueError):
        pass
    lines = cleaned.split("\n")
    non_status = [ln.strip() for ln in lines
                  if ln.strip() and not ln.strip().startswith("\u2713")]
    candidates = ["\n".join(non_status)] + list(reversed(non_status))
    for candidate in candidates:
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, str):
                parsed = json.loads(parsed)
            if isinstance(parsed, (list, dict)):
                return parsed
        except (json.JSONDecodeError, ValueError):
            continue
    return None


def _da_body_text(raw):
    """Decode an agent-browser string eval result (multi-line body innerText)."""
    if not raw:
        return ""
    cleaned = raw.strip()
    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, str):
            return parsed
    except json.JSONDecodeError:
        pass
    lines = cleaned.split("\n")
    non_status = [ln for ln in lines if ln.strip() and not ln.strip().startswith("\u2713")]
    try:
        parsed = json.loads("\n".join(ln.strip() for ln in non_status))
        if isinstance(parsed, str):
            return parsed
    except json.JSONDecodeError:
        pass
    return "\n".join(non_status)


def _da_merge_climb(models, data):
    """Merge climb-rule results ({elo, text}) into models dict (first wins)."""
    if not isinstance(data, list):
        return
    for item in data:
        if not isinstance(item, dict):
            continue
        raw_elo = (item.get("elo") or "").strip()
        try:
            elo = float(raw_elo)
        except (ValueError, TypeError):
            continue
        if not (700 <= elo <= 2000):
            continue
        lines = [ln.strip() for ln in (item.get("text") or "").splitlines()
                 if ln.strip() and ln.strip().lower() not in _DA_BADGE_LINES]
        if not lines or lines[0] != raw_elo:
            continue  # ranked-row containers start with the bare Elo itself
        name = " ".join(lines[1:]).strip()
        if _da_valid_name(name):
            models.setdefault(name.lower(), (name, elo))


def _da_harvest_sequence(models, body):
    """
    Harvest (name, elo) pairs from the page's innerText line stream, tolerant to
    the site's non-deterministic expanded layouts (chart-style / numbered
    rank-first / flat streams). Three complementary scans, dedup by name:
      A. head chart run: from the first Elo token to the first rank token —
         rows are Elo-first ("1375 | Kimi | K3 | 1365 | ...").
      B. chart-style anywhere: any Elo token followed by 1+ name lines until
         the next Elo/rank token (covers degenerate flat-stream tails; rank-
         first rows reject themselves here because the next token is a rank).
      C. numbered rows: "N. | name... | elo" with N >= floor (the main list
         continues the un-ranked chart head; task sub-boards restart at 1).
         Extra guard: tail Elo must not exceed the head's min Elo (+2) so
         task-sub-board ratings can never leak into the overall list.
    """
    lines = [ln.strip() for ln in (body or "").split("\n")
             if ln.strip() and ln.strip().lower() not in _DA_BADGE_LINES]
    n = len(lines)
    elos = [None] * n
    ranks = [False] * n
    for i, ln in enumerate(lines):
        elos[i] = _da_elo(ln)
        ranks[i] = bool(_DA_RANK_RE.match(ln))

    # -- scan A: first contiguous Elo-first run (the ranked head block) --
    head_elos = []
    k = 0
    while k < n and not ranks[k]:
        if elos[k] is not None:
            j = k + 1
            nm = []
            while j < n and not ranks[j] and elos[j] is None:
                nm.append(lines[j])
                j += 1
            name = " ".join(nm).strip()
            if _da_valid_name(name):
                models.setdefault(name.lower(), (name, float(elos[k])))
                head_elos.append(elos[k])
            k = j
        else:
            k += 1

    # -- scan B: Elo-first rows anywhere (flat-stream tails) --
    k = 0
    while k < n:
        if elos[k] is not None:
            j = k + 1
            nm = []
            while j < n and not ranks[j] and elos[j] is None:
                nm.append(lines[j])
                j += 1
            name = " ".join(nm).strip()
            if _da_valid_name(name):
                models.setdefault(name.lower(), (name, float(elos[k])))
            k = j
        else:
            k += 1

    # -- scan C: numbered "N. | name... | elo" rows (ranked tail) --
    floor = (len(head_elos) + 1) if head_elos else 15
    head_min = min(head_elos) if head_elos else None
    k = 0
    while k < n:
        if ranks[k]:
            try:
                rank = int(lines[k][:-1])
            except ValueError:
                k += 1
                continue
            j = k + 1
            nm = []
            while j < n and not ranks[j] and elos[j] is None:
                nm.append(lines[j])
                j += 1
            if j < n and elos[j] is not None and nm:
                name = " ".join(nm).strip()
                ok = rank >= floor and _da_valid_name(name)
                if ok and head_min is not None and elos[j] > head_min + 2:
                    ok = False  # task-sub-board rating, not the overall list
                if ok:
                    models.setdefault(name.lower(), (name, float(elos[j])))
                k = j + 1
                continue
        k += 1


def scrape_design_arena():
    """
    Scrape Design Arena leaderboard via browser JS eval (stats-53/54 chart-row layout).
    Since 2026-09-29 the site renders the "Overall Frontend" list at
    /leaderboard/code (the root /leaderboard is now a graph view), defaults to
    the top ~20 rows behind a "Show N More" button, and re-renders the expanded
    tail in NON-DETERMINISTIC layouts across loads (per-row chart columns, a
    numbered "N. name elo" list, or a degenerate flat stream). Strategy:
      1. Click the visible "Show N More" button until it disappears
         (BenchLM-style loop with an elo-leaf-count growth guard).
      2. Scroll + harvest in multiple passes:
           - climb rule over Elo leaves (chart-column rows), and
           - innerText sequence harvest (_da_harvest_sequence) covering the
             numbered and flat-stream layouts.
         All rules dedup by model name (first harvest wins).
    Raw Elo (~700-1400) is returned and rescaled to 0-100 by _benchmark_scale.
    """
    url = "https://www.designarena.ai/leaderboard/code"

    # Click the VISIBLE+ENABLED "Show N More" button (All Models tab; the
    # Open-Weights tab's own button stays offsetParent==null until tabbed).
    js_click_more = ("(function() {"
                     "  var btns = Array.from(document.querySelectorAll('button'))"
                     "    .filter(function(b) {"
                     "      return /show \\d+ more/i.test(b.textContent)"
                     "        && !b.disabled && b.offsetParent !== null;"
                     "    });"
                     "  if (btns.length > 0) { btns[btns.length - 1].click(); return true; }"
                     "  return false;"
                     "})()")

    # Expansion-progress metric: number of Elo-like leaves currently rendered.
    js_count_elo = (
        "Array.from(document.querySelectorAll('*')).filter(function(e){"
        "  return e.children.length === 0 && /^\\d{3,4}$/.test((e.textContent||'').trim()) "
        "    && +e.textContent.trim() >= 700 && +e.textContent.trim() <= 2000;"
        "}).length"
    )

    # Climb-rule extraction: from each Elo leaf up to its ranked-row container.
    js_climb = (
        "(function(){"
        "  var leaves = Array.from(document.querySelectorAll('*')).filter(function(e){"
        "    return e.children.length === 0 && /^\\d{3,4}$/.test((e.textContent||'').trim()) "
        "      && +e.textContent.trim() >= 700 && +e.textContent.trim() <= 2000;"
        "  });"
        "  var out = [];"
        "  leaves.forEach(function(e){"
        "    var elo = e.textContent.trim();"
        "    var anc = e, t = (anc.innerText||'').trim(), guard = 0;"
        "    while (guard++ < 6 && t === elo && anc.parentElement){"
        "      anc = anc.parentElement; t = (anc.innerText||'').trim();"
        "    }"
        "    out.push({elo: elo, text: t});"
        "  });"
        "  return out;"
        "})()"
    )

    # -- session flow (manual, BenchLM-style, so the page survives clicking) --
    run_browser("close", timeout=10)
    time.sleep(0.5)
    print(f"  Opening: {url}")
    run_browser("open", url, timeout=90)
    time.sleep(1)
    print("  Waiting for load event...")
    run_browser("wait", "--load", "load", timeout=75)
    time.sleep(1)
    print("  Waiting 12000ms for JS rendering...")
    time.sleep(12)

    # -- expand: click "Show N More" until it disappears / count stalls --
    MAX_LOAD_CLICKS = 25
    prev_count = -1
    for click_round in range(MAX_LOAD_CLICKS):
        result = run_browser("eval", js_click_more, timeout=15)
        if not (result and "true" in result.strip()):
            if click_round == 0:
                print("  Show-more button not found, using initial rows only")
            break
        time.sleep(3)  # wait for the expanded rows to render
        n_res = run_browser("eval", js_count_elo, timeout=10)
        try:
            n_rows = int(str(n_res).strip().strip('"'))
        except ValueError:
            n_rows = -1
        print(f"  Clicked 'Show N More' (round {click_round+1}) → {n_rows} elo rows")
        if n_rows >= 0 and n_rows == prev_count:
            print("  Elo-row count stopped growing; expansion done")
            break
        prev_count = n_rows

    # -- harvest: scroll + climb-rule + innerText sequence rules, dedup by name --
    models = {}
    scrolls = [None, "bottom", "middle", "bottom", "top"]
    prev_total = -1
    for pass_no, where in enumerate(scrolls):
        if where == "bottom":
            run_browser("eval", "window.scrollTo(0, document.body.scrollHeight); 'ok'", timeout=10)
        elif where == "middle":
            run_browser("eval",
                        "window.scrollTo(0, document.body.scrollHeight / 2); 'ok'", timeout=10)
        elif where == "top":
            run_browser("eval", "window.scrollTo(0, 0); 'ok'", timeout=10)
        time.sleep(2)

        raw2 = run_browser("eval", "(document.body.innerText||'')", timeout=30)
        body = _da_body_text(raw2)
        table_rows = _da_harvest_table(models, body)
        raw = run_browser("eval", js_climb, timeout=60)
        _da_merge_climb(models, _da_parse_json_loose(raw))
        _da_harvest_sequence(models, body)

        total = len(models)
        print(f"  Harvest pass {pass_no+1} ({where or 'top'}): {total} unique models "
              f"(table rows: {table_rows})")
        if total >= 120 and total == prev_total:
            break
        prev_total = total
    run_browser("close", timeout=10)

    result = sorted(models.values(), key=lambda m: -m[1])[:400]
    if result:
        print(f"    Got {len(result)} models (Elo {min(m[1] for m in result):.0f}-"
              f"{max(m[1] for m in result):.0f})")
    else:
        print("    Got 0 models")
    if len(result) < 20:
        print("    [WARN] No data from Design Arena")
    return result


def scrape_deepswe():
    """
    Scrape DeepSWE leaderboard via browser innerText extraction.
    DeepSWE shows frontier models ranked by PASS@1 on long-horizon SWE tasks.
    Score is 0-100% (PASS@1). Model names are in kebab-case (e.g., claude-fable-5).

    The page now has two leaderboard views: a v1.1 chart (scores embedded in
    graphics, not text) and a v1 table (MODEL / PASS@1 / AVG COST / OUT TOK / STEPS).
    We target the v1 table by finding the "MODEL" + "PASS@1" header pair in the
    body text. Each row has: model-name, truncated effort tag (e.g. "ax]" from
    "[HIGH]"), score (e.g. "74%±4%"), then cost/tokens/steps.
    """
    url = "https://deepswe.datacurve.ai/"
    # Find the v1 table by locating MODEL + PASS@1 header lines in body text.
    # The v1 table may be outside <section> tags, so we search the full body.
    js = (
        "(function() {"
        "  var body = document.body.innerText || '';"
        "  var lines = body.split(String.fromCharCode(10));"
        "  var start = -1;"
        "  for (var i = 0; i < lines.length; i++) {"
        "    if (lines[i].trim() === 'MODEL' && i+1 < lines.length && lines[i+1].trim() === 'PASS@1') {"
        "      start = i; break;"
        "    }"
        "  }"
        "  if (start < 0) return 'MODEL HEADER NOT FOUND';"
        "  return lines.slice(start, start + 200).join(String.fromCharCode(10));"
        "})()"
    )
    # Use extended timeouts for DeepSWE (SPA can be slow to render)
    text = load_and_eval_text(url, js, wait_ms=12000,
                               timeouts={'open': 120, 'wait': 90, 'eval': 90, 'close': 15})

    models = []
    seen_names = set()
    if text and 'MODEL HEADER NOT FOUND' not in text:
        # Parse lines after the column headers (MODEL, PASS@1, ...)
        # Each model block is: model-name, truncated effort tag, score%±err%, $cost, tokens, steps
        # The effort tag is a truncated bracket label, e.g. "ax]" from "[HIGH]",
        # "[xhigh]", "igh]" from "[HIGH]", "edium]" from "[MEDIUM]".
        lines = text.split('\n')
        in_table = False
        for line in lines:
            stripped = line.strip()
            if stripped == 'MODEL':
                in_table = True
                continue
            if not in_table:
                continue
            # Stop at footer/pagination text
            if 'All models run on' in stripped or stripped.startswith('0%') and '20%' in stripped:
                break
            # Match model name (kebab-case with at least one hyphen)
            model_match = re.match(r'^([a-zA-Z][\w.]+-[\w.-]+)$', stripped)
            if model_match:
                raw_name = model_match.group(1)
                if raw_name.startswith('mini-') or raw_name.startswith('deep-'):
                    continue
                if raw_name in seen_names:
                    continue
                seen_names.add(raw_name)
                # Convert kebab-case to Title Case: "claude-fable-5" → "Claude Fable 5"
                display_name = raw_name.replace('-', ' ').title()
                # Fix known all-caps acronyms that Title Case mangles
                for acronym in ('GPT', 'GLM'):
                    display_name = re.sub(
                        rf'\b{acronym[0]}{acronym[1:].lower()}\b', acronym, display_name
                    )
                # Store the name; score will be on a subsequent line
                models.append({'name': display_name, 'score': None})
                continue
            # Skip truncated effort-level artifacts (e.g. "ax]", "igh]", "edium]", "[xhigh]")
            if re.match(r'^(\[?\w*\]?|\w+\])$', stripped) and models and models[-1]['score'] is None:
                continue
            # Match score line like "70%±4%" or "70% ±4%"
            score_match = re.match(r'^(\d+)%\s*[±]\s*\d+%$', stripped)
            if score_match and models and models[-1]['score'] is None:
                score = float(score_match.group(1))
                if 0 < score <= 100:
                    models[-1]['score'] = score
        # Convert to tuples, drop entries without scores
        result = [(m['name'], m['score']) for m in models if m['score'] is not None]
        print(f"    Got {len(result)} models (via innerText)")
        return result

    # Fallback 1: use page_reader and parse text content
    print("    Browser eval failed, trying page_reader fallback...")
    result = _scrape_deepswe_fallback()
    if result:
        return result

    # Fallback 2: use web-reader skill for raw HTML
    print("    page_reader failed, trying web-reader fallback...")
    return _scrape_deepswe_webreader()


def _scrape_deepswe_fallback():
    """Fallback: parse DeepSWE from page_reader text content."""
    url = "https://deepswe.datacurve.ai/"
    tmp_file = "/tmp/deepswe_webreader.json"
    cmd = ["z-ai", "function", "-n", "page_reader", "-a", json.dumps({"url": url}), "-o", tmp_file]
    try:
        subprocess.run(cmd, capture_output=True, text=True, timeout=90)
    except subprocess.TimeoutExpired:
        print("    page_reader timed out")
        return []

    with open(tmp_file) as f:
        html = json.load(f).get('data', {}).get('html', '')

    # Extract text and find model-score pairs
    text = re.sub(r'<[^>]+>', ' ', html)
    text = re.sub(r'\s+', ' ', text).strip()

    # Match patterns like "claude-fable-5 [high] Default 70%±4%" or "claude-fable-5 70%"
    pattern = re.compile(r'([\w][\w.-]+)\s+(?:\[[\w]+\]\s+\w+\s+)?(\d+)\s*%\s*[±]')
    seen = {}
    models = []
    for m in pattern.finditer(text):
        raw_name = m.group(1)
        score = int(m.group(2))
        if raw_name.startswith('mini-') or raw_name.startswith('deep-'):
            continue
        if raw_name in seen:
            continue
        seen[raw_name] = True
        display_name = raw_name.replace('-', ' ').title()
        # Fix known all-caps acronyms that Title Case mangles
        for acronym in ('GPT', 'GLM'):
            display_name = re.sub(
                rf'\b{acronym[0]}{acronym[1:].lower()}\b', acronym, display_name
            )
        if 0 < score <= 100:
            models.append((display_name, float(score)))

    print(f"    Got {len(models)} models (via page_reader fallback)")
    return models


def _scrape_deepswe_webreader():
    """Fallback 2: parse DeepSWE using z-ai web-reader for HTML table extraction."""
    url = "https://deepswe.datacurve.ai/"
    tmp_file = "/tmp/deepswe_webreader2.json"
    cmd = ["z-ai", "function", "-n", "web_reader", "-a", json.dumps({"url": url}), "-o", tmp_file]
    try:
        subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    except subprocess.TimeoutExpired:
        print("    web_reader timed out")
        return []

    try:
        with open(tmp_file) as f:
            result = json.load(f)
        html = result.get('data', {}).get('html', '') or result.get('html', '')
        if not html:
            # Try content field
            html = result.get('data', {}).get('content', '') or result.get('content', '')
    except Exception as e:
        print(f"    web_reader read error: {e}")
        return []

    if not html:
        print("    web_reader returned empty content")
        return []

    # Extract text and find model-score pairs from HTML
    text = re.sub(r'<[^>]+>', ' ', html)
    text = re.sub(r'\s+', ' ', text).strip()

    # Match patterns like "claude-fable-5 [high] Default 70%±4%" or "claude-fable-5 70%"
    pattern = re.compile(r'([\w][\w.-]+)\s+(?:\[[\w]+\]\s+\w+\s+)?(\d+)\s*%\s*[±]')
    seen = {}
    models = []
    for m in pattern.finditer(text):
        raw_name = m.group(1)
        score = int(m.group(2))
        if raw_name.startswith('mini-') or raw_name.startswith('deep-'):
            continue
        if raw_name in seen:
            continue
        seen[raw_name] = True
        display_name = raw_name.replace('-', ' ').title()
        for acronym in ('GPT', 'GLM'):
            display_name = re.sub(
                rf'\b{acronym[0]}{acronym[1:].lower()}\b', acronym, display_name
            )
        if 0 < score <= 100:
            models.append((display_name, float(score)))

    print(f"    Got {len(models)} models (via web_reader fallback)")
    return models


def _scrape_vending_bench_webreader():
    """Fallback: parse VendingBench from web-reader raw HTML."""
    url = "https://andonlabs.com/evals/vending-bench-2"
    tmp_file = "/tmp/vending_webreader.json"
    cmd = ["z-ai", "function", "-n", "page_reader", "-a", json.dumps({"url": url}), "-o", tmp_file]
    try:
        subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    except subprocess.TimeoutExpired:
        print("    page_reader timed out")
        return []

    try:
        with open(tmp_file) as f:
            html = json.load(f).get('data', {}).get('html', '')
    except Exception as e:
        print(f"    page_reader read error: {e}")
        return []

    # Extract table rows from HTML
    # Match <tr> blocks with <td> cells containing model name and dollar score
    raw_models = []
    # Find all table rows
    rows = re.findall(r'<tr[^>]*>(.*?)</tr>', html, re.DOTALL | re.IGNORECASE)
    for row in rows:
        cells = re.findall(r'<td[^>]*>(.*?)</td>', row, re.DOTALL | re.IGNORECASE)
        if len(cells) >= 3:
            # cell[0] = rank, cell[1] = model name, cell[2] = score
            name = re.sub(r'<[^>]+>', '', cells[1]).strip()
            score_str = re.sub(r'<[^>]+>', '', cells[2]).strip()
            name = re.sub(r'\s+New$', '', name)
            # Strip trailing provider parenthetical ("Kimi K3 (Moonshot)")
            name = re.sub(r'\s*\([^)]*\)\s*$', '', name).strip()
            # Score may contain variance: "$11,181.87 ± $2,094" — extract first
            # dollar amount (may be negative for bankrupt runs: "$-31.18")
            dollar_match = re.search(r'\$\s*(-?[\d,]+(?:\.\d+)?)', score_str)
            if not dollar_match:
                continue
            dollar_str = dollar_match.group(1).replace(',', '')
            try:
                dollars = float(dollar_str)
                if name:
                    raw_models.append((name, dollars))
            except (ValueError, TypeError):
                pass

    if not raw_models:
        return []

    # Normalize to 0-100 by top dollars; clamp negatives to 0.0; dedupe
    max_dollars = max(s for _, s in raw_models)
    models = [(n, max(0.0, round((s / max_dollars) * 100.0, 1))) for n, s in raw_models]
    models = _dedupe_vending_models(models)
    print(f"    Got {len(models)} models (web-reader fallback, max=${max_dollars:,.2f})")
    return models


def _dedupe_vending_models(models):
    """
    Collapse provider/effort variants into one entry per model, keep-best.

    VendingBench lists separate rows per inference provider ("Kimi K3
    (Moonshot)" vs "Kimi K3 (Fireworks)" — parenthetical already stripped
    by the caller) and per effort level ("Claude Opus 4.8 - High" vs
    "- Max").  We report a single score per model — the best — matching
    how other sources behave and how build_unified_table merges.
    """
    best = {}
    for n, s in models:
        k = normalize_model_name(n)
        if k and (k not in best or s > best[k][0]):
            best[k] = (s, n)
    return sorted([(n, s) for s, n in best.values()], key=lambda x: -x[1])


def scrape_vending_bench():
    """
    Scrape VendingBench 2 leaderboard via an interactive browser session.

    VendingBench scores are dollar amounts (roughly $-40 to $11,000)
    representing simulated vending machine business profit over a year
    (avg of 5 runs).  Scores are normalized to 0-100 by dividing by the
    top model's dollar amount, so they integrate cleanly with other
    benchmarks; negative balances (bankrupt runs) clamp to 0.0.

    Site UI (as of 2026-09): filter pills [Frontier | Open | All] with
    Frontier active by default — which hides open-weight models like
    Kimi K3 — and a "Show 51 more" button at the table footer (10 rows
    shown initially, 61 total under "All").  We click "All" first, then
    exhaust "Show N more" before extracting.  NOTE: the page has other
    sections with a plain "Show more" button, so the regex requires a
    digit to avoid clicking the wrong control.

    Name handling: the site suffixes inference providers in parentheses
    ("Kimi K3 (Moonshot)") and effort levels after a hyphen ("Claude
    Fable 5 - High"); trailing parentheticals are stripped and variants
    merged keep-best.  "New" badges are removed.
    """
    url = "https://andonlabs.com/evals/vending-bench-2"
    print(f"  Opening {url}...")
    run_browser("close", timeout=10)
    time.sleep(0.5)
    run_browser("set", "viewport", "1920", "1080", timeout=10)
    run_browser("open", url, timeout=60)
    time.sleep(1)
    run_browser("wait", "--load", "load", timeout=45)
    time.sleep(8)  # Svelte hydration

    # Click the "All" filter pill so open-weight models are listed too.
    js_click_all = ("(function(){var bs=Array.from(document.querySelectorAll('button'))"
                    ".filter(function(x){return x.textContent.trim()==='All'"
                    "&& x.offsetParent!==null;});"
                    "if(bs.length){bs[0].click();return 'clicked';}return 'notfound';})()")
    res = run_browser("eval", js_click_all, timeout=15)
    print(f"  'All' filter: {(res or '').strip()}")
    time.sleep(2)

    # Click "Show N more" until the button disappears (row-growth guard
    # against a stuck button).  Digit required — plain "Show more" buttons
    # belong to other page sections.
    js_click_more = ("(function(){var bs=Array.from(document.querySelectorAll('button'))"
                     ".filter(function(b){return /show\\s+\\d+\\s+more/i.test(b.textContent)"
                     "&& b.offsetParent!==null && !b.disabled;});"
                     "if(bs.length){bs[bs.length-1].click();"
                     "return bs[bs.length-1].textContent.trim();}return 'gone';})()")
    MAX_SHOW_MORE_CLICKS = 10
    prev_rows = -1
    for click_round in range(MAX_SHOW_MORE_CLICKS):
        res = run_browser("eval", js_click_more, timeout=15)
        if not res or "gone" in res.strip():
            if click_round == 0:
                print("  'Show N more' not found — using initial rows only")
            break
        time.sleep(2.5)  # wait for rows to render
        n_res = run_browser("eval",
                            "document.querySelectorAll('table tbody tr').length",
                            timeout=10)
        try:
            n_rows = int(str(n_res).strip().strip('"'))
        except ValueError:
            n_rows = -1
        print(f"  Clicked '{(res or '').strip()}' (round {click_round+1}) → {n_rows} rows")
        if 0 <= n_rows == prev_rows:
            print("  Row count stopped growing; pagination done")
            break
        prev_rows = n_rows

    # Extract every row: rank | model | money balance (th,td — rank is a th)
    js_extract = ("(function(){var t=document.querySelector('table');if(!t)return '[]';"
                  "return JSON.stringify(Array.from(t.querySelectorAll('tbody tr'))"
                  ".map(function(tr){var c=tr.querySelectorAll('th,td');"
                  "return {model:c[1]?c[1].textContent.trim():'',"
                  "score:c[2]?c[2].textContent.trim():''};}));})()")
    data = None
    for attempt in range(3):
        raw = run_browser("eval", js_extract, timeout=30)
        if raw:
            try:
                parsed = json.loads(raw.strip())
                data = json.loads(parsed) if isinstance(parsed, str) else parsed
                if data:
                    break
            except (json.JSONDecodeError, ValueError):
                pass
        time.sleep(2)

    run_browser("close", timeout=10)

    raw_models = []
    if data and isinstance(data, list):
        for item in data:
            if not isinstance(item, dict):
                continue
            name = item.get("model", "").strip()
            score_str = item.get("score", "").strip()
            # Remove "New" badge
            name = re.sub(r'\s+New$', '', name)
            # Strip trailing provider parenthetical: "Kimi K3 (Moonshot)" → "Kimi K3"
            name = re.sub(r'\s*\([^)]*\)\s*$', '', name).strip()
            if not name:
                continue
            # Parse the mean dollar amount — may be negative ("$-31.18")
            # and carries run variance ("$11,181.87 ± $2,094").
            dollar_match = re.search(r'\$\s*(-?[\d,]+(?:\.\d+)?)', score_str)
            if not dollar_match:
                continue
            try:
                dollars = float(dollar_match.group(1).replace(',', ''))
            except (ValueError, TypeError):
                continue
            raw_models.append((name, dollars))

    if not raw_models:
        print("    [WARN] No data from VendingBench browser eval, trying web-reader fallback...")
        return _scrape_vending_bench_webreader()

    # Normalize to 0-100 by the top dollar amount; bankrupt (negative)
    # runs clamp to 0.0 — "no profit" is the floor on this scale.
    max_dollars = max(s for _, s in raw_models)
    clamped = sorted({n for n, s in raw_models if s <= 0})
    models = [(n, max(0.0, round((s / max_dollars) * 100.0, 1))) for n, s in raw_models]
    models = _dedupe_vending_models(models)
    if clamped:
        print(f"    Negative balances clamped to 0.0: {clamped}")
    print(f"    Got {len(models)} models across Frontier+Open (normalized from $, "
          f"max=${max_dollars:,.2f})")
    return models


def scrape_swe_marathon():
    """
    Scrape SWE-Marathon leaderboard via browser JS eval.
    SWE-Marathon benchmarks long-horizon SWE tasks (20 multi-hour, binary pass/fail).
    Score is Resolution Rate % (PASS@1), 0-100.
    Each leaderboard entry is a div with model name text lines and a "XX.X%" score.
    """
    url = "https://swe-marathon.org/"
    js = (
        # Find all divs that contain a score pattern like "29.0%"
        "var all=Array.from(document.querySelectorAll('div'));"
        "var entries=[];"
        "for(var i=0;i<all.length;i++){"
        "  var text=all[i].innerText;"
        "  if(!text)continue;"
        # Must contain a standalone percentage score (not part of a paragraph)
        "  var lines=text.split('\\n');"
        "  var scoreLine='';"
        "  var modelLines=[];"
        "  for(var j=0;j<lines.length;j++){"
        "    var l=lines[j].trim();"
        "    if(l.match(/^\\d+\\.?\\d*%$/)&&parseFloat(l)>0&&parseFloat(l)<=100){"
        "      scoreLine=l;"
        "    }else if(l.length>0&&!l.match(/^[\\d\\s%]+$/)&&l!=='NEW'){"
        "      modelLines.push(l);"
        "    }"
        "  }"
        # Only keep entries that have both model text and a score, and are actual
        # leaderboard entries (contain known model keywords, not just any text)
        "  if(scoreLine&&modelLines.length>0){"
        "    var mName=modelLines.join(' ');"
        # Skip non-model entries (paragraphs, descriptions, stats like "12.8%")
        "    if(mName.toLowerCase().indexOf('trials with')>=0)continue;"
        "    if(mName.toLowerCase().indexOf('task resolution')>=0)continue;"
        "    if(mName.length>80)continue;"
        "    entries.push({name:mName,score:scoreLine});"
        "  }"
        "}"
        # Deduplicate by model name (keep first/highest occurrence)
        "var seen={};var deduped=[];"
        "for(var k=0;k<entries.length;k++){"
        "  var e=entries[k];"
        "  if(!seen[e.name]){seen[e.name]=true;deduped.push(e);}"
        "}"
        "JSON.stringify(deduped);"
    )
    raw = load_and_eval(url, js, wait_ms=10000)

    models = []
    folded = {}
    if raw and isinstance(raw, list):
        for item in raw:
            if not isinstance(item, dict):
                continue
            name = item.get("name", "").strip()
            score_str = item.get("score", "").replace('%', '')

            # Clean: remove "NEW", "/ Agent", "†"
            name = re.sub(r'\s*NEW\s*', ' ', name)
            name = re.sub(r'\s*/\s*\S+.*$', '', name).strip()
            name = re.sub(r'\s*†\s*', '', name).strip()

            # stats-97 (2026-11-29): the board now lists harness variants as
            # 'Model [effort] [harness]' rows ('GPT-6.2 Astra [max] [Codex]',
            # 'Gemini 4 Neon [xhigh] [Antigravity CLI]'). Fold onto the base
            # model name — effort and harness are measurement apparatus, not
            # model identity (MaxxBench precedent: mini-swe-agent runs are
            # stored on plain model rows). The board carries one variant per
            # model today; a fold collision keeps the first (rank order).
            base = re.sub(r'\s*\[[^\]]+\]', '', name).strip()
            if base and base != name:
                if base in folded:
                    print(f"    [WARN] SWE-Marathon fold collision on '{base}'"
                          f" - keeping first, dropped '{name}'")
                    continue
                folded[base] = name
                name = base

            try:
                score = float(score_str)
            except (ValueError, TypeError):
                continue

            if not name or not re.search(r'[a-zA-Z]', name):
                continue
            if re.search(r'(CHEATING|ATTEMPT|PASS RATE|AXIS|CHART)', name.upper()):
                continue
            if score < 0 or score > 100:
                continue
            models.append((name, score))

        print(f"    Got {len(models)} models (via JS eval)")
        return models

    print("    [WARN] No data from SWE-Marathon")
    return []


def scrape_frontierswe():
    """
    Scrape FrontierSWE leaderboard via browser JS eval (site V2 layout).
    FrontierSWE benchmarks SWE skill at frontier difficulty (34 tasks, 5 trials
    per task, 20-hour budget). Score used: Mean@5 score % (0-100) from the
    home-page leaderboard, which lists the top 10 models as Tailwind grid rows:
      rank | model (+harness sub-label) | score% (+±CI sub-label) | avg cost | time
    The legacy V1 table (/v1) uses a different task set and scale — not mixed in.
    """
    url = "https://frontierswe.com/"
    js = (
        "Array.from(document.querySelectorAll('div.grid'))"
        ".filter(function(d){return (d.className||'').indexOf('grid-cols-')>=0 "
        "&& d.textContent.indexOf('%')>=0;})"
        ".filter(function(d){return !Array.from(d.querySelectorAll('div.grid'))"
        ".some(function(x){return x!==d && (x.className||'').indexOf('grid-cols-')>=0 "
        "&& x.textContent.indexOf('%')>=0;});})"
        ".map(function(r){var c=r.children;"
        "function fl(el){return ((el&&el.innerText)||'').split('\\n')[0].trim();}"
        "return {model:fl(c[3]),score:fl(c[4]),cost:fl(c[6]),time:fl(c[7])};})"
    )
    data = load_and_eval(url, js, wait_ms=10000)

    models = []
    if data and isinstance(data, list):
        for item in data:
            if not isinstance(item, dict):
                continue
            name = item.get("model", "").strip()
            score_str = item.get("score", "").strip().replace('%', '')
            try:
                score = float(score_str)
                if 0 <= score <= 100 and name:
                    models.append((name, score))
            except (ValueError, TypeError):
                pass
        print(f"    Got {len(models)} models")
    else:
        print(f"    [WARN] No data from FrontierSWE")
    return models


def scrape_cybergem():
    """
    Scrape CyberGem (CyberGym) leaderboard — cybersecurity vulnerability analysis.
    Data source: static JSON at /assets/data/cybergem.json fetched via page_reader.
    Score field: score_10 (0-1 range, multiply by 100 for percentage).

    Dedup strategy: when the same model appears under multiple agents, prefer
    the **vendor's own agent** (Anthropic Agent for Claude, OpenAI Agent for GPT, etc.)
    since those are official submissions. Fall back to best single-trial score.

    Entries skipped:
    - Multi-model systems (e.g. MDASH uses GPT-5.4 + Claude Opus 4.6)
    - Knowledge-base-augmented agents (e.g. Crystalline with pre-seeded KB)
    - Cybersecurity-specific fine-tunes (e.g. GPT-5.5-Cyber)
    - 30-trial runs (not comparable to 1-trial results)
    """
    url = "https://www.cybergym.io/cybergym/"
    tmp_file = "/tmp/cybergem_data.json"

    # Fetch the main leaderboard page (reliable via page_reader)
    cmd = ["z-ai", "function", "-n", "page_reader", "-a", json.dumps({"url": url}), "-o", tmp_file]
    try:
        subprocess.run(cmd, capture_output=True, text=True, timeout=90)
    except subprocess.TimeoutExpired:
        print("    page_reader timed out")
        return []

    try:
        with open(tmp_file) as f:
            wrapper = json.load(f)
        html = wrapper.get('data', {}).get('html', '')
    except Exception as e:
        print(f"    page_reader read error: {e}")
        return []

    if not html:
        print("    page_reader returned empty content")
        return []

    # Try to extract JSON from a <script> tag containing level1 data
    # (the page may embed the data inline or load it via dataUrl)
    data = None

    # Strategy 1: find inline JSON data in script tags
    script_blocks = re.findall(r'<script[^>]*>(.*?)</script>', html, re.DOTALL)
    for sb in script_blocks:
        if 'level1' in sb and 'score_10' in sb:
            # Found data embedded in script
            json_match = re.search(r'((?:\{[^{}]*\}[^{}]*)*"level1"\s*:\s*\[.*?\])', sb, re.DOTALL)
            if json_match:
                try:
                    data = json.loads('{' + json_match.group(1))
                    break
                except json.JSONDecodeError:
                    pass

    # Strategy 2: extract dataUrl and fetch the JSON via page_reader
    if data is None:
        data_url_match = re.search(r'dataUrl\s*:\s*"([^"]+)"', html)
        if data_url_match:
            rel_url = data_url_match.group(1)
            # Make absolute
            if rel_url.startswith('/'):
                abs_url = 'https://www.cybergym.io' + rel_url
            else:
                abs_url = rel_url

            json_tmp = "/tmp/cybergem_json.json"
            cmd2 = ["z-ai", "function", "-n", "page_reader", "-a", json.dumps({"url": abs_url}), "-o", json_tmp]
            try:
                subprocess.run(cmd2, capture_output=True, text=True, timeout=90)
                with open(json_tmp) as f:
                    wrapper2 = json.load(f)
                html2 = wrapper2.get('data', {}).get('html', '')
                if html2:
                    json_str = html2
                    pre_match = re.search(r'<pre[^>]*>(.*?)</pre>', html2, re.DOTALL)
                    if pre_match:
                        json_str = pre_match.group(1)
                    else:
                        json_str = re.sub(r'<[^>]+>', '', html2).strip()
                    if json_str.strip():
                        data = json.loads(json_str)
            except (subprocess.TimeoutExpired, Exception):
                pass

    # Strategy 3: parse the HTML table directly
    if data is None:
        data = {"level1": []}
        # Parse <tr> rows from the table body
        rows = re.findall(r'<tr[^>]*>(.*?)</tr>', html, re.DOTALL)
        for row in rows:
            cells = re.findall(r'<td[^>]*>(.*?)</td>', row, re.DOTALL)
            if len(cells) < 3:
                continue
            # Skip sub-rows (indented with arrow)
            if 'lb-subrow' in row:
                continue
            # Extract model name from lb-entry-name span
            name_match = re.search(r'lb-entry-name[^>]*>(.*?)</span>', cells[1], re.DOTALL)
            if not name_match:
                continue
            raw_name = re.sub(r'<[^>]+>', '', name_match.group(1)).strip()
            # Extract score from lb-score div
            score_match = re.search(r'lb-score[^>]*>([\d.]+)%', cells[2])
            if not score_match:
                continue
            score_val = float(score_match.group(1)) / 100.0
            # Determine focus (agent vs model)
            is_agent = 'lb-focus-agent' in row
            focus = 'agent' if is_agent else 'model'
            # Extract agent name from lb-entry-meta
            meta_match = re.search(r'lb-entry-meta[^>]*>(.*?)</span>', cells[1], re.DOTALL)
            agent_meta = re.sub(r'<[^>]+>', '', meta_match.group(1)).strip() if meta_match else ''
            # Determine agent name
            agent_name = ''
            if is_agent:
                agent_name = raw_name
            elif 'Anthropic Agent' in row or 'Anthropic' in cells[1]:
                agent_name = 'Anthropic Agent'
            elif 'OpenAI Agent' in row or 'OpenAI' in row:
                agent_name = 'OpenAI Agent'
            elif 'Meta Agent' in row:
                agent_name = 'Meta Agent'
            elif 'Claude Code' in row:
                agent_name = 'Claude Code'
            elif 'Gemini CLI' in row:
                agent_name = 'Gemini CLI'
            elif 'Kimi Agent' in row:
                agent_name = 'Kimi Agent'
            elif 'Codex CLI' in row:
                agent_name = 'Codex CLI'
            elif 'OpenHands' in row:
                agent_name = 'OpenHands'
            # For model-focused rows, the model name is in the first entry-name
            # For agent-focused rows, the model name is in the meta (uses X)
            if is_agent:
                model_name = agent_meta.replace('uses ', '').strip()
            else:
                model_name = raw_name

            if model_name and score_val > 0:
                data["level1"].append({
                    "model": model_name,
                    "score_10": score_val,
                    "agent": agent_name,
                    "focus": focus,
                    "trials": 1,
                })

    entries = data.get('level1', [])
    if not entries:
        print("    [WARN] No entries found in CyberGem data")
        return []

    # Model-to-vendor-agent mapping for priority selection
    VENDOR_AGENTS = {
        'claude': 'Anthropic Agent',
        'gpt-': 'OpenAI Agent',
        'gpt ': 'OpenAI Agent',
        'o3-': 'OpenAI Agent',
        'o4-': 'OpenAI Agent',
        'gemini': 'Gemini CLI',
        'glm-': 'Claude Code',
        'deepseek': 'Claude Code',
        'muse': 'Meta Agent',
        'minimax': 'MopMonk Agent',
        'kimi': 'Kimi Agent',
    }

    def _get_vendor_agent(model_name):
        mn = model_name.lower()
        for prefix, agent in VENDOR_AGENTS.items():
            if mn.startswith(prefix):
                return agent
        return None

    # Filter and dedup
    SKIP_PATTERNS = ['Multi-model', 'GPT-5.5-Cyber']
    model_best = {}

    for e in entries:
        model = e.get('model', '')
        trials = e.get('trials', 1)
        agent = e.get('agent', '')
        focus = e.get('focus', 'model')
        score = e.get('score_10', 0) * 100.0

        # Skip non-comparable entries
        if any(p in model for p in SKIP_PATTERNS):
            continue
        # Skip knowledge-base-augmented agents
        if 'pre-seeded' in agent.lower() or 'knowledge base' in agent.lower():
            continue
        # Skip 30-trial entries (not comparable to 1-trial)
        if trials != 1:
            continue
        # Skip agent-focused entries that wrap a model with custom scaffolding
        # (unless it's the vendor's own agent, which is the official submission)
        vendor = _get_vendor_agent(model)
        if focus == 'agent' and agent != vendor:
            continue

        # For same model, prefer vendor agent score, then best score
        if model not in model_best:
            model_best[model] = {'score': score, 'agent': agent}
        else:
            existing = model_best[model]
            existing_vendor = _get_vendor_agent(model)
            if existing['agent'] != existing_vendor and agent == existing_vendor:
                model_best[model] = {'score': score, 'agent': agent}
            elif (existing['agent'] == existing_vendor) == (agent == existing_vendor):
                if score > existing['score']:
                    model_best[model] = {'score': score, 'agent': agent}

    models = [(m, info['score']) for m, info in sorted(model_best.items(), key=lambda x: -x[1]['score'])]
    print(f"    Got {len(models)} models")
    return models


# ── EQBench Creative Writing v3 ────────────────────────────────────────────
# eqbench.com/creative_writing.html — LLM-judged creative writing leaderboard.
# Data lives as a CSV string embedded in creative_writing.js (plain HTTP fetch,
# no browser automation needed). Primary metric: elo_score (pairwise LLM-judge
# Elo); the alternative rubric score saturates at the top (entire top-15 within
# 16.4-17.1) so Elo is the headline metric — see scripts/analyze_eqbench*.py.
# Non-core benchmark: EXCLUDE_FROM_AVG in build_unified_table.
EQBENCH_CW_JS_URL = "https://eqbench.com/creative_writing.js"
# Anon/cloaked test models (OpenRouter anonymity-protocol entries: temporary,
# unverified identity). Excluded from ingestion. Note: grok-3-beta /
# grok-4.20-beta look similar but are real legacy models and stay.
EQB_ANON_MODELS = {
    "horizon-alpha", "horizon-beta", "pony-alpha", "optimus-alpha",
    "quasar-alpha", "cypher-alpha", "sherlock-dash-alpha",
    "hunter-alpha", "ox-alpha",
}
# Site name -> our display name (same model, different naming convention).
# 'Qwen/Qwen3.8-2.4T-A95B' is the HF repo name of the model we list as
# Qwen3.8-Max (2.4T total / 95B active MoE). User-approved alias.
EQB_NAME_ALIASES = {
    "qwen3.8-2.4t-a95b": "Qwen3.8-Max",
}
# Footnotes rendered as ★ next to the model name (models_meta.alias_note).
EQBENCH_ALIAS_NOTES = {
    "Qwen3.8-Max": "Listed by EQBench as Qwen/Qwen3.8-2.4T-A95B (same model — HF repo name)",
}


def scrape_eqbench_cw():
    """
    Scrape EQBench Creative Writing v3 leaderboard, return [(name, elo), ...].

    Name handling:
    - '*' prefix on the site is NOT a reliable open-weight marker (Gemini rows
      are starred, Kimi-K2-Instruct is not) → stripped; classification is done
      by classify_model() like every other source.
    - HF org prefixes stripped ('zai-org/GLM-5.2' → 'GLM-5.2').
    - Trailing date suffixes stripped ('gpt-5-2025-08-07' → 'gpt-5').
    - Anon/cloaked models skipped (EQB_ANON_MODELS).
    - Aliases applied (EQB_NAME_ALIASES); footnotes recorded via
      EQBENCH_ALIAS_NOTES in main().
    - Same-name rows after cleanup: keep best (highest Elo).
    """
    import urllib.request
    req = urllib.request.Request(
        EQBENCH_CW_JS_URL,
        headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36"},
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            js = resp.read().decode("utf-8", "replace")
    except Exception as e:
        print(f"    fetch failed: {e}")
        return []

    m = re.search(r"leaderboardDataCreativeWritingV3\s*=\s*`(.*?)`", js, re.S)
    if not m or not m.group(1).strip():
        print("    [WARN] CSV block not found in creative_writing.js")
        return []
    lines = [l for l in m.group(1).strip().splitlines() if l.strip()]
    header = [h.strip() for h in lines[0].split(",")]
    try:
        i_name = header.index("model_name")
        i_elo = header.index("elo_score")
    except ValueError:
        print(f"    [WARN] unexpected CSV header: {header}")
        return []

    best = {}
    n_anon = 0
    for line in lines[1:]:
        parts = [p.strip() for p in line.split(",")]
        if len(parts) != len(header):
            continue
        try:
            elo = float(parts[i_elo])
        except (ValueError, TypeError):
            continue
        raw = parts[i_name].lstrip("*").strip()
        base = raw.split("/")[-1].strip()
        bare = re.sub(r"-\d{8}$", "", base).lower()
        if bare in EQB_ANON_MODELS:
            n_anon += 1
            continue
        name = EQB_NAME_ALIASES.get(bare, re.sub(r"-\d{8}$", "", base))
        if name and (name not in best or elo > best[name]):
            best[name] = elo

    models = sorted(best.items(), key=lambda x: -x[1])
    print(f"    Got {len(models)} models (excluded {n_anon} anon/cloaked)")
    return models


# ── LLM Chess (maxim-saplin) ────────────────────────────────────────────────
# maxim-saplin.github.io/llm_chess — multi-game chess simulations: the LLM
# plays Black via a structured dialog (get board → legal moves → UCI move)
# against a Random Player and the Komodo Dragon engine, Elo-anchored by
# Dragon's rated levels (125 × level). 3 illegal moves = loss, so it measures
# planning + protocol adherence. Peer-reviewed (NeurIPS FoRLM 2025).
# Data lives as a CSV string embedded in data.js (plain HTTP fetch).
# Primary metric: elo (~-823..+1550; negative = below the Dragon anchor pool).
# Non-core benchmark: EXCLUDE_FROM_AVG in build_unified_table.
LLM_CHESS_DATA_URL = "https://maxim-saplin.github.io/llm_chess/data.js"

# Org prefixes used by the site (local quant uploads + bedrock-style names).
# ONLY these are stripped — a generic "word." rule would eat names like
# qwen3.8-27b (dot = version separator there, not org separator).
_CHESS_ORG_PREFIXES = r"(?:unsloth|zai|google|amazon|minimax|meta)"


def _chess_clean_name(raw):
    """
    Strip llm_chess naming conventions that do NOT change model identity.
    Order matters: thinking-config suffixes first, then dates, then effort
    levels. Returns the cleaned base name (or None for ablation rows).
    """
    n = raw.strip()
    n = n.split("/")[-1]                                   # unsloth/qwen3.8-27b
    n = re.sub(rf"^{_CHESS_ORG_PREFIXES}[._](?=[A-Za-z0-9])", "", n, flags=re.I)
    n = re.sub(r"@.*$", "", n)                             # @q4_k_m @bf16 @PGN
    n = re.sub(r"\|.*$", "", n)                            # |isol_temp06
    n = re.sub(r"_adaptive.*$", "", n)                     # _adaptive-thinking-high
    n = re.sub(r"_thinking.*$", "", n)                     # _thinking_16000
    n = re.sub(r"-\d{4}-\d{2}-\d{2}.*$", "", n)            # -2026-07-09(-xhigh)
    n = re.sub(r"-\d{8}.*$", "", n)                        # -20251101(_thinking...)
    n = re.sub(r"-\d{4}$", "", n)                          # checkpoint codes -0528/-0324
    n = re.sub(r"-preview-\d{2}-\d{2}$", "", n)            # Google date code -preview-05-06
    n = re.sub(r"-(?:xhigh|high|medium|low|minimal)$", "", n)  # reasoning effort
    n = re.sub(r"-v\d+:\d+$", "", n)                       # HF revision -v1:0 (colon form ONLY:
                                                           # plain -v\d+ would eat real versions
                                                           # like deepseek-v3 → "deepseek")
    n = re.sub(r"-(?:preview|latest|-?001)$", "", n)       # release stage / build batch
    n = n.strip("-_ ")
    if not n or n.startswith("non-"):                      # 'non-*' = pipeline ablations
        return None
    return n


# Same model, different naming convention (keys = post-cleanup lowercase name,
# values = our exact unified display names). CURATED, explicit — no fuzzy
# matching. Generated + reviewed via scripts/curate_chess_aliases.py.
# Note: hyphenated versions on the site (claude-opus-4-7) mean decimals
# (Claude Opus 4.7) — normalize_model_name turns them into "4 7", so the
# decimal-named rows of ours need explicit aliases.
CHESS_NAME_ALIASES = {
    "claude-opus-4-5": "Claude Opus 4.5",
    "claude-opus-4-6": "Claude Opus 4.6",
    "claude-opus-4-7": "Claude Opus 4.7",
    "claude-opus-4-8": "Claude Opus 4.8",
    "claude-sonnet-4-5": "Claude Sonnet 4.5",
    "claude-sonnet-4-6": "Claude Sonnet 4.6",
    "claude-haiku-4-5": "Claude Haiku 4.5",
    "claude-opus-4-1": "Claude 4.1 Opus",   # word order differs on our side
    "grok-3-mini-beta": "grok 3 mini",
    "grok-4-fast-non-reasoning": "grok 4 fast chat",  # chat mode = non-reasoning variant
    "llama-4-maverick-17b-128e-instruct": "Llama 4 Maverick",
    "llama4-scout-17b-instruct": "Llama 4 Scout",
    "llama-3.3-70b": "llama 3.3 70b instruct",
}

# Footnotes rendered as ★ next to the model name (models_meta.alias_note).
CHESS_ALIAS_NOTES = {
    "grok 4 fast chat": "LLM Chess lists this model as grok-4-fast-non-reasoning (its non-reasoning/chat variant)",
    "Llama 4 Maverick": "LLM Chess lists this model under its HF name llama-4-maverick-17b-128e-instruct",
    "Llama 4 Scout": "LLM Chess lists this model under its HF name llama4-scout-17b-instruct-v1:0",
}

# Deliberately NOT ingested (collision traps found during curation — see
# scripts/curate_chess_aliases.py):
#   - Parameter-size traps: normalize_model_name strips param sizes, so these
#     local-quant entries would land on a DIFFERENT model's row:
#     qwen3.8-27b(+unsloth) → "qwen 3.8" == Qwen3.8-Max (2.4T API model!) key;
#     gpt-oss-20b → "gpt oss" == gpt-oss-120b key; gemma-3-12b/27b-it →
#     "gemma 3 it" == gemma 3 4b it key (queued today, excluded proactively).
#   - Standard-tier gpt-5/5.1/5.2/5.4/5.5 (+ -chat variants): we track only
#     their Pro/Codex/mini/nano variants. build_unified_table's truncated-
#     family merge folds the bare keys into those rows (verified live:
#     gpt-5.5 landed on GPT-5.5 Pro as 99.3) — that would fabricate Pro-tier
#     data from standard-tier games. Excluded.
#   - qwen-max / qwen-plus: versionless keys that could merge into the first
#     "qwen <version>" row (Qwen3.8-Max). Excluded defensively.
# NOT excluded (verified no collision): glm-4.7-flash, deepseek V3.2
# non-reasoning, grok-4-1-fast-*, grok-4-20-* etc. normalize to keys we don't
# track → chess-only entries, visible on the explorer page only.
CHESS_EXCLUDE_MODELS = {
    "qwen3.8-27b", "gpt-oss-20b", "gemma-3-12b-it", "gemma-3-27b-it",
    "gpt-5", "gpt-5.1", "gpt-5.2", "gpt-5.4", "gpt-5.5",
    "gpt-5-chat", "gpt-5.1-chat", "gpt-5.2-chat",
    "qwen-max", "qwen-plus",
}


def scrape_llmchess():
    """
    Scrape the LLM Chess leaderboard, return [(name, elo), ...].

    Name handling:
    - quant/org/date/effort suffixes stripped via _chess_clean_name().
    - CURATED aliases only (CHESS_NAME_ALIASES); no fuzzy matching.
    - ablation rows ('non-*') and known-collision local quants skipped.
    - rows without an Elo (queued models on the site) skipped.
    - same-name rows after cleanup: keep best (highest Elo).
    """
    import urllib.request
    req = urllib.request.Request(
        LLM_CHESS_DATA_URL,
        headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36"},
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            js = resp.read().decode("utf-8", "replace")
    except Exception as e:
        print(f"    fetch failed: {e}")
        return []

    m = re.search(r"const data\s*=\s*`(.*?)`", js, re.S)
    if not m or not m.group(1).strip():
        print("    [WARN] CSV block not found in llm_chess data.js")
        return []
    lines = [l for l in m.group(1).strip().splitlines() if l.strip()]
    header = [h.strip() for h in lines[0].split(",")]
    try:
        i_name = header.index("Player")
        i_elo = header.index("elo")
    except ValueError:
        print(f"    [WARN] unexpected CSV header: {header}")
        return []

    best = {}
    n_queued = 0
    n_excluded = 0
    for line in lines[1:]:
        parts = [p.strip() for p in line.split(",")]
        if len(parts) != len(header):
            continue
        try:
            elo = float(parts[i_elo])
        except (TypeError, ValueError):
            n_queued += 1  # queued models: being tested, no rating yet
            continue
        base = _chess_clean_name(parts[i_name])
        if base is None or base.lower() in CHESS_EXCLUDE_MODELS:
            n_excluded += 1
            continue
        name = CHESS_NAME_ALIASES.get(base.lower(), base)
        if name and (name not in best or elo > best[name]):
            best[name] = elo

    models = sorted(best.items(), key=lambda x: -x[1])
    print(f"    Got {len(models)} models "
          f"(skipped {n_queued} queued/no-elo, {n_excluded} excluded/ablation)")
    return models


# ── stats-93: MaxxBench (unLAP, mirrored by BenchLM.ai) ─────────────────
# Anti-memorization coding eval: 89 DeepSWE feature-implementation tasks with
# MUTATED instructions/starting code (median +17 lines / +3.5%), two attempts
# per model in the mini-swe-agent harness — pass rate over 178 attempts. The
# companion to our DeepSWE column: same task family, changed requirements, so
# a big DeepSWE−MaxxBench gap flags task memorization, not skill.
# SCALE: 0-100 pass rates — no _benchmark_scale entry (identity passthrough).
# NON-CORE: EXCLUDE_FROM_AVG in build_unified_table — 14-model coverage must
# never tilt the Score blend; the column is context-only, exactly like its
# DeepSWE sibling.
# SOURCE: unLAP runs the benchmark (github.com/unlap-labs/maxxbench,
# Apache-2.0 harness); the machine-readable board is BenchLM's public
# markdown mirror (plain GET, "Last updated" dated). BenchLM catalog data is
# CC BY-NC 4.0 — fine for this non-commercial, attribution-carrying project.
# Only their SELF-RUN table ("Run by MaxxBench" column) is taken; BenchLM's
# own 'Estimated' aggregates never touch this column. Doc stamps:
# maxxbench_asof + maxxbench_source.
MAXX_MD_URL = "https://benchlm.ai/md/benchmarks/maxxbench.md"
MAXX_ASOF = None  # "Last updated" date from the mirror, stamped on the doc

MAXX_ROW_RE = re.compile(
    r"^\|\s*(\d+)\s*\|"            # rank
    r"\s*\[([^\]]+)\]\("           # [Model]
    r"[^)]*\)\s*\|"                # (link target)
    r"\s*[^|]+\|"                  # creator column
    r"\s*([\d.]+)\s*%\s*\|",       # score with % sign
    re.M)


def scrape_maxxbench():
    """Scrape the MaxxBench leaderboard (BenchLM md mirror) → [(name, score)].

    Names are BenchLM's display spellings, which our canonical rows match
    exactly (all 14 verified 2026-11-20, incl. 'DeepSeek V4.1 Flash 1017'
    and 'DeepSeek V4 Flash 0731' — our own OR-derived snapshot names)."""
    global MAXX_ASOF
    import urllib.request
    req = urllib.request.Request(
        MAXX_MD_URL,
        headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36"},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            md = resp.read().decode("utf-8", "replace")
    except Exception as e:
        print(f"    fetch failed: {e}")
        return []
    m = re.search(r"Last updated:\s*([A-Za-z]+ \d{1,2}, \d{4})", md)
    if m:
        try:
            MAXX_ASOF = time.strftime("%Y-%m-%d", time.strptime(m.group(1), "%B %d, %Y"))
        except ValueError:
            MAXX_ASOF = None
    rows, seen = [], set()
    for rank, name, score in MAXX_ROW_RE.findall(md):
        name = name.strip()
        try:
            val = float(score)
        except ValueError:
            continue
        if not name or name.lower() in seen or not (0.0 <= val <= 100.0):
            continue
        seen.add(name.lower())
        rows.append((name, val))
    rows.sort(key=lambda x: -x[1])
    print(f"    Got {len(rows)} models (mirror asof {MAXX_ASOF or 'unknown'})")
    return rows


# ── Model Name Cleaning ───────────────────────────────────────────────────
# Org names that get appended to model names by some benchmark sites.
# Two lists: with-separator (e.g., "ModelName Anthropic") and without-separator
# (e.g., "GLM-5.2Z.AI", "Kimi K2.6Moonshot").
ORG_SUFFIXES = [
    r'Anthropic$', r'OpenAI$', r'Google$', r'xAI$', r'xai$',
    r'DeepSeek$', r'Z\.?AI$', r'z\.?ai$', r'MiniMax$', r'Minimax$',
    r'Nvidia$', r'nvidia$', r'Alibaba$', r'Meta$',
    r'Self-host$',  # BenchLM appends this to open-weight models
    r'\bModel$',  # CyberGem appends this to model-focused entries
    r'Moonshot\s*AI$',  # Two-word org names
    r'Moonshot$',  # Without AI suffix
    r'Xiaomi$',
]

# Status tags BenchLM appends after org names (e.g., "AnthropicSupported", "OpenAIEstimated")
_STATUS_TAG = r'(?:Supported|Estimated|Self-host)'

# Org names concatenated WITHOUT a separator (e.g., "GLM-5.2Z.AI", "Kimi K2.6Moonshot")
# Order matters: longer/more-specific first to avoid partial matches.
ORG_CONCATENATED = [
    r'Moonshot\s*AI' + _STATUS_TAG + r'$',
    r'Moonshot' + _STATUS_TAG + r'$',
    r'Xiaomi' + _STATUS_TAG + r'$',
    r'MiniMax' + _STATUS_TAG + r'$',
    r'Minimax' + _STATUS_TAG + r'$',
    r'DeepSeek' + _STATUS_TAG + r'$',
    r'Z\.?AI' + _STATUS_TAG + r'$',
    r'z\.?ai' + _STATUS_TAG + r'$',
    r'Anthropic' + _STATUS_TAG + r'$',
    r'OpenAI' + _STATUS_TAG + r'$',
    r'Google' + _STATUS_TAG + r'$',
    r'xAI' + _STATUS_TAG + r'$',
    r'xai' + _STATUS_TAG + r'$',
    r'Alibaba' + _STATUS_TAG + r'$',
    r'Nvidia' + _STATUS_TAG + r'$',
    r'nvidia' + _STATUS_TAG + r'$',
    r'Meta' + _STATUS_TAG + r'$',
    # Fallback: plain org names without status tag
    r'Moonshot\s*AI$',
    r'Moonshot$',
    r'Xiaomi$',
    r'MiniMax$',
    r'Minimax$',
    r'DeepSeek$',
    r'Z\.?AI$',
    r'z\.?ai$',
    r'Anthropic$',
    r'OpenAI$',
    r'Google$',
    r'Alibaba$',
    r'Nvidia$',
    r'nvidia$',
    r'Meta$',
]

def clean_model_name(name):
    """
    Remove org-name artifacts appended by some benchmark parsers.
    Handles both space-separated and concatenated org names,
    including BenchLM's status tags (Supported/Estimated/Self-host).
    """
    cleaned = name
    # 0. Pre-strip trailing status tags that may appear without an org name
    #    (e.g., a model name accidentally ending with "Supported")
    cleaned = re.sub(r'(?:Supported|Estimated)\s*$', '', cleaned)
    # 1. Remove org names with a separator (space/punctuation before them)
    for pattern in ORG_SUFFIXES:
        cleaned = re.sub(pattern, '', cleaned, flags=re.IGNORECASE)
    # 2. Remove org names concatenated directly onto model name (no separator),
    #    including optional status tags (Supported/Estimated/Self-host)
    for pattern in ORG_CONCATENATED:
        cleaned = re.sub(pattern, '', cleaned, flags=re.IGNORECASE)
    return cleaned.strip()


# ── Model Classification ──────────────────────────────────────────────────
# Explicit overrides: checked FIRST before any pattern matching.
# These handle exceptions where a model family is generally open/closed
# but a specific variant is the opposite.
CLOSED_OVERRIDES = [
    r'qwen\s*3[\.]?7\b',              # All Qwen3.7 variants are closed-source
    r'qwen\s*3[\.]?6\s*max',          # Qwen3.6 Max is also a closed API-only tier
]

OPEN_OVERRIDES = [
    # Add any known open-weight models that match closed patterns here
]

# Generic open-weight indicators
OPEN_INDICATORS = [
    'llama', 'mistral', 'mixtral', 'qwen', 'deepseek', 'gemma',
    'phi-', 'falcon', 'yi-', 'zephyr', 'command r', 'dbrx',
    'internlm', 'baichuan', 'vicuna', 'openchat', 'starling',
    'nous', 'wizardlm', 'olmo', 'solar', 'jamba',
    'minimax', 'kimi', 'mimo', 'nemotron', 'glm',
    'open-weight', 'open-source', 'open weight',
]

# Generic closed-source indicators (takes priority over open)
CLOSED_INDICATORS = [
    'gpt-', 'gpt4', 'gpt 4', 'claude', 'gemini', 'grok',
    'chatgpt', 'o1-', 'o3-', 'o4-',
]


def classify_model(name):
    """
    Classify a model as 'closed' or 'open-weight'.

    Priority order:
    1. Explicit override patterns (for known exceptions)
    2. Closed indicators (GPT, Claude, Gemini, Grok, etc.)
    3. Open indicators (Llama, Mistral, Qwen, DeepSeek, etc.)
    4. Default to closed (safer assumption)
    """
    raw = name.lower()
    # Clean org-name artifacts before classification
    cleaned = clean_model_name(name).lower()

    # 1. Check explicit overrides first
    for pattern in CLOSED_OVERRIDES:
        if re.search(pattern, cleaned):
            return 'closed'
    for pattern in OPEN_OVERRIDES:
        if re.search(pattern, cleaned):
            return 'open-weight'

    # 2. Check closed indicators (higher priority — no "but check open too" logic)
    for ci in CLOSED_INDICATORS:
        if ci in cleaned:
            return 'closed'

    # 3. Check open indicators
    for oi in OPEN_INDICATORS:
        if oi in cleaned:
            return 'open-weight'

    # 4. Default to closed
    return 'closed'


# ── Score Normalization ───────────────────────────────────────────────────
def _benchmark_scale(benchmark_name):
    """
    Return (raw_min, raw_max) for benchmarks that don't use 0-100 natively.
    Returns None for benchmarks already on 0-100 scale.

    Arena.ai Text: Elo-like scores (~953-1508 range, rescaled to 0-100).
    SWE-Marathon: resolve% (typically ~0-30 range, rescaled to 0-100).
    """
    if benchmark_name == "Arena.ai Text":
        return (900.0, 1550.0)  # Elo range, rescaled to 0-100
    if benchmark_name == "Arena.ai Overall":
        # stats-88: task-outcome delta points (agent board). 0 = baseline,
        # so 50 on the 0-100 ladder = "exactly at the agent baseline".
        # Expands with data like every other non-0-100 station.
        return (-30.0, 30.0)
    if benchmark_name == "SWE-Marathon":
        return (0.0, 30.0)   # theoretical ceiling for resolve%
    if benchmark_name == "Artificial Analysis":
        return (0.0, 100.0)  # Intelligence Index ~1-63, rescaled to 0-100
    if benchmark_name == "Design Arena":
        return (800.0, 1400.0)  # Elo range (top ~1396, pool floor ~809), rescaled to 0-100
    if benchmark_name == "EQBench CW":
        return (200.0, 2116.1)  # Judge Elo (floor llama-3.2-1b 200, top claude-opus-5 2116); expands with data
    if benchmark_name == "LLM Chess":
        return (-850.0, 1550.0)  # game Elo vs Random/Dragon anchors (floor deepseek-v3 -823, top gpt-5.6-sol-xhigh 1549.7); expands with data
    return None


def _rescale_score(raw_score, benchmark_name, all_scores_for_bench=None):
    """
    Rescale a score to 0-100 if the benchmark uses a non-standard range.
    Uses theoretical min/max from _benchmark_scale() if available.
    Falls back to min-max of actual scraped data if all_scores_for_bench provided.
    """
    scale = _benchmark_scale(benchmark_name)
    if scale is None:
        return raw_score  # already 0-100

    lo, hi = scale
    # If we have actual data and it exceeds theoretical range, expand
    if all_scores_for_bench:
        actual_lo = min(all_scores_for_bench)
        actual_hi = max(all_scores_for_bench)
        lo = min(lo, actual_lo)
        hi = max(hi, actual_hi)

    if hi == lo:
        return raw_score  # avoid division by zero
    return (raw_score - lo) / (hi - lo) * 100.0


def normalize_score(score, benchmark_name):
    """
    Normalize scores to 0-100 scale.
    Most benchmarks already use 0-100, but some may use different scales.
    NOTE: For benchmarks needing min-max scaling, use _rescale_score()
    with all_scores_for_bench instead — this function is a simple passthrough.
    """
    scale = _benchmark_scale(benchmark_name)
    if scale is None:
        return min(score, 100.0)
    # Can't do min-max without all scores — caller should use _rescale_score
    return score


# ── stats-88: the merged Arena column ─────────────────────────────────────
# Ibrahim (2026-11-18): "use the overall score then fill the missing scores
# with arena's text scores because of lack of data ... so everything falls
# into one arena column (no more new column for the same benchmark)".
#
# The two boards measure different things and rank the shared cohort
# differently (2026-11-18 audit: Spearman 0.53 over the 37 dual-listed rows;
# Gemini 4 Argon is #7 Overall vs #2 Text) — so a naive side-by-side rescale
# would ship cross-source orderings that are unverifiable at best and
# backwards at worst (text-filled 90s above measured Overall 50-74s). The
# fill therefore EQUATES the text Elo onto the Overall delta distribution
# by quantile: a text-only model's cell = the Overall delta at the same
# percentile of its own board. Monotone in Elo (text ordering preserved),
# bounded to the Overall board's observed range (no functional-form fit to
# extrapolate — the linear anchor fit tried first produced negative cells
# below the calibration range: R² 0.42, elo 1300 → delta −31), and it
# re-equates automatically as either board moves. Disclosure ships per cell
# (models_meta.arena_source/arena_raw + UI marker) and per doc
# (arena_overall_asof / arena_text_publish_date).

def _arena_ladder(agent_deltas):
    """The Overall (lo, hi) delta ladder, expanded exactly like
    _rescale_score expands a station's range with its actual data — must
    stay in lockstep with build_unified_table's station rescale so cell
    inversion is exact."""
    lo, hi = _benchmark_scale("Arena.ai Overall")
    if agent_deltas:
        lo = min(lo, min(agent_deltas))
        hi = max(hi, max(agent_deltas))
    return lo, hi


def _qq_quantile(pct, sorted_vals):
    """Linear-interpolated quantile of a sorted sample at pct in [0, 1].
    stdlib-only (no numpy in the scraper)."""
    n = len(sorted_vals)
    if n == 0:
        return None
    if n == 1:
        return sorted_vals[0]
    pos = min(max(pct, 0.0), 1.0) * (n - 1)
    i = int(pos)
    if i >= n - 1:
        return sorted_vals[-1]
    frac = pos - i
    return sorted_vals[i] * (1.0 - frac) + sorted_vals[i + 1] * frac


def merge_arena_columns(closed_table, open_table, all_results,
                        all_benchmarks, avg_benchmarks):
    """
    Fold the 'Arena.ai Text' (Elo) and 'Arena.ai Overall' (agent delta)
    stations into ONE shipped column named 'Arena':
      - Overall cell where the agent board lists the model (primary).
      - else quantile-equated text fill (see the stats-88 block above).
    Rows keep no trace of the two station keys; per_benchmark, the doc
    benchmarks list and the avg set all ship 'Arena' in the text station's
    position. Returns ({row_name: source}, {row_name: raw_value}) for the
    models_meta stamp (arena_source / arena_raw).
    """
    tx_scale = _benchmark_scale("Arena.ai Text") or (900.0, 1550.0)
    tx_lo, tx_hi = tx_scale
    rows = [r for r in (closed_table + open_table) if r.get("name")]

    ag_st = all_results.get("Arena.ai Overall")
    tx_st = all_results.get("Arena.ai Text")

    if ag_st and tx_st:
        ag_deltas = [s for _, s in ag_st["closed"] + ag_st["open"]]
        tx_elos = [s for _, s in tx_st["closed"] + tx_st["open"]]
        lo, hi = _arena_ladder(ag_deltas)
        ag_sorted = sorted(ag_deltas)
        tx_sorted = sorted(tx_elos)
        n_tx = len(tx_sorted)

        def _tx_pct(elo):
            import bisect as _bisect
            less = _bisect.bisect_left(tx_sorted, elo)
            same = _bisect.bisect_right(tx_sorted, elo) - less
            # mid-rank: fraction of the text board this Elo sits above
            return (less + 0.5 * same) / n_tx if n_tx else 0.5

        src_by, raw_by = {}, {}
        n_ov = n_fill = n_dual = 0
        dual_errs = []
        for r in rows:
            name = r["name"]
            ov = r.get("Arena.ai Overall")
            tx = r.get("Arena.ai Text")
            if ov is not None:
                final = float(ov)
                raw_delta = lo + (hi - lo) * final / 100.0
                src, raw = "overall", round(raw_delta, 1)
                n_ov += 1
                if tx is not None:
                    # monitoring: what the fill WOULD have estimated
                    n_dual += 1
                    elo = tx_lo + (tx_hi - tx_lo) * float(tx) / 100.0
                    est = _qq_quantile(_tx_pct(elo), ag_sorted)
                    if est is not None:
                        dual_errs.append(abs(
                            (est - lo) / (hi - lo) * 100.0 - final))
            elif tx is not None:
                elo = tx_lo + (tx_hi - tx_lo) * float(tx) / 100.0
                est = _qq_quantile(_tx_pct(elo), ag_sorted)
                if est is None:
                    continue  # no Overall distribution — keep text untouched
                final = (est - lo) / (hi - lo) * 100.0
                src, raw = "text-calibrated", round(elo, 1)
                n_fill += 1
            else:
                # no Arena evidence at all — honest gap; still strip the
                # station keys so no row ships the old schema (a null-valued
                # 'Arena.ai Text'/'Arena.ai Overall' key would trip the
                # schema contract and confuse future schema readers)
                r.pop("Arena.ai Text", None)
                r.pop("Arena.ai Overall", None)
                continue
            r["Arena"] = round(final, 1)
            r.pop("Arena.ai Text", None)
            r.pop("Arena.ai Overall", None)
            src_by[name] = src
            raw_by[name] = raw
        all_results.pop("Arena.ai Overall", None)
        print(f"  [Arena merge] overall={n_ov} fill={n_fill} "
              f"(dual={n_dual}, fill-vs-measured median |err| "
              f"{sorted(dual_errs)[len(dual_errs)//2]:.1f} pts)"
              if dual_errs else
              f"  [Arena merge] overall={n_ov} fill={n_fill} (dual=0)")
    else:
        # Overall source unavailable (fetch + recovery failed): keep the
        # text cells under the new name, loudly flagged — the column is
        # then text-only for this run, never silently mixed.
        print("  [WARN] Arena Overall station missing — shipping text-only "
              "Arena cells for this run (no equating possible)")
        src_by, raw_by = {}, {}
        for r in rows:
            r.pop("Arena.ai Overall", None)
            tx = r.pop("Arena.ai Text", None)
            if tx is None:
                continue
            r["Arena"] = float(tx)
            elo = tx_lo + (tx_hi - tx_lo) * float(tx) / 100.0
            src_by[r["name"]] = "text-only"
            raw_by[r["name"]] = round(elo, 1)
        all_results.pop("Arena.ai Overall", None)

    # per_benchmark display lists: rebuild 'Arena' from the shipped rows,
    # drop the two station entries
    merged = {"closed": [], "open": []}
    for r in rows:
        v = r.get("Arena")
        if v is None:
            continue
        merged["closed" if classify_model(r["name"]) == "closed" else "open"].append(
            (r["name"], v))
    for half in merged.values():
        half.sort(key=lambda p: -p[1])
    all_results.pop("Arena.ai Text", None)
    all_results["Arena"] = merged

    # benchmarks list + avg set: rename in place (position preserved),
    # remove the Overall station from both
    for i, b in enumerate(all_benchmarks):
        if b == "Arena.ai Text":
            all_benchmarks[i] = "Arena"
    all_benchmarks[:] = [b for b in all_benchmarks if b != "Arena.ai Overall"]
    for i, b in enumerate(avg_benchmarks):
        if b == "Arena.ai Text":
            avg_benchmarks[i] = "Arena"
    avg_benchmarks[:] = [b for b in avg_benchmarks if b != "Arena.ai Overall"]

    # Re-bake the derived fields against the SHIPPED column set: the build
    # pass counted the two Arena stations separately (a dual-listed model
    # carried 2 of 9 core cells, admission ran pre-fold), while the shipped
    # truth is one 'Arena' cell of 8. Mirrors _rederive_group_scores
    # (merge_duplicate_rows.py) — same contract: coverage over the shipped
    # avg set, >=2 ranked / 1 unranked.
    for r in rows:
        cov = sum(1 for b in avg_benchmarks if r.get(b) is not None)
        r["num_benchmarks"] = cov
        r["cl"] = round(cov / len(avg_benchmarks) * 100, 1) if avg_benchmarks else 0
        if cov >= 2:
            r.pop("unranked", None)
        else:
            r["unranked"] = True

    return src_by, raw_by


# ── Model Metadata (OpenRouter) ────────────────────────────────────────────
# Enriches unified models with catalog metadata from OpenRouter's public API:
#   https://openrouter.ai/api/v1/models
# Extracted per model: provider, context/output limits, modalities, parameter
# counts (total + MoE active), pricing (USD / 1M tokens), tokenizer, knowledge
# cutoff, reasoning configuration, supported parameters, HF id, description.
# Future sources (NVIDIA, OpenCode, provider price sheets) can extend the same
# models_meta structure without schema changes.

OPENROUTER_MODELS_URL = "https://openrouter.ai/api/v1/models"
OR_CACHE_PATH = os.path.join(TMP_DIR, "openrouter_models.json")
OR_CACHE_TTL = 3600  # seconds — catalog changes are infrequent

HF_API_URL = "https://huggingface.co/api/models/{hf_id}?expand[]=safetensors"
HF_CACHE_PATH = os.path.join(TMP_DIR, "hf_param_counts.json")
HF_CACHE_TTL = 24 * 3600  # seconds — checkpoint totals are stable

# Tokens that may appear in benchmark model names but do not distinguish a
# different OpenRouter catalog entry (effort labels, release-stage noise, dates)
_OR_NOISE_TOKENS = {
    "thinking", "reasoning", "reason", "chat", "beta", "exp",
    "experimental", "preview", "stable", "latest", "with", "fallback",
    # distribution/edition words: a benchmark site may append them to a plain
    # catalog name ("gpt 5.5 instant" = OpenAI: GPT-5.5 served instantly);
    # they never distinguish a different catalog entry
    "instant", "fast", "multimodal",
}
_OR_DATE_TOKENS = [
    re.compile(r"\d{6,}"),                  # "0528", "2512", "20250528"
    re.compile(r"\d{2}[.,]\d{4}"),          # "03.2025", "08,2024"
    re.compile(r"(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])"),  # MMDD "0528"
    re.compile(r"20(?:2[3-9]|3\d)"),        # years 2023-203x
]


def _is_or_noise_token(tok):
    """True when a token is release-stage noise rather than a model variant."""
    if tok in _OR_NOISE_TOKENS:
        return True
    return any(p.fullmatch(tok) for p in _OR_DATE_TOKENS)


# ── Curated meta aliases (unified row name -> exact OpenRouter catalog id) ──
# The name matcher cannot bridge legitimate renames: curated display names in
# a different word order ("Claude 4.1 Opus" vs catalog "Claude Opus 4.1"),
# catalog listings replaced by their dated revision ("qwen3.8-max" became
# "qwen3.8-max-0902"), or HF-style spellings ("gemma 3 4b it"). Every entry
# here is hand-verified against the live catalog — exact ids ONLY, no fuzzy
# matching. A wrong alias would be worse than an honest dash, so anything
# ambiguous (versionless traps, free-only listings, models absent from the
# catalog) is deliberately NOT mapped. Re-verify this table on each use —
# ids can vanish from the catalog, in which case the row falls back to a dash.
#
# VARIANT DISCIPLINE (2026-09-06): a dated revision is a DISTINCT model, not a
# rename — "qwen/qwen3.8-max-0902" is an improved snapshot released 09/02/2026,
# different from the older "qwen/qwen3.8-max" (now delisted; the catalog only
# carries the 0902 listing, whose own description reads "updated snapshot of
# Qwen3.8 Max"). The pin below follows the only surviving listing for the
# endpoint benchmarks score; never merge a dated revision back into its base
# name, and never point one variant's metadata at another variant's repo.
META_NAME_ALIASES = {
    "Claude 4.1 Opus": "anthropic/claude-opus-4.1",   # word-order variant of the curated display name
    "Qwen3.8-Max": "qwen/qwen3.8-max-0902",           # base listing delisted; 0902 snapshot is what benchmarks score
    "Gemma 3 4B it": "google/gemma-3-4b-it",          # HF-style spelling; exact catalog id (stats-30 canon casing)
    "gemma 3 4b it": "google/gemma-3-4b-it",          # pre-canon spelling kept; lookup is case-insensitive anyway
}

# ── Curated HuggingFace id overrides (unified row name -> HF repo id) ──
# The catalog's own hugging_face_id field is the primary source; these fill
# open-weight rows where the catalog leaves it empty OR the model is absent
# from the catalog entirely (rows that never matched OpenRouter get NO meta
# record at all — apply_hf_overrides creates a minimal record for them).
#
# Same discipline as the aliases: exact ids ONLY, each verified live before
# being pinned. Verification ladder (2026-09-07 sweep, probe scripts under
# /home/z/my-project/scripts/probe_hf_open_models*.py):
#   1. direct GET https://huggingface.co/api/models/<id>  -> HTTP 200 required;
#   2. https://huggingface.co/models-json?search=<term>   -> the listing
#      confirms the id exists under the OFFICIAL org (exact-name confirmation,
#      never close-match picking). A 401 repo that DOES appear in the anonymous
#      search listing is a gated-but-real repo (page visitable); a 401 that is
#      absent from the listing is nonexistent-or-private -> no link.
# Prefix-display pins (same shape as Mistral Large 3 below): the leaderboard
# shows the shortened family name; the official org carries exactly one repo
# bearing the version token —
#   K-EXAONE 2.0 -> LGAI-EXAONE/K-EXAONE-2.0-750B-A37B (only "2.0" repo in the
#     official org; 236B variant carries no version token);
#   Nemotron 3 Nano Omni 30B A3B -> nvidia/...-Reasoning-BF16 (the bare family
#     id returns 401/absent; the official uploads are the Reasoning quant
#     triplet — same weights, BF16 is the full-precision canonical; quant
#     variants are NOT different model identities).
# Verified-ABSENT stays honestly linkless (401 + not in search): MiMo-V2-Omni,
# ERNIE 5.0 Thinking Preview (baidu org only hosts ERNIE-4.5), Command A+,
# Mercury 2 (inceptionai org empty), solar pro4 (upstage org has no pro4 repo),
# grok 4 fast chat, Qwen3.8-Max-0902 (Max line is API-only, no HF repo) and
# every closed family. Dated revisions must never link to their base model's
# repo (see variant note above).
OR_HF_ID_OVERRIDES = {
    "Granite 4.1 8B": "ibm-granite/granite-4.1-8b",
    "Mistral Large 3": "mistralai/Mistral-Large-3-675B-Instruct-2512",
    # 2026-09-07 sweep — open models absent from the OpenRouter catalog
    "MiMo-V2-Flash": "XiaomiMiMo/MiMo-V2-Flash",
    "MiniCPM5-1B": "openbmb/MiniCPM5-1B",
    "LFM2.5-2.6B": "LiquidAI/LFM2.5-2.6B",
    "LFM2.5-8B-A1B": "LiquidAI/LFM2.5-8B-A1B",
    "Olmo 3 7B Think": "allenai/Olmo-3-7B-Think",
    "Olmo 3.1 32B Instruct": "allenai/Olmo-3.1-32B-Instruct",
    "Olmo 3.1 32B Think": "allenai/Olmo-3.1-32B-Think",
    "INTELLECT-3": "PrimeIntellect/INTELLECT-3",
    "Ring-flash-2.0": "inclusionAI/Ring-flash-2.0",
    "Step3 VL 10B": "stepfun-ai/Step3-VL-10B",
    "Qwen3.8-Flash-Next": "Qwen/Qwen3.8-Flash-Next",
    # prefix-display pins (official org, unique version-bearing repo)
    "K-EXAONE 2.0": "LGAI-EXAONE/K-EXAONE-2.0-750B-A37B",
    "Nemotron 3 Nano Omni 30B A3B": "nvidia/Nemotron-3-Nano-Omni-30B-A3B-Reasoning-BF16",
}


def fetch_openrouter_models(force=False, retries=3):
    """Fetch (and cache) OpenRouter's public model catalog. Returns list of dicts."""
    if not force and os.path.exists(OR_CACHE_PATH):
        try:
            age = time.time() - os.path.getmtime(OR_CACHE_PATH)
            if age < OR_CACHE_TTL:
                with open(OR_CACHE_PATH) as f:
                    cached = json.load(f)
                # accept both bare list and full payload {"data": [...]}
                if isinstance(cached, dict):
                    cached = cached.get("data") or []
                return cached if isinstance(cached, list) else []
        except OSError:
            pass
    import urllib.request
    last_err = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(
                OPENROUTER_MODELS_URL,
                headers={"Accept": "application/json",
                         "User-Agent": "benchmark-arena-scraper/1.3"},
            )
            with urllib.request.urlopen(req, timeout=45) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            models = payload.get("data") or []
            if not models:
                raise ValueError("empty catalog returned")
            with open(OR_CACHE_PATH, "w") as f:
                json.dump(models, f, ensure_ascii=False)
            print(f"  [OpenRouter] fetched {len(models)} models from catalog")
            return models
        except Exception as e:
            last_err = e
            print(f"  [OpenRouter] fetch attempt {attempt + 1}/{retries} failed: {e}")
            time.sleep(2 * (attempt + 1))
    print(f"  [OpenRouter] WARNING: catalog fetch failed ({last_err}) — metadata will be empty")
    return []


def _or_org_and_base(entry):
    """'Anthropic: Claude Fable 5.1' -> ('Anthropic', 'Claude Fable 5.1')."""
    name = (entry.get("name") or "").strip()
    m = re.match(r"^([A-Za-z0-9.\- ]+?):\s*(.+)$", name)
    if m:
        return m.group(1).strip(), m.group(2).strip()
    return None, name


def _match_key_candidates(entry):
    """Normalized keys under which an OpenRouter entry can be matched."""
    keys = []
    tail = (entry.get("id") or "").split("/")[-1]
    org, base = _or_org_and_base(entry)
    for cand in (base, tail, f"{org} {base}" if org else None):
        if not cand:
            continue
        norm = normalize_model_name(cand)
        if norm and norm not in keys:
            keys.append(norm)
    return keys


def match_models_to_openrouter(unified_names, or_models):
    """Map each unified model name to the best OpenRouter catalog entry.

    Strategy (in order):
      0. Curated alias: META_NAME_ALIASES pins a unified name to an exact
         catalog id (hand-verified renames/word-order variants — no fuzzy
         matching). An alias id missing from the catalog is ignored.
      1. Exact normalized match on display name, catalog id tail, or org+name.
      2. Token-subset fallback: every token of the catalog entry appears in
         our name, and our extra tokens are release-stage noise ("thinking",
         "beta", dates…). Most specific candidate wins.

    Returns {unified_name: (entry, method)}; unmatched names are absent.
    """
    by_key = defaultdict(list)  # normalized key -> [entries]
    by_id = {}
    for e in or_models:
        if e.get("id"):
            by_id[e["id"]] = e
        tail = (e.get("id") or "").split("/")[-1]
        if ":" in tail:  # skip :free/:thinking/:extended catalog variants
            continue
        for k in _match_key_candidates(e):
            by_key[k].append(e)
    # stats-34: alias pins are case-insensitive — the display-casing canon
    # renames rows (stats-30) and must never stale a curated pin (the merges'
    # case-drift lesson; OR renamed Gemma's listing and unmasked exactly this)
    aliases_lower = {k.lower(): v for k, v in META_NAME_ALIASES.items()}

    def _prefer(entries):
        # shortest raw id tail first (plain model beats dated revision),
        # then newest release timestamp
        return sorted(
            entries,
            key=lambda x: (len((x.get("id") or "").split("/")[-1].split("-")),
                           -(x.get("created") or 0)),
        )[0]

    results = {}
    for name in unified_names:
        alias_id = aliases_lower.get(name.lower())
        if alias_id and alias_id in by_id:
            results[name] = (by_id[alias_id], "alias")
            continue
        n = normalize_model_name(name)
        if not n:
            continue
        if n in by_key:
            results[name] = (_prefer(by_key[n]), "exact")
            continue
        # subset fallback
        n_toks = set(n.split())
        best_key, best_entry = None, None
        for k, entries in by_key.items():
            k_toks = set(k.split())
            if not k_toks or not k_toks < n_toks:
                continue
            extras = n_toks - k_toks
            if not all(_is_or_noise_token(t) for t in extras):
                continue
            if best_key is None or len(k_toks) > len(set(best_key.split())):
                best_key, best_entry = k, _prefer(entries)
        if best_entry is not None:
            results[name] = (best_entry, "subset")
    return results


def _extract_param_counts(entry):
    """Parse (total_params_b, active_params_b) from name/id/description.

    Returns values in billions (1T = 1000B), None where unknown.
    Sources tried in order:
      1. MoE sentences in description ("49B active parameters out of 770B total")
      2. A-pattern in name/id ("Qwen3-VL-235B-A22B" -> 235B total, 22B active)
      3. Dense parameter mentions in description ("32.8B parameter model")
      4. Trailing size suffix in name ("Gemma 4 31B" -> 31B total)
    Guards against training-token / context-window numbers ("15T mixed").
    """
    total = active = None
    idname = " ".join(x for x in [entry.get("id") or "", entry.get("name") or ""] if x)
    desc = entry.get("description") or ""

    def _tb(num, unit):
        v = float(num)
        return v * 1000.0 if unit.upper() == "T" else v

    def _clean(text):
        """Strip code blocks/urls where param numbers are often misleading."""
        return re.sub(r"\[.*?\]\(.*?\)|`.*?`", " ", text)

    d, idn = _clean(desc), _clean(idname)

    def _token_guard(match_obj, text):
        """Reject captures followed by token/context words ("15T mixed")."""
        tail = text[match_obj.end():match_obj.end() + 24].lower()
        return not re.match(r"\s*(?:tokens?|context|window|mixed|vocab|corpus|dataset)", tail)

    # 1) MoE description sentences — active params
    for pat in (
        r"(\d+(?:\.\d+)?)\s*([TB])\s*B?\b(?:\s*\)?\s*)?(?:active|activated|activate[sd]?)\b",
        r"\bactivat\w*\s+(?:roughly\s+|approximately\s+|about\s+|~\s*)?(\d+(?:\.\d+)?)\s*([TB])\b",
        r"(\d+(?:\.\d+)?)\s*([TB])\b\s*B?\s*(?:parameters?|params?)\s+per\s+(?:forward\s+)?pass",
    ):
        for m in re.finditer(pat, d, re.IGNORECASE):
            if _token_guard(m, d):
                active = _tb(m.group(1), m.group(2))
                break
        if active is not None:
            break

    # 1b) MoE description sentences — total params
    for pat in (
        r"(\d+(?:\.\d+)?)\s*([TB])\s*B?\b\s*(?:\)?\s*)?(?:total\b|parameters?\s+total)",
        r"\btotal\s+(?:of\s+)?(\d+(?:\.\d+)?)\s*([TB])\b",
        r"(\d+(?:\.\d+)?)\s*([TB])\s*B?\b\s*(?:parameters?|params?)\b",
        r"\bout\s+of\s+(\d+(?:\.\d+)?)\s*([TB])\b",
    ):
        for m in re.finditer(pat, d, re.IGNORECASE):
            if _token_guard(m, d):
                total = _tb(m.group(1), m.group(2))
                break
        if total is not None:
            break

    # 2) A-pattern in name/id: "235B-A22B" -> (235, 22)
    m = re.search(r"(?<![\dxX])(\d+(?:\.\d+)?)\s*B\b.{0,12}?\bA(\d+(?:\.\d+)?)\s*B\b", idn, re.IGNORECASE)
    if m:
        total = total if total is not None else _tb(m.group(1), "B")
        active = active if active is not None else _tb(m.group(2), "B")

    # 3) Dense parameter mention in description
    if total is None:
        for pat in (
            r"(\d+(?:\.\d+)?)\s*([TB])\s*B?\b\s*[- ]?\s*(?:parameters?|params?)\b",
            r"(\d+(?:\.\d+)?)\s*([TB])\s*B?\b\s*dense\b",
            r"\bdense\s+(\d+(?:\.\d+)?)\s*([TB])\b",
        ):
            for m in re.finditer(pat, d, re.IGNORECASE):
                if _token_guard(m, d):
                    total = _tb(m.group(1), m.group(2))
                    break
            if total is not None:
                break

    # 4) Trailing size suffix in display name ("Gemma 4 31B" -> 31)
    if total is None:
        org, base = _or_org_and_base(entry)
        if base:
            m = re.search(r"(?<![\dxX])(\d+(?:\.\d+)?)\s*([TB])\s*$", base.strip())
            if m:
                total = _tb(m.group(1), m.group(2))

    return total, active


def _or_pricing_per_1m(pricing):
    """OpenRouter price strings (USD per token) -> USD per 1M tokens."""
    out = {}
    for src, dst in (("prompt", "input"), ("completion", "output"),
                     ("input_cache_read", "cache_read")):
        if src not in pricing or pricing[src] is None:
            continue
        try:
            v = float(pricing[src])
        except (TypeError, ValueError):
            continue
        out[dst] = round(v * 1_000_000, 4)
    return out


def build_meta_record(entry, method, free_variants=None):
    """Build the models_meta record for a matched OpenRouter entry.

    free_variants: catalog ids of this model's `:free` listings (same base id
    with a `:free` suffix). Persisted for the future per-provider "free at
    which seller" feature — never rendered as pricing.
    """
    org, _base = _or_org_and_base(entry)
    arch = entry.get("architecture") or {}
    prov = entry.get("top_provider") or {}
    created = entry.get("created")
    total, active = _extract_param_counts(entry)
    reasoning = entry.get("reasoning") or None
    return {
        "or_id": entry.get("id"),
        "or_name": entry.get("name"),
        "provider": org,
        "created": time.strftime("%Y-%m-%d", time.gmtime(created)) if created else None,
        "context_length": prov.get("context_length") or entry.get("context_length"),
        "max_output_tokens": prov.get("max_completion_tokens"),
        "modality": arch.get("modality"),
        "input_modalities": arch.get("input_modalities") or [],
        "output_modalities": arch.get("output_modalities") or [],
        "tokenizer": arch.get("tokenizer"),
        "knowledge_cutoff": entry.get("knowledge_cutoff"),
        "total_params_b": total,
        "active_params_b": active,
        "params_source": "openrouter" if total is not None else None,
        "pricing_usd_per_1m": _or_pricing_per_1m(entry.get("pricing") or {}),
        "reasoning": {
            "mandatory": reasoning.get("mandatory") if reasoning else None,
            "supported_efforts": reasoning.get("supported_efforts") if reasoning else None,
            "default_effort": reasoning.get("default_effort") if reasoning else None,
        } if reasoning else None,
        "supported_parameters": entry.get("supported_parameters") or [],
        "hugging_face_id": entry.get("hugging_face_id") or None,
        "or_free_variants": list(free_variants) if free_variants else None,
        "description": (entry.get("description") or "").strip() or None,
        "superseded_by": None,  # filled by annotate_supersession()
        "match": method,  # 'exact' | 'subset' — match confidence
    }


def fetch_hf_param_counts(hf_ids):
    """Fetch total parameter counts from HuggingFace safetensors metadata.

    Fallback for open-weight models whose OpenRouter description does not
    state parameter counts. Returns {hf_id: total_params_billions}.
    """
    if not hf_ids:
        return {}
    # cache (24h TTL)
    cache = {}
    if os.path.exists(HF_CACHE_PATH):
        try:
            if time.time() - os.path.getmtime(HF_CACHE_PATH) < HF_CACHE_TTL:
                with open(HF_CACHE_PATH) as f:
                    cache = json.load(f)
        except (OSError, ValueError):
            cache = {}

    import urllib.request
    from urllib.error import HTTPError
    out = {}
    for hf_id in hf_ids:
        if hf_id in cache:
            if cache[hf_id] is not None:
                out[hf_id] = cache[hf_id]
            continue
        url = HF_API_URL.format(hf_id=urllib.request.quote(hf_id, safe="/"))
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "benchmark-arena-scraper/1.3"})
            with urllib.request.urlopen(req, timeout=15) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            sf = payload.get("safetensors") or {}
            total = sf.get("total")
            out[hf_id] = round(total / 1e9, 1) if total else None
        except HTTPError:
            out[hf_id] = None  # definitive API answer (404/401) — negative-cache dead repos
        except Exception:
            pass  # transient (timeout/5xx) — leave uncached so the next run retries
        time.sleep(0.15)  # be polite to the API

    merged = dict(cache)
    merged.update(out)
    try:
        with open(HF_CACHE_PATH, "w") as f:
            json.dump(merged, f, ensure_ascii=False)
    except OSError:
        pass
    return {k: v for k, v in out.items() if v is not None}


def collect_model_metadata(unified_rows, or_models=None):
    """Enrich unified table rows with OpenRouter catalog metadata.

    Returns {display_name: meta_record}. Rows without a confident catalog
    match are omitted — the frontend treats a missing key as 'no metadata'.
    """
    names = [r["name"] for r in unified_rows]
    if not names:
        return {}
    if or_models is None:
        or_models = fetch_openrouter_models()
    if not or_models:
        return {}
    matches = match_models_to_openrouter(names, or_models)
    # `:free` catalog variants ("<base>:free") — persist on the base model's
    # record for the future per-provider free-model feature (raw data only,
    # never rendered as pricing; free listings carry no benchmark weight).
    free_by_base = {}
    for e in or_models:
        eid = e.get("id") or ""
        if eid.endswith(":free"):
            free_by_base.setdefault(eid[:-5], []).append(eid)
    meta = {}
    n_alias = n_exact = n_subset = 0
    for name in names:
        hit = matches.get(name)
        if not hit:
            continue
        entry, method = hit
        rec = build_meta_record(entry, method,
                                free_variants=free_by_base.get(entry.get("id")))
        meta[name] = rec
        if method == "exact":
            n_exact += 1
        elif method == "alias":
            n_alias += 1
        else:
            n_subset += 1
    # stats-62 (2026-10-18): OpenRouter retired ~60 legacy models from its
    # catalog, which used to erase their census keys even though the rows
    # still had fresh benchmark cells — the merge then misread "no metadata"
    # as "cells gone" and archived live models as no-coverage registry rows.
    # Keep every unified row in the census: unmatched names get a minimal
    # no-catalog record (OR-derived fields stay None = honest gaps); the
    # AA pricing/TTFT attach, deprecation and modality ladders still run
    # on them by name.
    n_nocatalog = 0
    for name in names:
        if name in meta:
            continue
        meta[name] = {
            "or_id": None,
            "or_name": name,
            "provider": None,
            "created": None,
            "context_length": None,
            "max_output_tokens": None,
            "modality": None,
            "input_modalities": [],
            "output_modalities": [],
            "tokenizer": None,
            "total_params_b": None,
            "active_params_b": None,
            "params_source": None,
            "pricing_usd_per_1m": None,
            "reasoning": None,
            "supported_parameters": [],
            "hugging_face_id": None,
            "or_free_variants": None,
            "description": None,
            "superseded_by": None,
            "match": "no-catalog",
        }
        n_nocatalog += 1
    unmatched = [n for n in names if matches.get(n) is None]
    print(f"  [OpenRouter] metadata matched {len(meta) - n_nocatalog}/{len(names)} "
          f"(exact {n_exact}, alias {n_alias}, subset {n_subset}, unmatched {len(unmatched)})"
          + (f" + {n_nocatalog} no-catalog census record(s) (stats-62)" if n_nocatalog else ""))
    for u in unmatched:
        print(f"    - no catalog match: {u}")

    # HuggingFace fallback: fill missing total params for open-weight models
    # with a HF repo (safetensors checkpoint totals are authoritative)
    need_hf = {m["hugging_face_id"]: name for name, m in meta.items()
               if m.get("hugging_face_id") and m.get("total_params_b") is None}
    if need_hf:
        hf_counts = fetch_hf_param_counts(sorted(need_hf))
        for hf_id, total_b in hf_counts.items():
            name = need_hf[hf_id]
            meta[name]["total_params_b"] = total_b
            meta[name]["params_source"] = "huggingface"
        if hf_counts:
            print(f"  [HuggingFace] filled total params for {len(hf_counts)} models")

    return meta


# ── stats-87: OpenRouter-only open models ("card models") ─────────────────
# Open-weight models listed on the OpenRouter catalog that NONE of the 13
# tracked benchmark sources (nor ECI) score: brand-new releases (e.g.
# LongCat-2.5, 2026-11-04), niche checkpoints, small local models. Today
# they are invisible to the app. This feature surfaces them as a
# display-only census section (mirrors the stats-65 "New & unranked"
# pattern): identity + catalog metadata only — every benchmark cell ships
# null, the row carries card=True, and nothing card-derived ever feeds the
# Score blend, avg-set, ranking, grades or guard floors.
# Open-weight evidence = the catalog's own hugging_face_id (no HF repo on
# record → not listed: open-weight cannot be verified, and the HF identity
# is the point of the feature — Ibrahim, 2026-11-17).

def _noise_folds(norm, covered):
    """True when two normalized names differ ONLY by plain release-stage
    noise tokens (thinking/beta/preview…). A thinking twin of a ranked
    model is the same product for meta purposes (the shared matcher folds
    the row-side direction), so it must not re-surface as a card row.
    Date-bearing twins stay DISTINCT on purpose (variant discipline,
    stats-70: a dated revision is a different model — a wrong merge is
    worse than an honest listing)."""
    at, bt = set(norm.split()), set(covered.split())
    if not (at < bt or bt < at):
        return False
    extras = (bt - at) if at < bt else (at - bt)
    return bool(extras) and all(t in _OR_NOISE_TOKENS for t in extras)


# ── stats-93 (C): curated Hugging-Face-only lane ──────────────────────────
# Open-weight LLMs released on Hugging Face with NO OpenRouter catalog
# presence at all (priced or free). The census diff above can only see
# OR-listed models, so these org-only releases were invisible everywhere
# (Ibrahim, 2026-11-19: "open weights models from huggingface such as
# LongCat, Nex ... don't appear on our leaderboard").
# Curation discipline (allowlist, never a sweep — a naive org crawl ships
# hundreds of distills/quants/research noise rows):
#   · mainline releases from the model's own org repo only
#   · NO quants/GGUF/FP8/NVFP4/MLX/ONNX, no distills, no fine-tunes of
#     other families, no packaging variants (bake-time regex is a safety
#     net, not the primary filter)
#   · AUTO-GRADUATE: once a lane entry's org+base appears on the OR catalog
#     in ANY tier (priced or :free), the lane row is skipped — the OR census
#     diff owns it from then on (ERNIE-5.5-Flash-Preview graduated on day 1
#     via the stats-93 free-only fix).
# Provenance per row: hf_only=True on the row, meta.match='curated-hf',
# meta.hf_lane_added = curation date. Same red lines as card_models: census
# namespace only, never in Score/rank/avg math.
CURATED_HF_LANE = [
    {"hf_id": "meituan-longcat/LongCat-2.5",      "added": "2026-11-20"},
    {"hf_id": "meituan-longcat/LongCat-Next",     "added": "2026-11-20"},
    {"hf_id": "meituan-longcat/LongCat-Flash-Chat",     "added": "2026-11-20"},
    {"hf_id": "meituan-longcat/LongCat-Flash-Thinking", "added": "2026-11-20"},
    {"hf_id": "meituan-longcat/LongCat-Flash-Omni",     "added": "2026-11-20"},
    {"hf_id": "meituan-longcat/LongCat-Flash-Lite",     "added": "2026-11-20"},
    {"hf_id": "nex-agi/Nex-N2.5-Max", "added": "2026-11-20"},
    {"hf_id": "nex-agi/Nex-N2-mini",  "added": "2026-11-20"},
    {"hf_id": "nex-agi/Nex-N2-Pro",   "added": "2026-11-20"},
    {"hf_id": "NousResearch/Arete-27B", "added": "2026-11-20"},
    {"hf_id": "nvidia/NVIDIA-Nemotron-3.5-Bolt-74B-A9B-24GB", "added": "2026-11-20"},
    {"hf_id": "nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B-4GB", "added": "2026-11-20"},
    {"hf_id": "KRAFTON/Raon-1-nano",          "added": "2026-11-20"},
    {"hf_id": "KRAFTON/Raon-1-mini-preview",  "added": "2026-11-20"},
    {"hf_id": "whittleOrg/Whittle-Next-27B-A3B", "added": "2026-11-20"},
    {"hf_id": "maxwell-model/Maxwell-V1-Flash",  "added": "2026-11-20"},
    {"hf_id": "upstage/Solar-Open2-250B",        "added": "2026-11-20"},
]
_HF_LANE_QUANT_RE = re.compile(
    r"(gguf|awq|gptq|nvfp4|int[48]|fp[48]|mlx|onnx|bnb|4-?bit|8-?bit"
    r"|uncensored|heretic|frankenmoe|unlocked|-it$)", re.IGNORECASE)
HF_LANE_CACHE_PATH = os.path.join(TMP_DIR, "hf_lane_meta.json")
HF_LANE_CACHE_TTL = 24 * 3600


def _hf_lane_graduated_on(hf_id, or_models):
    """Return the OR listing id when this HF repo is ON the OR catalog
    (any tier — priced, :free, or variant), else None."""
    org, _, repo = hf_id.partition("/")
    repo_l = repo.lower()
    for e in or_models or []:
        eid = e.get("id") or ""
        o, _, tail = eid.partition("/")
        if o.lower() != org.lower():
            continue
        if tail.split(":", 1)[0].lower() == repo_l:
            return eid
    return None


def _hf_lane_fetch_meta(hf_ids):
    """Fetch created date / downloads / likes for lane repos (24h cache).

    Returns {hf_id: {created, downloads, likes, pipeline_tag}}; a repo that
    fails (renamed, deleted, network) is simply absent — the lane row for it
    is skipped rather than guessed."""
    cache = {}
    if os.path.exists(HF_LANE_CACHE_PATH):
        try:
            if time.time() - os.path.getmtime(HF_LANE_CACHE_PATH) < HF_LANE_CACHE_TTL:
                with open(HF_LANE_CACHE_PATH) as f:
                    cache = json.load(f)
        except (OSError, ValueError):
            cache = {}
    import urllib.request
    out = {}
    for hf_id in hf_ids:
        if hf_id in cache:
            if cache[hf_id] is not None:
                out[hf_id] = cache[hf_id]
            continue
        try:
            url = "https://huggingface.co/api/models/" + urllib.request.quote(hf_id, safe="/")
            req = urllib.request.Request(url, headers={"User-Agent": "benchmark-arena-scraper/1.3"})
            with urllib.request.urlopen(req, timeout=15) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            out[hf_id] = {
                "created": (payload.get("createdAt") or "")[:10] or None,
                "downloads": payload.get("downloads"),
                "likes": payload.get("likes"),
                "pipeline_tag": payload.get("pipeline_tag"),
            }
        except Exception as e:  # noqa: BLE001
            print(f"    [HF lane] {hf_id}: fetch failed ({e}) — skipped")
            out[hf_id] = None
    # persist (None entries too — a dead repo must not re-fetch every run)
    try:
        merged = dict(cache)
        merged.update(out)
        with open(HF_LANE_CACHE_PATH, "w") as f:
            json.dump(merged, f)
    except OSError:
        pass
    return out


def _build_hf_lane_meta_record(hf_id, m, added):
    """Meta record for a lane row — SAME key shape as build_meta_record so
    the meta layer stays homogeneous; every OR-only field stays None (the
    model page renders honest dashes, never guesses)."""
    org, _, _repo = hf_id.partition("/")
    return {
        "or_id": None,
        "or_name": None,
        "provider": org,
        "created": m.get("created"),
        "context_length": None,
        "max_output_tokens": None,
        "modality": None,
        "input_modalities": [],
        "output_modalities": [],
        "tokenizer": None,
        "knowledge_cutoff": None,
        "total_params_b": m.get("total_params_b"),
        "active_params_b": None,
        "params_source": "huggingface" if m.get("total_params_b") is not None else None,
        "pricing_usd_per_1m": None,
        "reasoning": None,
        "supported_parameters": [],
        "hugging_face_id": hf_id,
        "or_free_variants": None,
        "description": None,
        "superseded_by": None,
        "match": "curated-hf",
        "hf_only": True,
        "hf_lane_added": added,
    }


def collect_hf_lane_rows(existing_norm_keys, or_models, all_benchmarks):
    """Build census rows for the curated HF-only allowlist (stats-93 C).

    existing_norm_keys — normKeys the lane must not duplicate (ranked rows +
    OR-census card rows). Returns (rows, meta) in the census shape:
    {name, num_benchmarks: 0, cl: 0, card: True, hf_only: True, cells None}.
    """
    lane = []
    for item in CURATED_HF_LANE:
        hf_id = (item.get("hf_id") or "").strip()
        added = item.get("added")
        if not hf_id or "/" not in hf_id:
            continue
        if _HF_LANE_QUANT_RE.search(hf_id):
            continue  # defensive: curation already excludes these
        grad = _hf_lane_graduated_on(hf_id, or_models)
        if grad:
            continue  # auto-graduate: the OR census diff owns it now
        repo = hf_id.split("/", 1)[1]
        norm = normalize_model_name(repo)
        if not norm or norm in existing_norm_keys:
            continue
        if any(_noise_folds(norm, ck) for ck in existing_norm_keys):
            continue  # noise-token twin of a row we already carry
        lane.append({"hf_id": hf_id, "repo": repo, "norm": norm, "added": added})
    if not lane:
        return [], {}
    metas = _hf_lane_fetch_meta([l["hf_id"] for l in lane])
    param_ids = [l["hf_id"] for l in lane if l["hf_id"] in metas]
    params = fetch_hf_param_counts(param_ids) if param_ids else {}
    rows, meta = [], {}
    for l in lane:
        m = metas.get(l["hf_id"])
        if not m:
            continue  # repo dead/renamed — never guess identity
        m = dict(m)
        m["total_params_b"] = params.get(l["hf_id"])
        rows.append({
            "name": l["repo"],
            "num_benchmarks": 0,
            "cl": 0,
            "card": True,
            "hf_only": True,
            "Epoch ECI": None,  # explicit so the ECI column renders its dash
        })
        for b in all_benchmarks:
            rows[-1][b] = None
        meta[l["repo"]] = _build_hf_lane_meta_record(l["hf_id"], m, l["added"])
    if rows:
        print(f"  [HF lane] {len(rows)} curated HF-only open model(s) "
              f"(no OpenRouter presence, provenance=curated-hf)")
    return rows, meta


def collect_card_models(unified_rows, all_benchmarks, or_models=None):
    """Diff the OpenRouter catalog against the benchmarked universe.

    Returns (card_rows, card_meta):
      card_rows — row-shaped entries for the OpenRouter-only open models:
                  {name, num_benchmarks: 0, cl: 0, card: True, <bench>: None…}
                  (shape-compatible with unified rows so the pivot renders
                  them unchanged; never placed inside unified_open/closed)
      card_meta — {display_name: meta_record} from build_meta_record()
    stats-93 (B): a model whose ONLY catalog presence is a `:free` variant
    counts as OpenRouter-listed (served by the free tier) and enters the
    census when HF-verified; a `:free` twin of a priced listing stays out.
    Deterministic: newest release first, undated last, then display name.
    """
    if or_models is None:
        or_models = fetch_openrouter_models()
    if not or_models:
        return [], {}
    names = [r["name"] for r in unified_rows if r.get("name")]
    # Every catalog entry the benchmarked universe already matched (alias /
    # exact / subset — the SAME matcher the meta layer uses), so a
    # benchmarked model can never re-appear as a card row under another
    # spelling. models_meta.or_id alone would miss subset-matched twins.
    matched_ids = set()
    if names:
        matches = match_models_to_openrouter(names, or_models)
        for entry, _method in matches.values():
            if entry.get("id"):
                matched_ids.add(entry["id"])
    covered_keys = {normalize_model_name(n) for n in names if normalize_model_name(n)}

    # stats-93 (B): :free-only listings. The wholesale ":" skip below made a
    # model whose ONLY catalog presence is a `:free` variant invisible to the
    # census (ERNIE-5.5-Flash-Preview class: served by OpenRouter's own free
    # tier, HF-verified — a real open model, not a pricing variant). Bases
    # with a priced (non-variant) listing stay represented by that priced
    # row; a `:free` entry whose base has NO priced listing passes the same
    # census checks as any other entry. Non-free variants
    # (:thinking/:extended/:batch) keep the wholesale skip.
    priced_bases = set()
    for e in or_models:
        peid = e.get("id") or ""
        if peid and ":" not in peid.split("/")[-1]:
            priced_bases.add(peid)
    picked = {}
    for entry in or_models:
        eid = entry.get("id") or ""
        tail = eid.split("/")[-1]
        is_free_only = False
        if ":" in tail:
            if not tail.endswith(":free"):
                continue  # :thinking/:extended/:batch variants — same skip as the matcher
            is_free_only = eid[: -len(":free")] not in priced_bases
            if not is_free_only:
                continue  # priced listing already represents this model
        if eid in matched_ids:
            continue
        if not (entry.get("hugging_face_id") or "").strip():
            continue  # open-weight cannot be verified — honest exclusion
        org, base = _or_org_and_base(entry)
        if not base:
            continue
        if (org or "").lower() == "openrouter" or eid.lower().startswith("openrouter/"):
            continue  # anonymity-protocol / cloaked test entries
        if is_free_only:
            # :free display names carry a " (free)" suffix — the census row
            # names the MODEL, not the pricing variant
            base = re.sub(r"\s*\(\s*free\s*\)\s*$", "", base, flags=re.IGNORECASE)
        norm = normalize_model_name(base)
        if not norm or norm in covered_keys:
            continue  # already on the board under another spelling
        if any(_noise_folds(norm, ck) for ck in covered_keys):
            continue  # noise-token twin of a ranked row (same product, no new information)
        prev = picked.get(norm)
        if prev is None or (entry.get("created") or 0) > (prev[0].get("created") or 0):
            picked[norm] = (entry, base)  # newest catalog twin wins per display identity

    card_rows, card_meta = [], {}
    for entry, base in picked.values():
        row = {
            "name": base,
            "num_benchmarks": 0,
            "cl": 0,
            "card": True,
            "Epoch ECI": None,  # explicit so the ECI column renders its dash
        }
        for b in all_benchmarks:
            row[b] = None
        card_rows.append(row)
        card_meta[base] = build_meta_record(entry, "card")
    # stats-93 (C): curated HF-only lane — org-only open models the OR diff
    # can never see. Non-fatal: a failed HF fetch ships the OR census alone.
    try:
        lane_covered = covered_keys | {
            normalize_model_name(n) for n in card_meta if normalize_model_name(n)}
        hf_rows, hf_meta = collect_hf_lane_rows(lane_covered, or_models, all_benchmarks)
        card_rows.extend(hf_rows)
        card_meta.update(hf_meta)
    except Exception as e:  # noqa: BLE001
        print(f"  [HF lane] failed (non-fatal): {e}")
    # newest release first (undated sink), display name as the tiebreak —
    # stable sorts compose: name ASC first, then date DESC keeps that order
    card_rows.sort(key=lambda r: r["name"])
    card_rows.sort(key=lambda r: (card_meta[r["name"]].get("created") or ""), reverse=True)
    if card_rows:
        print(f"  [Card models] {len(card_rows)} OpenRouter-only open model(s) "
              f"(hugging-face-verified, no benchmark coverage)")
    return card_rows, card_meta


# ── Supersession (older model generations) ──────────────────────────────
# Models get versioned re-releases (gpt-5.4-pro → gpt-5.5-pro …). Instead of
# hand-marking models "deprecated", supersession is derived from data:
#   1. parse each matched model's OpenRouter or_id into (family, variant, version)
#   2. siblings in the same family+variant are ordered by `created` date
#      (version number only breaks ties / fills missing dates)
#   3. every model except the newest sibling gets meta["superseded_by"]
# Variant matters: Gemini 3.8 Flash must never supersede Gemini 3.1 Pro —
# Flash and Pro are separate product lines.

_SERIES_NOISE_SUFFIX = re.compile(
    r"-(latest|preview|free|reasoning|thinking|batch|high|exp.*)$")
_SERIES_CANON_DATE = re.compile(r"-\d{8}$")
# stats-32: 4-digit MMDD snapshot tails ("-0731", "-0813", "-0613", "-0528" …)
# fold into the base so a dated snapshot groups with its base product line.
# Calendar-plausible ONLY (month 01-12, day 01-31): checkpoint-style tails
# ("minimax-m1-6402") and bare years ("gpt-x-2026") are never stripped.
_SERIES_MMDD_DATE = re.compile(r"-(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])$")
_SERIES_DOTTED_VER = re.compile(r"(\d+(?:\.\d+)+)")
# stats-32: optional "v" before a single version segment ("deepseek-v4-pro").
# Only 'v' is a version marker — "kimi-k3" stays unparseable by design.
_SERIES_SINGLE_VER = re.compile(r"(?:^|-)v?(\d+)(?:-|$)")

# stats-35: letter-prefixed version token as a LAST resort ("minimax-m3",
# "kimi-k3"). Fires only when the dotted and v?-single rules both miss, so
# it is purely additive: nothing that parses today changes grouping. The
# letter stays in the family key — the same convention as the dotted rule
# ('kimi-k2.6' -> fam 'kimi-k') — so 'minimax-m3' joins the ('minimax-m', '')
# line of m2.5/m2.7 and 'kimi-k3' joins K2.6. Tokens at string start
# ("o3-mini", "hy3") are skipped: the family key would be empty and the
# letter is part of the product NAME there, not a version marker.
_SERIES_LETTER_VER = re.compile(r"(?:^|-)([a-z])(\d+(?:\.\d+)*)(?=$|-)")


def parse_series(or_id):
    """'openai/gpt-5.4-pro' -> ('gpt', 'pro', (5, 4)) — or None when unparseable.

    stats-32: 4-digit MMDD snapshot tails are folded into the base before
    family parsing so 'deepseek/deepseek-v4-flash-0731' groups with
    'deepseek/deepseek-v4-flash', and a 'v'-prefixed single version
    ('deepseek/deepseek-v4-pro') now parses. The MMDD-stripped base is tried
    first with the raw base as fallback, so no existing parse regresses
    (catalog-wide dry run: 2 new supersession links, 0 removed).
    """
    if not or_id or "/" not in or_id:
        return None
    base = or_id.split("/", 1)[1].split(":", 1)[0]       # drop :free/:batch
    base = _SERIES_CANON_DATE.sub("", base)              # drop canonical -20260305
    for cand in (_SERIES_MMDD_DATE.sub("", base), base):  # MMDD-stripped first
        s = _SERIES_NOISE_SUFFIX.sub("", cand)
        m = _SERIES_DOTTED_VER.search(s) or _SERIES_SINGLE_VER.search(s)
        if m:
            ver = tuple(int(x) for x in m.group(1).split("."))
            fam = s[:m.start()].strip("-") or s[m.end():].strip("-")
            var = s[m.end():].strip("-") if m.start() > 0 else ""
            return (fam, var, ver)
        # stats-35: letter-prefixed version ("minimax-m3") — last resort,
        # fam keeps the trailing letter exactly like the dotted rule so
        # m3 lands in the same line as m2.5/m2.7.
        m2 = _SERIES_LETTER_VER.search(s)
        if m2 and m2.start() > 0:
            ver = tuple(int(x) for x in m2.group(2).split("."))
            fam = s[:m2.start(2)].strip("-")
            var = s[m2.end(2):].strip("-")
            return (fam, var, ver)
    return None


def annotate_supersession(models_meta):
    """Fill meta['superseded_by'] for older versions in the same product line.

    Ordering is by `created` date first (OpenRouter release timestamp), with
    the parsed version tuple as tiebreak. Models without a date sort last, so
    a dated sibling always wins 'newest'. Returns number of flagged models.
    """
    if not models_meta:
        return 0
    groups = defaultdict(list)
    for name, m in models_meta.items():
        s = parse_series(m.get("or_id"))
        if s:
            groups.setdefault((s[0], s[1]), []).append(
                (m.get("created") or "", s[2], name))
    n = 0
    for members in groups.values():
        if len(members) < 2:
            continue
        members.sort(reverse=True)          # date desc, then version desc
        newest_date, newest_ver, newest = members[0]
        newest_or = (models_meta.get(newest) or {}).get("or_id")
        # stats-35: flash/marketing guard (Ibrahim's note). A NEWER release
        # can carry a LOWER version number (kimi-k2.8 landing after
        # kimi-k3, a flash variant outperforming the pro line). Date-first
        # ordering stays the product-generation rule, but when versions
        # disagree with dates, say so loudly — the pairing gets a human
        # look instead of silently hiding the higher-version sibling.
        for d, ver, name in members[1:]:
            if ver > newest_ver:
                print(f"    [Supersession][WARN] version regression: {name} "
                      f"v{'.'.join(map(str, ver))} hidden behind {newest} "
                      f"v{'.'.join(map(str, newest_ver))} — verify true "
                      f"successor, not a side-grade release")
        for _, _, name in members[1:]:
            # stats-65: two rows sharing one OpenRouter or_id are the SAME
            # catalog entry listed under two display names (source rename —
            # 'Qwen3.8-Max' vs the freshly listed 'Qwen3.8-Max-0902', same
            # qwen/qwen3.8-max-0902). That is a duplicate, not a succession:
            # never chain one onto the other (the alphabetical name tiebreak
            # would otherwise hide the established, better-covered row).
            if newest_or and (models_meta.get(name) or {}).get("or_id") == newest_or:
                continue
            models_meta[name]["superseded_by"] = newest
            n += 1
    return n


# ── Supersession overrides ─────────────────────────────────────────────────
# Same-product-line pairs the automatic pass cannot reach (undated model or
# unparseable or_id). Keys/values are display names as they appear in the
# unified tables; both sides must exist in the current snapshot. Variants
# stay exact: 'gemini 3 pro' -> 'Gemini 3.1 Pro' shares the 'pro' line and
# never touches the Flash line (Pro and Flash are different models — one
# must never hide the other).
SUPERSEDE_OVERRIDES = {
    "gemini 3 pro": "Gemini 3.1 Pro",
    # stats-61 (2026-10-07): BenchLM's return re-admitted legacy rows that
    # have no OpenRouter or_id — the date/version auto-chainer groups by
    # parse_series(or_id) and can never reach them, so the leak guard flagged
    # them as visible old generations. Chain each to its line's current
    # generation (successors verified present as unified rows).
    "claude 3.7 sonnet": "Claude Sonnet 4",
    "grok 4 fast": "Grok 4.7",
    "gemini 1.5 pro": "Gemini 3.1 Pro",
    "gemini 1.5 pro 002": "Gemini 3.1 Pro",
    # stats-62 (2026-10-18): Gemini 2.0 Flash lost its OR or_id to the
    # catalog-retirement wave (no-catalog record -> created=None -> the
    # age-staleness pass can't see it) while AA still lists the row. Chain
    # it to its line's current generation.
    "gemini 2.0 flash": "Gemini 3.8 Flash",
    "mistral large 2": "Mistral Large 4",
    "mistral large 3": "Mistral Large 4",
    # GPT-5.5 instant is the ChatGPT-instant edition of the GPT-5.5 line;
    # GPT-5.6 (Sol/Terra/Luna) is its successor generation. Target uses a
    # trailing '*' -> resolved to the newest-created GPT-5.6* in the snapshot.
    "gpt 5.5 instant": "GPT-5.6*",
    # grok-4-fast was delisted from OpenRouter (no match, no date); the
    # Grok 4 "fast chat" edition belongs to the Grok 4 line that Grok 4.6
    # succeeded.
    "grok 4 fast chat": "Grok 4.6",
    # 2026-09 data refresh (109-row snapshot): Qwen3.5 Plus re-entered the
    # unified table with no OpenRouter meta, so the date-based auto pass
    # can't order it; same-line successor Qwen3.7 Plus exists (leak detector
    # same-line rule 'qwen/plus' v(3,5) vs v(3,7)).
    "qwen3.5 plus": "Qwen3.7 Plus",
    # Kimi K2.6 is a BARE row while the newer family release Kimi K2.7 Code
    # (2026-06-12) exists in another variant — the (family, variant) auto
    # pass skips cross-variant pairs, but the leak detector's cross-generation
    # rule demands bare rows hide behind newer family releases. Convergent
    # signal: BenchLM also tags Kimi K2.6 'Superseded' (see benchlm_status
    # monitor disagreements).
    "kimi k2.6": "Kimi K2.7 Code",
    # stats-50: the SimpleBench un-truncation re-admitted two old-generation
    # rows (each gained the 2nd benchmark the >=2-bench rule needs). The
    # leak detector's same-line rule demands they hide behind their newer
    # line successors, and the auto passes can't order them (no usable
    # dates / cross-variant pairs):
    #   - Grok 4.1 Fast: bare grok line v(4,1) vs Grok 4.7 v(4,7)
    #   - GPT-4.5-Preview ('gpt 4.5' after the preview strip): bare gpt line
    #     v(4,5); nearest alive successor generation is the GPT-5 Pro row
    "grok 4.1 fast": "Grok 4.7",
    # keys match the lowercased DISPLAY name (see lower_map above)
    "gpt-4.5-preview": "GPT-5 Pro",
    # 2026-09 EQBench snapshot (113-row): Granite 4.1 8B re-entered with no
    # OpenRouter meta, so the date-based auto pass can't order it; same-line
    # successor Granite 4.2 8B exists (leak detector same-line rule
    # 'granite/8b' v(4, 1) vs v(4, 2)).
    "granite 4.1 8b": "Granite 4.2 8B",
    # stats-54 (Design Arena full coverage, 2026-09-29): the 174-row DA column
    # re-admitted two legacy rows with no OpenRouter meta (no dates, auto pass
    # can't order them); the leak detector's same-line rule demands they hide:
    #   - Claude Opus 4: 'claude-opus/-' v(4,) vs v(5, 5) 'Claude Opus 5.5'
    #   - Grok-3-Beta:   'grok/-'        v(3,) vs v(4, 7) 'Grok 4.7'
    "claude opus 4": "Claude Opus 5.5",
    "grok-3-beta": "Grok 4.7",
}

# Models released this many months before the newest release in the snapshot
# are flagged stale (old generation) even when no successor exists in the
# data (e.g. Llama 4, gpt-oss-120b). They are hidden behind the same
# "Older versions" toggle as superseded models.
STALE_AFTER_MONTHS = 9


def _months_before(iso_date, months):
    """'2026-09-02', 9 -> '2025-12-02' (day clamped to the target month)."""
    y, mth, d = (int(x) for x in iso_date[:10].split("-"))
    total = y * 12 + (mth - 1) - months
    y2, m2 = divmod(total, 12)
    m2 += 1
    # clamp day to length of target month
    if m2 == 12:
        last = 31
    else:
        last = (date(y2, m2 + 1, 1) - date(y2, m2, 1)).days
    return f"{y2:04d}-{m2:02d}-{min(d, last):02d}"


def _resolve_override_target(new, row_names, models_meta):
    """Resolve an override target to a concrete row name.

    A trailing '*' means 'newest release in that family': among row names
    starting with the prefix, pick the one with the newest `created` date,
    breaking ties alphabetically for determinism. A plain value resolves to
    itself (checked by the caller).
    """
    if not new.endswith("*"):
        return new
    prefix = new[:-1].lower()
    cands = [r for r in row_names if r.lower().startswith(prefix)]
    if not cands:
        return None
    return max(cands, key=lambda r: ((models_meta.get(r) or {}).get("created") or "", r))


def apply_supersede_overrides(models_meta, row_names):
    """Force superseded_by for known same-line pairs the auto pass misses.

    Override keys are matched CASE-INSENSITIVELY against the unified row
    names (2026-09 lesson: 'gemini 3 pro' was keyed lowercase, but a data
    refresh delivered the row as display-case 'Gemini 3 Pro' and the
    override silently no-op'd — caught by the leak detector). The flag is
    written under the ACTUAL display name so the frontend join resolves.
    The overridden (old) model may have no meta entry at all (never matched
    in OpenRouter) — a minimal entry is created so the frontend join by
    display name still resolves. Targets may end in '*' (family-prefix,
    resolved to the newest created sibling). Targets are resolved
    case-insensitively too. Returns number applied.
    """
    lower_map = {}
    for name in row_names:
        lower_map.setdefault(name.lower(), name)
    n = 0
    for old, spec in SUPERSEDE_OVERRIDES.items():
        actual = lower_map.get(old.lower())
        if not actual:
            continue
        new = _resolve_override_target(spec, row_names, models_meta)
        if not new or new not in row_names or new == actual:
            continue
        entry = models_meta.setdefault(actual, {})
        if not entry.get("superseded_by"):
            entry["superseded_by"] = new
            n += 1
    return n


def annotate_stale_by_age(models_meta, row_names):
    """Flag successor-less old generations: created ≥ STALE_AFTER_MONTHS old.

    Age is measured against the newest release date in the snapshot (not
    wall-clock) so re-running on an old snapshot stays deterministic. Only
    models present in the unified tables get flagged. Returns count.
    """
    dates = [m.get("created") for name, m in models_meta.items()
             if name in row_names and m.get("created")]
    if not dates:
        return 0
    cutoff = _months_before(max(dates), STALE_AFTER_MONTHS)
    n = 0
    for name, m in models_meta.items():
        if name not in row_names or m.get("superseded_by") or m.get("stale"):
            continue
        c = m.get("created")
        if c and c <= cutoff:
            m["stale"] = True
            n += 1
    return n


_VERSIONY_TOKEN = re.compile(r"\d")


def annotate_legacy_bare_names(models_meta, row_names):
    """Flag undated, unversioned rows whose family has versioned siblings.

    A bare name like "Mistral" (no digit, no OpenRouter match, no date) next
    to versioned siblings ("Mistral Small 4", "Mistral Medium 3.5") is the
    vendor's original legacy row carried by old benchmark listings. Family =
    lowercase first token. Dated bare names (e.g. "Inkling", 2026-07) are a
    vendor's actual first release — never flagged. Returns count.
    """
    fams = defaultdict(list)
    for r in row_names:
        if r and r.strip():
            fams[r.strip().split()[0].lower()].append(r)
    n = 0
    for name in row_names:
        m = models_meta.get(name)
        if m and (m.get("created") or m.get("superseded_by") or m.get("stale")):
            continue
        base = name.strip()
        if _VERSIONY_TOKEN.search(base):
            continue
        siblings = [s for s in fams[base.split()[0].lower()]
                    if s != name and _VERSIONY_TOKEN.search(s)]
        if not siblings:
            continue
        entry = models_meta.setdefault(name, {})
        entry["stale"] = True
        n += 1
    return n

# stats-35: dates embedded in display names — 'GPT 4o Mini 2024.07 18',
# 'o3 2025.04 16' (YYYY.MM [DD]) and 'Command A 03.2025' (MM.YYYY).
_NAME_DATE_RE = re.compile(r"\b(20\d{2})\.(\d{2})(?:\s+(\d{1,2}))?\b")
_NAME_DATE_ALT_RE = re.compile(r"\b(\d{1,2})\.(20\d{2})\b")


def fill_created_from_names(models_meta, row_names):
    """stats-35: give undated rows a created date recovered from their
    display name so the staleness ladder can age them ('GPT 4o Mini
    2024.07 18', 'o3 2025.04 16'). Rows without an OpenRouter match have
    NO meta record at all, so a minimal entry is created when a date is
    found (same discipline as apply_supersede_overrides). These rows
    can't family-group (or_id None) so the date only feeds staleness.
    Stamps created_source='display_name' for provenance. Returns count."""
    n = 0
    for name in row_names:
        rec = models_meta.get(name) or {}
        if rec.get("created"):
            continue
        m = _NAME_DATE_RE.search(name)
        if m:
            iso = f"{m.group(1)}-{m.group(2)}-{m.group(3) or '01'}"
        else:
            m2 = _NAME_DATE_ALT_RE.search(name)
            if not m2:
                continue
            iso = f"{m2.group(2)}-{m2.group(1)}-01"
        rec = models_meta.setdefault(name, {})
        rec["created"] = iso
        rec["created_source"] = "display_name"
        n += 1
    if n:
        print(f"  [Created] recovered {n} release date(s) from display names")
    return n


def _load_aa_deprecation():
    """slug -> {deprecated, deprecatedTo} mined alongside AA pricing
    (stats-35). Same cache file, same module-stash pattern as pricing."""
    if _AA_DEPRECATED_LAST:
        return _AA_DEPRECATED_LAST
    if not os.path.exists(AA_PRICING_CACHE):
        return {}
    try:
        with open(AA_PRICING_CACHE) as f:
            payload = json.load(f)
        return payload.get("deprecation") or {}
    except (OSError, ValueError):
        return {}


def _newer_visible_brand_sibling(name, models_meta, row_names):
    """Newest VISIBLE shipped brand sibling strictly newer than `name`.

    Brand = leading alphabetic token of the normalized name ('GLM-5-Turbo'
    -> 'glm', 'GPT-5.4 mini' -> 'gpt', 'Kimi K3' -> 'kimi'): cross-variant
    succession (turbo/mini folded into the main line) is invisible to the
    (family, variant) supersession chainer but obvious at brand level.
    Undated `name` rows chain to ANY dated visible brand sibling (undated
    rows are typically legacy listings).

    Returns (hideable, sibling):
      (True, name2)  — demoting `name` cannot orphan the line; chain it to
                       sibling name2 (newest by created, alphabetical
                       tiebreak for determinism).
      (True, None)   — no brand context derivable: preserve pre-stats-64
                       behavior (trust the vendor deprecation signal).
      (False, None)  — the brand has NO newer visible shipped row: demoting
                       `name` would orphan the line (stats-64, Ibrahim
                       report 2026-10-24: AA deprecated Kimi K3 the day
                       K3.1 Pro launched while the successor had no
                       benchmark coverage — bare hiding left K2.7 Code as
                       the line's top visible row).
    """
    mine = models_meta.get(name) or {}
    my_created = mine.get("created")
    m = re.match(r"[a-z]+", name.strip().lower()) if name and name.strip() else None
    if not m:
        return True, None  # no brand context — preserve old behavior
    brand = m.group(0)
    best = None  # (created, name) — max tuple for determinism
    for other in row_names:
        if not other or other == name:
            continue
        om_brand = re.match(r"[a-z]+", other.strip().lower())
        if not om_brand or om_brand.group(0) != brand:
            continue
        om = models_meta.get(other) or {}
        if om.get("superseded_by") or om.get("stale"):
            continue  # only VISIBLE rows keep a lineage represented
        oc = om.get("created")
        if not oc:
            continue
        if not my_created or oc > my_created:
            if best is None or (oc, other) > best:
                best = (oc, other)
    if best:
        return True, best[1]
    return False, None


def validate_supersession_pointers(models_meta, row_names):
    """stats-86: closing pointer hygiene — every meta['superseded_by'] MUST
    resolve to a FINAL row name (the frontend join is against unified rows).

    The chain passes run at different stages; the stats-74 vendor-prefix
    fold and the casing canon can rename a target row AFTER a pointer was
    written to its pre-fold display name. 2026-11-17 live case: AA stub-
    retired 'Hy3' (deprecated:1, no deprecatedTo), the stats-65 brand-
    sibling fallback chained it to the then-row 'Hy4', and the fold renamed
    that row to 'Tencent Hy4' afterwards — leaving a dangling pointer the
    unit contract ('every superseded_by resolves to a real row') rejects.

    Resolution ladder for a dangling target:
      1. case-insensitive row-name hit,
      2. (family, variant) newest VISIBLE row via parse_series(or_id) — the
         same catalog-identity grouping the auto-chainer uses, so the
         rewrite never invents a lineage ('tencent/hy3' -> 'tencent/hy4').
    Still unresolvable: the pointer is REMOVED loudly and the row stays
    visible (successor_pending semantics) — hiding behind a phantom row
    would be worse. Returns number of repaired pointers.
    """
    if not models_meta or not row_names:
        return 0
    lower_map = {}
    for r in row_names:
        lower_map.setdefault(r.lower(), r)
    fam_map = {}
    for r in row_names:
        rec = models_meta.get(r) or {}
        if rec.get("superseded_by") or rec.get("stale"):
            continue  # only VISIBLE rows may represent a line
        s = parse_series(rec.get("or_id"))
        if not s:
            continue
        key = (s[0], s[1])
        cand = (rec.get("created") or "", r)
        prev = fam_map.get(key)
        if prev is None or cand > prev:
            fam_map[key] = cand
    n = 0
    for name, rec in models_meta.items():
        tgt = rec.get("superseded_by")
        if not tgt or tgt in row_names:
            continue
        fixed = lower_map.get(tgt.lower())
        if not fixed:
            s = parse_series(rec.get("or_id"))
            if s:
                fixed = fam_map.get((s[0], s[1]), (None, None))[1]
        if fixed and fixed != name:
            print(f"    [Supersession][stats-86] repaired dangling pointer: "
                  f"{name} -> '{tgt}' rewritten to '{fixed}'")
            rec["superseded_by"] = fixed
            n += 1
        else:
            print(f"    [Supersession][stats-86] WARNING: unresolvable "
                  f"successor '{tgt}' on {name!r} — pointer removed, row "
                  f"stays visible (successor_pending)")
            rec["superseded_by"] = None
            rec["successor_pending"] = True
            n += 1
    return n


def annotate_aa_deprecation(models_meta, row_names):
    """stats-35: vendor deprecation evidence from the AA flight payload.

    Policy (Ibrahim: 'if it plays well with us, use it'): AA's per-model
    'deprecated' flag never contradicts our own hiding decisions (2026-09-13
    audit — every disagreement is a model WE hide and AA still lists,
    never the reverse), so it is applied conservatively: only rows our own
    ladder could NOT hide get flagged. A resolvable deprecatedTo target
    wins over a bare stale flag; targets are matched by exact shortName
    only (never guessed by family). Rows already hidden by us are only
    counted as agreement — a signal-quality metric for the daily report.

    stats-64: a deprecation with NO resolvable target may only bare-hide
    the row when its brand has a newer visible shipped row (see
    _newer_visible_brand_sibling) — stats-65 chains it to that sibling.
    Otherwise the row stays VISIBLE with
    successor_pending=True — hiding it would leave the product line with
    no representative until the (unqualified) successor ships. Returns
    (newly_hidden, targeted, agreement, pending)."""
    dep = _load_aa_deprecation()
    if not dep or not models_meta:
        return 0, 0, 0, 0
    slug_map = _load_aa_slug_map()
    slug_to_row = {}
    row_lower = {}
    for r in row_names:
        row_lower.setdefault(r.lower(), r)
    for short, slug in slug_map.items():
        hit = row_lower.get(short.lower())
        if hit:
            slug_to_row.setdefault(slug, hit)
    n = n_t = n_agree = n_pending = n_chain = 0
    for name in row_names:
        rec = models_meta.get(name)
        if not rec:
            continue
        slug = _aa_slug_for(name, slug_map)
        info = dep.get(slug) if slug else None
        if not info or info.get("deprecated") != 1:
            continue
        rec["aa_deprecated"] = True
        if info.get("deprecatedTo"):
            rec["aa_deprecated_to"] = info["deprecatedTo"]
        if rec.get("superseded_by") or rec.get("stale"):
            n_agree += 1
            continue
        target = slug_to_row.get(info.get("deprecatedTo") or "")
        if target and target != name:
            rec["superseded_by"] = target
            n_t += 1
            n += 1
        else:
            hideable, sibling = _newer_visible_brand_sibling(name, models_meta, row_names)
            if sibling:
                # stats-65: the brand has moved past this row ON the board —
                # chain it to the newest visible newer sibling instead of a
                # bare stale flag. The stale label ("no successor ever
                # shipped") would be a lie when the successor is ranked
                # right there (Kimi K3 vs the freshly qualified K3.1 Pro),
                # and the chain keeps the model-page banner + successor
                # link navigable.
                rec["superseded_by"] = sibling
                n_chain += 1
                n += 1
            elif hideable:
                # Lineage represented upstream, but nothing chainable —
                # safe to demote (Claude 3 Haiku behind the Claude 4.x
                # line, MiMo-V2-* behind MiMo-V2.6, ...).
                rec["stale"] = True
                n += 1
            else:
                # stats-64: unresolved successor that has not shipped yet —
                # keep the row visible; ship the signal for monitoring
                # instead.
                rec["successor_pending"] = True
                n_pending += 1
    if n or n_agree or n_pending or n_chain:
        print(f"  [AA deprecation] newly hidden={n} (targeted={n_t}, "
              f"chained={n_chain}, stale={n - n_t - n_chain}) "
              f"agrees-with-ours={n_agree} successor_pending={n_pending}")
    return n, n_t, n_agree, n_pending



def apply_hf_overrides(models_meta, row_names):

    """Curated HuggingFace id overrides — runs AFTER supersession/staleness
    annotation so superseded rows without a catalog match (placeholder
    records) get their verified HF repo too (e.g. "Granite 4.1 8B").

    Rows that never matched the OpenRouter catalog have NO meta record at all
    (collect_model_metadata only creates records for catalog matches) — those
    get a minimal record created here so the row still carries its verified
    HF identity (e.g. "MiMo-V2-Flash", "Olmo 3.1 32B Think").

    Fills hugging_face_id on any record that lacks one, then tops up the
    safetensors parameter count for records that now carry an HF repo.
    Returns (n_ids_filled, n_params_filled).
    """
    filled = []
    for name, hf_id in OR_HF_ID_OVERRIDES.items():
        if name not in row_names:
            continue
        rec = models_meta.get(name)
        if rec is None:
            rec = models_meta.setdefault(name, {})
        if not rec.get("hugging_face_id"):
            rec["hugging_face_id"] = hf_id
            filled.append(hf_id)
    if not filled:
        return 0, 0
    n_params = 0
    need = {m.get("hugging_face_id"): name for name, m in models_meta.items()
            if m.get("hugging_face_id") in filled and m.get("total_params_b") is None}
    if need:
        counts = fetch_hf_param_counts(sorted(need))
        for hf_id, total_b in counts.items():
            if total_b is None:
                continue
            name = need[hf_id]
            models_meta[name]["total_params_b"] = total_b
            models_meta[name]["params_source"] = "huggingface"
            n_params += 1
    return len(filled), n_params


# ── Main Pipeline ──────────────────────────────────────────────────────────
# ── Providers catalog (pricing layer) ────────────────────────────────────
# providers.json powers the /providers page ("who sells which model, at what
# price"). Two keyless sources, fetched independently of the benchmark scrapes:
#   • LiteLLM model_prices_and_context_window.json — community catalog across
#     first-party labs, cloud platforms and serverless hosts (~2.5k chat rows)
#   • OpenRouter /api/v1/models — the aggregator view, already fetched (with
#     cache) for models_meta; reused here as its own provider section
# The main-table Price column does NOT come from here — it keeps using the
# exact-row OpenRouter match in models_meta.pricing_usd_per_1m (no new alias
# surface). This catalog is for the provider comparison page only.
# `--providers-only` refreshes it without touching benchmark data at all.

LITELLM_PRICES_URL = ("https://raw.githubusercontent.com/BerriAI/litellm/main/"
                      "model_prices_and_context_window.json")
LITELLM_CACHE_PATH = os.path.join(TMP_DIR, "litellm_prices.json")
LITELLM_CACHE_TTL = 6 * 3600  # seconds — prices move weekly, not by the minute

PROVIDERS_JSON_PATH = os.path.join(DOWNLOAD_DIR, "providers.json")
PROVIDERS_PUBLIC_PATH = os.path.join(PUBLIC_DIR, "providers.json")

# LiteLLM "<prefix>/" → (display name, kind). Shared display names merge into
# one provider group with per-key dedupe (qwencloud + qwen_ai_platform, …).
# kinds: first-party | cloud | serverless | aggregator
LITELLM_PROVIDERS = {
    # first-party labs (their own API)
    "openai": ("OpenAI", "first-party"),
    "anthropic": ("Anthropic", "first-party"),
    "gemini": ("Google AI Studio", "first-party"),
    "palm": ("Google AI Studio", "first-party"),
    "xai": ("xAI", "first-party"),
    "deepseek": ("DeepSeek", "first-party"),
    "mistral": ("Mistral", "first-party"),
    "codestral": ("Mistral", "first-party"),
    "moonshot": ("Moonshot AI", "first-party"),
    "zai": ("Z.ai", "first-party"),
    "minimax": ("MiniMax", "first-party"),
    "dashscope": ("Alibaba (DashScope)", "first-party"),
    "qwencloud": ("Alibaba (DashScope)", "first-party"),
    "qwen_ai_platform": ("Alibaba (DashScope)", "first-party"),
    "meta": ("Meta", "first-party"),
    "perplexity": ("Perplexity", "first-party"),
    "cognition": ("Cognition", "first-party"),
    "inception": ("Inception", "first-party"),
    "morph": ("Morph", "first-party"),
    "v0": ("Vercel v0", "first-party"),
    # cloud platforms (enterprise hosting of many labs' models)
    "azure": ("Azure OpenAI", "cloud"),
    "azure_ai": ("Azure AI Foundry", "cloud"),
    "bedrock": ("Amazon Bedrock", "cloud"),
    "bedrock_mantle": ("Amazon Bedrock", "cloud"),
    "amazon-nova": ("Amazon Bedrock", "cloud"),
    "vertex_ai": ("Google Vertex AI", "cloud"),
    "oci": ("Oracle OCI", "cloud"),
    "watsonx": ("IBM watsonx", "cloud"),
    "sagemaker": ("AWS SageMaker", "cloud"),
    "databricks": ("Databricks", "cloud"),
    "snowflake": ("Snowflake Cortex", "cloud"),
    "tencent": ("Tencent Cloud", "cloud"),
    # serverless / specialist GPU hosts
    "fireworks_ai": ("Fireworks AI", "serverless"),
    "together_ai": ("Together AI", "serverless"),
    "deepinfra": ("DeepInfra", "serverless"),
    "novita": ("Novita AI", "serverless"),
    "groq": ("Groq", "serverless"),
    "cerebras": ("Cerebras", "serverless"),
    "replicate": ("Replicate", "serverless"),
    "nebius": ("Nebius", "serverless"),
    "lambda_ai": ("Lambda", "serverless"),
    "sambanova": ("SambaNova", "serverless"),
    "hyperbolic": ("Hyperbolic", "serverless"),
    "cloudflare": ("Cloudflare Workers AI", "serverless"),
    "scaleway": ("Scaleway", "serverless"),
    "ovhcloud": ("OVHcloud", "serverless"),
    "nscale": ("Nscale", "serverless"),
    "anyscale": ("Anyscale", "serverless"),
    "baseten": ("Baseten", "serverless"),
    "gradient_ai": ("Gradient", "serverless"),
    "crusoe": ("Crusoe", "serverless"),
    "friendliai": ("FriendliAI", "serverless"),
    "gmi": ("GMI Cloud", "serverless"),
    "ollama": ("Ollama Cloud", "serverless"),
    "lemonade": ("Lemonade", "serverless"),
    "pinstripes": ("Pinstripes", "serverless"),
    "scx-ai": ("SCX AI", "serverless"),
    "darkbloom": ("Darkbloom", "serverless"),
    "tensormesh": ("Tensormesh", "serverless"),
    "publicai": ("PublicAI", "serverless"),
    "libertai": ("LibertAI", "serverless"),
    # aggregators / gateways
    "vercel_ai_gateway": ("Vercel AI Gateway", "aggregator"),
    "wandb": ("W&B Inference Gateway", "aggregator"),
    "llamagate": ("Llamagate", "aggregator"),
    "github_copilot": ("GitHub Copilot", "aggregator"),
}
# LiteLLM also carries openrouter/* rows — the aggregator section comes from
# the OpenRouter API itself, so the LiteLLM copy would only duplicate prices.
LITELLM_SKIP_PREFIXES = {"openrouter"}

# Bare (unprefixed) chat keys — infer the org. Dotted invocation names
# ("anthropic.claude-…", "amazon.nova-…", "zai.glm-…") are Bedrock/LiteLLM
# routing aliases whose content already exists under bedrock/, azure/ or the
# slash prefixes — skipping them keeps per-provider counts honest instead of
# doubling rows with near-duplicate variants.
_BARE_DOT_RE = re.compile(r"^[a-z0-9][a-z0-9-]*\.[a-z]", re.IGNORECASE)
_BARE_ORG_RULES = [
    (re.compile(r"^(gpt-|o[134](-|\b)|chatgpt|codex|omni-|computer-use|deep-research)"),
     ("OpenAI", "first-party")),
    (re.compile(r"^claude"), ("Anthropic", "first-party")),
    (re.compile(r"^(gemini|gemma|imagen|veo)"), ("Google AI Studio", "first-party")),
    (re.compile(r"^(mistral|ministral|magistral|pixtral|voxtral|devstral|open-mistral|open-mixtral)"),
     ("Mistral", "first-party")),
    (re.compile(r"^(command|rerank-|embed-)"), ("Cohere", "first-party")),
    (re.compile(r"^deepseek"), ("DeepSeek", "first-party")),
    (re.compile(r"^grok"), ("xAI", "first-party")),
    (re.compile(r"^jamba"), ("AI21 Labs", "first-party")),
    (re.compile(r"^ernie"), ("Baidu", "first-party")),
    (re.compile(r"^(moonshot|kimi)"), ("Moonshot AI", "first-party")),
    (re.compile(r"^(glm|chatglm)"), ("Z.ai", "first-party")),
    (re.compile(r"^(qwen|qwq|qvq)"), ("Alibaba (DashScope)", "first-party")),
    (re.compile(r"^llama", re.IGNORECASE), ("Meta", "first-party")),
    (re.compile(r"^sonar"), ("Perplexity", "first-party")),
]

PROVIDER_KIND_ORDER = ["first-party", "cloud", "serverless", "aggregator"]


def _provider_slug(name):
    """Stable id for a provider group ("Alibaba (DashScope)" → alibaba-dashscope)."""
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def fetch_litellm_prices(force=False, retries=3):
    """Fetch (and cache) LiteLLM's aggregated model pricing catalog."""
    if not force and os.path.exists(LITELLM_CACHE_PATH):
        try:
            if time.time() - os.path.getmtime(LITELLM_CACHE_PATH) < LITELLM_CACHE_TTL:
                with open(LITELLM_CACHE_PATH) as f:
                    return json.load(f)
        except (OSError, ValueError):
            pass
    import urllib.request
    last_err = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(LITELLM_PRICES_URL,
                                         headers={"User-Agent": "benchmark-arena-scraper/1.4"})
            with urllib.request.urlopen(req, timeout=60) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            try:
                with open(LITELLM_CACHE_PATH, "w") as f:
                    json.dump(payload, f, ensure_ascii=False)
            except OSError:
                pass
            return payload
        except Exception as e:  # noqa: BLE001 — retry, then surface
            last_err = e
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"LiteLLM price catalog fetch failed after {retries} tries: {last_err}")


def _litellm_provider_of(key):
    """Map a LiteLLM key to (provider_name, kind). None = skip the row."""
    if "/" in key:
        prefix = key.split("/", 1)[0]
        if prefix in LITELLM_SKIP_PREFIXES:
            return None
        hit = LITELLM_PROVIDERS.get(prefix)
        return hit
    if _BARE_DOT_RE.match(key):
        return None  # dotted invocation alias — content exists elsewhere
    for rx, org in _BARE_ORG_RULES:
        if rx.match(key):
            return org
    return None


def _per_1m(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if f < 0:
        return None  # OpenRouter uses -1 for "unknown"
    return round(f * 1_000_000, 4)


def _litellm_model_row(key, entry):
    """One catalog row: {id, in, out, cache, ctx, free?, base?}. None when unusable."""
    inn = _per_1m(entry.get("input_cost_per_token"))
    if inn is None:
        return None
    out = _per_1m(entry.get("output_cost_per_token"))
    cache = _per_1m(entry.get("cache_read_input_token_cost"))
    ctx = entry.get("max_input_tokens") or entry.get("max_tokens")
    row = {
        "id": key,
        "in": inn,
        "out": out,
        **({"cache": cache} if cache is not None else {}),
        "ctx": int(ctx) if isinstance(ctx, (int, float)) and ctx > 0 else None,
    }
    # Zero-priced LiteLLM rows are free listings of their paid sibling
    # (e.g. together_ai/.../Llama-3.3-70B-Instruct-Turbo-Free). Persist the
    # flag + base id so the pivot matcher and the availability layer key off
    # them the same way as the '-free'/' :free' API rows (stats-14/18
    # discipline: free listings keep their id, they are never folded away).
    if inn == 0 and (out or 0) == 0:
        last = key.rsplit("/", 1)[-1]
        for suf in ("-free", "-Free", "_free", ":free"):
            if last.endswith(suf) and len(last) > len(suf):
                row["free"] = True
                row["base"] = key[: len(key) - len(suf)]
                break
    return row


def _openrouter_model_row(entry):
    pricing = entry.get("pricing") or {}
    inn = _per_1m(pricing.get("prompt"))
    if inn is None:
        return None
    out = _per_1m(pricing.get("completion"))
    cache = _per_1m(pricing.get("input_cache_read"))
    prov = entry.get("top_provider") or {}
    ctx = prov.get("context_length") or entry.get("context_length")
    row = {
        "id": entry.get("id"),
        "name": entry.get("name"),
        "in": inn,
        "out": out,
        **({"cache": cache} if cache is not None else {}),
        "ctx": int(ctx) if isinstance(ctx, (int, float)) and ctx > 0 else None,
    }
    if inn == 0 and (out or 0) == 0:
        row["free"] = True
    return row


# ── Open provider API catalogs (keyless /v1/models endpoints) ──────────────
# Added 2026-09-07 (stats-17) to widen the providers page beyond
# LiteLLM+OpenRouter. All are open — no API key needed. Shapes vary:
#   NVIDIA NIM   — bare OpenAI list (id/owned_by only; no pricing/context)
#   OpenCode Zen — bare OpenAI list; carries several '-free' twin ids
#   OrcaRouter   — OpenRouter-style schema (pricing per-token AND *_per_million,
#                  context_length, top_provider) incl. '-free' twins
#   Poe (stats-59) — OpenAI-compatible catalog where pricing.prompt/completion
#                  are per-token USD STRINGS ("0.0000020202" = $2.02/1M) and
#                  context_length lives under context_window. PRICED BOTS ONLY
#                  (priced_only=True): Poe returns pricing=null for per-request
#                  bots, subscription-gated bots and non-text modality bots —
#                  null ≠ free there (investigated with Ibrahim 2026-10-03;
#                  e.g. gpt-4o is null-priced yet subscription-gated), so an
#                  unpriced Poe row must not imply a free listing. Explicitly
#                  zero-priced token rows (if any) still classify as free via
#                  the zero-price rule below.
#
# FREE-LISTING DISCIPLINE: an id ending '-free' (or ':free') is a FREE LISTING
# of its base model — stored with free=True + base=<id minus suffix> so the
# future "free at which provider" feature can key off it. Free does NOT mean
# unlimited: none of these APIs expose rate-limit numbers, so the data never
# claims more than "free" and the UI tooltip carries the rate-limit caveat.
# Prices are parsed only where the API exposes them (OrcaRouter, Poe); NVIDIA /
# OpenCode rows keep null prices and render an honest dash. A bare trailing
# "/free" segment (orcarouter/free — their free auto-router) is marked free
# with no base id.
#
# FREE-TIER PROVIDERS (stats-18): NVIDIA NIM serves its whole /v1/models
# catalog free of charge, rate-limited (confirmed by Ibrahim 2026-09-07).
# Marked at the PROVIDER level (free_tier=True) — the API exposes no pricing
# so rows keep null prices; the UI shows the free chip + rate-limit caveat.
# LATENCY: none of the catalogs exposes per-model latency/throughput numbers
# (probed 2026-09-07: bare id/owned_by for NIM+Zen; pricing+context only for
# Orca/Poe; OpenRouter /api/v1/models has none and its front stats endpoints
# 404 keyless). Only honest signal available = edge RTT measured at build
# time (measure_edge_rtt) — network round-trip to the API edge from the
# scrape node, NOT model latency; header-tooltip material only.
OPEN_PROVIDER_APIS = [
    {
        "name": "NVIDIA NIM",
        "kind": "serverless",
        "url": "https://integrate.api.nvidia.com/v1/models",
        "cache": os.path.join(TMP_DIR, "openapi_nvidia_nim.json"),
        "free_tier": True,
    },
    {
        "name": "OpenCode Zen",
        "kind": "aggregator",
        "url": "https://opencode.ai/zen/v1/models",
        "cache": os.path.join(TMP_DIR, "openapi_opencode_zen.json"),
    },
    {
        "name": "OrcaRouter",
        "kind": "aggregator",
        "url": "https://api.orcarouter.ai/v1/models",
        "cache": os.path.join(TMP_DIR, "openapi_orcarouter.json"),
    },
    {
        # stats-59: Poe — token-priced bots only; null pricing ≠ free there
        "name": "Poe",
        "kind": "aggregator",
        "url": "https://api.poe.com/v1/models",
        "cache": os.path.join(TMP_DIR, "openapi_poe.json"),
        "priced_only": True,
    },
]
OPEN_API_CACHE_TTL = 3600  # seconds — mirrors the OpenRouter catalog cache


def measure_edge_rtt(url, tries=3, timeout=10):
    """Median edge RTT (ms) from `tries` fresh GETs to a keyless catalog.

    Network round-trip to the API edge from the scrape node — explicitly NOT
    model latency. Stored as edge_rtt_ms on the provider object; the UI only
    surfaces it in column-header tooltips. Non-fatal: any failure returns None.
    """
    import urllib.request
    times = []
    for _ in range(tries):
        try:
            req = urllib.request.Request(
                url, headers={"User-Agent": "benchmark-arena-scraper/1.4"})
            t0 = time.monotonic()
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                resp.read(65536)  # headers + first chunk, not the full payload
            times.append((time.monotonic() - t0) * 1000)
        except Exception:  # noqa: BLE001 — one failed probe is not an error
            continue
    if not times:
        return None
    times.sort()
    return round(times[len(times) // 2])


def _free_listing_of(rid):
    """Classify a catalog id as a free listing.

    Returns (is_free, base_id_or_None):
      'deepseek/deepseek-v4-flash-free' -> (True, 'deepseek/deepseek-v4-flash')
      'org/model:free'                  -> (True, 'org/model')
      'orcarouter/free'                 -> (True, None)   # free router, no base
      'deepseek/deepseek-v4-flash'      -> (False, None)
    """
    if not rid:
        return False, None
    last = rid.rsplit("/", 1)[-1]
    low = last.lower()
    if low == "free":
        return True, None
    for suf in ("-free", ":free"):
        if low.endswith(suf) and len(last) > len(suf):
            return True, rid[: len(rid) - len(suf)]
    return False, None


def fetch_open_provider_models(url, cache_path, label, retries=3):
    """Fetch (and cache) a keyless OpenAI-compatible /v1/models catalog."""
    if os.path.exists(cache_path):
        try:
            if time.time() - os.path.getmtime(cache_path) < OPEN_API_CACHE_TTL:
                with open(cache_path) as f:
                    cached = json.load(f)
                if isinstance(cached, dict):
                    cached = cached.get("data") or []
                if isinstance(cached, list) and cached:
                    return cached
        except (OSError, ValueError):
            pass
    import urllib.request
    last_err = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(
                url,
                headers={"Accept": "application/json",
                         "User-Agent": "benchmark-arena-scraper/1.4"},
            )
            with urllib.request.urlopen(req, timeout=45) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            models = payload.get("data") if isinstance(payload, dict) else payload
            models = models or []
            if not isinstance(models, list) or not models:
                raise ValueError("empty model list returned")
            try:
                with open(cache_path, "w") as f:
                    json.dump(models, f, ensure_ascii=False)
            except OSError:
                pass
            print(f"  [{label}] fetched {len(models)} models")
            return models
        except Exception as e:  # noqa: BLE001 — retry, then degrade
            last_err = e
            print(f"  [{label}] fetch attempt {attempt + 1}/{retries} failed: {e}")
            time.sleep(2 * (attempt + 1))
    print(f"  [{label}] WARNING: catalog fetch failed ({last_err}) — "
          f"provider section will be missing this run")
    return []


def _api_provider_row(entry):
    """Parse one entry from a keyless provider API into a providers.json row.

    Prices only when the API exposes them (OrcaRouter: per-token strings and
    per-million doubles); never fabricated from the free flag — free rows keep
    whatever pricing the API stated (usually nothing) plus free/base markers.
    """
    rid = entry.get("id")
    if not rid:
        return None
    pricing = entry.get("pricing") or {}
    inn = _per_1m(pricing.get("prompt"))
    out = _per_1m(pricing.get("completion"))
    for field, target in (("prompt_per_million", "in"), ("completion_per_million", "out")):
        val = pricing.get(field)
        if val is not None:
            try:
                num = float(val)
                if target == "in" and inn is None:
                    inn = num
                elif target == "out" and out is None:
                    out = num
            except (TypeError, ValueError):
                pass
    prov = entry.get("top_provider") or {}
    # stats-59: Poe nests context in context_window; 2026-11-16 upstream
    # also ships context_window as a bare INT on some entries — guard the
    # .get chain and adopt the int honestly instead of crashing the whole
    # catalog build ('int' object has no attribute 'get').
    cw_raw = entry.get("context_window")
    cw = cw_raw if isinstance(cw_raw, dict) else {}
    cw_int = cw_raw if isinstance(cw_raw, (int, float)) and not isinstance(cw_raw, bool) else None
    ctx = (prov.get("context_length") or entry.get("context_length")
           or cw.get("context_length") or cw_int)
    is_free, base = _free_listing_of(rid)
    row = {
        "id": rid,
        "name": entry.get("name") or rid,
        "in": inn,
        "out": out,
        "ctx": int(ctx) if isinstance(ctx, (int, float)) and ctx > 0 else None,
    }
    if is_free:
        row["free"] = True
        if base:
            row["base"] = base
    if (inn is not None and inn == 0 and (out or 0) == 0) and not is_free:
        # zero-priced listing without a free suffix (OpenRouter-style) —
        # still a free listing, just with no base derivable from the id
        row["free"] = True
    return row


_PROV_KEY_RE = re.compile(r"[^a-z0-9]")


def _prov_norm_key(raw):
    """Python twin of src/lib/pivot.js normKey(): lowercase -> drop the org
    prefix (last '/' segment) -> strip every non-alphanumeric char. Joins
    display names across seller catalogs under the SAME conservative
    discipline the Compare pivot matcher follows (no fuzzy matching)."""
    if not raw:
        return None
    s = str(raw).lower().strip()
    slash = s.rfind("/")
    if slash != -1:
        s = s[slash + 1:]
    s = _PROV_KEY_RE.sub("", s)
    return s or None


def _bake_provider_display_names(groups):
    """stats-19: bake a full display name onto every catalog row via exact
    normKey join against rows that carry a real name (OpenRouter/OrcaRouter
    style "Vendor: Model" preferred). The listings then present ONE name
    format — the full model name — while the raw API id stays on the row
    for the UI hover tooltip (Ibrahim: one format, id on hover + card).

    Discipline: exact normalized key match only; a key mapping to two
    different names stays unnamed (honest id-only fallback in the UI);
    free twins join on their base id, never the suffixed listing id;
    _api_provider_row's `name = id` fallback does NOT count as a name.
    Returns the number of rows that gained a name."""
    def _row_join_key(m):
        return _prov_norm_key(m.get("base") if m.get("free") and m.get("base")
                              else m.get("id"))

    name_pool = defaultdict(set)
    for (_n, _k), g in groups.items():
        for m in g["models"]:
            nm = m.get("name")
            if not nm or nm == m.get("id"):
                continue  # id fallback is not a name
            key = _row_join_key(m)
            if key:
                name_pool[key].add(nm)
    name_by_key = {}
    for key, names in name_pool.items():
        vendored = {n for n in names if ": " in n}
        pool = vendored or names
        if len(pool) == 1:
            name_by_key[key] = next(iter(pool))
    n_named = 0
    for (_n, _k), g in groups.items():
        for m in g["models"]:
            if m.get("name") and m["name"] != m.get("id"):
                continue
            nm = name_by_key.get(_row_join_key(m))
            if nm:
                m["name"] = nm
                n_named += 1
    return n_named


def build_providers_json(or_models=None, litellm=None):
    """Build providers.json: per-provider model price catalogs."""
    if or_models is None:
        or_models = fetch_openrouter_models()
    if litellm is None:
        litellm = fetch_litellm_prices()

    groups = {}  # (name, kind) → {"seen": set, "models": list}
    unmapped = defaultdict(int)

    def add_model(name, kind, row):
        g = groups.setdefault((name, kind), {"seen": set(), "models": []})
        if row["id"] in g["seen"]:
            return
        g["seen"].add(row["id"])
        g["models"].append(row)

    for key, entry in litellm.items():
        if not isinstance(entry, dict) or entry.get("mode") != "chat":
            continue
        org = _litellm_provider_of(key)
        if org is None:
            if "/" not in key and not _BARE_DOT_RE.match(key):
                unmapped[key] += 1
            continue
        row = _litellm_model_row(key, entry)
        if row is not None:
            add_model(org[0], org[1], row)

    or_rows = []
    for entry in or_models:
        row = _openrouter_model_row(entry)
        if row is not None:
            or_rows.append(row)
    if or_rows:
        groups.setdefault(("OpenRouter", "aggregator"),
                          {"seen": set(), "models": []})
        g = groups[("OpenRouter", "aggregator")]
        for row in or_rows:
            if row["id"] not in g["seen"]:
                g["seen"].add(row["id"])
                g["models"].append(row)

    # keyless provider APIs (NVIDIA NIM, OpenCode Zen, OrcaRouter) — non-fatal:
    # a failed fetch only omits that provider section for this run
    api_meta = {src["name"]: src for src in OPEN_PROVIDER_APIS}
    edge_rtt = {}
    for src in OPEN_PROVIDER_APIS:
        entries = fetch_open_provider_models(src["url"], src["cache"], src["name"])
        if not entries:
            continue
        rtt = measure_edge_rtt(src["url"])
        if rtt is not None:
            edge_rtt[src["name"]] = rtt
        g = groups.setdefault((src["name"], src["kind"]),
                              {"seen": set(), "models": []})
        for entry in entries:
            row = _api_provider_row(entry)
            if row is not None and src.get("priced_only") and row.get("in") is None:
                # stats-59 (Poe): null pricing there means per-request /
                # subscription-gated / non-text — NOT free. A null-priced row
                # would read as a free listing, so priced-only sources skip it.
                continue
            if row is not None and row["id"] not in g["seen"]:
                g["seen"].add(row["id"])
                g["models"].append(row)

    def _prov_sort_key(m):
        # unpriced rows (NVIDIA/OpenCode API rows expose no pricing) sink to
        # the end of their card instead of crashing on None arithmetic
        inn = m.get("in")
        total = (inn + (m.get("out") or 0)) if inn is not None else None
        return (total is None, total if total is not None else 0, m["id"])

    # stats-19: one display-name format across the whole listing — bake the
    # full model name onto id-only rows before the payload is written
    n_named = _bake_provider_display_names(groups)
    if n_named:
        print(f"  [providers] baked full display names on {n_named} id-only rows "
              f"(exact normKey join; ambiguous keys left unnamed)")

    providers = []
    for (name, kind), g in groups.items():
        models = sorted(g["models"], key=_prov_sort_key)
        prov = {
            "id": _provider_slug(name),
            "name": name,
            "kind": kind,
            "models": models,
        }
        src = api_meta.get(name)
        if src:
            # stats-18: provider-level free tier (NVIDIA NIM) + measured edge RTT
            if src.get("free_tier"):
                prov["free_tier"] = True
            if name in edge_rtt:
                prov["edge_rtt_ms"] = edge_rtt[name]
        providers.append(prov)
    providers.sort(key=lambda p: (PROVIDER_KIND_ORDER.index(p["kind"]),
                                  -len(p["models"]), p["name"]))

    payload = {
        "as_of": time.strftime("%Y-%m-%d"),
        "kinds": PROVIDER_KIND_ORDER,
        "sources": {
            "catalog": "LiteLLM model_prices_and_context_window.json (community catalog)",
            "aggregator": "OpenRouter /api/v1/models (router list price)",
            "apis": "keyless /v1/models catalogs: NVIDIA NIM · OpenCode Zen · OrcaRouter · Poe (token-priced bots only)",
        },
        "providers": providers,
    }
    for path in (PROVIDERS_JSON_PATH, PROVIDERS_PUBLIC_PATH):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            json.dump(payload, f, indent=2, ensure_ascii=False)
    total = sum(len(p["models"]) for p in providers)
    print(f"\n  providers.json: {len(providers)} providers, {total} model rows "
          f"-> {PROVIDERS_PUBLIC_PATH}")
    for p in providers[:8]:
        print(f"    {p['name']} ({p['kind']}): {len(p['models'])} models")
    if unmapped:
        top_unmapped = sorted(unmapped.items(), key=lambda kv: -kv[1])[:10]
        print(f"  [providers] unmapped bare keys skipped: {top_unmapped}")
    return payload


def _run_providers_only():
    """--providers-only: refresh providers.json without touching benchmarks."""
    print("=" * 60)
    print("  PROVIDERS CATALOG (pricing layer) — providers only")
    print("=" * 60)
    build_providers_json()


def scrape_all():
    """Scrape all benchmarks and return unified results."""
    all_results = {}

    print("=" * 60)
    print("  LLM BENCHMARK AGGREGATOR - Scraping all leaderboards")
    print("=" * 60)

    # 1. Artificial Analysis — JS eval (virtual table)
    print("\n[1/5] Artificial Analysis")
    aa_models = scrape_artificial_analysis()
    aa_closed = [(n, s) for n, s in aa_models if classify_model(n) == 'closed']
    aa_open = [(n, s) for n, s in aa_models if classify_model(n) == 'open-weight']
    all_results["Artificial Analysis"] = {"closed": aa_closed, "open": aa_open}
    print(f"  Found: {len(aa_closed)} closed, {len(aa_open)} open models")

    # 2. BenchLM.ai — JS eval (virtual table)
    print("\n[2/5] BenchLM.ai")
    bl_models = scrape_benchlm()
    bl_closed = [(n, s) for n, s in bl_models if classify_model(n) == 'closed']
    bl_open = [(n, s) for n, s in bl_models if classify_model(n) == 'open-weight']
    all_results["BenchLM.ai"] = {"closed": bl_closed, "open": bl_open}
    print(f"  Found: {len(bl_closed)} closed, {len(bl_open)} open models")

    # 3. Arena.ai Text — JS eval (Elo-based, 394 models)
    print("\n[3/5] Arena.ai Text")
    ar_models = scrape_arena_text()
    ar_closed = [(n, s) for n, s in ar_models if classify_model(n) == 'closed']
    ar_open = [(n, s) for n, s in ar_models if classify_model(n) == 'open-weight']
    all_results["Arena.ai Text"] = {"closed": ar_closed, "open": ar_open}
    print(f"  Found: {len(ar_closed)} closed, {len(ar_open)} open models")

    # 4. SimpleBench.com — snapshot with cell parser
    print("\n[4/5] SimpleBench.com")
    sb = BENCHMARKS["SimpleBench.com"]
    snap = load_and_snapshot(sb["url"], sb["wait_after_load"], sb["snapshot_depth"])
    sb_models = parse_simplebench(snap)
    sb_closed = [(n, s) for n, s in sb_models if classify_model(n) == 'closed']
    sb_open = [(n, s) for n, s in sb_models if classify_model(n) == 'open-weight']
    all_results["SimpleBench.com"] = {"closed": sb_closed, "open": sb_open}
    print(f"  Found: {len(sb_closed)} closed, {len(sb_open)} open models")

    # 5. ARC-AGI-2 — snapshot with cell parser
    print("\n[5/5] ARC-AGI-2")
    ap = BENCHMARKS["ARC-AGI-2"]
    snap = load_and_snapshot(ap["url"], ap["wait_after_load"], ap["snapshot_depth"])
    ap_models = parse_arcprize(snap)
    ap_closed = [(n, s) for n, s in ap_models if classify_model(n) == 'closed']
    ap_open = [(n, s) for n, s in ap_models if classify_model(n) == 'open-weight']
    all_results["ARC-AGI-2"] = {"closed": ap_closed, "open": ap_open}
    print(f"  Found: {len(ap_closed)} closed, {len(ap_open)} open models")

    return all_results


# ── Synthesis & Formatting ────────────────────────────────────────────────

# Patterns to strip from display names (config modes, effort levels, API modes)
_DISPLAY_STRIP = re.compile(
    r'\s*(?:\(with fallback\)|\(thinking\)|\(no thinking\)|\(refine\.?\)|\(reasoning\)'
    # stats-80: effort parentheticals now also arrive as
    # '(Max, Default Fallback)' (AA display rows) — the effort token with an
    # optional ', fallback' / 'with fallback' / ', Default Fallback' tail is
    # ONE marker, never a distinct model.
    r'|\((?:high|xhigh|x-high|medium|low|minimal|adaptive|max|auto|\d+[kK]?)'
    r'(?:\s*(?:,|with)\s*(?:default\s+)?fallback)?\)'
    r'|\((?:thinking|reasoning|refine\.?|no\s*thinking)\s*,?\s*\d+[kK]?\))'
    r'|\s+max\b'
    r'\s*',
    re.IGNORECASE
)


def clean_display_name(name):
    """Return a human-friendly display name: org suffixes + config parentheticals removed."""
    n = clean_model_name(name).strip()
    n = _DISPLAY_STRIP.sub(' ', n)
    n = re.sub(r'\s+', ' ', n).strip()
    return n


# ── stats-30: display-casing canon ──────────────────────────────────────
# Vendor (OpenRouter or_name) casing is the site convention. Scraped source
# names sometimes arrive all-lowercase ("deepseek v4 flash") and the shortest-
# variant display rule then bakes that casing into rows and meta keys.
# This pass re-cases ONLY all-lowercase names (surgical — mixed-case names are
# the convention's source and are never touched) by aligning tokens to the
# vendor or_name where available, else a brand map. Matching/joins are
# unaffected: normKey is case-insensitive; ids, slugs and URLs are untouched
# (slugify lowercases, so casing-only renames keep every deep link valid).
BRAND_CASING = {
    'gpt': 'GPT', 'ai': 'AI', 'deepseek': 'DeepSeek', 'llama': 'Llama',
    'qwen': 'Qwen', 'gemma': 'Gemma', 'grok': 'Grok', 'glm': 'GLM',
    'mimo': 'MiMo', 'olmo': 'OLMo', 'kimi': 'Kimi', 'minimax': 'MiniMax',
    'ernie': 'ERNIE', 'gemini': 'Gemini', 'claude': 'Claude',
    # OpenAI's official style keeps these lowercase ("o3 Mini", "GPT-4o"):
    'o1': 'o1', 'o3': 'o3', 'o4': 'o4', '4o': '4o',
}
KEEP_LOWER = {'it'}  # HF-style "-it" suffix (gemma-3-4b-it) stays lowercase


def _vendor_casing_registry(models_meta):
    """normalize_model_name(meta key) -> vendor or_name (casing reference)."""
    reg = {}
    for k, rec in (models_meta or {}).items():
        if rec.get('or_name'):
            reg.setdefault(normalize_model_name(k), rec['or_name'])
    return reg


def _casing_fallback_word(w):
    """Brand-map -> keep-lower -> digit-led unit case -> capitalize first."""
    lw = w.lower()
    if lw in BRAND_CASING:
        return BRAND_CASING[lw]
    if lw in KEEP_LOWER:
        return w
    if w and w[0].isdigit():
        m = re.match(r'^(\d[\d.]*)([a-z]+)$', lw)
        return m.group(1) + m.group(2).upper() if m else w  # 4b -> 4B, 120b -> 120B
    return w[0].upper() + w[1:] if w else w  # mini -> Mini


def canonicalize_model_casing(name, reg):
    """All-lowercase display names -> vendor-aligned casing. Others untouched."""
    if not name or name != name.lower():
        return name
    vendor = reg.get(normalize_model_name(name))
    if vendor:
        v = re.sub(r'^[^:]{1,24}:\s*', '', vendor)  # strip "Vendor: " prefix
        v_tokens = [t for t in re.split(r'[\s-]+', v) if t]
        used = set()
        parts = []
        for part in re.split(r'(\s+|-)', name):
            if not part or re.match(r'^[\s-]+$', part):
                parts.append(part)
                continue
            repl = None
            for i, vt in enumerate(v_tokens):
                if i not in used and vt.lower() == part.lower():
                    repl = vt
                    used.add(i)
                    break
            parts.append(repl if repl else _casing_fallback_word(part))
        fixed = ''.join(parts)
        # alignment only re-cases (wording is structurally preserved), so the
        # result always equals the input case-insensitively
        return fixed
    return ''.join(
        part if (not part or re.match(r'^[\s-]+$', part)) else _casing_fallback_word(part)
        for part in re.split(r'(\s+|-)', name)
    )


def canonicalize_display_casing(all_results, closed_table, open_table, models_meta):
    """Re-case all-lowercase display names across the published document.

    Touches: unified row names, per-benchmark row names, models_meta keys and
    superseded_by references. Meta renames are collision-safe (an existing
    differently-cased twin is never clobbered). Matching layers (normKey joins,
    or_id, slugs) are untouched. Returns the number of renamed strings.
    """
    reg = _vendor_casing_registry(models_meta)

    def canon(n):
        return canonicalize_model_casing(n, reg)

    n_renamed = 0
    for row in closed_table + open_table:
        c = canon(row['name'])
        if c != row['name']:
            row['name'] = c
            n_renamed += 1
    for bdata in all_results.values():
        for cat in ('closed', 'open'):
            new = []
            for n, s in bdata[cat]:
                c = canon(n)
                if c != n:
                    n_renamed += 1
                new.append((c, s))
            bdata[cat] = new

    if models_meta:
        renames = {}
        for k in list(models_meta):
            c = canon(k)
            if c != k:
                if c in models_meta:
                    print(f"  [Casing] SKIP meta key {k!r} -> {c!r} (collision)")
                    continue
                renames[k] = c
        for old, newk in renames.items():
            models_meta[newk] = models_meta.pop(old)
            n_renamed += 1
        for rec in models_meta.values():
            tgt = rec.get('superseded_by')
            if tgt:
                c = renames.get(tgt) or (canon(tgt) if tgt == tgt.lower() else None)
                if c and c != tgt:
                    rec['superseded_by'] = c
    return n_renamed


def normalize_model_name(name):
    """
    Normalize model names for cross-benchmark matching.
    Strips: org artifacts, API-mode parentheticals, config-level parentheticals,
            bare effort words (high/low/… — stats-28).
    Normalizes: hyphens↔spaces, case of variant suffixes, version prefixes,
                spacing between letters/digits, parenthetical style variants,
                full-date tokens to their MMDD tail (20260813 → 0813).
    Keeps meaningful model-name suffixes (Pro, Ultra, Flash, Code, etc.)
    and 4-digit date suffixes ("0813", "0731") — dated snapshots are distinct
    models, never merged into their base (stats-28).
    """
    n = clean_model_name(name).strip()

    # ── Formatting-only wrappers (stats-70) ──
    # "Grok 3 [Beta]" ↔ "grok-3-beta": square brackets carry no identity.
    n = re.sub(r'\s*\[([^\]]*)\]', r' \1 ', n)
    # Parenthesised dates are the same snapshot as the bare spelling:
    # "o3 (2025-04-16)" ↔ "o3 2025-04-16", "… Preview (09-2025)" ↔ "… Preview 09-2025".
    n = re.sub(r'\s*\((\d{2,4}(?:[-./]\d{2,4})+)\)', r' \1', n)
    # Slash-written snapshot dates fold to the compact tail:
    # "DeepSeek R1 (05/28)" ↔ "DeepSeek-R1-0528", "Instruct (25/07)" ↔ "Instruct-2507".
    n = re.sub(r'(?<!\d)(\d{2})/(\d{2})(?!\d)', r'\1\2', n)
    # MoE size pairs are identity (Qwen3 235B-A22B vs 30B-A3B): pin them to
    # one hyphenated token so the size-suffix strip below can't drop either
    # half. "Qwen3 235B-A22B" ↔ "Qwen3-235B-A22B".
    n = re.sub(r'[\s-]+(\d+(?:\.\d+)?)[Bb][\s-]+[Aa](\d+(?:\.\d+)?)[Bb]\b', r'-\1b-a\2b', n)

    # ── Remove API-mode / non-variant parentheticals entirely ──
    n = re.sub(r'\s*\(with fallback\)', '', n, flags=re.IGNORECASE)
    n = re.sub(r'\s*\(thinking\)', '', n, flags=re.IGNORECASE)
    n = re.sub(r'\s*\(refine\.?\)', '', n, flags=re.IGNORECASE)
    n = re.sub(r'\s*\(reasoning\)', '', n, flags=re.IGNORECASE)
    n = re.sub(r'\s*\(no thinking\)', '', n, flags=re.IGNORECASE)
    n = re.sub(r'\s*\(latest\)', '', n, flags=re.IGNORECASE)
    n = re.sub(r'\s*\(new\)', '', n, flags=re.IGNORECASE)

    # ── Remove config-level parentheticals (e.g., (High), (xHigh), (Medium), etc.) ──
    # 2026-09-30: AA now renders one row per reasoning-effort config —
    # 'GPT-6.1 Sol (max)', '(xhigh)', … and the spelled-out 'None' effort as
    # '(Non-reasoning)' — all collapse into the family base (keep-best),
    # matching the documented effort-variant policy (stats-28, line 1474).
    # stats-80 (2026-11-12, Ibrahim): the effort marker grew a routing tail —
    # 'Claude Fable 5.2 (Max, Default Fallback)', '(Xhigh, Default Fallback)',
    # … (15 census rows across the Fable 5.2 / Opus 5.5 / Sonnet 5.5
    # families). AA bills every fallback variant at the same list price and
    # the effort token is config, not identity, so '<effort>(,|with)
    # [default] fallback' folds into the family base exactly like the bare
    # '(effort)' and '(effort with fallback)' forms did. The OLD spelled-out
    # AA shape '(Adaptive Reasoning, Max Effort, Default Fallback)' stays
    # unfolded here on purpose — it is pricing-ladder-only (_aa_base_name);
    # row identity must never guess across a multi-word variant block.
    n = re.sub(r'\s*\((?:high|xhigh|x-high|medium|low|minimal|adaptive|max|none|non[-\s]?reasoning|\d+[kK]?|auto)(?:\s*(?:,|with)\s*(?:default\s+)?fallback)?\)\s*', ' ', n, flags=re.IGNORECASE)
    # Also handle combined parentheticals like "(Thinking 16K)" from ARC
    n = re.sub(r'\s*\((?:thinking|reasoning|refine\.?|no\s*thinking)\s*,?\s*\d+[kK]?\)', '', n, flags=re.IGNORECASE)
    # Handle hyphen-separated effort levels: "Model - High" → "Model" (VendingBench format)
    # 'none' included for parity with the parenthetical rule above ("Fable 5 - None").
    n = re.sub(r'\s+-\s+(?:high|xhigh|x-high|medium|low|minimal|adaptive|max|none)\s*$', '', n, flags=re.IGNORECASE)

    # ── Normalize variant-name parentheticals → strip parens, keep word ──
    # Handles: "(Pro)" ↔ " Pro", "(Ultra)" ↔ " Ultra", etc.
    # This ensures "Model (pro)" and "Model Pro" produce the same key.
    # Note: "max" is NOT here — it's handled above as config-level (removed entirely).
    n = re.sub(
        r'\s*\((pro|ultra|flash|lite|plus|premium|turbo|nano|heavy|code|instruct|chat|base|preview)\)\s*',
        r' \1 ', n, flags=re.IGNORECASE
    )

    # ── Strip non-distinguishing trailing words ──
    # "Preview" is a release-stage marker (pre-release), not a distinct model.
    # "Gemini 3.1 Pro Preview" ↔ "Gemini 3.1 Pro"
    n = re.sub(r'\s+preview\s*$', '', n, flags=re.IGNORECASE)
    # NOTE: "Deep Think" is NOT stripped — it denotes a distinct model variant
    # (e.g., "Gemini 3 Pro Deep Think" is a different model from "Gemini 3 Pro").

    # ── Strip "v" prefix before version numbers ──
    # "v5.2" ↔ "5.2", "V3" ↔ "3"
    n = re.sub(r'\bv(\d)', r'\1', n, flags=re.IGNORECASE)

    # ── Canonicalize full-date tokens to their MMDD tail (20260813 -> 0813) ──
    # Arena spells the 0813 snapshot "deepseek v4 pro high 20260813"; OpenRouter
    # lists the same model as deepseek-v4-pro-0813. Folding the century part
    # makes both spellings join the same (distinct) dated row. The hyphenated
    # spelling ("GPT-5.6 Luna 2026-07-30") folds too, before the generic
    # hyphen->space pass would shatter it into "2026 07 30".
    # stats-70: a hyphen before the year ("o1-2024-12-17") and the dotted
    # "YYYY.MM DD" spelling ("o3 2025.04 16") fold the same way.
    n = re.sub(r'[\s-]+(?:19|20)\d{2}(\d{4})(?!\d)', r' \1', n)
    n = re.sub(r'[\s-]+(?:19|20)\d{2}-(\d{2})-(\d{2})(?!\d)', r' \1\2', n)
    n = re.sub(r'[\s-]+(?:19|20)\d{2}\.(\d{2})[\s.-]+(\d{2})(?!\d)', r' \1\2', n)

    # ── KEEP 4-digit date suffixes — they are model identity, not noise ──
    # (stats-28) Dated snapshots are DISTINCT models: "DeepSeek V4 Pro 0813"
    # vs "DeepSeek V4 Pro", "DeepSeek V4 Flash 0731" vs "DeepSeek V4 Flash",
    # "GPT-4 0613" vs "GPT-4". The old blanket strip (`\s+(?:20)?\d{4}\b`,
    # added pre-stats-24) erased that distinction and silently merged each
    # variant's benchmark scores into the base row (max per cell), so the
    # newer snapshot was invisible in the unified tables — Ibrahim, 2026-09-09:
    # "I don't see any distinction between DeepSeek V4 Pro and DeepSeek V4
    # Pro 0813". Catalog slugs were never affected (hyphenated tails never
    # matched this space-separated pattern), so the meta layer already kept
    # them apart; only the unified-table layer needed the fix.

    # ── Strip bare effort words (stats-28) — same noise as their paren forms ──
    # Arena appends effort levels without parens: "deepseek v4 pro high
    # 20260813", "deepseek v4 flash high preview". Mirrors the
    # (high)/(low)/(medium)/(none)/… paren rule above; trailing "max" keeps
    # its own dedicated rule below (established "Qwen3.8 Max" convention).
    # stats-50 NOTE: that convention has a KNOWN FLAW — space-form "Qwen 3.7
    # Max" loses "max" while hyphen "Qwen3.8-Max" keeps it, so the
    # truncated-family pass then merges flagship Max scores onto the Plus
    # rows. Root fix (normalize rework + display names + row-set review)
    # is stats-51; tonight the affected SimpleBench entries are routed via
    # SB_NAME_ALIASES instead.
    n = re.sub(r'\s+(?:xhigh|x-high|high|medium|low|minimal|adaptive|none)\b', ' ', n, flags=re.IGNORECASE)

    # ── Strip parameter-size suffixes (open-weight technical designations) ──
    # "Qwen 3.8 2.4T" → "Qwen 3.8", "Model 397B" → "Model"
    # stats-50 NOTE: this also collapses Llama 3.1 405B/70B/8B onto one key —
    # a mixed-size row risk (see stats-51). SimpleBench's 405B entry is
    # skipped at the source until then.
    n = re.sub(r'\s+\d+(?:\.\d+)?[TtBb]\b', '', n)
    # "Model A95B" → "Model" (letter-prefix param sizes)
    n = re.sub(r'\s+[A-Za-z]\d+[Bb]\b', '', n)

    # ── Strip trailing "max" as config/effort variant ──
    # "Qwen3.8 Max" ↔ "Qwen3.8" — safe because \b can't match mid-word (MiniMax)
    n = re.sub(r'\s+max\b', '', n, flags=re.IGNORECASE)

    # ── Normalize hyphen ↔ space in model names ──
    # "GLM-5.2" ↔ "GLM 5.2", "GPT-5.5" ↔ "GPT 5.5", "MiniMax-M3" ↔ "MiniMax M3"
    # Step 1: letter-hyphen-digit (e.g., "GLM-5.2" → "GLM 5.2")
    n = re.sub(r'(?<=[A-Za-z])-(?=\d)', ' ', n)
    # Step 2: digit-hyphen-digit (e.g., "Qwen3-235b" → "Qwen3 235b")
    n = re.sub(r'(?<=\d)-(\d)', r' \1', n)
    # Step 3: any remaining hyphens → space
    # Handles "MiniMax-M3" ↔ "MiniMax M3", "Nex-N2-Pro" ↔ "Nex N2 Pro", etc.
    # Safe because org suffixes are already stripped; all hyphens are within the model name.
    n = re.sub(r'-', ' ', n)
    # stats-69 NOTE: deliberately NO parameter-size re-strip here. Folding
    # "-27B"/"-32B" sizes after hyphen normalization would collapse hyphenated
    # size variants ('Qwen3.8-27B') into the family key ('qwen 3.8') that
    # spaced sources ('Qwen3.8 Max') already occupy — live incident: the
    # 27B row vanished and its BenchLM/ARC/EQBench cells folded into the
    # Qwen3.8-Max row. Hyphenated sources (BenchLM, 2026-11 Arena) keep
    # size-distinct keys; formatting-only spelling forks are healed at the
    # merge layer instead (stats-69 established-name pass + stats-70 dedup).

    # ── Add space between letter and digit when directly adjacent (no separator) ──
    # "GPT4o" → "GPT 4o", "Claude4" → "Claude 4", "Qwen3.7 Max" → "Qwen 3.7 Max"
    # Handles both integer (4) and decimal (3.7) version numbers glued to letters.
    n = re.sub(r'(?<=[A-Za-z])(\d+\.\d+)', r' \1', n)
    n = re.sub(r'(?<=[A-Za-z])(?<!\.)((?:\d+\.\d+|\d+)(?=[A-Za-z]))', r' \1', n)
    # Also: digit(s) at end after letters with no space
    n = re.sub(r'(?<=[A-Za-z])(\d+)(?=\s|$|\()', r' \1', n)

    # ── Normalize specific org names ──
    n = re.sub(r'\bZ\.?AI\b', '', n, flags=re.IGNORECASE)

    # ── Normalize case: lowercase the whole thing for matching ──
    n = n.lower().strip()

    # ── Normalize whitespace ──
    n = re.sub(r'\s+', ' ', n).strip()
    return n


def get_model_family_and_version(normalized_name):
    """
    Extract (family, version) from a normalized model name for version deduplication.
    Returns (None, None) if no version pattern is detected.

    Strategy: match the version number (with optional generation letter),
    then include any trailing sub-variant words (sol, terra, pro, flash …)
    as part of the family.  This ensures distinct variants get distinct
    families and are never cross-deduped.

    Examples:
      "glm 5.2"           -> ("glm", 5.2)
      "glm 5"             -> ("glm", 5.0)
      "kimi k2.7 code"    -> ("kimi k code", 2.7)
      "deepseek 4 pro"    -> ("deepseek pro", 4.0)
      "deepseek 4 flash"  -> ("deepseek flash", 4.0)
      "nemotron 3 ultra"  -> ("nemotron ultra", 3.0)
      "gemma 4 31b"       -> (None, None)
      "minimax m 3"       -> ("minimax m", 3.0)
      "gpt 5.6 sol"       -> ("gpt sol", 5.6)
      "gpt 5.6 terra"     -> ("gpt terra", 5.6)
      "gpt 5.5"           -> ("gpt", 5.5)
      "claude opus 4.8"   -> ("claude opus", 4.8)
      "claude fable 5"    -> ("claude fable", 5.0)
      "mimo 2.5 pro"      -> ("mimo pro", 2.5)
      "glm 5v turbo"      -> (None, None)   [vision variant, not a version]
      "gemini 3 pro deep think" -> ("gemini pro deep think", 3.0)
      "gemini 3 deep think"   -> ("gemini deep think", 3.0)
    """
    n = normalized_name.strip().lower()

    # Match: (family)(space)(optional gen-letter)(version)(optional trailing sub-variant) end
    # The trailing sub-variant (group 4) is included in the family to keep
    # distinct model variants (Sol vs Terra, Pro vs Flash, Deep Think) separate.
    # Supports 1-3 trailing variant words to handle multi-word suffixes like
    # "deep think" and "pro deep think".
    m = re.search(
        r'^(.+?)\s+([a-z])?(\d+(?:\.\d+)?)(?:\s+([a-z]\w*(?:\s+[a-z]\w+){0,2}))?\s*$',
        n
    )
    if not m:
        return (None, None)

    family = m.group(1).strip()
    gen_letter = m.group(2)
    version = float(m.group(3))
    trailing = m.group(4)

    # Append generation letter to family (e.g., "kimi k" for Kimi K2.7)
    if gen_letter:
        family = f"{family} {gen_letter}"
    # Append trailing sub-variant to family (e.g., "gpt sol" for GPT-5.6 Sol)
    if trailing:
        family = f"{family} {trailing}"

    family = re.sub(r'\s+', ' ', family.strip())

    if not family or len(family) < 2:
        return (None, None)

    return (family, version)


def dedup_older_versions(rows, normalize_fn, core_benchmarks=None):
    """
    Remove inferior same-version variants within the same model family.

    When multiple models share the exact same (family, version) but differ
    only in trailing variant words (e.g. plain "GPT-5.5" vs "GPT-5.5 Pro"),
    only the entry with the most benchmark coverage (highest CL) is kept.

    Different versions (e.g. GPT-5.5 vs GPT-5.6) are ALWAYS preserved —
    they represent distinct product releases, not duplicates.
    Different families (e.g. "gpt sol" vs "gpt terra") are also preserved.

    stats-57: the removed duplicate's UNIQUE cells fold into the kept row
    (gap-fill only — never overwrite). E.g. 'Claude 4.5 Haiku' admitted on
    AA-only coverage folds its AA cell into the better-covered
    'Claude Haiku 4.5' instead of losing it.
    """
    from collections import defaultdict

    # Build (family, version) -> list of row indices
    group_entries = defaultdict(list)
    for i, row in enumerate(rows):
        key = normalize_fn(row['name'])
        family, version = get_model_family_and_version(key)
        if family is None or version is None:
            continue
        group_entries[(family, version)].append(i)

    to_remove = set()
    for (family, version), indices in group_entries.items():
        if len(indices) < 2:
            continue
        # Keep entry with: most benchmarks, then has Artific.A score, then CL
        best = max(indices, key=lambda i: (
            rows[i]['num_benchmarks'],
            rows[i].get('Artificial Analysis') is not None,
            rows[i]['cl'],
        ))
        for idx in indices:
            if idx != best:
                # stats-57: fold unique coverage into the kept row
                src, dst = rows[idx], rows[best]
                for b, v in src.items():
                    if b in ('name', 'num_benchmarks', 'cl', 'unranked'):
                        # 'unranked' (stats-65) is a per-row ADMISSION flag, not
                        # a cell — folding an unranked duplicate into a ranked
                        # row must never carry the flag over (it would strip
                        # the kept row's Score and rank).
                        continue
                    if dst.get(b) is None and v is not None:
                        dst[b] = v
                if core_benchmarks is not None:
                    core_cov = sum(1 for b in core_benchmarks if dst.get(b) is not None)
                    dst['num_benchmarks'] = core_cov
                    dst['cl'] = round(core_cov / len(core_benchmarks) * 100, 1)
                to_remove.add(idx)

    if not to_remove:
        return rows, []

    removed_names = [rows[i]['name'] for i in sorted(to_remove)]
    rows = [r for i, r in enumerate(rows) if i not in to_remove]
    return rows, removed_names


def build_unified_table(all_results):
    """
    Build a unified table with each model's scores across benchmarks.
    DeepSWE, VendingBench, and CyberGem are excluded from the average calculation
    (shown in per-benchmark results only, not blended into global score).
    Returns: (closed_table, open_table, all_benchmarks, avg_benchmarks)
    """
    all_benchmarks = list(all_results.keys())
    # Benchmarks excluded from the global average
    EXCLUDE_FROM_AVG = {"DeepSWE", "VendingBench", "CyberGem", "EQBench CW", "LLM Chess",
                        "MaxxBench"}
    avg_benchmarks = [b for b in all_benchmarks if b not in EXCLUDE_FROM_AVG]

    # Collect all models with their per-benchmark scores
    model_scores = defaultdict(lambda: {"classification": "closed", "scores": {}})

    # ── First pass: collect raw scores per benchmark for rescaling ──
    raw_scores_per_bench = defaultdict(list)
    for bname, bdata in all_results.items():
        for category in ["closed", "open"]:
            for model_name, score in bdata[category]:
                raw_scores_per_bench[bname].append(score)

    # ── Second pass: store rescaled scores ──
    for bname, bdata in all_results.items():
        all_s = raw_scores_per_bench[bname]
        for category in ["closed", "open"]:
            for model_name, raw_score in bdata[category]:
                score = _rescale_score(raw_score, bname, all_s)
                cls = classify_model(model_name)
                key = normalize_model_name(model_name)
                model_scores[key]["classification"] = cls
                if bname not in model_scores[key]["scores"] or score > model_scores[key]["scores"][bname]:
                    model_scores[key]["scores"][bname] = score
                display = clean_display_name(model_name)
                if "display_name" not in model_scores[key] or len(display) < len(model_scores[key].get("display_name", "z" * 999)):
                    model_scores[key]["display_name"] = display

    # ── Merge versionless entries into versioned counterparts ──
    # E.g. SimpleBench's "Claude Fable" (no version) should merge into
    # "Claude Fable 5" from other benchmarks.
    versionless_keys = [
        k for k, d in model_scores.items()
        if get_model_family_and_version(k)[0] is None
    ]
    for vk in list(versionless_keys):
        # Find a versioned key that starts with the same text + space + digit
        for ok in list(model_scores.keys()):
            if ok == vk or not ok.startswith(vk + ' '):
                continue
            rest = ok[len(vk) + 1:]
            if rest and rest[0].isdigit():
                # Merge scores from versionless into versioned
                for bench, score in model_scores[vk]["scores"].items():
                    existing = model_scores[ok]["scores"].get(bench)
                    if existing is None or score > existing:
                        model_scores[ok]["scores"][bench] = score
                del model_scores[vk]
                break

    # ── Merge truncated-family entries into their full-family counterparts ──
    # E.g. ARC-AGI-2's "Claude 4.7" (missing "Opus") should merge into
    # "Claude Opus 4.7" from other benchmarks.
    # Strategy: if key X has version V and a single-word family, and key Y
    # shares the same version V with a multi-word family that STARTS WITH
    # X's family, merge X into Y.
    #
    # IMPORTANT: Do NOT merge when Y's extra words are smaller-variant
    # indicators (Flash, Lite, Mini, Nano).  E.g. "glm 5.3" must NOT be
    # merged into "glm 5.3 flash" — the base model's scores would
    # incorrectly inflate the smaller variant.
    # stats-50 NOTE: the same class extends beyond size words — "pro"/"plus"/
    # "max"/"terminus thinking" etc. are tier/edition words, and merges like
    # "deepseek 3.1" → "deepseek 3.1 terminus thinking" or "gpt 5.5" →
    # "gpt 5.5 pro" are wrong-joins of the same kind. Widening this set
    # reshapes the row set (verified tonight: it re-admits a zoo of tiny
    # open-weight rows) — deferred to stats-51 with a full review.
    _VARIANT_SMALLER = {'flash', 'lite', 'mini', 'nano', 'small', 'tiny'}

    _merged_truncated = set()
    for xk in list(model_scores.keys()):
        if xk in _merged_truncated:
            continue
        xfam, xver = get_model_family_and_version(xk)
        if xfam is None or xver is None:
            continue
        # Only consider single-word families (likely truncated)
        if ' ' in xfam:
            continue
        # Find the best match (most benchmarks) among candidates
        best_yk = None
        best_nbench = 0
        for yk in list(model_scores.keys()):
            if yk == xk or yk in _merged_truncated:
                continue
            # stats-81: a base model is NOT a truncated family. When X's full
            # key is a word-prefix of Y's key ("gpt 5.5" -> "gpt 5.5 pro"),
            # Y is a variant/tier of X and must keep its own row; folding
            # would swallow the base and mislabel its cells. Observed:
            # Arena's GPT-5.5 (High) (1481.3, rescaled 89.4-89.5 by vintage)
            # landed on our GPT-5.5 Pro row for four published docs while
            # plain GPT-5.5 vanished — and the upstream HF dataset never
            # listed GPT-5.5 Pro once (full-split audit 2026-11-16).
            # True truncations keep their shape because the extra family
            # word sits BEFORE the version ("claude 4.7" -> "claude opus
            # 4.7" is not a key-prefix). _VARIANT_SMALLER below stays as a
            # second line of defense for non-prefix shapes.
            if yk.startswith(xk + ' '):
                continue
            yfam, yver = get_model_family_and_version(yk)
            if yfam is None or yver is None or yver != xver:
                continue
            if ' ' not in yfam:
                continue
            # Check if x's family is a prefix of y's family (word-level)
            if yfam.startswith(xfam + ' '):
                # Block merge if y's extra words include smaller-variant suffixes.
                # Use any() — if ANY extra word is a smaller-variant tag (Flash, Lite, …),
                # the longer name is a smaller/cheaper variant and must NOT absorb the
                # base model's scores.  E.g. "Qwen3.8" must NOT merge into
                # "Qwen3.8-Flash-Next" even though "Next" isn't a size tag.
                extra_words = yfam[len(xfam) + 1:].split()
                if extra_words and any(w in _VARIANT_SMALLER for w in extra_words):
                    continue
                n_bench = len(model_scores[yk]["scores"])
                if n_bench > best_nbench:
                    best_nbench = n_bench
                    best_yk = yk
        if best_yk:
            for bench, score in model_scores[xk]["scores"].items():
                existing = model_scores[best_yk]["scores"].get(bench)
                if existing is None or score > existing:
                    model_scores[best_yk]["scores"][bench] = score
            del model_scores[xk]
            _merged_truncated.add(xk)

    # Build tables
    n_core = len(avg_benchmarks)  # total core benchmarks for CL calculation

    def build_table(classification):
        rows = []
        for key, data in model_scores.items():
            if data["classification"] != classification:
                continue
            scores = data["scores"]
            avg_scores = {b: s for b, s in scores.items() if b not in EXCLUDE_FROM_AVG}
            cl_pct = len(avg_scores) / n_core * 100
            # Admission (stats-65, 2026-10-24 — Ibrahim proposal, approved):
            #   >=2 core benchmarks  -> ranked row (unchanged rule)
            #   exactly 1 core bench -> UNRANKED row: real cells ship, but the
            #   row carries unranked=True and the frontend shows it in the
            #   dimmed "New & unranked" section under the ranked table — no
            #   computed rating, no rank number. It graduates automatically
            #   when a 2nd source lands. This REPLACES the stats-57
            #   tracked-family AA-only exception (one admission path; no more
            #   diluted single-source "scores" where missing benches counted
            #   as neutral 50). The family-key mismatch that silently broke
            #   stats-57 ('Kimi K3.1 Pro' -> fam 'kimi k pro' vs tracked
            #   'kimi k') becomes moot with the exception gone.
            #   0 core benchmarks    -> still out (measured 2026-09-30: keeps
            #   the metadata-only zoo off the board).
            if len(avg_scores) < 2:
                if len(avg_scores) != 1:
                    continue
                unranked = True
            else:
                unranked = False

            # Confidence Level: fraction of core benchmarks covered
            cl = cl_pct
            row = {
                "name": data.get("display_name", key),
                "num_benchmarks": len(avg_scores),
                "cl": round(cl, 1),
            }
            if unranked:
                row["unranked"] = True
            for b in all_benchmarks:
                s = scores.get(b, None)
                row[b] = round(s, 1) if s is not None else None
            rows.append(row)

        # Sort by: (1) has Artific.A score, (2) Artific.A desc, (3) CL desc, (4) name
        rows.sort(key=lambda x: (
            0 if x.get("Artificial Analysis") is not None else 1,
            -(x.get("Artificial Analysis") or 0),
            -x["cl"],
            x["name"],
        ))

        # Remove same-version duplicates (e.g. two "gpt sol 5.6" entries)
        rows, removed = dedup_older_versions(rows, normalize_model_name, avg_benchmarks)
        if removed:
            print(f"  [dedup] Removed duplicates from {classification}: {removed}")

        # Re-sort after dedup (order may have shifted)
        rows.sort(key=lambda x: (
            0 if x.get("Artificial Analysis") is not None else 1,
            -(x.get("Artificial Analysis") or 0),
            -x["cl"],
            x["name"],
        ))

        return rows

    closed_table = build_table("closed")
    open_table = build_table("open-weight")

    # ── Post-build validation: warn if smaller variant has more coverage ──
    _VARIANT_TAGS = {'flash', 'lite', 'mini', 'nano', 'small', 'tiny'}
    for label, table in [("closed", closed_table), ("open", open_table)]:
        for row in table:
            norm = normalize_model_name(row['name'])
            fam, ver = get_model_family_and_version(norm)
            if not fam:
                continue
            words = fam.split()
            if len(words) >= 2 and words[-1] in _VARIANT_TAGS:
                base_fam = ' '.join(words[:-1])
                base_norm = f"{base_fam} {ver}"
                base_rows = [r for r in table if normalize_model_name(r['name']) == base_norm]
                if not base_rows:
                    continue
                base_row = base_rows[0]
                if row['num_benchmarks'] > base_row['num_benchmarks']:
                    print(f"  [WARN] {label}: variant \"{row['name']}\" ({row['num_benchmarks']} benches) "
                          f"has more coverage than base \"{base_row['name']}\" ({base_row['num_benchmarks']} benches)")

    return closed_table, open_table, all_benchmarks, avg_benchmarks


def _pearson_r(x, y):
    """Compute Pearson correlation between two equal-length lists of floats."""
    n = len(x)
    if n < 3:
        return None
    mean_x = sum(x) / n
    mean_y = sum(y) / n
    num = sum((a - mean_x) * (b - mean_y) for a, b in zip(x, y))
    den_x = sum((a - mean_x) ** 2 for a in x) ** 0.5
    den_y = sum((b - mean_y) ** 2 for b in y) ** 0.5
    if den_x == 0 or den_y == 0:
        return None
    return num / (den_x * den_y)


def check_benchmark_overlap(all_results, closed_table, open_table, avg_benchmarks):
    """
    Check known overlap pairs for correlation inflation and return a
    human-readable note for the report.

    Two checks:
      1. Static note — always printed, shows known overlaps and estimated
         impact on the unified average.
      2. Dynamic flag — computes Pearson r between the two sites' scores
         for shared models; warns if r exceeds OVERLAP_CORRELATION_THRESHOLD.
    """
    lines = []
    lines.append("-" * 80)
    lines.append("  METRIC OVERLAP AWARENESS")
    lines.append("-" * 80)

    n_avg = len(avg_benchmarks)

    for pair in OVERLAP_PAIRS:
        site_a, site_b = pair["sites"]
        shared = pair["shared"]
        wa = pair["weight_a"]
        wb = pair["weight_b"]

        # Estimated double-counting impact on the unified average:
        # P(overlap) ≈ (wa/n_avg) + (wb/n_avg) — the fraction of the
        # unified avg that could be inflated by shared signal.
        impact_pct = ((wa + wb) / n_avg) * 100

        lines.append(f"  {site_a} <-> {site_b}")
        lines.append(f"    Shared sub-benchmarks: {', '.join(shared)}")
        lines.append(f"    Est. contribution to each aggregate: "
                      f"{site_a} ~{wa:.0%}, {site_b} ~{wb:.0%}")
        lines.append(f"    Est. double-counting in unified avg: ~{impact_pct:.1f}% "
                      f"(of {n_avg}-benchmark average)")

        # Dynamic correlation check
        if site_a in all_results and site_b in all_results:
            r_values = []
            for category in ("closed", "open"):
                # Build model -> score maps from each site
                scores_a = {normalize_model_name(n): s
                            for n, s in all_results[site_a][category]}
                scores_b = {normalize_model_name(n): s
                            for n, s in all_results[site_b][category]}
                common = sorted(set(scores_a) & set(scores_b))
                if len(common) >= 3:
                    xa = [scores_a[k] for k in common]
                    xb = [scores_b[k] for k in common]
                    r = _pearson_r(xa, xb)
                    if r is not None:
                        r_values.append((category, r, len(common)))

            if r_values:
                for cat, r, n_models in r_values:
                    flag = ""
                    if r >= OVERLAP_CORRELATION_THRESHOLD and n_models >= OVERLAP_MIN_SAMPLES_FOR_FLAG:
                        flag = "  ⚠️ HIGH — overlap may be distorting rankings"
                    lines.append(f"    Correlation ({cat}): r={r:.2f} "
                                  f"({n_models} shared models){flag}")
            else:
                lines.append("    Correlation: insufficient shared models to compute")

        lines.append("")

    lines.append("  No sites are excluded from the average due to overlap.")
    lines.append("  This section monitors for growing correlation between overlapping sites.")

    return "\n".join(lines)


def format_results(all_results, closed_table, open_table, all_benchmarks, avg_benchmarks):
    """Format the final output as a readable report."""

    output = []
    output.append("=" * 80)
    output.append("  LLM BENCHMARK AGGREGATE - Unified Summary")
    output.append("=" * 80)
    output.append(f"  Benchmarks: {', '.join(all_benchmarks)}")
    output.append(f"  Avg computed over: {', '.join(avg_benchmarks)}")
    output.append(f"  Date: {time.strftime('%Y-%m-%d %H:%M')}")
    output.append("")

    # ── Per-benchmark individual results ──
    output.append("-" * 80)
    output.append("  PER-BENCHMARK RESULTS")
    output.append("-" * 80)

    for bname, bdata in all_results.items():
        output.append(f"\n  {bname}:")
        if bdata["closed"]:
            output.append("    Closed-Source Top 5:")
            for i, (name, score) in enumerate(bdata["closed"][:TOP_N], 1):
                output.append(f"      {i}. {name} — {score:.1f}")
        else:
            output.append("    Closed-Source: No models found")
        if bdata["open"]:
            output.append("    Open-Weight Top 5:")
            for i, (name, score) in enumerate(bdata["open"][:TOP_N], 1):
                output.append(f"      {i}. {name} — {score:.1f}")
        else:
            output.append("    Open-Weight: No models found")

    # ── Pivot tables (raw scores, no unified average) ──
    short_names = {
        "Artificial Analysis": "Artific.A",
        "BenchLM.ai": "BenchLM",
        "Arena.ai Text": "Arena.ai",
        "SimpleBench.com": "SimpleB",
        "ARC-AGI-2": "ARC-AGI2",
        "Design Arena": "Design",
        "SWE-Marathon": "SWE-Mara",
        "FrontierSWE": "Frontier",
        "DeepSWE": "DeepSWE",
        "VendingBench": "Vending",
        "CyberGem": "CyberG",
    }
    headers = [short_names.get(b, b[:10]) for b in all_benchmarks]
    col_w = 8

    for label, table in [("Closed-Source", closed_table), ("Open-Weight", open_table)]:
        output.append("")
        output.append("=" * 80)
        n_show = min(TOP_N, len(table))
        n_ranked = sum(1 for r in table if not r.get("unranked"))
        n_unranked = len(table) - n_ranked
        output.append(f"  {label} Models — Pivot ({n_ranked} ranked"
                      f"{f', {n_unranked} unranked' if n_unranked else ''} — {n_show}/{len(table)} shown, sorted by Artificial Analysis)")
        output.append("=" * 80)
        if not table:
            output.append("  No models found")
            continue

        # Rank + CL columns
        rank_w = 4
        header_line = f"  {'#':>{rank_w}}  {'Model':<28}  " + "  ".join(f"{h:>{col_w}}" for h in headers) + f"  {'CL':>4}"
        sep_line = "  " + "-" * (rank_w + 2 + 28 + 2 + (col_w + 2) * len(all_benchmarks) + 2 + 4)
        output.append(header_line)
        output.append(sep_line)

        for idx, row in enumerate(table[:TOP_N], 1):
            cells = []
            for b in all_benchmarks:
                v = row.get(b)
                if v is not None:
                    cells.append(f"{v:>{col_w}.1f}")
                else:
                    cells.append(" " * col_w)
            bench_str = "  ".join(cells)
            # unranked rows carry no rank claim in the text report either
            rank_cell = "—" if row.get("unranked") else str(idx)
            output.append(f"  {rank_cell:>{rank_w}}  {row['name'][:28]:<28}  {bench_str}  {row['cl']:>3.0f}%")

    # ── Summary stats ──
    output.append("")
    output.append("=" * 80)
    output.append("  SUMMARY")
    output.append("=" * 80)
    all_rows = closed_table + open_table
    n_qualified = sum(1 for r in all_rows if not r.get("unranked"))
    n_unranked = len(all_rows) - n_qualified
    output.append(f"  Ranked models (>=2 core benchmarks): {n_qualified} "
                  f"({sum(1 for r in closed_table if not r.get('unranked'))} closed, "
                  f"{sum(1 for r in open_table if not r.get('unranked'))} open-weight)")
    output.append(f"  Unranked models (1 core benchmark — visible, no rating claim): {n_unranked}")
    output.append(f"  Core benchmarks ({len(avg_benchmarks)}): {', '.join(avg_benchmarks)}")
    output.append(f"  Non-core (shown but not counted in CL): {', '.join(b for b in all_benchmarks if b not in avg_benchmarks)}")
    output.append(f"  CL = core benchmarks covered / total core benchmarks")
    output.append(f"  Sorted by Artificial Analysis score (descending). No unified average.")
    output.append("")

    # ── Overlap awareness note ──
    overlap_note = check_benchmark_overlap(all_results, closed_table, open_table, avg_benchmarks)
    if overlap_note:
        output.append(overlap_note)

    return "\n".join(output)



def save_results_json(all_results, closed_table, open_table, all_benchmarks, avg_benchmarks, models_meta=None, card_models=None):
    """Save raw results to JSON for debugging."""
    data = {
        "timestamp": time.strftime("%Y-%m-%d %H:%M"),
        "benchmarks": all_benchmarks,
        "avg_benchmarks": avg_benchmarks,
        "per_benchmark": {},
        "unified_closed": closed_table,
        "unified_open": open_table,
    }
    if models_meta:
        data["models_meta"] = models_meta
    # stats-87: OpenRouter-only open models — a doc-level display-only
    # census section (never inside unified_open/closed, so every ranked
    # count, rank map and guard band is untouched). Omitted when empty so
    # a failed catalog fetch never ships a fake-empty section.
    if card_models:
        data["card_models"] = card_models
    # stats-68: arena vintage stamp — present only when the prior-public
    # recovery fed the arena column (Cloudflare wall); auditable in the doc.
    if ARENA_TEXT_ASOF:
        data["arena_text_asof"] = ARENA_TEXT_ASOF
    # stats-80: the dataset's own leaderboard publish date (audit trail for
    # arena-column staleness - see _arena_fetch_dataset).
    if ARENA_TEXT_PUBLISH_DATE:
        data["arena_text_publish_date"] = ARENA_TEXT_PUBLISH_DATE
    # stats-88: the agent board's publish date — the measured half of the
    # merged Arena column has its own vintage, auditable in the doc.
    if ARENA_OVERALL_PUBLISH_DATE:
        data["arena_overall_asof"] = ARENA_OVERALL_PUBLISH_DATE
    # stats-82: ECI vintage stamp + source attribution — the column is a
    # licensed external composite (CC-BY 4.0); its values drift on Epoch's
    # refits, so every shipped doc carries the fetch date it reflects.
    if ECI_ASOF:
        data["eci_asof"] = ECI_ASOF
        data["eci_source"] = "epoch.ai/data/eci_scores.csv (Epoch Capabilities Index, CC-BY 4.0)"
    # stats-93: MaxxBench vintage stamp + attribution — the column mirrors
    # unLAP's board via BenchLM's markdown mirror; its cells drift on
    # unLAP re-runs, so the shipped doc carries the vintage it reflects.
    if MAXX_ASOF:
        data["maxxbench_asof"] = MAXX_ASOF
        data["maxxbench_source"] = (
            "benchlm.ai/benchmarks/maxxbench — MaxxBench by unLAP (anti-memorization "
            "DeepSWE mutations, self-run), mirrored by BenchLM.ai, CC BY-NC 4.0")
    for bname, bdata in all_results.items():
        data["per_benchmark"][bname] = {
            "closed": [(n, s) for n, s in bdata["closed"][:TOP_N]],
            "open": [(n, s) for n, s in bdata["open"][:TOP_N]],
        }

    os.makedirs(DOWNLOAD_DIR, exist_ok=True)
    path = os.path.join(DOWNLOAD_DIR, "benchmark_results.json")
    with open(path, "w") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    print(f"\n  Raw results saved to: {path}")
    return path


# ── BenchLM status monitoring signal ──────────────────────────────────────
# Per the 2026-09 dry run (scripts/dryrun_benchlm_supersede.py): BenchLM's
# 'Superseded' tag is NOT auto-wired into our supersession system — our
# OpenRouter-date rules already cover 12/15 of its tags and are strictly more
# principled (dated, variant-safe, red-lined), while blind wiring hides
# flagships (GPT-5.6 Sol). Instead the tag is kept as an early-warning
# signal: saved per scrape, diffed between runs, and cross-checked against
# our current-gen flags so a human can trigger an in-depth check and curate
# SUPERSEDE_OVERRIDES only when justified.

BENCHLM_STATUS_PATH = os.path.join(DOWNLOAD_DIR, "benchlm_status.json")


def _save_benchlm_status(census, by_name, extra_by_name=None):
    """Save the BenchLM status census as a sidecar JSON (monitoring only).

    Rotates the previous file to .prev so the post-scrape monitor can diff
    status demotions (Current/Established → Superseded) between runs.
    stats-61: optionally carries `extra` (per-model Elo + raw "$in / $out"
    price from the 2026-10 table layout) — additive key, monitor-ignored.
    Non-fatal on any I/O error — scraping must never fail because of it.
    """
    try:
        if os.path.exists(BENCHLM_STATUS_PATH):
            shutil.copyfile(BENCHLM_STATUS_PATH, BENCHLM_STATUS_PATH + ".prev")
        payload = {
            "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "census": census,
            "by_name": by_name,
            "extra": extra_by_name or {},
        }
        with open(BENCHLM_STATUS_PATH, "w") as f:
            json.dump(payload, f, indent=2, ensure_ascii=False)
        print(f"    Status sidecar saved: {BENCHLM_STATUS_PATH} "
              f"({len(by_name)} models, prev rotated)")
    except Exception as e:
        print(f"    [WARN] could not save BenchLM status sidecar: {e}")


def _monitor_benchlm_status(closed_table, open_table, models_meta):
    """Post-scrape monitor: cross-check BenchLM status tags vs our flags.

    Reports (never mutates data):
      1. Demotions since the previous scrape (Current/Established → Superseded).
      2. Disagreements: models WE treat as current-gen (no superseded_by/stale)
         that BenchLM tags 'Superseded' → in-depth-check candidates for a
         curated SUPERSEDE_OVERRIDES pair.
      3. Convergence: how many of its Superseded tags our system already flags.
    """
    try:
        with open(BENCHLM_STATUS_PATH) as f:
            sidecar = json.load(f)
    except Exception:
        print("  [BenchLM-monitor] no status sidecar (BenchLM scrape failed?) — skipped")
        return
    by_name = sidecar.get("by_name") or {}
    if not by_name:
        print("  [BenchLM-monitor] empty status sidecar — skipped")
        return
    prev = {}
    try:
        with open(BENCHLM_STATUS_PATH + ".prev") as f:
            prev = json.load(f).get("by_name") or {}
    except Exception:
        pass

    def key_for(name):
        try:
            return normalize_model_name(name)
        except Exception:
            return name.lower()

    demotions, disagreements, converged = [], [], 0
    for row in closed_table + open_table:
        name = row.get("name")
        if not name:
            continue
        status = by_name.get(key_for(name))
        if not status:
            continue
        meta = models_meta.get(name) or {}
        older = bool(meta.get("superseded_by") or meta.get("stale"))
        if status == "Superseded":
            if older:
                converged += 1
            else:
                disagreements.append(name)
        p = prev.get(key_for(name))
        if p and p != "Superseded" and status == "Superseded":
            demotions.append(f"{name}: {p} -> Superseded")

    print(f"  [BenchLM-monitor] census: {sidecar.get('census', {})} | "
          f"unified rows matched: {converged + len(disagreements)}")
    if demotions:
        print(f"  [BenchLM-monitor] STATUS DEMOTIONS since last scrape "
              f"({len(demotions)}) — in-depth check recommended:")
        for d in demotions:
            print(f"    - {d}")
    else:
        print("  [BenchLM-monitor] no status demotions since last scrape")
    if disagreements:
        print(f"  [BenchLM-monitor] DISAGREEMENTS — BenchLM 'Superseded' but WE "
              f"treat as current-gen ({len(disagreements)}): {disagreements}")
        print("      (per-row lifecycle tag, usually NOT a model-line death; "
              "run an in-depth check before curating SUPERSEDE_OVERRIDES)")
    else:
        print("  [BenchLM-monitor] zero disagreements with our current-gen flags")
    print(f"  [BenchLM-monitor] convergence: {converged} of its 'Superseded' tags "
          f"already flagged by our own supersession rules")


def _scrape_site(site_name):
    """Scrape a single site and save to a temp file."""
    if site_name == "Artificial Analysis":
        models = scrape_artificial_analysis()
    elif site_name == "BenchLM.ai":
        models = scrape_benchlm()
    elif site_name == "Arena.ai Text":
        models = scrape_arena_text()
    elif site_name == "Arena.ai Overall":
        models = scrape_arena_overall()
    elif site_name == "SimpleBench.com":
        models = scrape_simplebench()
    elif site_name == "ARC-AGI-2":
        models = scrape_arcprize()
    elif site_name == "Design Arena":
        models = scrape_design_arena()
    elif site_name == "DeepSWE":
        models = scrape_deepswe()
    elif site_name == "MaxxBench":
        models = scrape_maxxbench()
    elif site_name == "VendingBench":
        models = scrape_vending_bench()
    elif site_name == "SWE-Marathon":
        models = scrape_swe_marathon()
    elif site_name == "FrontierSWE":
        models = scrape_frontierswe()
    elif site_name == "CyberGem":
        models = scrape_cybergem()
    elif site_name == "EQBench CW":
        models = scrape_eqbench_cw()
    elif site_name == "LLM Chess":
        models = scrape_llmchess()
    else:
        return

    closed = [(n, s) for n, s in models if classify_model(n) == 'closed']
    open_w = [(n, s) for n, s in models if classify_model(n) == 'open-weight']
    path = f"{TMP_DIR}/bench_{site_name.replace(' ', '_').replace('.', '')}.json"
    if not closed and not open_w:
        # Don't cache empty results — remove stale file so we retry next time
        if os.path.exists(path):
            os.remove(path)
        raise ValueError(f"No models found for {site_name}")
    with open(path, 'w') as f:
        # stats-68: arena artifacts carry the vintage stamp so a cache-hit
        # combine run (BENCH_CACHE_TTL) keeps doc.arena_text_asof even though
        # scrape_arena_text() never runs in that process.
        asof = ARENA_TEXT_ASOF if site_name == "Arena.ai Text" else None
        pub = ARENA_TEXT_PUBLISH_DATE if site_name == "Arena.ai Text" else None
        if site_name == "Arena.ai Overall":
            pub = ARENA_OVERALL_PUBLISH_DATE
        json.dump({'closed': closed, 'open': open_w, 'asof': asof,
                   'publish_date': pub}, f, ensure_ascii=False)
    print(f"  [{site_name}] {len(closed)}c {len(open_w)}o")


def _run_meta_only():
    """--meta-only: refresh OpenRouter metadata on the last saved results."""
    path = os.path.join(DOWNLOAD_DIR, "benchmark_results.json")
    if not os.path.exists(path):
        print(f"  [meta-only] no saved results at {path}")
        return
    with open(path) as f:
        data = json.load(f)
    rows = data.get("unified_closed", []) + data.get("unified_open", [])
    meta = collect_model_metadata(rows)
    # stats-19: available_at is a curated cross-seller layer (hand-baked with
    # exact-match + pins, commit db3ea19) that this flow cannot rebuild — the
    # providers catalogs don't expose it in this path. Preserve it from the
    # saved snapshot so a meta refresh can never regress the live feature.
    saved_meta = data.get("models_meta") or {}
    n_preserved = 0
    for name, rec in meta.items():
        prev = saved_meta.get(name) or {}
        if prev.get("available_at") and not rec.get("available_at"):
            rec["available_at"] = prev["available_at"]
            n_preserved += 1
    if n_preserved:
        print(f"  [available-at] preserved curated seller map for {n_preserved} record(s)")
    row_names = {r["name"] for r in rows if r.get("name")}
    fill_created_from_names(meta, row_names)   # stats-35: name-embedded dates
    n_sup = annotate_supersession(meta)
    n_ov = apply_supersede_overrides(meta, row_names)
    n_stale = annotate_stale_by_age(meta, row_names)
    n_bare = annotate_legacy_bare_names(meta, row_names)
    annotate_aa_deprecation(meta, row_names)   # stats-35: vendor deprecation
    n_hf, n_hfp = apply_hf_overrides(meta, row_names)
    n_aa, _aa_moves = apply_aa_pricing(meta)
    try:
        enrich_modalities(meta)
    except Exception as e:
        print(f"  [Modalities] enrichment failed (non-fatal): {e}")
    if n_sup:
        print(f"  [Supersession] flagged {n_sup} older model version(s)")
    if n_ov:
        print(f"  [Supersession] applied {n_ov} override pair(s)")
    if n_stale:
        print(f"  [Staleness] flagged {n_stale} model(s) older than {STALE_AFTER_MONTHS} months")
    if n_bare:
        print(f"  [Staleness] flagged {n_bare} legacy bare-name model(s)")
    if n_hf:
        print(f"  [HuggingFace] applied {n_hf} curated id override(s) (+{n_hfp} param fills)")
    # stats-87: rebuild the OpenRouter-only census on meta-only days too, so
    # the card section's pricing/context stay as fresh as the ranked meta.
    try:
        card_rows, card_meta = collect_card_models(
            rows, data.get("benchmarks") or [])
        if card_meta:
            meta.update(card_meta)
        if card_rows:
            data["card_models"] = card_rows
    except Exception as e:  # noqa: BLE001
        print(f"  [Card models] failed (non-fatal): {e}")
    data["models_meta"] = meta
    with open(path, "w") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    print(f"  models_meta saved to {path} ({len(meta)} entries)")


def main():
    """Main entry point. Scrapes each site sequentially, combines results."""
    if "--meta-only" in sys.argv:
        _run_meta_only()
        return
    if "--providers-only" in sys.argv:
        _run_providers_only()
        return
    # Ensure no stale browser from a previous crashed run
    try:
        run_browser("close", timeout=5)
    except Exception:
        pass
    start_time = time.time()
    all_results = {}
    site_files = {
        "Artificial Analysis": f"{TMP_DIR}/bench_Artificial_Analysis.json",
        "BenchLM.ai": f"{TMP_DIR}/bench_BenchLMai.json",
        "Arena.ai Text": f"{TMP_DIR}/bench_Arenaai_Text.json",
        "Arena.ai Overall": f"{TMP_DIR}/bench_Arenaai_Overall.json",
        "SimpleBench.com": f"{TMP_DIR}/bench_SimpleBenchcom.json",
        "ARC-AGI-2": f"{TMP_DIR}/bench_ARC-AGI-2.json",
        "Design Arena": f"{TMP_DIR}/bench_Design_Arena.json",
        "DeepSWE": f"{TMP_DIR}/bench_DeepSWE.json",
        "MaxxBench": f"{TMP_DIR}/bench_MaxxBench.json",
        "VendingBench": f"{TMP_DIR}/bench_VendingBench.json",
        "SWE-Marathon": f"{TMP_DIR}/bench_SWE-Marathon.json",
        "FrontierSWE": f"{TMP_DIR}/bench_FrontierSWE.json",
        "CyberGem": f"{TMP_DIR}/bench_CyberGem.json",
        "EQBench CW": f"{TMP_DIR}/bench_EQBench_CW.json",
        "LLM Chess": f"{TMP_DIR}/bench_LLM_Chess.json",
    }

    print("=" * 60)
    print("  LLM BENCHMARK AGGREGATOR")
    print("=" * 60)

    # Scrape each site (skip if temp file exists and is fresh)
    for site_name in site_files:
        print(f"\n[{list(site_files.keys()).index(site_name)+1}/{len(site_files)}] {site_name}")
        path = site_files[site_name]
        if os.path.exists(path):
            try:
                age = time.time() - os.path.getmtime(path)
                # Default 5 min; raise via BENCH_CACHE_TTL when orchestrating
                # per-site runs (results then reused by the final combine run)
                if age < int(os.environ.get("BENCH_CACHE_TTL", "300")):
                    print(f"  Using cached results ({age:.0f}s old)")
                    continue
            except OSError:
                pass
        try:
            _scrape_site(site_name)
        except Exception as e:
            print(f"  [ERROR] {site_name} failed: {e}")
            # Ensure browser is closed after failure
            try:
                run_browser("close", timeout=5)
            except Exception:
                pass

    # Load all results
    global ARENA_TEXT_ASOF, ARENA_TEXT_PUBLISH_DATE
    global ARENA_OVERALL_PUBLISH_DATE
    for site_name, path in site_files.items():
        if os.path.exists(path):
            with open(path) as f:
                data = json.load(f)
            all_results[site_name] = {
                'closed': [tuple(x) for x in data['closed']],
                'open': [tuple(x) for x in data['open']],
            }
            # stats-68: cache-hit combine run — restore the arena vintage
            # stamp saved with the artifact (live runs re-set it in-process).
            if site_name == "Arena.ai Text" and data.get("asof"):
                ARENA_TEXT_ASOF = data["asof"]
            # stats-80: restore the dataset publish date alongside the asof
            # vintage stamp so the doc carries it on cache-hit runs too.
            if site_name == "Arena.ai Text" and data.get("publish_date"):
                ARENA_TEXT_PUBLISH_DATE = data["publish_date"]
            # stats-88: same restore for the agent board's publish date.
            if site_name == "Arena.ai Overall" and data.get("publish_date"):
                ARENA_OVERALL_PUBLISH_DATE = data["publish_date"]

    # Build unified table (handles rescaling internally via _rescale_score)
    closed_table, open_table, all_benchmarks, avg_benchmarks = build_unified_table(all_results)

    # stats-88: fold Arena.ai Text + Arena.ai Overall into ONE shipped
    # 'Arena' column (Overall-primary, quantile-equated text fill) BEFORE
    # any downstream consumer sees the tables — metadata, monitors, casing,
    # archive links, ECI attach, card models and the report all operate on
    # the final column set only.
    try:
        arena_src_by, arena_raw_by = merge_arena_columns(
            closed_table, open_table, all_results,
            all_benchmarks, avg_benchmarks)
    except Exception as e:  # noqa: BLE001
        print(f"  [Arena merge] failed (non-fatal): {e}")
        arena_src_by, arena_raw_by = {}, {}

    # Enrich models with OpenRouter catalog metadata (params, modalities,
    # pricing, context, reasoning…). Non-fatal: leaderboard works without it.
    try:
        models_meta = collect_model_metadata(closed_table + open_table)
        row_names = {r["name"] for r in closed_table + open_table if r.get("name")}
        fill_created_from_names(models_meta, row_names)  # stats-35: name dates
        n_sup = annotate_supersession(models_meta)
        n_ov = apply_supersede_overrides(models_meta, row_names)
        n_stale = annotate_stale_by_age(models_meta, row_names)
        n_bare = annotate_legacy_bare_names(models_meta, row_names)
        annotate_aa_deprecation(models_meta, row_names)  # stats-35: AA deprecation
        n_hf, n_hfp = apply_hf_overrides(models_meta, row_names)
        n_aa, n_aa_moves = apply_aa_pricing(models_meta)
        try:
            enrich_modalities(models_meta)
        except Exception as e:
            print(f"  [Modalities] enrichment failed (non-fatal): {e}")
        if n_sup:
            print(f"  [Supersession] flagged {n_sup} older model version(s)")
        if n_ov:
            print(f"  [Supersession] applied {n_ov} override pair(s)")
        if n_stale:
            print(f"  [Staleness] flagged {n_stale} model(s) older than {STALE_AFTER_MONTHS} months")
        if n_bare:
            print(f"  [Staleness] flagged {n_bare} legacy bare-name model(s)")
        if n_hf:
            print(f"  [HuggingFace] applied {n_hf} curated id override(s) (+{n_hfp} param fills)")
        if n_aa:
            print(f"  [Pricing] AA list prices on {n_aa} rows ({n_aa_moves} differ from OpenRouter)")
    except Exception as e:
        print(f"  [OpenRouter] metadata collection failed (non-fatal): {e}")
        models_meta = {}

    # stats-88: per-row Arena provenance — arena_source ('overall' = measured
    # on the agent board, 'text-calibrated' = quantile-equated from Text,
    # 'text-only' = Overall source down) and arena_raw (the raw value the
    # cell was built from: delta points for overall, Elo for the fill). The
    # UI marker + tooltip and the prior-public Overall recovery both read it.
    for _n, _src in arena_src_by.items():
        rec = models_meta.setdefault(_n, {})
        rec["arena_source"] = _src
        if _n in arena_raw_by:
            rec["arena_raw"] = arena_raw_by[_n]

    # EQBench alias footnotes (data-driven; renders as ★ next to the model
    # name in the UI). e.g. EQBench lists Qwen3.8-Max under its HF repo name.
    if models_meta:
        for _name, _note in EQBENCH_ALIAS_NOTES.items():
            if _name in models_meta and not models_meta[_name].get("alias_note"):
                models_meta[_name]["alias_note"] = _note
        # LLM Chess footnotes (e.g. HF-style names, variant mapping)
        for _name, _note in CHESS_ALIAS_NOTES.items():
            if _name in models_meta and not models_meta[_name].get("alias_note"):
                models_meta[_name]["alias_note"] = _note

    # BenchLM 'Superseded' tags: monitoring signal only (never auto-wired —
    # see the dry run in scripts/dryrun_benchlm_supersede.py).
    try:
        _monitor_benchlm_status(closed_table, open_table, models_meta)
    except Exception as e:
        print(f"  [BenchLM-monitor] failed (non-fatal): {e}")

    # Rescale non-0-100 benchmarks in all_results for per-benchmark display only
    # (pivot table already has correct scores from build_unified_table)
    for bname, bdata in list(all_results.items()):
        scale = _benchmark_scale(bname)
        if scale is None:
            continue
        all_s = [s for _, s in bdata["closed"] + bdata["open"]]
        if not all_s:
            continue
        all_results[bname] = {
            'closed': [(n, _rescale_score(s, bname, all_s)) for n, s in bdata["closed"]],
            'open': [(n, _rescale_score(s, bname, all_s)) for n, s in bdata["open"]],
        }

    # stats-30: display-casing canon (vendor-aligned) — after all name-keyed
    # annotations, before reporting/publish, so rows, per-benchmark lists and
    # meta keys ship with one consistent casing convention
    try:
        n_casing = canonicalize_display_casing(all_results, closed_table, open_table, models_meta)
        if n_casing:
            print(f"  [Casing] canonicalized {n_casing} all-lowercase display name(s) (vendor-aligned)")
    except Exception as e:
        print(f"  [Casing] canonicalization failed (non-fatal): {e}")

    # stats-49: archived-page links for empty AA cells — after the casing
    # canon so names/keys are final; runs on the same rows that ship.
    if models_meta:
        try:
            enrich_archive_links(models_meta, closed_table + open_table)
        except Exception as e:
            print(f"  [AA archive links] enrichment failed (non-fatal): {e}")

    # stats-82: Epoch Capabilities Index — first-class composite column.
    # Post-build attach: raw values, strict normKey join, no new rows, no
    # rescale, never in the Overall blend (doc benchmarks list untouched —
    # the UI renders ECI as a dedicated fixed column outside the avg-set).
    try:
        attach_eci_cells(closed_table, open_table, models_meta=models_meta)
    except Exception as e:  # noqa: BLE001
        print(f"  [ECI] attach failed (non-fatal): {e}")

    # stats-86: closing supersession-pointer hygiene — all renames (fold +
    # casing) are final here, so dangling pointers get one last repair pass
    # against the rows that actually ship.
    try:
        n_fixed = validate_supersession_pointers(
            models_meta, [r["name"] for r in closed_table + open_table])
        if n_fixed:
            print(f"  [Supersession][stats-86] pointer hygiene: {n_fixed} "
                  f"repaired/removed")
    except Exception as e:  # noqa: BLE001
        print(f"  [Supersession][stats-86] hygiene failed (non-fatal): {e}")

    # stats-87: OpenRouter-only open models — the last meta pass (all
    # annotation ladders are done), so card records never join the
    # supersession/stale/casing chains that key off the unified universe.
    # Display-only census: card rows ship in their own doc section, card
    # meta rides models_meta so pricing/context/HF identity render.
    card_models = []
    try:
        card_models, card_meta = collect_card_models(
            closed_table + open_table, all_benchmarks)
        if card_meta:
            models_meta.update(card_meta)
    except Exception as e:  # noqa: BLE001
        print(f"  [Card models] failed (non-fatal): {e}")

    # Format and display
    report = format_results(all_results, closed_table, open_table, all_benchmarks, avg_benchmarks)
    print("\n" + report)

    # Save JSON
    save_results_json(all_results, closed_table, open_table, all_benchmarks, avg_benchmarks,
                      models_meta=models_meta, card_models=card_models)

    # Providers catalog (pricing layer) — non-fatal, independent of benchmarks
    try:
        build_providers_json()
    except Exception as e:
        print(f"  [providers] catalog build failed (non-fatal): {e}")

    elapsed = time.time() - start_time
    print(f"  Total time: {elapsed:.1f}s")
    print()

    return report


if __name__ == "__main__":
    main()