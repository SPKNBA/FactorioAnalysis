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
rm -f "$RESULT" "$WORK/test.zip"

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

passes=$(grep -c '^PASS' "$RESULT" || true)
fails=$(grep -c -E '^(FAIL|ERROR)' "$RESULT" || true)
echo "--------------------------------"
echo "passed: $passes   failed/errored: $fails"
grep -q '^DONE' "$RESULT" || { echo "suite did not finish"; exit 1; }
[ "$fails" -eq 0 ]
