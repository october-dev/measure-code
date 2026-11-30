#!/usr/bin/env bash
# Builds throwaway synthetic git repos and checks full mode, simple mode, the census and task mining,
# capacity, branch selection, the build probe, edge cases (empty, non-git, shallow), verification and
# the output boundary, the status rules (a build nobody asked for is info, not partial), dream mode, and the hashed
# commit and own-file id lists across two repos that share history (a fork) under one studio salt.
# Usage: bash tests/selftest.sh   (PY=/path/to/python3 to pick an interpreter)
set -euo pipefail
PY="${PY:-python3}"
HERE="$(cd "$(dirname "$0")/.." && pwd)"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
M="$HERE/scripts/measure_code.py"
C="$HERE/scripts/add_census.py"
export GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null
REPO="$WORK/demo"
mkdir -p "$REPO/src/ops" "$REPO/tests" "$REPO/.github/workflows" "$REPO/svc"
cd "$REPO"
git init -q -b main
commit_as() {  # date, author name, author email, message, [committer name, committer email], [extra -m]
  git add -A
  GIT_AUTHOR_DATE="$1" GIT_COMMITTER_DATE="$1" GIT_COMMITTER_NAME="${5:-$2}" GIT_COMMITTER_EMAIL="${6:-$3}" \
    git -c user.name="$2" -c user.email="$3" commit -qm "$4" ${7:+-m "$7"}
}
printf 'def add(a, b):\n    return a + b\n' > src/calc.py
printf '# Demo\n\n## Usage\n\nRun it.\n' > README.md
commit_as "2023-03-01T10:00:00Z" "Dev One" "one@example.com" "initial calculator"
printf 'def add(a, b):\n    if a is None or b is None:\n        raise ValueError("missing")\n    return float(a) + float(b)\n' > src/calc.py
cat > tests/test_calc.py <<'PYEOF'
from src.calc import add


def test_add():
    assert add(1, 2) == 3


def test_add_missing():
    try:
        add(None, 2)
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError")
PYEOF
printf 'on: push\njobs:\n  t:\n    runs-on: ubuntu-latest\n    steps:\n      - run: pytest\n' > .github/workflows/ci.yml
commit_as "2024-06-01T10:00:00Z" "Dev Two" "two@example.com" "fix crash on missing operand"
printf '\n\ndef sub(a, b):\n    return a - b\n' >> src/calc.py
printf '\n\ndef test_sub():\n    from src.calc import sub\n    assert sub(3, 1) == 2\n' >> tests/test_calc.py
printf 'pytest\nrequests\n' > requirements.txt
commit_as "2025-02-01T10:00:00Z" "Dev One" "one@example.com" "add subtraction (#12)"
{ echo 'def mul(a, b):'; for i in $(seq 1 12); do echo "    if a == $i:"; echo "        return $i * b"; done; echo '    return a * b'; } > src/ops/mul.py
printf 'from .mul import mul\n' > src/ops/__init__.py
commit_as "2025-02-10T10:00:00Z" "Claude Smith" "claude@gemini.com" "Bug 123 - add multiply" "" "" "Co-authored-by: Claude Smith <claude@gemini.com>"
printf '# Demo\n\n## Usage\n\nRun it now.\n' > README.md
commit_as "2025-02-15T10:00:00Z" "Dev Three" "123+dev3@users.noreply.github.com" "fix typo in readme"
printf '\n\ndef div(a, b):\n    return a / b\n' >> src/calc.py
printf '\n\ndef test_div():\n    from src.calc import div\n    assert div(4, 2) == 2\n' >> tests/test_calc.py
commit_as "2025-02-20T10:00:00Z" "Dev One" "one@example.com" "add division (#14)" "GitHub" "noreply@github.com"
git checkout -q -b xqbranch
printf '\n\ndef power(a, b):\n    return a ** b\n' >> src/calc.py
commit_as "2025-03-01T10:00:00Z" "Dev Two" "two@example.com" "implement power"
git checkout -q main
GIT_AUTHOR_DATE="2025-03-02T10:00:00Z" GIT_COMMITTER_DATE="2025-03-02T10:00:00Z" \
  git -c user.name="Dev Two" -c user.email="two@example.com" merge -q --no-ff xqbranch -m "Merge pull request #15 from dev/xqbranch"
printf 'module example.com/svc\n\ngo 1.20\n' > svc/go.mod
printf 'package main\n\nfunc main() {}\n' > svc/main.go
commit_as "2025-03-05T10:00:00Z" "dependabot[bot]" "bot@example.com" "bump deps" "" "" "Co-authored-by: Claude <noreply@anthropic.com>"
FIX_SHA="$(git log --format=%H --grep='fix crash' -n1)"

"$PY" "$M" "$REPO" --out "$WORK/full" --label demo-repo --build discover --blame-seconds 60 >/dev/null
"$PY" "$M" "$REPO" --out "$WORK/simple" --label demo-repo --mode simple >/dev/null

# Task mining is required: a draft with no ideas and no skip reason is refused.
echo '{"self_contained": 4, "categories": {}}' > "$WORK/no-ideas.json"
if "$PY" "$C" "$WORK/no-ideas.json" --out "$WORK/tmp" --repo "$REPO" 2>/dev/null; then echo "census without task mining was accepted"; exit 1; fi

cat > "$WORK/census.json" <<EOF
{"model": "test-model-1", "reviewer_judgement": 5, "self_contained": 4,
 "categories": {"complex_logic": ["Input validation that rejects missing operands before arithmetic",
                                  "Branch-heavy multiplication with early returns for small operands"],
                "work_units": ["A small arithmetic module with unit tests", "Uses calc_mod internally"],
                "defect_repairs": ["A crash on missing operands fixed by validating inputs first"]},
 "defect_repairs_with_test": 1,
 "themes": ["arithmetic helpers"],
 "ideas": [{"kind": "bug_repair", "text": "Reject missing operands before arithmetic and cover the case with a unit test",
            "grounding": {"commit": "$FIX_SHA"}},
           {"kind": "feature", "text": "Add an expression parser that computes nested arithmetic with operator precedence",
            "grounding": {"file": "src/calc.py"}},
           {"kind": "net_new", "text": "Add an expression parser that computes nested arithmetic with operator precedence",
            "grounding": {"file": "src/calc.py"}},
           {"kind": "repo_evolution", "text": "Split the arithmetic helpers into a package with one module per operation family",
            "grounding": {"commit": "0000000000000000000000000000000000000000"}},
           {"kind": "long_horizon", "text": "Build a plugin system so new operators register themselves without core changes",
            "grounding": {"file": ".env"}},
           {"kind": "net_new", "text": "Fix a typo in the usage section of the documentation for new readers",
            "grounding": {"file": "README.md"}},
           {"kind": "net_new", "text": "Add a Zorblax exporter that writes every result to a remote ledger service",
            "grounding": {"file": "src/calc.py"}}]}
EOF
"$PY" "$C" "$WORK/census.json" --out "$WORK/full" --repo "$REPO" 2>/dev/null >/dev/null
"$PY" "$M" "$REPO" --out "$WORK/full" --label demo-repo --build discover --blame-seconds 60 >/dev/null
"$PY" "$M" "$REPO" --out "$WORK/fullbuild" --label demo-repo --build full --blame-seconds 0 >/dev/null
# The default build level (detect) with every default lane done is `measured`; the build is info only.
mkdir -p "$WORK/detect" && cp "$WORK/full/census.json" "$WORK/detect/census.json"
"$PY" "$M" "$REPO" --out "$WORK/detect" --label demo-repo --blame-seconds 60 >/dev/null

# Edge cases: empty repository, folder without git, shallow clone.
mkdir "$WORK/empty" && git -C "$WORK/empty" init -q
"$PY" "$M" "$WORK/empty" --out "$WORK/o-empty" >/dev/null
mkdir -p "$WORK/plain/src" && printf 'def f():\n    return 1\n' > "$WORK/plain/src/a.py"
"$PY" "$M" "$WORK/plain" --out "$WORK/o-plain" >/dev/null
"$PY" "$M" "$WORK/plain" --out "$WORK/o-plain-simple" --mode simple >/dev/null
git clone -q --depth 1 "file://$REPO" "$WORK/shallow"
"$PY" "$M" "$WORK/shallow" --out "$WORK/o-shallow" --no-sync >/dev/null

# Branch selection: the real history lives on a branch that is not checked out.
B="$WORK/branchy"; mkdir -p "$B" && cd "$B" && git init -q -b old
for i in $(seq 1 15); do printf "x = $i\n" > "f$i.py"; commit_as "2022-0$(( (i % 9) + 1 ))-01T10:00:00Z" "Dev One" "one@example.com" "step $i"; done
git checkout -q --orphan main && git rm -rqf . && printf 'y = 1\n' > main.py && commit_as "2025-06-01T10:00:00Z" "Dev One" "one@example.com" "fresh start"
cd "$WORK"
"$PY" "$M" "$B" --out "$WORK/o-ref-auto" --mode simple --tree head --ref auto >/dev/null
"$PY" "$M" "$B" --out "$WORK/o-ref-head" --mode simple --tree head --ref head >/dev/null
"$PY" "$M" "$B" --out "$WORK/o-ref-all" --mode simple --tree head --all-refs >/dev/null

"$PY" - "$WORK" "$FIX_SHA" <<'EOF'
import csv, json, sys, pathlib
w = pathlib.Path(sys.argv[1])
load = lambda p: json.loads((w / p / "measure.json").read_text())
d = load("full")
assert d["schema"] == "october.measure/v1" and d["kind"] == "code" and d["mode"] == "full" and d["tool_version"] == "0.8.5"
g = d["git"]
assert g["commits"] == 9 and g["authors_human"] == 4 and g["authors_bot"] == 1, g
assert g["pre_cutoff_commits"] == 2 and g["history_complete"] is True, g
assert g["pr_merged_count"] == 2, ("PRs: only GitHub-committed (#N) and merge subjects on first-parent count", g["pr_merged_count"])
assert g["ai_coauthored_commits"] == 1 and g["ai_agent_commits"] == 0, ("a person named Claude is not an AI tool", g)
assert d["tests"]["test_files"] == 1 and d["tests"]["tests_declared"] == 4, d["tests"]
assert d["tests"]["frameworks"] == ["pytest"], ("test tools only", d["tests"]["frameworks"])
tk = d["tasks"]
assert tk["commit_kinds"]["bugfix"] == 1, ("'Bug 123 - add' and 'fix typo' are not fixes", tk["commit_kinds"])
assert tk["candidates"]["bugfix"] == 1 and tk["capacity"]["bugfix_with_regression_test"] == 1, tk
cap = tk["capacity"]
assert cap["mineable_commits"] >= 1 and cap["mineable_by_kind"]["feature"] >= 1 and cap["chore_commits_excluded"] >= 1, cap
assert cap["fix_subjects_not_corroborated"] >= 1, cap
assert set(tk["candidates"]) == {"bugfix", "feature", "restructure", "exploratory"}
assert d["signals"]["ci"]["runs_tests"] and d["signals"]["docs"]["readme"]
assert d["signals"]["dependencies"]["direct_runtime"] == 2
b = d["build"]
assert b["level"] == "discover" and b["build_ok"] is True and b["roots_found"] == 2 and b["roots_probed"] == 2, b
assert b["status"] == "built" and b["runnability"] is None and b["discover_index"] is not None, b
assert d["code_age"]["status"] == "complete" and d["code_age"]["coverage_share"] == 1.0
# census: logic depth computed from weighted counts, reviewer judgement kept, grounding checked
c = d["census"]
assert c["weighted_total"] == 3.0 * 2 + 2.0 * 1 + 0.75 * 1 + 0.5 * 1 and c["logic_depth"] == 2 and c["reviewer_judgement"] == 5, c
assert len(c["categories"]["work_units"]) == 1 and c["model"] == "test-model-1"
assert c["ideas_total"] == 2 and c["ideas_by_kind"] == {"net_new": 1, "bug_repair": 1, "repo_evolution": 0, "long_horizon": 0}, c
assert c["task_mining"]["status"] == "done" and c["task_mining"]["dropped_ideas"] == 5, c["task_mining"]
assert "grounding" not in json.dumps(c)
lg = d["logic"]
assert lg["authoritative"] == "reviewer_census" and lg["logic_depth"] == 2 and lg["deterministic_depth"] is not None, lg
assert d["task_mining"]["status"] == "done" and d["task_mining"]["ideas_total"] == 2
assert d["status"] == "measured" and d["status_reasons"] == [] and d["skip_reason"] is None, (d["status"], d["status_reasons"])
row = list(csv.DictReader(open(w / "full/summary_row.csv")))[0]
assert row["commits"] == "9" and row["tasks_bugfix"] == "1" and row["mined_ideas"] == "2" and row["mined_bug_repair"] == "1"
assert row["logic_depth_authoritative"] == "reviewer_census" and row["capacity"] == str(cap["mineable_commits"])
fb = load("fullbuild")["build"]
assert fb["status"] in ("environment_missing", "tests_passed"), fb["status"]
if fb["status"] == "environment_missing":  # no pytest here: the repo is not blamed, runnability is not scored
    assert fb["runnability"] is None and fb["failure_class"] == "environment" and fb["build_ok"] is True, fb
    assert "build_environment_missing" in load("fullbuild")["status_reasons"]
s = load("simple")
assert s["mode"] == "simple" and s["status"] == "estimate" and s["estimate"] is True and "simple_mode" in s["status_reasons"]
assert s["git"]["commits"] == 9 and s["tasks"]["candidates"] is None and s["task_mining"]["status"] == "not_run"
assert s["build"]["build_ok"] is None and s["recommendation"]["full_run"] in ("recommended", "optional", "not worth it")
assert s["tree"]["code_lines_total"] > 0
e = load("o-empty")
assert e["status"] == "partial" and e["skip_reason"] == "no_commits" and e["git"]["commits"] == 0
p = load("o-plain")
assert p["status"] == "partial" and p["skip_reason"] == "not_a_git_repository" and p["git"]["commits"] is None
assert p["tree"]["code_lines_total"] == 2
assert load("o-plain-simple")["status"] == "estimate"
sh = load("o-shallow")
assert sh["git"]["history_shallow"] is True and sh["git"]["history_complete"] is False and "shallow_clone" in sh["status_reasons"]
assert sh["git"]["pre_cutoff_share"] is None and sh["git"]["ai_assisted_share"] is None and sh["git"]["authors_human"] is None
assert sh["code_age"] is None and sh["tasks"]["capacity"] is None
assert not any("commit" in r for r in sh["classification"]["demo_reasons"]), sh["classification"]
ra, rh, rall = load("o-ref-auto"), load("o-ref-head"), load("o-ref-all")
assert ra["history_ref"]["measured"] == "deepest_branch" and ra["git"]["commits"] == 15 and ra["history_ref"]["head_commits"] == 1, ra["history_ref"]
assert rh["history_ref"]["measured"] == "head" and rh["git"]["commits"] == 1 and rh["history_ref"]["deeper_ref_exists"] is True
assert rall["history_ref"]["measured"] == "all_refs" and rall["git"]["commits"] == 16
text = "".join((w / p / f).read_text() for p in ("full", "simple", "o-shallow", "o-ref-auto") for f in ("measure.json", "report.md"))
for leak in ("Dev One", "one@example.com", "calc", "subtraction", "Zorblax", "Claude Smith", "gemini.com", sys.argv[2][:10], "xqbranch"):
    assert leak not in text, leak
print("selftest: measure.json checks OK")
EOF

# Verification: an untouched file re-measures clean; an edited one does not.
"$PY" "$M" "$REPO" --verify "$WORK/full/measure.json" >/dev/null
"$PY" - "$WORK/full/measure.json" "$WORK/tampered.json" <<'EOF'
import json, sys
d = json.load(open(sys.argv[1])); d["git"]["commits"] += 100; json.dump(d, open(sys.argv[2], "w"))
EOF
if "$PY" "$M" "$REPO" --verify "$WORK/tampered.json" >/dev/null; then echo "tampered measure.json passed verification"; exit 1; fi
echo "selftest: verify OK"

# Units: matchers, classifier, bands, boundary.
"$PY" - "$M" "$C" "$WORK" <<'EOF'
import importlib.util, json, pathlib, sys
def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path); mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod); return mod
m, c = load("m", sys.argv[1]), load("c", sys.argv[2])
w = pathlib.Path(sys.argv[3])
assert m.ai_trailer("Claude <noreply@anthropic.com>") and m.ai_identity("GitHub Copilot", "") and m.ai_identity("Claude Code", "")
assert not m.ai_identity("Claude", "claude@gemini.com") and not m.ai_identity("Cursor", "") and not m.ai_identity("Devin", "devin@example.com")
assert not m.BOT_RX.search("123+dev@users.noreply.github.com") and m.BOT_RX.search("dependabot[bot]")
assert m.commit_kind("Bug 123 - add multiply", 0, 1) == "feature" and m.commit_kind("fix crash", 0, 1) != "bugfix"
assert m.commit_kind("[CORE-12] fix crash on load", 3, 1) == "bugfix"
assert m.NOISE_RX.search("bump lodash") and m.NOISE_RX.search("fix typo") and not m.NOISE_RX.search("add retry to uploads")
band, _, _ = m.logic_band({"source_code_lines": 500_000, "branches_per_kloc": 80, "files_nesting_5plus_share": 0.04,
                           "top_level_modules": 30}, {"test_to_source_line_ratio": 0.1})
assert band < 6, ("large repos must not saturate the deterministic band", band)
assert m.classify_failure("ModuleNotFoundError: No module named 'x'", False) == "environment"
assert m.classify_failure("SyntaxError: invalid syntax", False) == "repo" and m.classify_failure("", True) == "timeout"
pj = w / "fw"; pj.mkdir()
(pj / "package.json").write_text(json.dumps({"dependencies": {"react": "18"}, "devDependencies": {"jest": "29"}}))
assert m.detect_test_frameworks(pj, ["package.json"]) == ["jest"]
r = m.stage_blame(w / "demo", "2025-01-01", -1)
assert r["status"] == "partial" and r["partial_reason"] == "budget_exhausted" and r["share_written_since_cutoff"] is None
assert c.band_of(0) == 0 and c.band_of(8) == 2 and c.band_of(80) == 6
assert m.boundary({"git": {"note": "secret/path.py"}}, set())
assert m.boundary({"census": {"summary": "written by someone@example.com"}}, set())
assert not m.boundary({"label": "x", "git": {"first_commit": "2020-01-01"}}, set())
print("selftest: units and boundary OK")
EOF
# Dream mode: validate and insert "Why this is special", keep it on re-runs, refuse bad drafts, honour --no-dream.
D="$HERE/scripts/add_dream.py"
cat > "$WORK/dream.txt" <<'EOF'
This little arithmetic library punches well above its size. Across 9 commits, 4 people turned a one-line helper into
input-checked math with a real test suite behind it. CI runs those tests on every push, and the crash fix shipped
together with the test that guards it. It is small, but it was built the way careful teams build big things.
EOF
"$PY" "$D" "$WORK/dream.txt" --out "$WORK/detect" --repo "$REPO" --check 2>/dev/null
if grep -q "Why this is special" "$WORK/detect/report.md"; then echo "--check wrote the section"; exit 1; fi
"$PY" "$D" "$WORK/dream.txt" --out "$WORK/detect" --repo "$REPO" >/dev/null 2>&1
"$PY" "$M" "$REPO" --verify "$WORK/detect/measure.json" >/dev/null   # the payload digest covers the inserted pitch
"$PY" "$M" "$REPO" --out "$WORK/detect" --label demo-repo --blame-seconds 60 >/dev/null 2>&1   # a re-run keeps it
refuse() {  # name, draft text: add_dream must refuse it
  printf '%s\n' "$2" > "$WORK/bad.txt"
  if "$PY" "$D" "$WORK/bad.txt" --out "$WORK/detect" --repo "$REPO" --check 2>/dev/null; then echo "dream accepted: $1"; exit 1; fi
}
refuse empty ""
refuse too-short "Great repo. Ships tests. Built with care."
refuse too-long "$(for i in 1 2 3 4 5 6 7; do printf 'It has 9 commits of careful work. '; done)"
refuse email "It has 9 commits of careful work. Ask one@example.com for more. Tests run in CI. It is small but polished."
refuse path "It has 9 commits of careful work. The heart lives in src/ops/mul.py today. Tests run in CI. It is small but polished."
refuse file-name "It has 9 commits of careful work. The core sits in one README.md file. Tests run in CI. It is small but polished."
refuse author "It has 9 commits of careful work. Dev One wrote most of it with love. Tests run in CI. It is small but polished."
refuse invented-number "It has 9 commits of careful work. It already serves 250,000 players a day. Tests run in CI. It is small but polished."
refuse url "It has 9 commits of careful work. See https://example.org/store for the page. Tests run in CI. It is small but polished."
refuse secret "It has 9 commits of careful work. The key AKIA$(printf "%s" ABCDEFGHIJKLMNOP) sits in config. Tests run in CI. It is small but polished."
refuse bullets "- It has 9 commits of careful work.
- Tests run in CI.
- It is small.
- It is polished."
# --no-dream: on the measurement, and on an existing output through add_dream.
"$PY" "$M" "$REPO" --out "$WORK/nodream" --label demo-repo --blame-seconds 0 --no-dream >/dev/null 2>&1
cp -R "$WORK/detect" "$WORK/declined" && "$PY" "$D" --no-dream --out "$WORK/declined" >/dev/null 2>&1
if "$PY" "$D" "$WORK/dream.txt" --out "$WORK/declined" 2>/dev/null; then echo "dream added after --no-dream"; exit 1; fi
# The shipped synthetic example passes the same checks against its own report.
"$PY" "$D" "$HERE/examples/starfall-client/dream.txt" --out "$HERE/examples/starfall-client" --check 2>/dev/null
"$PY" - "$WORK" <<'EOF'
import csv, json, sys, pathlib
w = pathlib.Path(sys.argv[1])
load = lambda p: json.loads((w / p / "measure.json").read_text())
d = load("detect")
assert d["status"] == "measured" and d["status_reasons"] == [], (d["status"], d["status_reasons"])
assert d["status_info"] == {"build": "not_requested"} and d["build"]["status"] == "not_requested", (d["status_info"], d["build"]["status"])
rep = (w / "detect/report.md").read_text()
assert "**Status: measured**" in rep and "info: build not_requested" in rep, rep[:400]
dr = d["dream"]
assert dr["status"] == "written" and dr["title"] == "Why this is special" and dr["sentences"] == 4 and "9 commits" in dr["text"], dr
assert rep.rstrip().endswith("careful teams build big things."), rep[-300:]
assert rep.index("## Why this is special") > rep.index("## Caveats"), "the pitch comes last, after the measured sections"
assert "not a measurement" in rep.split("## Why this is special")[1]
row = list(csv.DictReader(open(w / "detect/summary_row.csv")))[0]
assert row["status"] == "measured" and row["status_info"] == "build:not_requested" and row["dream_status"] == "written", row
nd = load("nodream")
assert nd["dream"]["status"] == "skipped" and "Why this is special" not in (w / "nodream/report.md").read_text()
assert "code_age_not_run" in nd["status_reasons"] and nd["status"] == "partial", "an explicitly skipped lane is still partial"
dc = load("declined")
assert dc["dream"]["status"] == "skipped" and "Why this is special" not in (w / "declined/report.md").read_text()
assert json.loads((w / "declined/dream.json").read_text())["status"] == "skipped"
assert load("full")["dream"]["status"] == "pending" and "Why this is special" not in (w / "full/report.md").read_text()
print("selftest: status rules and dream mode OK")
EOF
# v0.5: people by year with identity merging, ticket references, the pre-ChatGPT cutoff, labels, restriction flags.
P="$WORK/people"; mkdir -p "$P/Plugins/ThirdParty/zqlib" "$P/Content" "$P/Platforms/PS5" && cd "$P" && git init -q -b main
printf 'a = 1\n' > a.py; printf 'K=1\n' > .env; printf 'x' > Content/Hero.uasset; printf 'x' > Content/Level.umap
printf 'int f();\n' > Plugins/ThirdParty/zqlib/lib.h; printf 'x\n' > Platforms/PS5/cfg.ini
commit_as "2021-05-03T10:00:00Z" "Jane Q Dev" "jane@corp.example" "PRJ-7 initial"
printf 'a = 2\n' > a.py; commit_as "2021-05-20T10:00:00Z" "jane q dev" "jane.home@else.example" "fix crash PRJ-8"
printf 'a = 3\n' > a.py; commit_as "2022-03-01T10:00:00Z" "jqd" "991+jqdev@users.noreply.github.com" "tidy (refs #31)"
printf 'a = 4\n' > a.py; commit_as "2023-02-01T10:00:00Z" "Jane Q Dev" "991+jqdev@users.noreply.github.com" "fix load bug UTF-8 SHA-256 PRJ-8"
printf 'a = 5\n' > a.py; commit_as "2024-07-01T10:00:00Z" "Other Person" "other@corp.example" "add feature"
printf 'a = 6\n' > a.py; commit_as "2024-07-02T10:00:00Z" "dependabot[bot]" "bot@example.com" "bump PRJ-99"
cd "$WORK"
"$PY" "$M" "$P" --out "$WORK/o-people" --mode simple --label people-repo >/dev/null 2>&1
"$PY" "$M" "$P" --out "$WORK/o-people-early" --mode simple --cutoff-early 2021-06-01 --link-salt s3cret \
  --flag client_owned --flag player_personal_data=no >/dev/null 2>&1
"$PY" "$M" "$P" --out "$WORK/o-people-full" --label people-repo --blame-seconds 0 --no-dream >/dev/null 2>&1
"$PY" - "$WORK" "$M" <<'PYEOF'
import json, sys, pathlib, hashlib, importlib.util
w = pathlib.Path(sys.argv[1])
spec = importlib.util.spec_from_file_location("m", sys.argv[2]); m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
d = json.loads((w / "o-people/measure.json").read_text())
pe = d["people"]
# Jane's three identities (two emails share a normalised name, the noreply login links the third) are one person
assert pe["merged_people"] == 2 and pe["identities"] == 5, pe
assert pe["by_year"] == {"2021": {"unique_people": 1, "active_person_months": 1}, "2022": {"unique_people": 1, "active_person_months": 1},
                         "2023": {"unique_people": 1, "active_person_months": 1}, "2024": {"unique_people": 1, "active_person_months": 1}}, pe["by_year"]
jane = max(pe["persons"], key=lambda p: p["commits"])
assert jane["commits"] == 4 and jane["months"] == ["2021-05", "2022-03", "2023-02"] and len(jane["tokens"]) == 4, jane
assert m.link_hash("email", "jane@corp.example") in jane["tokens"] and m.link_hash("gh", "jqdev") in jane["tokens"]
assert m.link_hash("x", "y") == hashlib.sha256(b"|x|y").hexdigest()[:16]
tr = d["ticket_refs"]
assert tr["commits_with_ref"] == 5 and tr["fix_commits_with_ref"] == 2, tr        # bot commits count for refs, merges do not
assert tr["by_pattern"]["project_key"] == {"commits": 4, "distinct_keys": 3}, tr["by_pattern"]   # UTF-8 and SHA-256 are not keys
assert tr["by_pattern"]["hash_number"] == {"commits": 1, "distinct_keys": 1}
assert m.link_hash("ticket", "PRJ-8") in tr["key_hashes"] and m.link_hash("ticket", "#31") in tr["key_hashes"]
assert m.link_hash("ticket", "UTF-8") not in tr["key_hashes"] and len(tr["key_hashes"]) == 4
g, c = d["git"], d["cutoffs"]
assert g["pre_chatgpt_commits"] == 3 and g["pre_chatgpt_share"] == 0.5 and d["cutoff_early"] == "2022-11-30", g
assert c["pre_chatgpt"] == {"date": "2022-11-30", "count": 3, "share": 0.5, "label": "verified", "unit": "commits"}, c
assert c["pre_2025"]["count"] == 6 and c["pre_2025"]["date"] == "2025-01-01"
r = d["restrictions"]["flags"]
assert d["restrictions"]["ownership"] == "own" and r["client_owned"]["value"] is None and r["client_owned"]["label"] == "unknown"
assert r["secrets"]["value"] is True and r["secrets"]["count"] == 1 and r["secrets"]["label"] == "verified", r["secrets"]
assert r["platform_nda"]["value"] is True and r["third_party_middleware"]["value"] is True, r
ec = d["engine_content"]
assert ec["files_by_type"]["uasset"] == 1 and ec["files_by_type"]["umap"] == 1, ec
assert ec["blueprints"] is None and ec["status"] == "not_run" and ec["label"] == "unknown", ec   # simple mode: counter not run
lb = d["labels"]
assert lb["tree.code_lines_total"]["label"] == "estimated" and lb["tree.code_lines_total"]["method"]
assert lb["git.commits"]["label"] == "verified" and lb["engine_content.blueprints"]["label"] == "unknown"
assert d["own_code"]["own_loc"] is None and d["own_code"]["label"] == "unknown"
assert all(v["label"] in m.LABELS_VOCAB for v in lb.values())
assert all(v.get("method") for v in lb.values() if v["label"] == "estimated"), "estimated needs a method"
e = json.loads((w / "o-people-early/measure.json").read_text())
assert e["git"]["pre_chatgpt_commits"] == 2 and e["cutoffs"]["pre_chatgpt"]["date"] == "2021-06-01"
assert e["people"]["link_salt_used"] and m.link_hash("email", "jane@corp.example") not in json.dumps(e), "the salt changes every key"
assert m.link_hash("ticket", "PRJ-8", "s3cret") in e["ticket_refs"]["key_hashes"]
er = e["restrictions"]
assert er["ownership"] == "client_owned" and er["flags"]["client_owned"] == {"value": True, "label": "self_reported", "method": "stated by the seller"}
assert er["flags"]["player_personal_data"]["value"] is False and er["flags"]["player_personal_data"]["label"] == "self_reported"
f = json.loads((w / "o-people-full/measure.json").read_text())
assert f["labels"]["tree.code_lines_total"]["label"] == "verified" and f["people"]["merged_people"] == 2
rep = (w / "o-people-full/report.md").read_text()
assert "## 11. People by year" in rep and "pre-ChatGPT" in rep and "| platform nda | yes" in rep, rep
row = (w / "o-people-full/summary_row.csv").read_text()
assert "pre_chatgpt_share" in row and "people_merged" in row and "commits_with_ticket_ref" in row
for o in ("o-people", "o-people-early", "o-people-full"):
    text = (w / o / "measure.json").read_text() + (w / o / "report.md").read_text()
    for leak in ("Jane", "jane", "jqdev", "corp.example", "PRJ", "zqlib", "Other Person", "Platforms"):
        assert leak not in text, (o, leak)
# shallow and plain folders: unknown, never zero
p = json.loads((w / "o-plain/measure.json").read_text())
assert p["people"]["merged_people"] is None and p["people"]["label"] == "unknown" and p["cutoffs"]["pre_chatgpt"]["count"] is None
assert p["labels"]["git.commits"]["label"] == "unknown"
em = json.loads((w / "o-empty/measure.json").read_text())
assert em["people"]["merged_people"] == 0 and em["ticket_refs"]["commits_with_ref"] == 0
sh = json.loads((w / "o-shallow/measure.json").read_text())
assert sh["people"]["merged_people"] is None and sh["git"]["pre_chatgpt_commits"] is None
print("selftest: people, tickets, cutoffs, labels and restrictions OK")
PYEOF
"$PY" "$M" "$P" --verify "$WORK/o-people-full/measure.json" >/dev/null
if "$PY" "$M" "$P" --out "$WORK/o-badflag" --mode simple --flag nonsense >/dev/null 2>&1; then echo "unknown flag accepted"; exit 1; fi
# Own code (section 8 rules), the vendored Blueprint counter on synthetic packages, settling, fresh uploads, Perforce.
U="$WORK/unreal"; mkdir -p "$U" && cd "$U" && git init -q -b main
"$PY" - "$U" <<'PYEOF'
import struct, pathlib, sys
u = pathlib.Path(sys.argv[1])
def fstr(s):
    b = s.encode("latin-1") + b"\0"
    return struct.pack("<i", len(b)) + b
def package(names, nodes, cooked=False):
    head = struct.pack("<Iiiii", 0x9E2A83C1, -7, 864, 522, 0) + struct.pack("<ii", 0, 0) + fstr("None")
    head += struct.pack("<I", 0x80000000 if cooked else 0)
    offset = len(head) + 8 + 16
    table = b"".join(fstr(n) + b"\0\0\0\0" for n in names)
    body = struct.pack("<iiii", names.index("NodeGuid"), 0, names.index("StructProperty"), 0) * nodes if "NodeGuid" in names else b""
    return head + struct.pack("<ii", len(names), offset) + b"\0" * 16 + table + body + b"\0" * 64
def w(rel, data):
    p = u / rel; p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data) if isinstance(data, bytes) else p.write_text(data)
bp = ["Blueprint", "K2Node_CallFunction", "NodeGuid", "StructProperty", "EdGraph"]
w("Game.uproject", '{"FileVersion": 3}')
w("Content/Blueprints/BP_Hero.uasset", package(bp + ["HeroThing"], 3))
w("Content/Blueprints/BP_Copy.uasset", package(bp + ["HeroThing"], 3))          # same bytes: counted once
w("Content/Blueprints/Big.uasset", "version https://git-lfs.github.com/spec/v1\noid sha256:00\nsize 9\n")
w("Content/Blueprints/Tex.uasset", package(["Texture2D", "StructProperty", "PixelFormat"], 0))
w("Content/StarterContent/BP_Door.uasset", package(bp + ["DoorThing"], 2))      # template content
w("Content/Maps/Main.umap", package(["LevelScriptBlueprint", "K2Node_Event", "NodeGuid", "StructProperty", "World"], 4))
w("Content/AI/BT_Main.uasset", package(["BehaviorTreeGraphNode_Root", "NodeGuid", "StructProperty", "BehaviorTree"], 2))
lines = lambda n, tag: "".join(f"int {tag}_{i} = {i};\n\n" for i in range(n))
w("Source/Game/Player.cpp", "// Fill out your copyright notice in the Description page of Project Settings.\n" + lines(10, "p"))
w("Source/Game/Player.h", lines(4, "h"))
w("Source/Game/Copy.cpp", "// Fill out your copyright notice in the Description page of Project Settings.\n" + lines(10, "p"))
w("Source/Game/Zq1.cpp", "// Copyright 2020 Zq Studio. All rights reserved.\n" + lines(5, "a"))
w("Source/Game/Zq2.cpp", "// Copyright (c) 2021 Zq Studio\n" + lines(5, "b"))
w("Source/Game/Acme.cpp", "// Copyright 2019 Acme Middleware Ltd. All Rights Reserved.\n" + lines(7, "c"))
w("Source/Game/Epic.cpp", "// Copyright Epic Games, Inc. All Rights Reserved.\n" + lines(6, "e"))
w("Source/Game/Player.generated.h", lines(8, "g"))
w("Source/Game/Game.Build.cs", lines(3, "r")); w("Source/Game.Target.cs", lines(3, "t"))
w("Source/Game/Android/Glue.java", lines(2, "j"))
w("Source/ThirdParty/zqlib/lib.cpp", lines(9, "v"))
w("Intermediate/Build/x.cpp", lines(5, "x"))
w("Plugins/ZqTool/ZqTool.uplugin", '{"CreatedBy": "Zq Studio"}'); w("Plugins/ZqTool/Source/Tool.cpp", lines(6, "zt"))
w("Plugins/Qxplug/Qxplug.uplugin", '{"CreatedBy": "Some Vendor GmbH"}'); w("Plugins/Qxplug/Source/Qxplug.cpp", lines(11, "vd"))
w("settle.json.txt", "x")
PYEOF
rm -f settle.json.txt
commit_as "2020-02-01T10:00:00Z" "Zq Dev" "zq@studio.example" "import project"
commit_as "2020-02-02T10:00:00Z" "Zq Dev" "zq@studio.example" "touch" 2>/dev/null || true
printf '{"plugins": {"ZqTool": "own"}, "content": {"Blueprints": "own", "Maps": "own", "AI": "bought"}}' > "$WORK/settle.json"
cd "$WORK"
"$PY" "$M" "$U" --out "$WORK/o-u" --label game-x --blame-seconds 0 --no-dream >/dev/null 2>&1
"$PY" "$M" "$U" --out "$WORK/o-u-studio" --label game-x --blame-seconds 0 --no-dream --studio-name "Zq Studio" >/dev/null 2>&1
"$PY" "$M" "$U" --out "$WORK/o-u-settled" --label game-x --blame-seconds 0 --no-dream --settle "$WORK/settle.json" \
  --project-type client_game >/dev/null 2>&1
printf '{"files": {"Source/Game/Acme.cpp": "excluded"}}' > "$WORK/settle-files.json"
"$PY" "$M" "$U" --out "$WORK/o-u-filesettled" --label game-x --blame-seconds 0 --no-dream --settle "$WORK/settle-files.json" >/dev/null 2>&1
mkdir -p "$WORK/bin"
cat > "$WORK/bin/p4" <<'SH'
#!/bin/sh
case "$*" in
  *"changes -s submitted //depot/main/..."*) for c in 1 2 3; do printf '... change %s\n... time %s\n... user u%s\n' $c $((1500000000 + c * 86400)) $c; done ;;
  *"changes -s submitted //depot/dev/..."*) for c in 3 4; do printf '... change %s\n... time %s\n... user u%s\n' $c $((1500000000 + c * 86400)) $c; done ;;
  *users*) printf '... User a\n... User b\n... User c\n' ;;
esac
SH
chmod +x "$WORK/bin/p4"
PATH="$WORK/bin:$PATH" "$PY" "$M" "$U" --out "$WORK/o-u-p4" --mode simple --p4-path //depot/main/... --p4-path //depot/dev/... >/dev/null 2>&1
"$PY" - "$WORK" "$M" <<'PYEOF'
import json, sys, pathlib, importlib.util
w = pathlib.Path(sys.argv[1])
spec = importlib.util.spec_from_file_location("m", sys.argv[2]); m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
# the TOTAL line, thousands separators included
t = m.parse_bp_line("TOTAL: Behavior Tree graphs 3, Behavior Tree nodes 1,204, blueprint nodes 12,345, blueprints 1,002, lfs pointer 2")
assert t == {"behavior_tree_graphs": 3, "behavior_tree_nodes": 1204, "blueprint_nodes": 12345, "blueprints": 1002, "lfs_pointer": 2}, t
assert m.bp_summary(t)["other_graphs"] == {"behavior_tree": {"graphs": 3, "nodes": 1204}} and m.bp_summary(t)["cooked"] == 0
assert m.parse_bp_line("TOTAL: ") == {}
assert m.is_lfs_pointer(b"version https://git-lfs.github.com/spec/v1\n") and not m.is_lfs_pointer(b"\xc1\x83\x2a\x9e")
d = json.loads((w / "o-u/measure.json").read_text())
ec = d["engine_content"]
assert ec["status"] == "counted" and ec["blueprints"] == 2 and ec["blueprint_nodes"] == 5, ec      # the copy counted once
assert ec["level_blueprints"] == 1 and ec["level_blueprint_nodes"] == 4 and ec["duplicate_blueprints"] == 1, ec
assert ec["lfs_pointer"] == 1 and ec["other_graphs"] == {"behavior_tree": {"graphs": 1, "nodes": 2}}, ec
assert ec["label"] == "estimated" and ec["partial"] and ec["partial_reason"] == "counts incomplete", ec   # an LFS pointer
assert ec["own"]["blueprints"] == 1 and ec["own"]["blueprint_nodes"] == 3 and ec["excluded"]["blueprints"] == 1, ec  # StarterContent
oc = d["own_code"]
ex = oc["excluded"]
assert oc["unreal_projects"] == 1 and oc["lfs_pointer_assets"] == 1
assert ex["build_rules"] == {"files": 2, "loc": 6} and ex["generated"]["files"] == 1 and ex["duplicate_content"] == {"files": 1, "loc": 11}, ex
assert ex["foreign_copyright"] == {"files": 1, "loc": 8} and ex["engine_template_code"]["files"] == 1, ex
assert ex["vendored"]["loc"] == 9 and ex["build_output_or_cache"]["loc"] == 5 and ex["unsettled_plugin"]["files"] == 2, ex
# own: Player.cpp 11 (UE default notice kept), Player.h 4, Zq1/Zq2 6 each (presumed studio holder), Glue.java 2
assert oc["own_loc"] == 29 and oc["own_files"] == 5, oc
assert oc["label"] == "estimated" and "presumed" in oc["method"] and oc["unsettled"]["plugins"] == 2, oc
assert oc["content_folders"] == {"total": 4, "own": 0, "template": 1, "bought": 0, "unsettled": 3}, oc["content_folders"]
assert oc["unsettled"]["non_cpp_code_in_unreal_loc"] == 2
st = json.loads((w / "o-u-studio/measure.json").read_text())["own_code"]
assert st["own_loc"] == 35 and st["excluded"]["third_party_plugin"] == {"files": 1, "loc": 11} and "unsettled_plugin" not in st["excluded"], st
fs = json.loads((w / "o-u-filesettled/measure.json").read_text())["own_code"]
assert fs["unsettled"]["foreign_copyright_files"] == 0 and fs["unsettled"]["copyright_holders_presumed"] is False, ("a settled, excluded file is not an open question", fs["unsettled"])
assert fs["excluded"]["foreign_copyright"]["files"] == 1, fs["excluded"]
assert json.loads((w / "o-u/measure.json").read_text())["own_code"]["unsettled"]["foreign_copyright_files"] == 1
se = json.loads((w / "o-u-settled/measure.json").read_text())
assert se["own_code"]["content_folders"] == {"total": 4, "own": 2, "template": 1, "bought": 1, "unsettled": 0}, se["own_code"]["content_folders"]
assert se["own_code"]["excluded"]["unsettled_plugin"]["files"] == 1 and se["own_code"]["own_loc"] == 35
ct = se["code_table"]
assert ct["type"] == "client_game" and ct["type_label"] == "self_reported" and ct["vcs"] == "git" and ct["own_loc"] == 35, ct
assert ct["blueprints"] == 2 and ct["blueprint_nodes"] == 5 and ct["primary_language"] == "C++" and ct["contributors_people"] == 1, ct
assert ct["pct_merged"] is None and se["labels"]["code_table.pct_merged"]["label"] == "unknown"
assert set(ct) >= {"project", "engine", "commits", "prs_merged", "source_files", "test_files", "first_commit", "last_commit",
                   "assets_own", "assets_excluded"}
assert ct["assets_excluded"] >= 2 and ct["assets_own"] >= 3, ct      # StarterContent and the bought AI folder are excluded
# fresh upload: two commits a day apart
assert d["git"]["fresh_upload"] is True and d["status_info"].get("history") == "fresh_upload", d["status_info"]
rep = (w / "o-u/report.md").read_text()
assert "## 12. Own code" in rep and "Fresh upload" in rep and "counts incomplete" in rep and "| foreign copyright | 1 | 8 |" in rep, rep
# the settling list names folders, plugins and files, privately; measure.json and report.md never do
pv = (w / "o-u/.private/settling.md").read_text()
assert "Acme" in pv and "Content/StarterContent" in pv and "Plugins/Qxplug" in pv and "Some Vendor GmbH" in pv and "PRIVATE" in pv
for o in ("o-u", "o-u-studio", "o-u-settled", "o-u-p4"):
    text = (w / o / "measure.json").read_text() + (w / o / "report.md").read_text()
    for leak in ("Acme", "Qxplug", "ZqTool", "StarterContent", "Zq Studio", "BP_Hero", "Glue", "Player", "Blueprints/"):
        assert leak not in text, (o, leak)
pf = json.loads((w / "o-u-p4/measure.json").read_text())
p4 = pf["perforce"]
assert p4["status"] == "counted" and p4["submitted_changes"] == 4 and p4["paths"] == 2, p4   # change 3 sits in both streams
assert p4["submitting_accounts"] == 4 and p4["server_users"] == 3 and p4["first_change"] == "2017-07-15", p4
assert pf["code_table"]["vcs"] == "git+perforce"
assert json.loads((w / "o-people/measure.json").read_text())["perforce"]["status"] == "not_requested"
print("selftest: own code, Blueprints, settling, fresh upload and Perforce OK")
PYEOF
"$PY" "$M" "$U" --verify "$WORK/o-u/measure.json" >/dev/null

# Distinct commits across a studio: two synthetic repos sharing history (a fork), hashed with one studio salt file.
FA="$WORK/fork-a"; FB="$WORK/fork-b"; SALT="$WORK/studio/.state/commit-salt"
mkdir -p "$FA/src" && cd "$FA" && git init -q -b main
printf 'int add(int a, int b) { return a + b; }\n' > src/add.c
commit_as "2021-05-01T10:00:00Z" "Dev One" "one@example.com" "start"
printf 'int sub(int a, int b) { return a - b; }\n' > src/sub.c
commit_as "2022-06-01T10:00:00Z" "Dev One" "one@example.com" "subtract"
printf 'int mul(int a, int b) { return a * b; }\n' > src/mul.c
commit_as "2023-01-15T10:00:00Z" "Dev Two" "two@example.com" "multiply"
git clone -q "$FA" "$FB" && cd "$FB"
printf 'int dvd(int a, int b) { return b ? a / b : 0; }\n' > src/div.c
commit_as "2024-03-01T10:00:00Z" "Dev Three" "three@example.com" "divide in the fork"
printf 'int neg(int a) { return -a; }\n' > src/neg.c
commit_as "2025-02-01T10:00:00Z" "Dev Three" "three@example.com" "negate in the fork"
cd "$WORK"
"$PY" "$M" "$FA" --out "$WORK/fo-a" --label fork-a --no-dream --commit-salt-file "$SALT" >/dev/null 2>&1
"$PY" "$M" "$FB" --out "$WORK/fo-b" --label fork-b --no-dream --commit-salt-file "$SALT" >/dev/null 2>&1
"$PY" "$M" "$FB" --out "$WORK/fo-b-other" --label fork-b --no-dream >/dev/null 2>&1   # no studio salt file
test -s "$SALT"
"$PY" - "$WORK" "$FA" "$FB" <<'PYEOF'
import json, subprocess, sys
from pathlib import Path
w, fa, fb = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
def ids(o, name="commits.sha256.txt"):
    lines = (w / o / name).read_text().splitlines()
    head = [l for l in lines if l.startswith("#")]
    body = [l.split() for l in lines if l and not l.startswith("#")]
    assert any(l.startswith("# salt-fingerprint: ") for l in head) and any("safe to send" in l for l in head), head
    assert all(len(b[0]) == 16 and all(c in "0123456789abcdef" for c in b[0]) for b in body), body
    return {b[0]: b[1] for b in body}, [l for l in head if l.startswith("# salt-fingerprint")][0]
a, fpa = ids("fo-a"); b, fpb = ids("fo-b"); other, fpo = ids("fo-b-other")
assert len(a) == 3 and len(b) == 5, (len(a), len(b))
assert len(set(a) & set(b)) == 3 and len(set(a) | set(b)) == 5        # the fork's shared history counts once
assert fpa == fpb and fpo != fpa and not set(other) & set(a)           # another salt: nothing matches
assert sorted(b.values())[0] == "2021-05-01" and sum(d < "2022-11-30" for d in b.values()) == 2
shas = subprocess.run(["git", "-C", fb, "log", "--format=%H"], capture_output=True, text=True).stdout.split()
txt = (w / "fo-b/commits.sha256.txt").read_text()
assert not any(s[:12] in txt for s in shas), "raw commit ids leaked"
fa_files, _ = ids("fo-a", "own_files.sha256.txt"); fb_files, _ = ids("fo-b", "own_files.sha256.txt")
assert len(fa_files) == 3 and len(fb_files) == 5 and len(set(fa_files) & set(fb_files)) == 3
assert all(v == "1" for v in fb_files.values())                        # one own line per file
d = json.loads((w / "fo-b/measure.json").read_text())
ci = d["commit_ids"]
assert ci["status"] == "written" and ci["count"] == 5 and ci["own_files"] == 5 and ci["label"] == "verified", ci
assert ci["salt_source"] == "studio salt file" and fpb.endswith(ci["salt_fingerprint"])
assert json.loads((w / "fo-b-other/measure.json").read_text())["commit_ids"]["salt_source"] == "this run only"
assert "Commit ids: 5 hashed commit ids" in (w / "fo-b/report.md").read_text()
assert d["git"]["commits"] == 5 and "salt" not in json.dumps(d["git"])  # old fields unchanged
pf = json.loads((w / "o-u-p4/measure.json").read_text())["commit_ids"]
assert pf["p4_changes"] == 4 and pf["count"] == len(ids("o-u-p4")[0]) >= 4, pf
sh = json.loads((w / "o-shallow/measure.json").read_text())["commit_ids"]
assert sh["status"] == "not_written" and sh["count"] is None and sh["label"] == "unknown", sh
assert not (w / "o-shallow/commits.sha256.txt").exists()
print("selftest: commit ids across a fork (3 shared, 5 distinct), own file ids, salts and Perforce OK")
PYEOF

# v0.7: the AI check (trailers versus in-game words, pace), the three buckets, --ai-from, engine modifications, Cocos caches.
A="$WORK/aichk"; mkdir -p "$A/src" && cd "$A" && git init -q -b main
printf 'x = 0\n' > src/a.py; commit_as "2022-06-01T10:00:00Z" "Dev A" "a@example.com" "initial"
printf 'x = 1\n' > src/a.py; commit_as "2024-03-01T10:00:00Z" "Dev A" "a@example.com" "Add codex entries for the lore codex" "" "" \
  "$(printf 'Co-authored-by: Codex Keeper <keeper@game.example>\nTool: cursor for the level editor\nGenerated with codex data from the design sheet')"
printf 'x = 2\n' > src/a.py; commit_as "2024-11-01T10:00:00Z" "Dev B" "b@example.com" "tune drift" "" "" "Co-Authored-By: Claude Opus 4.5 <noreply@anthropic.com>"
printf 'x = 3\n' > src/a.py; commit_as "2025-01-15T10:00:00Z" "Dev A" "a@example.com" "add copilot mode for co-op" "" "" "The copilot drives the second car."
printf 'x = 4\n' > src/a.py; commit_as "2025-02-01T10:00:00Z" "Dev B" "b@example.com" "add pause menu" "" "" "🤖 Generated with [Claude Code](https://claude.com/claude-code)"
printf 'x = 5\n' > src/a.py; commit_as "2025-02-02T10:00:00Z" "Dev A" "a@example.com" "add save slots" "" "" "Assisted-by: Cursor"
printf 'x = 6\n' > src/a.py; commit_as "2025-02-03T10:00:00Z" "Dev A" "a@example.com" "add replay" "Copilot" "198982749+Copilot@users.noreply.github.com"
printf '# notes\n' > AGENTS.md; commit_as "2025-03-05T10:00:00Z" "Dev B" "b@example.com" "add notes"
for i in $(seq 10 39); do printf "y = $i\n" > src/b.py; commit_as "2025-06-10T08:$i:00Z" "Dev C" "c@example.com" "step $i"; done
for i in $(seq 10 34); do printf "z = $i\n" > src/c.py; commit_as "2025-07-01T08:$i:00Z" "Dev D" "d@example.com" "move $i"; done
cd "$WORK"
"$PY" "$M" "$A" --out "$WORK/o-ai" --label ai-repo --blame-seconds 60 >/dev/null 2>&1
"$PY" "$M" "$A" --out "$WORK/o-ai-from" --label ai-repo --blame-seconds 0 --ai-from 2025-03-01 >/dev/null 2>&1
"$PY" "$M" "$A" --out "$WORK/o-ai-simple" --label ai-repo --mode simple >/dev/null 2>&1

# a tiny synthetic "engine": imported, then changed by a studio commit; a pristine copy is the baseline
E="$WORK/enginefork"; mkdir -p "$E/Engine/Build" "$E/Engine/Source/Runtime/Core" "$E/Game/Source/Game" && cd "$E" && git init -q -b main
printf '{"MajorVersion": 9, "MinorVersion": 9, "PatchVersion": 1, "BranchName": "x"}\n' > Engine/Build/Build.version
for i in $(seq 1 10); do echo "int core_$i();"; done > Engine/Source/Runtime/Core/Core.cpp
for i in $(seq 1 5); do echo "int math_$i();"; done > Engine/Source/Runtime/Core/Math.cpp
printf 'int main() {\n  int a = 1;\n  return a;\n}\n' > Game/Source/Game/Game.cpp
commit_as "2024-01-01T10:00:00Z" "Dev A" "a@example.com" "import engine"
mkdir -p "$WORK/ue-base" && cp -R Engine "$WORK/ue-base/Engine"
sed -i.bak 's/int core_3();/int core_3(int studio);/' Engine/Source/Runtime/Core/Core.cpp && rm Engine/Source/Runtime/Core/Core.cpp.bak
printf 'int studio_a();\n\nint studio_b();\n' >> Engine/Source/Runtime/Core/Core.cpp
printf 'int s1();\nint s2();\nint s3();\n' > Engine/Source/Runtime/Core/Studio.cpp
commit_as "2024-02-01T10:00:00Z" "Dev A" "a@example.com" "engine: studio changes"
cd "$WORK"
"$PY" "$M" "$E" --out "$WORK/o-eng-base" --label eng --blame-seconds 0 --engine-baseline "$WORK/ue-base" >/dev/null 2>&1
"$PY" "$M" "$E" --out "$WORK/o-eng-hist" --label eng --blame-seconds 0 >/dev/null 2>&1
git clone -q "$E" "$WORK/enginefork-tag" && git -C "$WORK/enginefork-tag" tag 9.9.1-release HEAD~1
"$PY" "$M" "$WORK/enginefork-tag" --out "$WORK/o-eng-tag" --label eng --blame-seconds 0 >/dev/null 2>&1

# a Cocos Creator project with its lowercase caches, build output and bundled engine copies committed
K="$WORK/cocos"; mkdir -p "$K/assets/scripts" "$K/library/imports/ab" "$K/temp/quick-scripts" "$K/local" "$K/build/web-mobile" \
  "$K/native/engine/common/Classes" "$K/engine/cocos/core" && cd "$K" && git init -q -b main
printf '{"engine": "cocos-creator-js", "packages": "packages", "version": "2.4.11"}\n' > project.json
printf 'export class Game {\n  score = 0;\n  add(n: number) {\n    this.score += n;\n  }\n}\n' > assets/scripts/Game.ts
for i in $(seq 1 50); do echo "var lib_$i = $i;"; done > library/imports/ab/x.js
for i in $(seq 1 20); do echo "var tmp_$i = $i;"; done > temp/quick-scripts/y.js
for i in $(seq 1 3); do echo "var loc_$i = $i;"; done > local/z.js
for i in $(seq 1 7); do echo "var out_$i = $i;"; done > build/web-mobile/main.js
for i in $(seq 1 40); do echo "declare const cc_$i: number;"; done > creator.d.ts
for i in $(seq 1 10); do echo "int app_$i();"; done > native/engine/common/Classes/AppDelegate.cpp
for i in $(seq 1 8); do echo "export const e$i = $i;"; done > engine/cocos/core/a.ts
commit_as "2024-05-01T10:00:00Z" "Dev A" "a@example.com" "cocos project"
cd "$WORK"
"$PY" "$M" "$K" --out "$WORK/o-cocos" --label cocos --blame-seconds 0 >/dev/null 2>&1

"$PY" - "$WORK" "$M" <<'PYEOF'
import csv, importlib.util, json, sys, pathlib
w = pathlib.Path(sys.argv[1])
spec = importlib.util.spec_from_file_location("m", sys.argv[2]); m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
load = lambda p: json.loads((w / p / "measure.json").read_text())
# trailers and marker lines versus in-game words
assert m.ai_marks("Co-authored-by: Codex Keeper <keeper@game.example>") == set()
assert m.ai_marks("Generated with codex data from the design sheet") == set()
assert m.ai_marks("Tool: cursor for the level editor") == set() and m.ai_marks("Tool: Cursor") == {"ai_trailer"}
assert m.ai_marks("The codex and the copilot seat unlock in act two.") == set()
assert m.ai_marks("\U0001f916 Generated with [Claude Code](https://claude.com/claude-code)") == {"generated_marker"}
assert m.ai_marks("Co-Authored-By: Claude Opus 4.5 <noreply@anthropic.com>") == {"coauthor_trailer"}
assert m.ai_marks("Assisted-by: GitHub Copilot") == {"ai_trailer"} and m.ai_marks("AI-assisted: yes") == {"ai_trailer"}
assert m.ai_config_kind("AGENTS.md") == "agents_md" and m.ai_config_kind("game/.cursorrules") == "cursorrules"
assert m.ai_config_kind("docs/codex.md") is None
d = load("o-ai")
ai, cb = d["ai_check"], d["commit_buckets"]
assert ai["commits"] == 63 and ai["explicit_ai_commits"] == 4, ai
mk = ai["marks_by_kind"]
assert mk == {"coauthor_trailer": 1, "ai_trailer": 1, "generated_marker": 1, "agent_author": 0, "agent_committer": 1}, mk
assert ai["by_month"]["2024-03"]["verdict"] == "no_ai_signal", "an in-game codex is not an AI mark"
# pace: 30 commits in one person-day is high pace; 25 is not (the flag is for more than 25)
pc = ai["pace"]
assert pc["threshold"] == 25 and pc["high_pace_person_days"] == 1 and pc["max_commits_per_person_day"] == 30, pc
assert pc["median_commits_per_person_day"] == 1 and pc["p90_commits_per_person_day"] == 25 and pc["people"] == 4, pc
assert ai["high_pace_commits"] == 30 and ai["high_pace_only_commits"] == 30
assert ai["by_month"]["2025-06"]["verdict"] == "high_pace" and ai["by_month"]["2025-06"]["label"] == "estimated"
assert ai["by_month"]["2025-06"]["max_commits_per_person_day"] == 30 and ai["by_month"]["2025-06"]["high_pace_person_days"] == 1
assert ai["by_month"]["2025-07"]["verdict"] == "no_ai_signal" and ai["by_month"]["2025-07"]["max_commits_per_person_day"] == 25
assert ai["by_month"]["2025-02"]["verdict"] == "ai_marked" and ai["by_month"]["2025-02"]["label"] == "verified"
assert ai["first_ai_mark"] == "2024-11-01" and ai["first_signal"] == "2024-11-01" and ai["first_config_file"] == "2025-03-05", ai
assert ai["config_files"] == {"agents_md": {"first_added": "2025-03-05", "files_added": 1}}, ai["config_files"]
assert ai["first_high_pace_day"] == "2025-06-10" and ai["verdict"] == "ai_marked"
# the three buckets: every commit in exactly one
assert cb["pre_2025"]["commits"] == 3 and cb["pre_2025"]["ai_marked"] == 1 and cb["pre_2025"]["pre_chatgpt"] == 1, cb["pre_2025"]
assert cb["ai_assisted"]["commits"] == 33 and cb["ai_assisted"]["ai_marked"] == 3 and cb["ai_assisted"]["high_pace_only"] == 30
assert cb["human_2025_26"]["commits"] == 27 and cb["total"] == 63
assert sum(cb[b]["commits"] for b in m.BUCKETS) == d["git"]["commits"] == 63
assert cb["pre_2025"]["commits"] == d["cutoffs"]["pre_2025"]["count"], "buckets agree with the pre-2025 cutoff"
assert cb["pre_2025"]["label"] == "verified" and cb["ai_assisted"]["label"] == "estimated" and cb["human_2025_26"]["label"] == "estimated"
assert cb["likely_ai_assisted_after_ai_from"] is None and cb["ai_from"] is None
ol = cb["own_lines"]
assert ol and ol["status"] == "complete" and ol["pre_2025"] + ol["human_2025_26"] + ol["ai_assisted"] == 3, ol
assert ol["human_2025_26"] == 1 and ol["ai_assisted"] == 2 and ol["pre_2025"] == 0, ol    # a.py: AGENTS commit is not code; b.py high pace
assert d["labels"]["ai_check.explicit_ai_commits"]["label"] == "verified"
assert d["labels"]["ai_check.high_pace_commits"]["label"] == "estimated"
# --ai-from adds a self-reported count and leaves the verified buckets alone
f = load("o-ai-from")["commit_buckets"]
assert all(f[b]["commits"] == cb[b]["commits"] for b in m.BUCKETS)
la = f["likely_ai_assisted_after_ai_from"]
assert f["ai_from"] == "2025-03-01" and la["commits"] == 56 and la["label"] == "self_reported", la
assert la["of_which_ai_assisted"] == 30 and la["of_which_human_2025_26"] == 26 and la["of_which_pre_2025"] == 0, la
assert load("o-ai-from")["labels"]["commit_buckets.likely_ai_assisted_after_ai_from"]["label"] == "self_reported"
row = list(csv.DictReader(open(w / "o-ai-from/summary_row.csv")))[0]
assert row["bucket_pre_2025_commits"] == "3" and row["bucket_ai_assisted_commits"] == "33" and row["bucket_human_2025_26_commits"] == "27"
assert row["ai_explicit_commits"] == "4" and row["ai_high_pace_commits"] == "30" and row["likely_ai_assisted_after_ai_from"] == "56"
assert row["ai_first_signal"] == "2024-11-01" and row["ai_verdict"] == "ai_marked" and row["ai_from"] == "2025-03-01"
assert list(row)[:3] == ["label", "mode", "status"] and "own_loc" in row and "pre_cutoff_share" in row  # old columns kept
rep = (w / "o-ai-from/report.md").read_text()
assert "## 13. AI check and commit buckets" in rep and "Self-reported (--ai-from 2025-03-01): 56" in rep
assert "- Commit buckets: pre-2025 3" in rep and "- AI check: 4 commits" in rep
s = load("o-ai-simple")
assert s["ai_check"]["explicit_ai_commits"] == 4 and s["commit_buckets"]["ai_assisted"]["commits"] == 33 and s["commit_buckets"]["own_lines"] is None
assert load("shallow" if (w / "shallow/measure.json").exists() else "o-shallow")["commit_buckets"]["status"] == "not_run"
# engine modifications versus a pristine baseline; estimated from history without one; an upstream tag as baseline
b = load("o-eng-base")["own_code"]
es = b["engine_sources"]
assert len(es) == 1 and es[0]["kind"] == "unreal_engine" and es[0]["folder"] == "Engine" and es[0]["upstream_version"] == "9.9.1", es
assert es[0]["baseline"] == "provided" and es[0]["label"] == "verified" and es[0]["modified_loc"] == 6, es
assert es[0]["files_changed"] == 1 and es[0]["files_added"] == 1 and es[0]["files"] == 3 and es[0]["loc"] == 20, es
assert b["own_engine_modifications"] == {"loc": 6, "files": 2, "label": "verified",
                                         "method": "changed and added lines versus a pristine upstream copy"}, b["own_engine_modifications"]
assert b["own_loc_without_engine_modifications"] == 4 and b["own_loc"] == 10 and b["loc_total_tree"] == 24, b
assert b["excluded"]["engine_source"] == {"files": 3, "loc": 14} and b["removed_loc_total"] == 14 and b["reconciles"] is True, b
assert "engine_source" in b["excluded"] and b["label"] == "verified", "untouched engine source stays excluded"
hb = load("o-eng-hist")["own_code"]
eh = hb["engine_sources"][0]
assert eh["baseline"] == "history" and eh["label"] == "estimated" and eh["modified_loc"] == 6 and eh["files_touched"] == 2, eh
assert eh["import_commits"] == 1 and eh["studio_commits"] == 1 and hb["own_loc"] == 10 and hb["label"] == "estimated", hb
assert hb["own_engine_modifications"]["label"] == "estimated" and hb["reconciles"] is True
tb = load("o-eng-tag")["own_code"]["engine_sources"][0]
assert tb["baseline"] == "upstream_tag" and tb["label"] == "verified" and tb["modified_loc"] == 6, tb
ids = [l for l in (w / "o-eng-base/own_files.sha256.txt").read_text().splitlines() if l and not l.startswith("#")]
assert sorted(int(l.split()[1]) for l in ids) == [3, 3, 4], ids   # Game.cpp 4, Core.cpp 3 changed lines, Studio.cpp 3
row = list(csv.DictReader(open(w / "o-eng-base/summary_row.csv")))[0]
assert row["loc_total_tree"] == "24" and row["own_loc"] == "10" and row["own_engine_modifications"] == "6" and row["own_loc_removed"] == "14"
er = (w / "o-eng-base/report.md").read_text()
assert "- Two LOC figures: **24** lines in the whole tree" in er and "**10** own lines" in er and "| unreal engine | Engine | 9.9.1 |" in er
pv = (w / "o-eng-base/.private/settling.md").read_text()
assert "Engine folders" in pv and "ue-base" in pv, "the baseline path stays in the private list"
assert "ue-base" not in json.dumps(load("o-eng-base")) and "ue-base" not in er
# Cocos: lowercase caches and build output are not own code, nor are bundled engine copies
c = load("o-cocos")["own_code"]
assert c["cocos_projects"] == 1 and c["own_loc"] == 6 and c["own_files"] == 1, c
assert c["excluded"]["build_output_or_cache"] == {"files": 4, "loc": 80}, c["excluded"]
assert c["excluded"]["engine_source"] == {"files": 3, "loc": 58}, c["excluded"]
assert c["loc_total_tree"] == 144 and c["reconciles"] is True, c
kinds = sorted((e["kind"], e["folder"], e["upstream_version"]) for e in c["engine_sources"])
assert kinds == [("cocos_engine", "engine", "2.4.11"), ("cocos_native", "native", "2.4.11")], kinds
assert all(e["modified_loc"] == 0 for e in c["engine_sources"])
print("selftest: AI check, pace flags, buckets, --ai-from, engine baseline and Cocos caches OK")
PYEOF

# 0.8.1: sync, every branch, the right branch, the studio's own remote, cherry-picks once, the cache, the boundary.
X="$WORK/x"; mkdir -p "$X"
mc() { "$PY" "$M" "$@" --no-dream >/dev/null 2>&1; }
# A remote whose default is master; an orphan, README-only main; console and mobile ports; a single-branch clone of main.
R="$X/remote-src"; mkdir -p "$R" && cd "$R" && git init -q -b master
for i in $(seq 1 12); do printf "def f$i():\n    return $i\n" > "m$i.py"; commit_as "2023-0$(( (i % 9) + 1 ))-02T10:00:00Z" "Dev One" "one@example.com" "game step $i"; done
git checkout -q -b console && for i in 1 2 3; do printf "def c$i():\n    return $i * 2\n    # port\n" > "port$i.py"; commit_as "2024-01-0${i}T10:00:00Z" "Dev Two" "two@example.com" "port $i"; done
git checkout -q master && git checkout -q -b mobile && for i in 1 2; do printf "def mob$i():\n    return $i * 3\n" > "mob$i.py"; commit_as "2024-02-0${i}T10:00:00Z" "Dev Two" "two@example.com" "handheld $i"; done
git checkout -q --orphan main && git rm -rqf . && printf '# readme\n' > README.md && commit_as "2025-03-01T10:00:00Z" "Dev One" "one@example.com" "empty main"
git checkout -q master
git clone -q --single-branch --branch main "file://$R" "$X/clone-main"
cd "$R" && printf "def late():\n    return 0\n" > late.py && commit_as "2024-05-01T10:00:00Z" "Dev One" "one@example.com" "late master commit"
cd "$WORK"
mc "$X/clone-main" --out "$X/o-sync" --mode simple
mc "$X/clone-main" --out "$X/o-nosync-head" --mode simple --no-sync --ref head --tree head
cd "$R" && printf "def later():\n    return 1\n" > later.py && commit_as "2024-06-01T10:00:00Z" "Dev One" "one@example.com" "later" \
  && printf "def last():\n    return 2\n" > last.py && commit_as "2024-07-01T10:00:00Z" "Dev One" "one@example.com" "last" \
  && git branch -q -D mobile && cd "$WORK"
mc "$X/clone-main" --out "$X/o-sync" --mode simple                      # same output folder, no --force
# README-only default branch, a full master and a long orphan docs branch
D="$X/docs-remote"; mkdir -p "$D" && cd "$D" && git init -q -b main && printf '# x\n' > README.md && commit_as "2022-01-01T10:00:00Z" "Dev One" "one@example.com" "readme"
git checkout -q --orphan master && git rm -rqf . && for i in 1 2 3 4; do printf "def g$i(a):\n    if a:\n        return a + $i\n    return $i\n" > "g$i.py"; commit_as "2022-02-0${i}T10:00:00Z" "Dev One" "one@example.com" "g $i"; done
git checkout -q --orphan docs && git rm -rqf . && for i in 1 2 3 4 5 6 7; do printf "# page $i\n" > "p$i.md"; commit_as "2022-03-0${i}T10:00:00Z" "Dev One" "one@example.com" "doc $i"; done
printf 'x = 1\n' > tool.py && commit_as "2022-03-09T10:00:00Z" "Dev One" "one@example.com" "doc tool"
git checkout -q main && git clone -q "file://$D" "$X/docs-clone" && cd "$WORK"
mc "$X/docs-clone" --out "$X/o-docs" --mode simple
# A studio fork with an engine's upstream remote fetched next to origin
U="$X/upstream"; mkdir -p "$U" && cd "$U" && git init -q -b main && printf 'int core(void) { return 1; }\n' > core.c && commit_as "2021-01-01T10:00:00Z" "Up One" "up1@example.org" "core"
git clone -q "file://$U" "$X/origin-fork" && cd "$X/origin-fork" && printf 'int game(void) { return 2; }\n' > game.c && commit_as "2022-01-01T10:00:00Z" "Dev One" "one@example.com" "game"
cd "$U" && for i in $(seq 1 12); do printf "int u$i(void) { return $i; }\n" > "u$i.c"; commit_as "2023-01-1${i: -1}T10:00:00Z" "Up $i" "up$i@example.org" "upstream $i"; done
git clone -q "file://$X/origin-fork" "$X/studio" && cd "$X/studio" && git remote add upstream "file://$U" && git fetch -q upstream && cd "$WORK"
mc "$X/studio" --out "$X/o-up" --mode simple
mc "$X/studio" --out "$X/o-upx" --mode simple --exclude-remote upstream
mc "$X/studio" --out "$X/o-up2" --mode simple --remote upstream
# Nine same-day changes cherry-picked to two platform branches
CP="$X/picks"; mkdir -p "$CP" && cd "$CP" && git init -q -b main && printf 'def base():\n    return 0\n' > base.py && commit_as "2024-12-01T10:00:00Z" "Dev One" "one@example.com" "base"
git checkout -q -b xbox && git checkout -q -b ps && git checkout -q main
for i in $(seq 1 9); do printf "def fix$i():\n    return $i\n" > "fix$i.py"; commit_as "2025-03-01T1${i}:00:00Z" "Dev One" "one@example.com" "fix $i"; done
for br in xbox ps; do git checkout -q $br; for c in $(git rev-list --reverse main~9..main); do GIT_COMMITTER_DATE="2025-03-0$([ $br = xbox ] && echo 2 || echo 3)T10:00:00Z" git -c user.name="Dev One" -c user.email=one@example.com cherry-pick $c >/dev/null; done; done
git checkout -q main && cd "$WORK"
mc "$CP" --out "$X/o-picks" --mode simple
# Detached checkout with two local commits, a backdated commit, and a stale temporary worktree from a killed run
DH="$X/detached"; git clone -q "file://$CP" "$DH" && cd "$DH" && git checkout -q --detach && printf 'def d1():\n    return 1\n' > d1.py && commit_as "2025-04-01T10:00:00Z" "Dev One" "one@example.com" "d1" \
  && printf 'def d2():\n    return 2\n' > d2.py && commit_as "2025-04-02T10:00:00Z" "Dev One" "one@example.com" "d2"
git add -A && GIT_AUTHOR_DATE="2019-01-01T10:00:00Z" GIT_COMMITTER_DATE="2025-04-03T10:00:00Z" git -c user.name="Dev One" -c user.email=one@example.com commit -q --allow-empty -m "backdated"
mkdir -p "$X/o-det/.state" && git -C "$DH" worktree add -q --detach "$X/o-det/.state/wt-deadbeef" HEAD~1 && cd "$WORK"
mc "$DH" --out "$X/o-det" --mode simple
# Worktree that cannot be created: falls back with a status reason
mkdir -p "$X/o-wtfail/.state" && touch "$X/o-wtfail/.state/wt-$(git -C "$R" rev-parse master | cut -c1-8)"
mc "$X/clone-main" --out "$X/o-wtfail" --mode simple
# A subfolder of a clone that is behind; a bare clone; a Unity version with junk after it
git clone -q "file://$R" "$X/sub-clone" && git -C "$X/sub-clone" reset -q --hard HEAD~2 && mkdir -p "$X/sub-clone/tools" && printf 'x = 1\n' > "$X/sub-clone/tools/t.py"
mc "$X/sub-clone/tools" --out "$X/o-sub" --mode simple --tree head
git clone -q --bare "file://$R" "$X/bare.git"
mc "$X/bare.git" --out "$X/o-bare" --mode simple
UN="$X/unity"; mkdir -p "$UN/Assets" "$UN/ProjectSettings" && cd "$UN" && git init -q -b main && printf 'm_EditorVersion: 2021.3.4f1_x@evil.example\n' > ProjectSettings/ProjectVersion.txt \
  && printf 'class A {}\n' > Assets/A.cs && commit_as "2022-01-01T10:00:00Z" "Dev One" "one@example.com" "unity" && cd "$WORK"
mc "$UN" --out "$X/o-unity" --mode simple
# Census hand-edited after add_census, a folder name that is a token, a tag that is an email
mkdir -p "$X/o-census" && "$PY" - "$WORK/full/census.json" "$X/o-census/census.json" <<'CEOF'
import json, sys
c = json.load(open(sys.argv[1]))
c["summary"] = "Boss logic lives in Assets/Scripts/Boss.cs on branch release/xbox"
c["themes"] = ["AKIAABCDEFGHIJKLMNOP leaked", "Handles input and saving across scenes"]
c["ideas"] = [{"kind": "net_new", "text": "Ask J. Roe about ghp_abcdefghijklmnopqrstuvwxyz0123456789"}]
c["what_could_not_be_assessed"] = ["see C:\\Users\\dev\\notes for the rest"]
json.dump(c, open(sys.argv[2], "w"))
CEOF
TOK="$X/ghp_abcdefghijklmnopqrstuvwxyz0123456789"; git clone -q "file://$CP" "$TOK"
"$PY" "$M" "$TOK" --out "$X/o-census" --no-dream --build detect --blame-seconds 0 >/dev/null 2>&1 || true
set +e; "$PY" "$M" "$CP" --out "$X/o-badtag" --mode simple --tag "owner:dev@example.com" >/dev/null 2>&1; BADTAG=$?; set -e
UPX="$(printf '%s' "$X/clone-main" | tr 'a-z' 'A-Z')"
if [ -d "$UPX" ]; then mc "$UPX" --out "$X/o-case" --mode simple; fi   # case-insensitive disks: another spelling is not a subfolder
"$PY" - "$X" "$BADTAG" <<'PYEOF2'
import json, sys, pathlib, subprocess
x = pathlib.Path(sys.argv[1])
L = lambda o: json.loads((x / o / "measure.json").read_text())
d = L("o-sync")
assert d["tool_version"] == "0.8.5"
s, b, r = d["sync"], d["branches"], d["history_ref"]
assert s["status"] == "fetched" and s["remotes_counted"] == 1 and s["commits_fetched"] == 2, ("re-run fetched the 2 new commits", s)
assert d["git"]["commits"] == 12 + 3 + 3 + 2 + 1, ("cache recomputed after the sync; the deleted mobile branch is kept (no prune)", d["git"]["commits"])
assert b["measured_branch_reason"] == "remote_default" and b["tree_measured_on"] == "measured_branch_worktree", b
assert b["measured_branch_commits"] == 15 and d["tree"]["source_files"] == 15, (b, d["tree"]["source_files"])
assert b["commits_only_on_other_branches"] == 3 + 2 + 1 and b["source_lines_added_on_other_branches"] == 9 + 4, b
assert r["policy"] == "all" and r["measured"] == "all_refs" and r["duplicate_patch_commits"] == 0, r
wt = subprocess.run(["git", "-C", str(x / "clone-main"), "worktree", "list"], capture_output=True, text=True).stdout
assert len(wt.strip().splitlines()) == 1, ("temporary worktree removed", wt)
assert subprocess.run(["git", "-C", str(x / "clone-main"), "rev-parse", "--abbrev-ref", "HEAD"], capture_output=True, text=True).stdout.strip() == "main"
n = L("o-nosync-head")
assert n["sync"]["status"] == "skipped" and n["history_ref"]["measured"] == "head" and n["git"]["commits"] == 1, n["sync"]
dc = L("o-docs")["branches"]
assert dc["measured_branch_reason"].startswith("largest_source_tree") and L("o-docs")["tree"]["source_files"] == 4, dc
up, up2 = L("o-up"), L("o-up2")
assert up["sync"]["remotes_not_counted"] == 1 and up["git"]["commits"] == 2 and up["sync"]["other_remotes_extra_commits"] == 12, ("another remote is never subtracted by default", up["git"]["commits"], up["sync"])
upx = L("o-upx")
assert upx["git"]["commits"] == 1 and upx["people"]["merged_people"] == 1 and upx["sync"]["remotes_excluded"] == 1, ("--exclude-remote leaves an engine upstream's history out", upx["git"]["commits"])
assert up2["git"]["commits"] == 14, up2["git"]["commits"]
pk = L("o-picks")
assert pk["branches"]["duplicate_patches"]["duplicates"] == 18 and pk["git"]["commits"] == 10, (pk["branches"]["duplicate_patches"], pk["git"]["commits"])
assert pk["commit_buckets"]["ai_assisted"]["commits"] == 0 and pk["history_ref"]["commits_raw"] == 28, (pk["commit_buckets"]["ai_assisted"], pk["history_ref"])
assert pk["branches"]["source_lines_added_on_other_branches"] == 0, pk["branches"]
de = L("o-det")
assert de["git"]["commits"] == 10 + 3 and de["branches"]["measured_branch_reason"] == "checkout_ahead_of_remote_default", (de["git"]["commits"], de["branches"])
assert de["date_check"]["suspect_commits"] == 1 and de["labels"]["cutoffs.pre_2025"]["label"] == "estimated", de["date_check"]
assert not (x / "o-det/.state/wt-deadbeef").exists()
assert len(subprocess.run(["git", "-C", str(x / "detached"), "worktree", "list"], capture_output=True, text=True).stdout.strip().splitlines()) == 1
wf = L("o-wtfail")
assert "tree_not_primary" in wf["status_reasons"] and wf["branches"]["tree_measured_on"].startswith("checkout"), wf["status_reasons"]
if (x / "o-case/measure.json").exists():
    assert "inside a larger" not in L("o-case")["lanes"]["history"] and L("o-case")["git"]["commits"] == 21, L("o-case")["lanes"]
sb = L("o-sub")
assert sb["sync"]["status"] == "fetched" and sb["sync"]["commits_fetched"] == 0, sb["sync"]
ba = L("o-bare")
assert ba["tree"]["source_files"] == 15 and ba["branches"]["tree_measured_on"] == "measured_branch_worktree", (ba["tree"]["source_files"], ba["branches"])
assert L("o-unity")["build"]["engine_version"] == "2021.3.4f1", L("o-unity")["build"]["engine_version"]
c = L("o-census")
assert c["label"].startswith("repo-") and c["census"]["summary"] is None and c["census"]["revalidated_dropped"] >= 4, (c["label"], c["census"])
assert c["census"]["themes"] == ["Handles input and saving across scenes"] and c["census"]["ideas"] == [], c["census"]
assert c["census"]["what_could_not_be_assessed"] == [], c["census"]
assert sys.argv[2] == "2" and not (x / "o-badtag/measure.json").exists(), "a tag holding an email stops the run"
text = "".join((x / o / f).read_text() for o in ("o-sync", "o-up", "o-picks", "o-det", "o-census", "o-bare") for f in ("measure.json", "report.md"))
for leak in ("port1", "mob1", "master", "xbox", "Dev Two", "two@example.com", "handheld", "Up 3", "up3@example", "Boss",
             "AKIAABCDEFGHIJKLMNOP", "ghp_abc", "J. Roe", "Users", "evil"):
    assert leak not in text, leak
print("selftest: 0.8.1 sync, branch choice, own remote, cherry-picks, cache, worktrees, dates, bare, boundary OK")
PYEOF2

# 0.8.3: tweaked ports, the checkout's own remote, cutoff in the cache, --verify on another checkout, an old-dated tip,
# lowercase names, person-like tags, labels
TP="$X/tweaked"; mkdir -p "$TP" && cd "$TP" && git init -q -b main && printf 'def base():\n    return 0\n' > base.py && commit_as "2024-12-01T10:00:00Z" "Dev One" "one@example.com" "base"
git checkout -q -b xbox && git checkout -q -b ps && git checkout -q main
for i in $(seq 1 9); do printf "def fix$i():\n    a = 1\n    b = 2\n    c = 3\n    d = 4\n    return $i\n" > "fix$i.py"; commit_as "2025-03-01T1${i}:00:00Z" "Dev One" "one@example.com" "handle the input lag case $i"; done
for br in xbox ps; do git checkout -q $br; for i in $(seq 1 9); do printf "def fix$i():\n    a = 1\n    b = 2\n    c = 3\n    d = 4\n    return $i  # $br\n" > "fix$i.py"; commit_as "2025-03-0$([ $br = xbox ] && echo 2 || echo 3)T1${i}:00:00Z" "Dev One" "one@example.com" "handle the input lag case $i"; done; done
git checkout -q main && cd "$WORK"
mc "$TP" --out "$X/o-tweaked" --mode simple
# engine clone: origin is the engine's upstream, the checkout tracks the studio's remote
EU="$X/eng-up"; mkdir -p "$EU" && cd "$EU" && git init -q -b main && for i in $(seq 1 6); do printf "int e$i;\n" > "e$i.c"; commit_as "2021-0$i-01T10:00:00Z" "Eng $i" "eng$i@example.org" "engine $i"; done
git clone -q "file://$EU" "$X/eng-studio-src" && cd "$X/eng-studio-src" && printf 'int g;\n' > g.c && commit_as "2023-01-01T10:00:00Z" "Dev One" "one@example.com" "game" && cd "$WORK"
git clone -q "file://$EU" "$X/eng-clone" && cd "$X/eng-clone" && git remote add studio "file://$X/eng-studio-src" && git fetch -q studio && git checkout -q -b work --track studio/main && cd "$WORK"
mc "$X/eng-clone" --out "$X/o-eng" --exclude-remote origin
# the same output folder with another cutoff recomputes every date count
mc "$X/eng-clone" --out "$X/o-eng" --cutoff 2022-06-01 --exclude-remote origin
# --verify from a checkout that is not the measured branch
git clone -q "file://$R" "$X/ver-clone" && git -C "$X/ver-clone" checkout -q console
mc "$X/ver-clone" --out "$X/o-ver"
"$PY" "$M" "$X/ver-clone" --verify "$X/o-ver/measure.json" > "$X/ver.txt" 2>&1 || true
# an old-dated commit at the tip of the measured branch
OD="$X/olddate"; git clone -q "file://$CP" "$OD" && cd "$OD" && printf 'def late():\n    return 9\n' > late.py && git add -A && GIT_AUTHOR_DATE="2015-01-01T10:00:00Z" GIT_COMMITTER_DATE="2015-01-01T10:00:00Z" git -c user.name="Dev One" -c user.email=one@example.com commit -qm "old dated" && cd "$WORK"
mc "$OD" --out "$X/o-olddate" --mode simple --no-sync
mc "$TP" --out "$X/o-tag" --mode simple --tag "owner:Jane Roe" || true
GW="$X/gradle"; mkdir -p "$GW/app/src" && cd "$GW" && git init -q -b main && for i in $(seq 1 200); do echo "@rem line $i" >> gradlew.bat; echo "# line $i" >> gradlew; done \
  && printf 'fun main() {\n    println(1)\n}\n' > app/src/Main.kt && commit_as "2023-01-01T10:00:00Z" "Dev One" "one@example.com" "app" && cd "$WORK"
mc "$GW" --out "$X/o-gradle" --mode simple
"$PY" - "$X" "$M" <<'PYEOF3'
import json, sys, pathlib, importlib.util
x = pathlib.Path(sys.argv[1]); L = lambda o: json.loads((x / o / "measure.json").read_text())
spec = importlib.util.spec_from_file_location("m", sys.argv[2]); m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
tw = L("o-tweaked")
dp = tw["branches"]["duplicate_patches"]
assert dp["near_duplicates"] == 18 and tw["git"]["commits"] == 10, ("tweaked ports counted once", dp, tw["git"]["commits"])
assert tw["commit_buckets"]["ai_assisted"]["commits"] == 0, ("ports do not flip to AI by pace", tw["commit_buckets"]["ai_assisted"])
e = L("o-eng")
assert e["sync"]["remote_choice"] == "upstream_of_checkout" and e["git"]["commits"] == 1 and e["people"]["merged_people"] == 1, (e["sync"], e["git"]["commits"])
assert e["git"]["pre_cutoff_commits"] == 0 and e["cutoff"] == "2022-06-01", ("cutoff change recomputed, not cached", e["git"]["pre_cutoff_commits"])
v = (x / "ver.txt").read_text()
assert "verify: all stable figures match" in v, v
od = L("o-olddate")
assert od["branches"]["duplicate_patches"]["duplicates"] == 18 and od["git"]["commits"] == 11, (od["branches"]["duplicate_patches"], od["git"]["commits"])
assert not (x / "o-tag" / "measure.json").exists() or "Jane Roe" not in (x / "o-tag" / "measure.json").read_text()
assert m.person_like("the console port was led by jane and rahul") and m.person_like("lead artist rahul drew the menus")
assert not m.person_like("built by hand with the team") and not m.person_like("made by the studio for players")
assert m.text_problems("census.summary", "see https://example.com/x for the build", set())
assert m.text_problems("tags[0]", "owner:Jane Roe", set()) and not m.text_problems("tags[0]", "project:alpha", set())
assert tw["label"].startswith("repo-") and tw["label"] != "tweaked", tw["label"]
bd = L("o-det")
assert bd["cutoffs"]["pre_chatgpt"]["label"] == "estimated", ("suspect dates soften every date count", bd["cutoffs"])
gr = L("o-gradle")
assert next(iter(gr["tree"]["languages"])) == "Kotlin" and "Batch" not in gr["tree"]["languages"] and "Shell" not in gr["tree"]["languages"], gr["tree"]["languages"]
print("selftest: 0.8.3 tweaked ports, checkout's remote, cutoff cache, verify, old-dated tip, names, tags, labels, build wrappers OK")
PYEOF3
# 0.8.4: git-flow with recurring subjects stays distinct; other remotes never subtracted; name filters
GF="$X/gitflow"; mkdir -p "$GF" && cd "$GF" && git init -q -b main
for i in $(seq 1 20); do printf "def m$i():\n    return $i\n" > "m$i.py"; commit_as "2024-0$(( (i % 9) + 1 ))-05T10:00:00Z" "Dev One" "one@example.com" "main work item $i"; done
git checkout -q -b develop
SUBJ=("Update localization strings" "Address review comments" "Fix lint warnings" "Tune spawn rates" "Refactor input handling" "Polish menu layout" "Adjust camera easing" "Clean up physics step")
for i in $(seq 1 40); do printf "def d$i():\n    v = $i * 3\n    return v\n" > "d$i.py"; commit_as "2025-04-$(printf %02d $(( (i % 28) + 1 )))T1$(( i % 10 )):00:00Z" "Dev One" "one@example.com" "${SUBJ[$(( i % 8 ))]}"; done
git checkout -q main && cd "$WORK"
git clone -q "file://$GF" "$X/gf-clone" && git -C "$X/gf-clone" fetch -q origin develop:refs/remotes/origin/develop
mc "$X/gf-clone" --out "$X/o-gf" --mode simple --no-sync
for kind in backup fork oldhost; do
  git clone -q --mirror "file://$GF" "$X/rem-$kind.git"
  git clone -q "file://$GF" "$X/r-$kind" && git -C "$X/r-$kind" remote add $kind "file://$X/rem-$kind.git" && git -C "$X/r-$kind" fetch -q $kind
  mc "$X/r-$kind" --out "$X/o-r-$kind" --mode simple
done
"$PY" - "$X" "$M" <<'PYEOF4'
import json, sys, pathlib, importlib.util
x = pathlib.Path(sys.argv[1]); L = lambda o: json.loads((x / o / "measure.json").read_text())
spec = importlib.util.spec_from_file_location("m", sys.argv[2]); m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
gf = L("o-gf")
assert gf["git"]["commits"] == 60 and gf["branches"]["duplicate_patches"].get("near_duplicates", 0) == 0, ("recurring subjects on different files are distinct", gf["git"]["commits"], gf["branches"]["duplicate_patches"])
for kind in ("backup", "fork", "oldhost"):
    r = L(f"o-r-{kind}")
    assert r["git"]["commits"] == 60, (f"a {kind} remote never subtracts the studio's own history", r["git"]["commits"])
ordinary = ["Physics and rendering code share one scheduler across the frame",
            "The lead programmer path through the build is documented in the wiki",
            "Jobs run by jenkins rebuild the client every night",
            "Saves are written by the game in a compact binary format",
            "Matchmaking and lobby code live in one service",
            "Levels are made by hand and checked by automated tests",
            "Credits screen lists the studio and its tools",
            "Audio and animation work share one event system",
            "The engine fixed timestep keeps physics deterministic",
            "Thanks to caching the shader warmup is short"]
bad = [t for t in ordinary if m.person_like(t, set())]
assert not bad, ("ordinary sentences are not names", bad)
for t in ("jane fixed the netcode and rahul rewrote the lobby", "credit: rahul mehta", "the console port was led by jane and rahul",
          "lead artist rahul drew the menus", "priya's branch holds the port"):
    assert m.person_like(t, set()), t
assert m.text_problems("tags[0]", "owner:jane roe", set()) and m.text_problems("tags[0]", "owner:Jane Roe", set())
for t in ("engine:Unreal Engine", "genre:Tower Defense", "project:Star Fall", "platform:PlayStation"):
    assert not m.text_problems("tags[0]", t, set()), t
deny = {"will page", "mark stone", "will@example.com"}
toks = m.name_tokens(deny)
for t in ("Players page through the inventory and will mark favourites", "A save mark is written at each stone checkpoint"):
    assert not m.text_problems("census.summary", t, deny) and not m.person_like(t, toks), t
assert m.text_problems("census.summary", "Most of the netcode came from will page early on", deny)
print("selftest: 0.8.4 git-flow subjects, other remotes, name filters OK")
PYEOF4
# a console that cannot print every character (cp1252 or ascii on Windows) never crashes a run
# 0.8.5: ports edited by more than a line on the same day are another branch line (no high-pace day); an engine fork
# without --exclude-remote is flagged; an unknown --exclude-remote name is refused
P4="$X/ports4"; mkdir -p "$P4" && cd "$P4" && git init -q -b main && printf 'def base():\n    return 0\n' > base.py && commit_as "2024-12-01T10:00:00Z" "Dev One" "one@example.com" "base"
git checkout -q -b xbox && git checkout -q -b ps && git checkout -q main
for i in $(seq 1 9); do printf "def fix$i():\n    a = 1\n    b = 2\n    return $i\n" > "fix$i.py"; commit_as "2025-03-01T1${i}:00:00Z" "Dev One" "one@example.com" "handle case $i"; done
for br in xbox ps; do git checkout -q $br; for i in $(seq 1 9); do printf "def fix$i():\n    x = 10  # $br\n    y = 20  # $br\n    z = 30\n    w = 40\n    return $i\n" > "fix$i.py"; commit_as "2025-03-01T1${i}:30:00Z" "Dev One" "one@example.com" "handle case $i"; done; done
git checkout -q main && cd "$WORK"
mc "$P4" --out "$X/o-ports4" --mode simple
EU="$X/eng-up"; mkdir -p "$EU" && cd "$EU" && git init -q -b main
for i in $(seq 1 12); do printf "int e$i(void) { return $i; }\n" > "e$i.c"; commit_as "2021-0$(( (i % 9) + 1 ))-05T10:00:00Z" "Eng $i" "eng$i@example.org" "engine $i"; done
git clone -q --bare "file://$EU" "$X/eng-studio.git" && git clone -q "file://$X/eng-studio.git" "$X/eng-work" && cd "$X/eng-work"
for i in 1 2; do printf "int g$i(void) { return $i; }\n" > "g$i.c"; commit_as "2024-05-0${i}T10:00:00Z" "Dev One" "one@example.com" "game $i"; done
git push -q origin main && git remote add upstream "file://$EU" && git fetch -q upstream && cd "$WORK"
mc "$X/eng-work" --out "$X/o-engflag" --mode simple
rc=0; "$PY" "$M" "$X/eng-work" --out "$X/o-engbad" --mode simple --exclude-remote upstrem --no-dream >/dev/null 2>&1 || rc=$?
[ $rc -eq 2 ] || { echo "FAIL - an unknown --exclude-remote name must be refused"; exit 1; }
BK="$X/backup"; git clone -q "file://$X/eng-studio.git" "$BK" && cd "$BK" && git remote add backup "file://$X/eng-studio.git" && git fetch -q backup && cd "$WORK"
mc "$BK" --out "$X/o-backup" --mode simple
MEASURE_CODE_NEAR_DUP_SECONDS=0 "$PY" "$M" "$TP" --out "$X/o-budget" --mode simple --no-dream >/dev/null 2>&1
"$PY" - "$X" "$M" <<'PYEOF2'
import json, sys, pathlib
x = pathlib.Path(sys.argv[1])
L = lambda p: json.loads((x / p / "measure.json").read_text())
p4 = L("o-ports4")
ai = p4["ai_check"]
assert p4["git"]["commits"] == 28 and ai["high_pace_commits"] == 0 and p4["commit_buckets"]["ai_assisted"]["commits"] == 0, ("edited same-day ports are other branch lines, not a high-pace day", p4["git"]["commits"], ai.get("high_pace_commits"))
assert ai["pace"]["branch_lines"] >= 3, ai["pace"]
ef = L("o-engflag")
assert "uncounted_remote_shares_history" in ef["status_reasons"], ef["status_reasons"]
assert "exclude-remote" in (x / "o-engflag" / "report.md").read_text()
bk = L("o-backup")
assert "uncounted_remote_shares_history" not in bk["status_reasons"], ("a backup mirror is not an engine fork", bk["status_reasons"])
import importlib.util
spec = importlib.util.spec_from_file_location("m", str(pathlib.Path(sys.argv[2]))); m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
for t in ("Meshes exported by maya are cleaned up", "The dev added hot reload to the editor", "Mark fixed points on the spline",
          "Physics and rendering code share one scheduler", "Jobs run by jenkins nightly"):
    assert not m.person_like(t), t
for t in ("credit: olga petrova", "written by priyanka", "jane fixed the netcode and rahul rewrote the lobby"):
    assert m.person_like(t), t
for tag in ("tool:Maya Pipeline", "engine:Unreal Engine", "genre:Tower Defense", "project:Star Fall"):
    assert not m.text_problems("tags[0]", tag, set(), check_names=False), tag
for tag in ("client:Jane Roe", "by:wei zhang", "owner:jane roe"):
    assert m.text_problems("tags[0]", tag, set(), check_names=False), tag
bud = L("o-budget")["branches"]["duplicate_patches"]
assert bud["near_duplicate_budget_hit"] is True and bud["status"] == "checked_partial", bud
print("selftest: 0.8.5 branch-line pace, engine-fork hint, unknown --exclude-remote OK")
PYEOF2
PYTHONIOENCODING=ascii "$PY" "$M" "$GF" --out "$X/o-ascii" --mode simple --no-sync --tag "genre:café arena" --review >/dev/null
test -s "$X/o-ascii/report.md"
echo "selftest: ascii console OK"
PY="$PY" bash "$HERE/tests/drift_selftest.sh"
echo "selftest: passed"
