#!/usr/bin/env python3
"""drift_check: is an earlier measure-code result still right, or does the repo need a re-run?

A fast check for repos already measured with an older measure-code (before 0.8.1). It brings the copy up to date with
its own remote (the same rules as measure-code: the counted remote only, no prompts, nothing pruned, the checkout never
touched), counts branches and commits across every branch, works out which branch measure-code 0.8.1 would measure,
and compares all of that with the previous measure.json. Verdict: ok_keep (the old result stands) or rerun (with
reasons from a closed list), or check_failed when the remote could not be reached.

Counts only: no branch names, paths, authors or messages are written. Standard library only, Python 3.9+.

    drift_check.py <repo> --previous <out>/code/<label>/measure.json [--commit-salt-file <salt>]
    drift_check.py --url <git url> --previous <measure.json> [--commit-salt-file <salt>]   # no local copy
    drift_check.py --table <studio out folder>       # drift-table.md and drift-table.csv from every drift.json
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import hashlib
import io
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import measure_code as mc  # noqa: E402  (same folder; reuses its git, sync and branch rules)

TOOL = "drift_check"
VERSION = mc.VERSION
SCHEMA = "october.drift/v1"
REASONS = (
    "commits_missing",                # every branch together holds clearly more commits than the old result counted
    "remote_had_unpulled_commits",    # the local copy was behind its remote, and those commits were not in the old count
    "tree_on_other_branch",           # lines were measured on a branch other than the one 0.8.1 picks, which holds more
    "tree_behind",                    # the measured branch has moved on by a material amount of source since
    "other_branch_work_unmeasured",   # branches with work of their own that the old count left out
    "previous_shallow",               # the old run was on a shallow clone: no history figures
    "previous_no_history",            # the old run found no commits, or no git
    "previous_sync_failed",           # the old run could not reach its remote
    "previous_commit_not_found",      # the commit the old run measured is no longer in the history (rewritten)
    "previous_unreadable",            # the previous measure.json is missing or not a measure-code result
    "previous_unverifiable",          # its payload digest does not match, or it has no commit fingerprint: edited or incomplete
    "previous_older_multi_branch",    # made before 0.8.4 on a repo with several branches or remotes: ports, near-copies or
                                      # other remotes' history may have been counted wrongly
                                      # twice and could flip commits to AI-assisted, which only a re-run corrects
    "branch_choice_uncertain",        # URL mode could not size the branches, so the measured branch is not certain
)
FAIL_REASONS = ("sync_failed", "clone_failed", "no_commits_now", "not_synced")
GAP_SHARE, GAP_MIN, GAP_MIN_SMALL, SMALL_REPO = 0.02, 10, 5, 100
TREE_SHARE, TREE_MIN, TREE_SHARE_MIN = 0.02, 500, 50


def now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def file_sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def ver_tuple(v) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", str(v or "0"))[:3])


def read_ids(path: Path) -> tuple:
    """(salt fingerprint, set of ids) from a commits.sha256.txt."""
    fp, ids = None, set()
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.startswith("# salt-fingerprint:"):
                fp = line.split(":", 1)[1].strip()
            elif line and not line.startswith("#"):
                ids.add(line.split()[0])
    except OSError:
        return None, None
    return fp, ids


def git(repo: Path, *a, timeout: int = 3600) -> str:
    return mc.git(repo, *a, timeout=timeout)


def source_files_only(repo: Path, sha: str) -> tuple:
    """Source file count without reading blob sizes (for blob-less clones): (files, files) so the ranking still works."""
    n = 0
    try:
        raw = git(repo, "ls-tree", "-r", "-z", "--name-only", sha)
    except RuntimeError:
        return 0, 0
    for path in raw.split("\0"):
        if path and Path(path).suffix.lower() in mc.LANG_BY_EXT and not mc.vendor_kind(path) and not mc.is_test_path(path):
            n += 1
    return n, n


def tips_of(repo: Path, patterns: list, head_sha, sizes: bool) -> list:
    try:
        raw = git(repo, "for-each-ref", "--format=%(objectname) %(objecttype) %(refname)", *patterns)
    except RuntimeError:
        raw = ""
    order = [head_sha] if head_sha else []
    for line in raw.splitlines():
        sha, typ, name = (line.split(" ", 2) + ["", ""])[:3]
        if typ == "commit" and not name.endswith("/HEAD") and sha not in order:
            order.append(sha)
    tips = []
    for sha in order[:200]:
        try:
            n = int(git(repo, "rev-list", "--count", sha).strip() or 0)
        except RuntimeError:
            n = 0
        sf, sb = mc.source_size(repo, sha) if sizes else source_files_only(repo, sha)
        tips.append({"sha": sha, "commits": n, "source_files": sf, "source_bytes": sb})
    return tips


def is_ancestor(repo: Path, a: str, b: str) -> bool:
    try:
        git(repo, "merge-base", "--is-ancestor", a, b)
        return True
    except RuntimeError:
        return False


SOURCE_GLOBS = None


def added_source_lines(repo: Path, old: str, new: str) -> int | None:
    """Source lines added from the old measured commit to the branch 0.8.1 picks (third-party, generated, tests out).
    Only source files are diffed, so a blob-less clone fetches just those."""
    global SOURCE_GLOBS
    if SOURCE_GLOBS is None:
        SOURCE_GLOBS = [f"*{e}" for e in sorted(mc.LANG_BY_EXT)]
    try:
        raw = git(repo, "diff", "--numstat", "--no-renames", old, new, "--", *SOURCE_GLOBS, timeout=1800)
    except RuntimeError:
        return None
    total = 0
    for line in raw.splitlines():
        a, _, rest = line.partition("\t")
        path = rest.partition("\t")[2]
        if a.isdigit() and not mc.vendor_kind(path) and not mc.is_test_path(path):
            total += int(a)
    return total


def check(repo: Path | None, url: str | None, prev_path: Path, salt_file: Path | None, extra_remotes: list,
          no_sync: bool, exclude: list | tuple = ()) -> dict:
    res = {"schema": SCHEMA, "tool": TOOL, "tool_version": VERSION, "checked_at": now(), "mode": "url" if url else "local",
           "verdict": None, "reasons": [], "label": None, "sync_status": None,
           "previous": {"file_sha256": None, "payload_digest": None, "payload_verified": None, "tool_version": None, "commits": None,
                        "history_policy": None, "status": None, "source_files": None, "code_lines": None},
           "now": {"branches": None, "commits_all_branches": None, "commits_default_branch": None,
                   "commits_fetched": None, "missing_from_previous": None, "missing_label": None,
                   "missing_on_other_branches": None, "branches_with_own_work": None, "primary_reason": None,
                   "previous_tree_commit": None, "source_lines_added_since_previous_tree": None,
                   "branch_sizes": None,
                   "commit_dedupe": "not_run: raw counts (cherry-picked copies counted on each branch)"}}
    prev = None
    try:
        prev = json.loads(prev_path.read_text(encoding="utf-8"))
        assert prev.get("kind") == "code"
        res["previous"]["file_sha256"] = file_sha(prev_path)
    except (OSError, ValueError, AssertionError):
        res["verdict"], res["reasons"] = "rerun", ["previous_unreadable"]
        return res
    pv = res["previous"]
    g = prev.get("git") or {}
    pdig = (prev.get("provenance") or {}).get("payload_digest")
    try:
        pver = bool(pdig) and pdig == mc.payload_digest(prev)
    except Exception:  # noqa: BLE001  (a malformed file is simply unverifiable)
        pver = False
    pv.update(payload_digest=pdig, payload_verified=pver, tool_version=prev.get("tool_version"),
              commits=g.get("commits"), history_policy=(prev.get("history_ref") or {}).get("measured"),
              status=prev.get("status"), source_files=(prev.get("tree") or {}).get("source_files"),
              code_lines=(prev.get("tree") or {}).get("code_lines_total"))
    res["label"] = prev.get("label")
    reasons = []
    if not pver or not (prev.get("provenance") or {}).get("head_commit_fingerprint") and (g.get("commits") or 0):
        reasons.append("previous_unverifiable")
    preasons = prev.get("status_reasons") or []
    if g.get("history_shallow") or "shallow_clone" in preasons:
        reasons.append("previous_shallow")
    if "no_commits" in preasons or "not_a_git_repository" in preasons or not g.get("commits"):
        reasons.append("previous_no_history")
    if "sync_failed" in preasons or (prev.get("sync") or {}).get("status") in ("failed", "partly_fetched"):
        reasons.append("previous_sync_failed")

    tmp = None
    try:
        if url:
            tmp = Path(tempfile.mkdtemp(prefix="drift-"))
            repo = tmp / "r.git"
            try:
                subprocess.run(["git", *mc.NET_OPTS, "clone", "--bare", "--filter=blob:none", "--quiet", url, str(repo)],
                               capture_output=True, check=True, env=mc.net_env(), timeout=mc.NET_TIMEOUT)
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
                res["verdict"], res["reasons"] = "check_failed", ["clone_failed"]
                return res
            res["sync_status"] = "fetched"  # a fresh clone of the remote
            union = ["--branches", "--tags"]
            patterns = ["refs/heads"]
            head_sha = None
            try:
                default_sha = git(repo, "rev-parse", "--verify", "-q", "HEAD^{commit}").strip()
            except RuntimeError:
                default_sha = None
            res["now"]["commits_fetched"] = None
            sizes = blob_sizes_available(repo)
        else:
            repo = repo.resolve()
            counted, remotes, _why = mc.counted_remotes(repo, [r for r in extra_remotes if r not in exclude])
            counted = [r for r in counted if r not in exclude] or counted
            sy = mc.sync_repo(repo, not no_sync, counted, remotes)
            res["sync_status"] = sy["status"]
            res["now"]["commits_fetched"] = sy.get("commits_fetched")
            if sy["status"] in ("failed", "partly_fetched"):
                res["verdict"], res["reasons"] = "check_failed", ["sync_failed"]
                return res
            if sy["status"] == "skipped":  # --no-sync: the remote may hold more, so nothing can be kept
                res["verdict"], res["reasons"] = "check_failed", ["not_synced"]
                return res
            try:
                head_sha = git(repo, "rev-parse", "--verify", "-q", "HEAD^{commit}").strip()
            except RuntimeError:
                head_sha = None
            union = mc.union_revs(head_sha, counted, remotes, repo, exclude)
            patterns = ["refs/heads"] + [f"refs/remotes/{r}" for r in counted]
            default_sha = sy.get("_default")
            sizes = not is_partial(repo)
        try:
            total = int(git(repo, "rev-list", "--count", *union).strip() or 0)
        except RuntimeError:
            total = 0
        n = res["now"]
        n["commits_all_branches"] = total
        if not total:
            if "previous_no_history" in reasons and not (g.get("commits") or 0):
                res["verdict"], res["reasons"] = "ok_keep", []  # empty then, empty now
            else:
                res["verdict"], res["reasons"] = "check_failed", ["no_commits_now"]
            return res
        tips = tips_of(repo, patterns, head_sha, sizes)
        n["branches"] = len(tips)
        n["branch_sizes"] = "bytes" if sizes else "file_counts"
        if default_sha:
            n["commits_default_branch"] = next((t["commits"] for t in tips if t["sha"] == default_sha), None)
        primary, why = mc.pick_primary(tips, default_sha, head_sha, lambda a, b: is_ancestor(repo, a, b))
        n["primary_reason"] = why.split(" (")[0]

        # which commit did the old run measure files on? (its fingerprint is a hash of the commit id)
        old_fp = (prev.get("provenance") or {}).get("head_commit_fingerprint")
        shas = [x for x in git(repo, "rev-list", *union).split() if x]
        old_tree = None
        if old_fp:
            old_tree = next((s for s in shas if mc.h("head:" + s, 32) == old_fp), None)

        # commits the old result left out: exact with the studio's salt, otherwise from the counts
        old_count = g.get("commits") or 0
        missing = missing_other = None
        salt = None
        if salt_file and salt_file.is_file():
            salt = salt_file.read_text(encoding="utf-8").strip() or None
        ids_path = prev_path.parent / "commits.sha256.txt"
        fp, old_ids = read_ids(ids_path) if ids_path.exists() else (None, None)
        if salt and old_ids is not None and fp == mc.salt_fingerprint(salt):
            on_primary = set(git(repo, "rev-list", primary).split()) if primary else set()
            miss = [s for s in shas if mc.id_hash(salt, "commit", s) not in old_ids]
            missing, missing_other = len(miss), sum(1 for s in miss if s not in on_primary)
            n["missing_label"] = "verified"
        else:
            missing = max(0, total - old_count)
            n["missing_label"] = "estimated"
        n["missing_from_previous"] = missing
        n["missing_on_other_branches"] = missing_other

        gap = missing if n["missing_label"] == "verified" else max(0, total - old_count)
        if gap >= GAP_MIN or (old_count < SMALL_REPO and gap >= GAP_MIN_SMALL) or (gap >= 2 and gap >= GAP_SHARE * max(old_count, 1)):
            reasons.append("commits_missing")
        pdp = ((prev.get("branches") or {}).get("duplicate_patches") or {}) if isinstance(prev, dict) else {}
        psy = (prev.get("sync") or {}) if isinstance(prev, dict) else {}
        if ver_tuple(pv["tool_version"]) < (0, 8, 4) and (len(tips) > 1 or (pdp.get("near_duplicates") or 0) > 0
                                                          or (psy.get("remotes_not_counted") or 0) > 0):
            reasons.append("previous_older_multi_branch")
        if not sizes and n["primary_reason"].startswith("largest_source_tree"):
            reasons.append("branch_choice_uncertain")
        if (n["commits_fetched"] or 0) > 0 and (missing or 0) > 0:
            reasons.append("remote_had_unpulled_commits")
        others = [t for t in tips if t["sha"] != primary and not is_ancestor(repo, t["sha"], primary)]
        n["branches_with_own_work"] = len(others)
        if others and ((missing_other or 0) > 0 if missing_other is not None
                       else (pv["history_policy"] != "all_refs" and total > old_count)):
            reasons.append("other_branch_work_unmeasured")
        if old_fp and not old_tree and "previous_no_history" not in reasons:
            reasons.append("previous_commit_not_found")
        elif old_tree:
            n["previous_tree_commit"] = ("same_as_primary" if old_tree == primary else
                                         "behind_primary" if is_ancestor(repo, old_tree, primary) else "other_branch")
            if old_tree != primary:
                added = added_source_lines(repo, old_tree, primary)
                n["source_lines_added_since_previous_tree"] = added
                base = pv["code_lines"] or 0
                material = added is not None and added > 0 and (added >= TREE_MIN or base == 0
                                                              or (added >= TREE_SHARE_MIN and added >= TREE_SHARE * base))
                if added is None or material:
                    reasons.append("tree_on_other_branch" if n["previous_tree_commit"] == "other_branch" else "tree_behind")
        res["reasons"] = [r for r in REASONS if r in reasons]
        res["verdict"] = "rerun" if res["reasons"] else "ok_keep"
        return res
    finally:
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)


def blob_sizes_available(repo: Path) -> bool:
    """Can a blob-less clone report sizes? `git ls-tree -l` asks the promisor remote for the missing objects in one
    batch; if that works on the default commit, sizes are used for the branch choice."""
    try:
        git(repo, "ls-tree", "-r", "-l", "HEAD", timeout=1800)
        return True
    except RuntimeError:
        return False


def is_partial(repo: Path) -> bool:
    """A blob-less or tree-less clone: blob sizes would be fetched one by one, so source files are counted instead."""
    try:
        return "true" in git(repo, "config", "--get-regexp", r"remote\..*\.promisor")
    except RuntimeError:
        return False


ALLOWED_STR = re.compile(r"^([0-9a-f]{8,64}|\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ|\d+(\.\d+){0,3}|[a-z][a-z0-9_.:/ ()-]{0,120})$")


def boundary(doc: dict) -> list:
    """Every string is an enum word, a version, a timestamp or a hex digest, except the label, which is copied from
    the previous measure.json (where it already passed measure-code's boundary)."""
    bad = []
    for path, v in mc.leaves(doc):
        if not isinstance(v, str) or path == "label":
            continue
        if not ALLOWED_STR.match(v) or "/" in v and path not in ("schema", "now.commit_dedupe"):
            bad.append(path)
    return bad


def write(doc: dict, out: Path) -> None:
    bad = boundary(doc)
    if bad:
        raise SystemExit("drift_check: output refused, unexpected text in " + ", ".join(bad))
    out.parent.mkdir(parents=True, exist_ok=True)
    mc.atomic_write(out, json.dumps(doc, indent=1, sort_keys=False) + "\n")


def table(folder: Path) -> int:
    rows = []
    for dj in sorted(folder.rglob("drift.json")):
        try:
            d = json.loads(dj.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if d.get("schema") != SCHEMA:
            continue
        mj = dj.parent / "measure.json"
        if mj.exists() and (d.get("previous") or {}).get("file_sha256") != file_sha(mj):
            continue  # the repo was measured again since this check: the old row no longer applies
        n, p = d.get("now") or {}, d.get("previous") or {}
        rows.append({"repo": d.get("label") or "repo", "verdict": d.get("verdict"),
                     "old_commits": p.get("commits"), "commits_all_branches": n.get("commits_all_branches"),
                     "missing_from_previous": n.get("missing_from_previous"), "missing_label": n.get("missing_label"),
                     "branches": n.get("branches"), "branches_with_own_work": n.get("branches_with_own_work"),
                     "previous_tree": n.get("previous_tree_commit"), "old_version": p.get("tool_version"),
                     "reasons": " ".join(d.get("reasons") or [])})
    if not rows:
        print("drift_check: no drift.json found under", folder)
        return 1
    cols = list(rows[0])
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=cols)
    w.writeheader()
    w.writerows(rows)
    (folder / "drift-table.csv").write_text(buf.getvalue(), encoding="utf-8")
    cnt = {v: sum(1 for r in rows if r["verdict"] == v) for v in ("rerun", "ok_keep", "check_failed")}
    fmt = lambda x: "" if x is None else (f"{x:,}" if isinstance(x, int) else str(x))
    L = ["# Drift check", "", f"{len(rows)} repos: **{cnt['rerun']} to re-run**, {cnt['ok_keep']} keep the earlier result, "
         f"{cnt['check_failed']} could not be checked (fix access and run again).", "",
         "| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    order = {"rerun": 0, "check_failed": 1, "ok_keep": 2}
    for r in sorted(rows, key=lambda r: (order.get(r["verdict"], 3), -((r["missing_from_previous"] or 0)))):
        L.append("| " + " | ".join(fmt(r[c]) for c in cols) + " |")
    old = sum(r["old_commits"] or 0 for r in rows)
    new = sum(r["commits_all_branches"] or 0 for r in rows)
    L += ["", f"**Totals:** {cnt['rerun']} re-run, {cnt['ok_keep']} keep, {cnt['check_failed']} not checked; "
              f"commits in earlier results {old:,}, on every branch now {new:,} (raw, each commit once per repo).", "",
          "Re-run measure-code (0.8.1 or later) only on the `rerun` rows, with the same labels and salts, then rebuild the bundle."]
    (folder / "drift-table.md").write_text("\n".join(L) + "\n", encoding="utf-8")
    print(f"wrote {folder / 'drift-table.md'} and drift-table.csv: {cnt['rerun']} rerun, {cnt['ok_keep']} keep, "
          f"{cnt['check_failed']} check_failed")
    return 0


def main(argv=None) -> int:
    for _stream in (sys.stdout, sys.stderr):  # a Windows console in cp1252 must never crash a run on a character
        try:
            _stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    ap = argparse.ArgumentParser(description="Check whether an earlier measure-code result needs a re-run (counts only).")
    ap.add_argument("repo", nargs="?", type=Path, help="local copy of the repo (any clone; it is brought up to date)")
    ap.add_argument("--url", help="git URL to check without a local copy (a temporary blob-less clone, deleted after)")
    ap.add_argument("--previous", type=Path, help="the earlier measure.json of this repo")
    ap.add_argument("--out", type=Path, help="where to write drift.json (default: next to the previous measure.json)")
    ap.add_argument("--commit-salt-file", type=Path,
                    help="the studio's commit salt (the one the earlier run used): gives an exact count of commits it left out")
    ap.add_argument("--remote", action="append", default=[], help="also count this remote (as with measure-code)")
    ap.add_argument("--exclude-remote", action="append", default=[], help="leave out the history this remote holds (as with measure-code)")
    ap.add_argument("--no-sync", action="store_true", help="do not fetch first (offline copies)")
    ap.add_argument("--table", type=Path, metavar="FOLDER", help="build drift-table.md/.csv from every drift.json under FOLDER")
    a = ap.parse_args(argv)
    if a.table:
        return table(a.table.expanduser())
    if not a.previous or (not a.repo and not a.url) or (a.repo and a.url):
        ap.error("give a repo folder or --url, and --previous")
    if a.repo and not a.repo.expanduser().is_dir():
        ap.error("repository folder not found")
    doc = check(a.repo.expanduser() if a.repo else None, a.url, a.previous.expanduser(),
                a.commit_salt_file.expanduser() if a.commit_salt_file else None, a.remote, a.no_sync, a.exclude_remote)
    out = (a.out.expanduser() if a.out else a.previous.expanduser().parent) / "drift.json"
    write(doc, out)
    print(f"drift_check: {doc['verdict']}" + (f" ({', '.join(doc['reasons'])})" if doc["reasons"] else "") + f" -> {out}")
    return 0 if doc["verdict"] != "check_failed" else 3


if __name__ == "__main__":
    sys.exit(main())
