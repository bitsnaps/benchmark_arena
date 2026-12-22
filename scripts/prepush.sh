#!/usr/bin/env bash
# Pre-push gate for benchmark_arena — run this before every `git push`.
# Mirrors exactly what CI runs before deploying (see .github/workflows/deploy.yml).
#   1. unit tests (vitest)          — store freshness/ranking logic
#   2. data leak guard (python)     — committed JSON has no visible old generations
#   3. build + browser e2e (playwright) — UI hides older models everywhere
set -euo pipefail
cd "$(dirname "$0")/.."

echo "── 1/3  unit tests ──────────────────────────────────────────"
pnpm run test

echo "── 2/3  data leak guard ─────────────────────────────────────"
pnpm run test:leak

echo "── 3/3  build + e2e ─────────────────────────────────────────"
pnpm run build
# stats-103 (2026-12-21): the providers spec is the suite's heaviest DOM
# (977-row Bedrock card) and in the 4GB/64MB-shm sandbox its RENDERER dies
# stochastically ("Target crashed", crash point moves between runs — #69,
# #80, #86 — while the same data passed ALL 90 checks standalone minutes
# earlier; catalogs byte-identical upstream, so not data/layout). Two
# mitigations, both environment-only:
#   a) run providers.e2e in its own runner invocation (fresh preview server,
#      fresh runner process, as in its standalone-green runs); CI still runs
#      the single full suite on larger runners;
#   b) bounded retry for the crash SIGNATURE only — an assertion failure
#      never retries, so no check can be bypassed by a flake.
try_e2e () {
  local attempt out
  for attempt in 1 2; do
    if out=$(node tests/run-e2e.mjs "$@" 2>&1); then
      printf '%s\n' "$out"
      return 0
    fi
    printf '%s\n' "$out"
    # Retry only for PROCESS-level deaths: an explicit crash signature, or a
    # failed invocation with NO assertion marker anywhere (a spec killed by
    # the sandbox memory margin dies silently, zero output). Any run where a
    # check actually failed (✗ / assertion output) and no crash occurred
    # NEVER retries — no check can be bypassed by a flake.
    if [ "$attempt" -lt 2 ] && { printf '%s' "$out" | grep -qE "Target crashed|Page crashed|Target closed" \
        || ! printf '%s' "$out" | grep -q "✗"; }; then
      echo "  [prepush] process-level e2e death (crash signature or silent kill) — retrying once with fresh browser/preview"
      pkill -f vite 2>/dev/null || true
      sleep 2
    else
      return 1
    fi
  done
}
try_e2e providers.e2e.mjs
try_e2e $(ls tests/e2e/*.e2e.mjs | xargs -n1 basename | grep -v '^providers\.e2e\.mjs$')

echo ""
echo "PREPUSH GATE PASSED — safe to push."
