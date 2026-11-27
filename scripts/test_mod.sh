#!/usr/bin/env bash
# Headless in-engine tests for the factorio-hud-bridge mod.
#
# Runs the real game binary in --benchmark mode with an isolated config and
# write-data folder (.test-run/, gitignored), so it never touches your saves,
# settings or mod list, and can run while the game is open.
#
#   scripts/test_mod.sh            # create a fresh map and run the suite
#   FACTORIO=/path/to/factorio scripts/test_mod.sh
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
FACTORIO="${FACTORIO:-/Applications/factorio.app/Contents/MacOS/factorio}"
WORK="$ROOT/.test-run"

mkdir -p "$WORK/user" "$WORK/mods"
cat > "$WORK/config.ini" <<EOF
[path]
read-data=__PATH__system-read-data__
write-data=$WORK/user
[other]
check-updates=false
enable-crash-log-uploading=false
EOF

ln -sfn "$ROOT/mod/factorio-hud-bridge" "$WORK/mods/factorio-hud-bridge"
ln -sfn "$ROOT/tests/fhud-test" "$WORK/mods/fhud-test"
cat > "$WORK/mods/mod-list.json" <<'EOF'
{"mods":[
  {"name":"base","enabled":true},
  {"name":"elevated-rails","enabled":true},
  {"name":"quality","enabled":true},
  {"name":"recycler","enabled":true},
  {"name":"space-age","enabled":true},
  {"name":"factorio-hud-bridge","enabled":true},
  {"name":"fhud-test","enabled":true}
]}
EOF

RESULT="$WORK/user/script-output/fhud-test.txt"
BOM_DIR="$WORK/user/script-output/fhud-test-bom"
rm -rf "$RESULT" "$WORK/test.zip" "$BOM_DIR" "$WORK/user/script-output/factorio-hud"

run() { "$FACTORIO" --config "$WORK/config.ini" --mod-directory "$WORK/mods" --disable-audio "$@"; }

if ! run --create "$WORK/test.zip" > "$WORK/create.log" 2>&1; then
    echo "Map creation failed:"; grep -i -A12 "error" "$WORK/create.log" | head -40; exit 1
fi
if ! run --benchmark "$WORK/test.zip" --benchmark-ticks 650 > "$WORK/run.log" 2>&1; then
    echo "Factorio stopped with an error:"; grep -i -A14 "error" "$WORK/run.log" | head -40
    [ -f "$RESULT" ] && { echo "--- partial results ---"; cat "$RESULT"; }
    exit 1
fi
if [ ! -f "$RESULT" ]; then
    echo "No results written."; tail -20 "$WORK/run.log"; exit 1
fi

cat "$RESULT"
grep -h "fhud-test:" "$WORK/user/factorio-current.log" | sed 's/^ *[0-9.]* Script [^:]*: *//' || true

# Python side: the BOM model on its own, then every Lua export recomputed in Python.
# The project venv has networkx + graphviz (pip install -e .); fall back to python3.
DEFAULT_PY="python3"
[ -x "$ROOT/.venv/bin/python" ] && DEFAULT_PY="$ROOT/.venv/bin/python"
PY="${PYTHON:-$DEFAULT_PY}"
echo "--- Python BOM model (game-free) ---"
"$PY" "$ROOT/scripts/smoke_bom.py" > "$WORK/bom-smoke.txt" 2>&1 || true
grep -E '^(FAIL|ALL|[0-9]+ FAILURES)' "$WORK/bom-smoke.txt" || tail -5 "$WORK/bom-smoke.txt"
echo "--- Live web view (game-free) ---"
"$PY" "$ROOT/scripts/smoke_live.py" > "$WORK/live-smoke.txt" 2>&1 || true
grep -E '^(FAIL|ALL|[0-9]+ FAILURES)' "$WORK/live-smoke.txt" || tail -5 "$WORK/live-smoke.txt"
echo "--- BOM cross-check: Lua exports vs Python model ---"
# fhud-test-bom/: the test mod's exports; factorio-hud/: written by the real /fhud-bom code path.
"$PY" "$ROOT/scripts/check_bom.py" "$BOM_DIR" "$WORK/user/script-output/factorio-hud/bom-electronic-circuit.json" \
    "$WORK/user/script-output/factorio-hud/live.json" \
    > "$WORK/bom-check.txt" 2>&1 || true
grep -vE '^PASS' "$WORK/bom-check.txt"

passes=$(( $(grep -c '^PASS' "$RESULT" || true) + $(grep -c '^PASS' "$WORK/bom-smoke.txt" || true) + $(grep -c '^PASS' "$WORK/bom-check.txt" || true) + $(grep -c '^PASS' "$WORK/live-smoke.txt" || true) ))
fails=$(( $(grep -c -E '^(FAIL|ERROR)' "$RESULT" || true) + $(grep -c -E '^(FAIL|ERROR|Traceback)' "$WORK/bom-smoke.txt" || true) + $(grep -c -E '^(FAIL|Traceback)' "$WORK/bom-check.txt" || true) ))
grep -q '^ALL BOM SMOKE CHECKS PASSED' "$WORK/bom-smoke.txt" || fails=$((fails + 1))
grep -q '^ALL LIVE VIEW CHECKS PASSED' "$WORK/live-smoke.txt" || fails=$((fails + 1))
fails=$(( fails + $(grep -c -E '^(FAIL|Traceback)' "$WORK/live-smoke.txt" || true) ))
grep -q 'exports match the Python model' "$WORK/bom-check.txt" || fails=$((fails + 1))
echo "--------------------------------"
echo "passed: $passes   failed/errored: $fails"
grep -q '^DONE' "$RESULT" || { echo "suite did not finish"; exit 1; }
[ "$fails" -eq 0 ]
