#!/usr/bin/env bash
# Rebuild examples/starfall-client from a synthetic repository (every name, file and commit is invented).
# Usage: bash examples/build_example.sh   (needs git and python3; writes examples/starfall-client)
set -euo pipefail
HERE="$(cd "$(dirname "$0")/.." && pwd)"; W="$(mktemp -d)"; trap 'rm -rf "$W"' EXIT
export GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null
R="$W/starfall-client"; mkdir -p "$R/src/sim" "$R/src/net" "$R/tests" && cd "$R" && git init -q -b main
who=("Ana Example:ana@example.com" "Ben Example:ben@example.com" "Cai Example:cai@example.com")
n=0
for y in 2020 2021 2022 2023 2024; do
  for m in 01 03 05 07 09 11; do
    for k in 1 2 3 4 5 6 7 8; do
      n=$((n+1)); a="${who[$((n % 3))]}"
      f="src/$([ $((n % 2)) = 0 ] && echo sim || echo net)/mod$((n % 23)).py"
      printf 'def step_%s(state, dt):\n    if state is None:\n        raise ValueError("no state")\n    for i in range(%s):\n        state = state + dt * i\n    return state\n' "$n" "$((n % 7 + 1))" >> "$f"
      [ $((n % 5)) = 0 ] && printf 'def test_step_%s():\n    assert True\n' "$n" >> "tests/test_mod$((n % 9)).py"
      git add -A
      GIT_AUTHOR_DATE="$y-$m-0${k}T10:00:00Z" GIT_COMMITTER_DATE="$y-$m-0${k}T10:00:00Z" \
        git -c user.name="${a%%:*}" -c user.email="${a##*:}" commit -qm "$([ $((n % 4)) = 0 ] && echo "fix crash in step $n" || echo "add simulation step $n")"
    done
    git tag -a "v$y.$m" -m "release" 2>/dev/null || true
  done
done
cd "$HERE"
OUT="$HERE/examples/starfall-client"; rm -rf "$OUT"
python3 scripts/measure_code.py "$R" --out "$OUT" --label starfall-client --tag project:starfall --no-sync >/dev/null
python3 - "$OUT/measure.json" > "$W/dream.txt" <<'PY'
import json, sys
d = json.load(open(sys.argv[1])); g = d["git"]
print(f"This is a game client with a real history: {g['commits']:,} commits between 2020 and 2024.")
print(f"Under the hood it steps a simulation and a network layer, with {d['tests']['test_files']:,} test files beside them.")
print(f"Three people kept it moving release after release, with {g.get('tags') or 0:,} release tags along the way.")
print("Every commit was written before 2025, so this is years of human game-making, not a weekend of generated code.")
PY
python3 scripts/add_dream.py "$W/dream.txt" --out "$OUT" --repo "$R" >/dev/null
cp "$W/dream.txt" "$OUT/dream.txt"
rm -rf "$OUT/.state" "$OUT/.private"
echo "rebuilt $OUT"
