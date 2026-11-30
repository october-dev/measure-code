#!/usr/bin/env bash
# drift_check: no drift keeps the old result; new remote commits, an empty default branch measured instead of the full
# one, a platform branch with its own work and a shallow earlier run all ask for a re-run; --url mode; no names leak.
set -euo pipefail
PY="${PY:-python3}"
HERE="$(cd "$(dirname "$0")/.." && pwd)"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
M="$HERE/scripts/measure_code.py"; D="$HERE/scripts/drift_check.py"
export GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null
c() { git add -A; GIT_AUTHOR_DATE="$1" GIT_COMMITTER_DATE="$1" git -c user.name="Zed Qwerty" -c user.email=zq@example.com commit -qm "$2"; }
old() { "$PY" "$M" "$1" --out "$2" --mode simple --no-sync --ref head --tree head --commit-salt-file "$WORK/salt" --no-dream >/dev/null 2>&1; }
drift() { "$PY" "$D" "$@" --commit-salt-file "$WORK/salt" >/dev/null 2>&1 || true; }
echo "s3cr3t-salt-for-tests" > "$WORK/salt"
mkrepo() {  # $1 dir: master with 12 commits
  mkdir -p "$1" && cd "$1" && git init -q -b master && git config uploadpack.allowfilter true
  for i in $(seq 1 12); do printf "def f$i(a):\n    if a:\n        return $i\n    return 0\n" > "m$i.py"; c "2023-0$(( (i % 9) + 1 ))-02T10:00:00Z" "step $i"; done
  cd "$WORK"
}
# 1 no drift
mkrepo "$WORK/r1"; git clone -q "file://$WORK/r1" "$WORK/c1"; old "$WORK/c1" "$WORK/out/code/a"
drift "$WORK/c1" --previous "$WORK/out/code/a/measure.json"
# 6 --url mode on the same repo
mkdir -p "$WORK/url"; cp "$WORK/out/code/a/measure.json" "$WORK/out/code/a/commits.sha256.txt" "$WORK/url/"
drift --url "file://$WORK/r1" --previous "$WORK/url/measure.json"
# 2 new commits on the remote
mkrepo "$WORK/r2"; git clone -q "file://$WORK/r2" "$WORK/c2"; old "$WORK/c2" "$WORK/out/code/b"
cd "$WORK/r2"; for i in $(seq 1 15); do printf "x$i = $i\n" > "n$i.py"; c "2024-03-0$(( (i % 9) + 1 ))T10:00:00Z" "more $i"; done; cd "$WORK"
drift "$WORK/c2" --previous "$WORK/out/code/b/measure.json"
# 3 empty main (the remote default) next to a full master; the old run measured main
mkrepo "$WORK/r3"; cd "$WORK/r3"; git checkout -q --orphan main && git rm -rqf . && printf '# readme\n' > README.md && c "2025-03-01T10:00:00Z" "readme"
cd "$WORK"; git clone -q --single-branch --branch main "file://$WORK/r3" "$WORK/c3"; old "$WORK/c3" "$WORK/out/code/c"
drift "$WORK/c3" --previous "$WORK/out/code/c/measure.json"
# 4 a platform branch with its own work; the old run counted master only
mkrepo "$WORK/r4"; cd "$WORK/r4"; git checkout -q -b xqport
for i in 1 2 3; do printf "def p$i():\n    return $i\n" > "p$i.py"; c "2024-01-0${i}T10:00:00Z" "port $i"; done; git checkout -q master; cd "$WORK"
git clone -q "file://$WORK/r4" "$WORK/c4"; old "$WORK/c4" "$WORK/out/code/d"
drift "$WORK/c4" --previous "$WORK/out/code/d/measure.json"
# 5 the old run was on a shallow clone
mkrepo "$WORK/r5"; git clone -q --depth 1 "file://$WORK/r5" "$WORK/c5"; old "$WORK/c5" "$WORK/out/code/e"
drift "$WORK/c5" --previous "$WORK/out/code/e/measure.json"
# 7 an empty repo then and now keeps its result
mkdir -p "$WORK/r7" && git -C "$WORK/r7" init -q -b main && git clone -q "file://$WORK/r7" "$WORK/c7" 2>/dev/null
old "$WORK/c7" "$WORK/empty/code/g"; drift "$WORK/c7" --previous "$WORK/empty/code/g/measure.json"
# 8 tampered previous result (commit count bumped, digest left as it was) and an unsynced check
mkrepo "$WORK/r8"; git clone -q "file://$WORK/r8" "$WORK/c8"; old "$WORK/c8" "$WORK/t8/code/h"
"$PY" - "$WORK/t8/code/h/measure.json" <<'TEOF'
import json, sys
p = sys.argv[1]; d = json.load(open(p)); d["git"]["commits"] += 30; json.dump(d, open(p, "w"))
TEOF
drift "$WORK/c8" --previous "$WORK/t8/code/h/measure.json"
mkdir -p "$WORK/t9"; old "$WORK/c8" "$WORK/t9/code/i"; drift "$WORK/c8" --previous "$WORK/t9/code/i/measure.json" --no-sync
# 9 an older (0.8.0) result on a repo with two branches, re-signed so only the version differs
mkrepo "$WORK/r10"; cd "$WORK/r10"; git checkout -q -b xqport; printf "def q():\n    return 1\n" > q.py; c "2024-02-01T10:00:00Z" "port"; git checkout -q master; cd "$WORK"
git clone -q "file://$WORK/r10" "$WORK/c10"; "$PY" "$M" "$WORK/c10" --out "$WORK/t10/code/j" --mode simple --commit-salt-file "$WORK/salt" --no-dream >/dev/null 2>&1
"$PY" - "$M" "$WORK/t10/code/j/measure.json" <<'TEOF'
import importlib.util, json, sys
spec = importlib.util.spec_from_file_location("m", sys.argv[1]); m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
p = sys.argv[2]; d = json.load(open(p)); d["tool_version"] = "0.8.0"; d["provenance"]["payload_digest"] = m.payload_digest(d)
json.dump(d, open(p, "w"))
TEOF
drift "$WORK/c10" --previous "$WORK/t10/code/j/measure.json"
mkdir -p "$WORK/t10b/code"; cp -R "$WORK/t10/code/j" "$WORK/t10b/code/j3"; rm -f "$WORK/t10b/code/j3/drift.json"
"$PY" - "$M" "$WORK/t10b/code/j3/measure.json" <<'TEOF'
import importlib.util, json, sys
spec = importlib.util.spec_from_file_location("m", sys.argv[1]); m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
p = sys.argv[2]; d = json.load(open(p)); d["tool_version"] = "0.8.3"; d["provenance"]["payload_digest"] = m.payload_digest(d)
json.dump(d, open(p, "w"))
TEOF
drift "$WORK/c10" --previous "$WORK/t10b/code/j3/measure.json"
# 10 nine new commits in a small repo (40 commits) ask for a re-run
mkdir -p "$WORK/r11" && cd "$WORK/r11" && git init -q -b master && for i in $(seq 1 40); do printf "v$i = $i\n" > "s$i.py"; c "2023-05-0$(( (i % 9) + 1 ))T10:00:00Z" "s $i"; done; cd "$WORK"
git clone -q "file://$WORK/r11" "$WORK/c11"; old "$WORK/c11" "$WORK/t11/code/k"
cd "$WORK/r11"; for i in $(seq 1 9); do printf "w$i = $i\n" > "w$i.py"; c "2024-06-0${i}T10:00:00Z" "w $i"; done; cd "$WORK"
drift "$WORK/c11" --previous "$WORK/t11/code/k/measure.json"
"$PY" - "$WORK" <<'TEOF'
import json, sys, pathlib
w = pathlib.Path(sys.argv[1]); L = lambda p: json.loads((w / p).read_text())
h, i, j, k = L("t8/code/h/drift.json"), L("t9/code/i/drift.json"), L("t10/code/j/drift.json"), L("t11/code/k/drift.json")
assert h["verdict"] == "rerun" and "previous_unverifiable" in h["reasons"] and h["previous"]["payload_verified"] is False, h
assert i["verdict"] == "check_failed" and i["reasons"] == ["not_synced"] and i["sync_status"] == "skipped", i
assert j["verdict"] == "rerun" and "previous_older_multi_branch" in j["reasons"], j
j3 = L("t10b/code/j3/drift.json")
assert j3["verdict"] == "rerun" and "previous_older_multi_branch" in j3["reasons"], ("0.8.3 multi-branch results are re-run", j3)
assert k["verdict"] == "rerun" and "commits_missing" in k["reasons"] and k["now"]["missing_from_previous"] == 9, k
print("drift selftest: tampered, unsynced, older multi-branch and small-repo rules OK")
TEOF
"$PY" "$D" --table "$WORK/out" >/dev/null
"$PY" - "$WORK" "$D" <<'PYEOF'
import json, sys, pathlib, hashlib
w = pathlib.Path(sys.argv[1])
L = lambda p: json.loads((w / p).read_text())
a, u, b, cc, d, e = (L(p) for p in ("out/code/a/drift.json", "url/drift.json", "out/code/b/drift.json",
                                    "out/code/c/drift.json", "out/code/d/drift.json", "out/code/e/drift.json"))
assert a["verdict"] == "ok_keep" and a["reasons"] == [] and a["now"]["missing_from_previous"] == 0, a
assert a["now"]["missing_label"] == "verified" and a["now"]["previous_tree_commit"] == "same_as_primary", a["now"]
assert a["previous"]["file_sha256"] == hashlib.sha256((w / "out/code/a/measure.json").read_bytes()).hexdigest()
assert u["mode"] == "url" and u["verdict"] == "ok_keep" and u["now"]["branch_sizes"] == "bytes" and u["sync_status"] == "fetched", u
assert b["verdict"] == "rerun" and "commits_missing" in b["reasons"] and "remote_had_unpulled_commits" in b["reasons"], b
assert b["now"]["missing_from_previous"] == 15 and b["now"]["commits_fetched"] == 15, b["now"]
assert cc["verdict"] == "rerun" and "commits_missing" in cc["reasons"] and "tree_on_other_branch" in cc["reasons"], cc
assert cc["now"]["previous_tree_commit"] == "other_branch", cc["now"]
assert d["verdict"] == "rerun" and "other_branch_work_unmeasured" in d["reasons"] and "commits_missing" in d["reasons"], d
assert d["now"]["missing_on_other_branches"] == 3 and d["now"]["branches_with_own_work"] == 1, d["now"]
assert e["verdict"] == "rerun" and "previous_shallow" in e["reasons"], e
text = "".join((w / p).read_text() for p in ("out/code/a/drift.json", "out/code/c/drift.json", "out/code/d/drift.json",
                                              "out/drift-table.md", "out/drift-table.csv"))
for leak in ("xqport", "master", "main", "Zed", "Qwerty", "zq@example", str(w), "s3cr3t"):
    assert leak not in text.replace("remote_default", ""), leak
t = (w / "out/drift-table.md").read_text()
assert "4 to re-run" in t and "1 keep" in t, t
import subprocess
br = subprocess.run(["git", "-C", str(w / "c3"), "rev-parse", "--abbrev-ref", "HEAD"], capture_output=True, text=True).stdout.strip()
assert br == "main" and not (w / "c3" / "m1.py").exists(), "the checkout is never changed"
g = json.loads((w / "empty/code/g/drift.json").read_text())
assert g["verdict"] == "ok_keep", g
# a repo measured again after its drift check drops out of the table
import subprocess, sys as _s
ma = w / "out/code/a/measure.json"; dd = json.loads(ma.read_text()); dd["measured_at"] = "2030-01-01T00:00:00Z"; ma.write_text(json.dumps(dd))
D = sys.argv[2]
subprocess.run([_s.executable, D, "--table", str(w / "out")], capture_output=True)
t2 = (w / "out/drift-table.md").read_text()
assert "1 keep" not in t2 and "0 keep" in t2, t2
print("drift selftest: OK")
PYEOF
