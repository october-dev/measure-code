#!/usr/bin/env python3
"""measure-code: measure one git repository privately.

Two modes:

  --mode simple   listing and metadata only: history without file lists, a sampled
                  line count, path-based signals. No build, no blame, no review.
                  Minutes even on large repos. Every figure is marked as an
                  estimate. Says whether a full run is worth it.
  --mode full     (default) every lane: history census with lines changed per
                  commit, every file read, hygiene and sourcing signals, code age
                  by blame, build probe (detect by default; discover/full execute
                  repo code), and the reviewer census and task mining written
                  with add_census.py, which a full run requires.

Dream mode: after the audit the agent writes a short "Why this is special" pitch
with add_dream.py. It lands in the `dream` block of measure.json and in the last
section of report.md, labelled and kept apart from the measured sections.
--no-dream skips it.

Writes into --out:

  measure.json          all counts (schema october.measure/v1, kind "code")
  summary_row.json/.csv one flat row per repository, for spreadsheets
  report.md             the same numbers for people
  commits.sha256.txt    one salted, truncated hash per commit (and Perforce changelist) with its day, so a
                        studio can count distinct commits across forks, copies and mirrors; safe to send
  own_files.sha256.txt  one salted, truncated hash per own-code file content with its lines, so a studio
                        can count a file that appears in two repos once; safe to send

`--verify <measure.json>` re-measures a copy of the repository and checks the
stable figures, fingerprints and digests of an existing measure.json.

Network use: before measuring, a read-only `git fetch` from the repository's own
remote (every branch and tag; nothing is pushed, the checkout is never changed;
--no-sync turns it off), plus LFS downloads for Unreal/Unity projects measured
on another branch, and --install if asked (build commands otherwise run with
offline settings). Nothing is uploaded. Authors are counted, never
named. Paths, commit messages, branch names and emails never reach the output:
every string in the output must sit in a declared field, and the run refuses
to write anything else.

Each stage is cached under <out>/.state/ so an interrupted run resumes.
Python 3.9+ standard library only.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import hashlib
import json
import os
import platform
import random
import re
import secrets
import shutil
import subprocess
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

TOOL = "measure-code"
VERSION = "0.8.5"
SCHEMA = "october.measure/v1"
SKETCH_K = 256
TASK_KINDS = ("bugfix", "feature", "restructure", "exploratory")

# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------


def h(value: str, n: int = 16) -> str:
    return hashlib.sha256(value.encode("utf-8", "replace")).hexdigest()[:n]


def bottom_k(values, k: int = SKETCH_K) -> list:
    return sorted({h(v, 16) for v in values})[:k]


def iso_day(ts) -> str | None:
    if ts is None:
        return None
    return dt.datetime.fromtimestamp(ts, tz=dt.timezone.utc).strftime("%Y-%m-%d")


def atomic_write(path: Path, text: str) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def log(msg: str) -> None:
    print(f"[{TOOL}] {msg}", file=sys.stderr, flush=True)


GIT_ENV = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0"}


def git(repo: Path, *args: str, timeout: int = 3600) -> str:
    try:
        out = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, check=False, env=GIT_ENV, timeout=timeout)
    except subprocess.TimeoutExpired:  # a timeout is handled like any other git failure, so every stage degrades the same way
        raise RuntimeError(f"git {args[0]} timed out")
    if out.returncode != 0:
        raise RuntimeError(f"git {args[0]} failed")
    return out.stdout.decode("utf-8", "replace")


def git_records(repo: Path, rec: str, *args: str, timeout: int = 7200):
    """Stream `git log` output record by record (split on rec) instead of holding the whole history in memory."""
    import codecs
    p = subprocess.Popen(["git", "-C", str(repo), *args], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=GIT_ENV)
    dec = codecs.getincrementaldecoder("utf-8")("replace")
    t0, pending = time.time(), []
    try:
        while True:
            chunk = p.stdout.read(1 << 20)
            if not chunk:
                break
            if time.time() - t0 > timeout:
                p.kill()
                raise RuntimeError(f"git {args[0]} timed out")
            text = dec.decode(chunk)
            if rec not in text:
                pending.append(text)
                continue
            parts = ("".join(pending) + text).split(rec)
            pending = [parts.pop()]
            for part in parts:
                yield part
        tail = "".join(pending) + dec.decode(b"", final=True)
        if tail:
            yield tail
    finally:
        if p.poll() is None:
            p.kill()
        rc = p.wait()
    if rc != 0:
        raise RuntimeError(f"git {args[0]} failed")


def pct(sorted_vals: list, q: float):
    if not sorted_vals:
        return None
    return sorted_vals[int(q * (len(sorted_vals) - 1))]


class Stages:
    def __init__(self, out: Path, force: bool, prefix: str):
        self.dir = out / ".state"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.force = force
        self.prefix = prefix

    def run(self, name: str, fn):
        path = self.dir / f"{self.prefix}-{name}.json"
        if path.exists() and not self.force:
            log(f"{name}: cached (use --force to redo)")
            return json.loads(path.read_text(encoding="utf-8"))
        t0 = time.time()
        log(f"{name}: running")
        result = fn()
        atomic_write(path, json.dumps(result, indent=1, sort_keys=True))
        log(f"{name}: done in {time.time() - t0:.1f}s")
        return result


# --------------------------------------------------------------------------
# vocabularies
# --------------------------------------------------------------------------

LANG_BY_EXT = {
    ".py": "Python", ".pyi": "Python",
    ".js": "JavaScript", ".mjs": "JavaScript", ".cjs": "JavaScript", ".jsx": "JavaScript",
    ".ts": "TypeScript", ".tsx": "TypeScript", ".mts": "TypeScript",
    ".java": "Java", ".kt": "Kotlin", ".kts": "Kotlin", ".scala": "Scala", ".groovy": "Groovy",
    ".cs": "C#", ".fs": "F#", ".vb": "Visual Basic",
    ".c": "C", ".h": "C/C++ header", ".cc": "C++", ".cpp": "C++", ".cxx": "C++",
    ".hpp": "C/C++ header", ".hh": "C/C++ header", ".hxx": "C/C++ header", ".inl": "C++",
    ".m": "Objective-C", ".mm": "Objective-C", ".swift": "Swift",
    ".go": "Go", ".rs": "Rust", ".rb": "Ruby", ".php": "PHP", ".pl": "Perl", ".lua": "Lua",
    ".dart": "Dart", ".ex": "Elixir", ".exs": "Elixir", ".erl": "Erlang", ".hs": "Haskell",
    ".clj": "Clojure", ".r": "R", ".jl": "Julia", ".zig": "Zig", ".nim": "Nim",
    ".gd": "GDScript", ".shader": "Shader", ".hlsl": "Shader", ".glsl": "Shader",
    ".cginc": "Shader", ".compute": "Shader", ".usf": "Shader", ".ush": "Shader",
    ".wgsl": "Shader", ".metal": "Shader",
    ".sh": "Shell", ".bash": "Shell", ".zsh": "Shell", ".ps1": "PowerShell", ".bat": "Batch",
    ".sql": "SQL", ".html": "HTML", ".htm": "HTML", ".css": "CSS", ".scss": "SCSS",
    ".sass": "SCSS", ".less": "Less", ".vue": "Vue", ".svelte": "Svelte", ".astro": "Astro",
    ".proto": "Protobuf", ".graphql": "GraphQL", ".gql": "GraphQL",
    ".tf": "Terraform", ".hcl": "HCL", ".nix": "Nix",
}
LANGUAGES = set(LANG_BY_EXT.values())
NON_CODE_LANGS = {
    ".json": "JSON", ".yaml": "YAML", ".yml": "YAML", ".toml": "TOML", ".xml": "XML",
    ".md": "Markdown", ".rst": "reStructuredText", ".txt": "Text", ".ini": "INI", ".cfg": "INI",
}
LINE_COMMENT = {
    "Python": ("#",), "Shell": ("#",), "Ruby": ("#",), "Perl": ("#",), "R": ("#",),
    "Elixir": ("#",), "Julia": ("#",), "Nim": ("#",), "GDScript": ("#",), "PowerShell": ("#",),
    "Terraform": ("#", "//"), "HCL": ("#", "//"), "Nix": ("#",), "SQL": ("--",), "Lua": ("--",),
    "Haskell": ("--",), "Erlang": ("%",), "Clojure": (";",), "Batch": ("REM", "::"), "Visual Basic": ("'",),
}
VENDOR_DIRS = {
    "node_modules", "vendor", "third_party", "thirdparty", "3rdparty", "bower_components", "Pods",
    "Carthage", "ThirdParty", ".venv", "venv", "site-packages", "__pycache__", ".git",
}
GENERATED_DIRS = {"dist", "build", "out", ".next", ".nuxt", "coverage", "generated", "gen", "target"}
GENERATED_SUFFIXES = (".min.js", ".min.css", ".bundle.js", ".pb.go", "_pb2.py", ".g.cs", ".designer.cs",
                      ".generated.cs", ".lock", "-lock.json", ".map", ".g.dart", ".freezed.dart")
GENERATED_MARKER = re.compile(r"(auto-?generated|do not edit|@generated|generated by)", re.I)

TEST_PATTERNS = [
    re.compile(r"(^|/)(tests?|__tests__|spec|specs|testing|test_?suite|e2e)(/|$)", re.I),
    re.compile(r"(^|/)test_[^/]+\.py$"), re.compile(r"_test\.(py|go|rb|exs?|dart)$"),
    re.compile(r"\.(test|spec)\.[cm]?[jt]sx?$"), re.compile(r"(Test|Tests|Spec)\.(java|kt|cs|swift|scala|php)$"),
    re.compile(r"(^|/)(EditMode|PlayMode)Tests?(/|$)"), re.compile(r"_spec\.rb$"),
]
TEST_CASE_RX = re.compile(
    r"^\s*(?:async\s+)?def\s+test_\w+|^\s*(?:it|test|specify)\s*(?:\(|[\"'])|^func\s+Test\w+\s*\(|#\[test\]|\[(?:Test|Fact|Theory|UnityTest)\]|@Test\b",
    re.M)
MOCK_RX = re.compile(r"\b(mock|Mock|MagicMock|patch\(|jest\.fn|vi\.fn|sinon\.|stub\(|spyOn|Substitute\.For|Mockito)")
ASSERT_RX = re.compile(r"\b(assert\w*|expect\s*\(|Assert\.\w+|should\.|t\.(?:Error|Fatal)\w*|require\.\w+)")
LLM_MARKER_RX = re.compile(r"(as an ai (?:language )?model|here(?:'s| is) the (?:updated|complete|full) (?:code|version)|"
                           r"i hope this helps|certainly! here|your code here|replace with your actual)", re.I)
HEALTH_RX = re.compile(r"[\"'/](healthz?|readyz|livez|health-check|status)[\"'/]", re.I)
METRICS_RX = re.compile(r"(prometheus|opentelemetry|statsd|micrometer|metrics\.(?:counter|gauge|histogram))", re.I)

FRAMEWORKS = {
    "react": r"\"react\"", "next": r"\"next\"", "vue": r"\"vue\"", "nuxt": r"\"nuxt\"", "svelte": r"\"svelte\"",
    "angular": r"@angular/core", "react-native": r"\"react-native\"", "electron": r"\"electron\"",
    "express": r"\"express\"", "fastify": r"\"fastify\"", "nestjs": r"@nestjs/core", "django": r"\bdjango\b",
    "flask": r"\bflask\b", "fastapi": r"\bfastapi\b", "rails": r"\brails\b", "spring": r"spring-boot",
    "laravel": r"laravel/framework", "gin": r"gin-gonic/gin", "echo": r"labstack/echo", "actix": r"\bactix-web\b",
    "axum": r"\baxum\b", "pytorch": r"\btorch\b", "tensorflow": r"\btensorflow\b", "jax": r"\bjax\b",
    "scikit-learn": r"scikit-learn|sklearn", "pandas": r"\bpandas\b", "spark": r"pyspark|spark-core",
    "airflow": r"apache-airflow", "dbt": r"dbt-core", "flutter": r"sdk:\s*flutter", "phaser": r"\"phaser\"",
    "three.js": r"\"three\"", "babylon.js": r"@babylonjs", "pygame": r"\bpygame\b", "bevy": r"\bbevy\b",
}
LOGGING = {"winston", "pino", "bunyan", "loguru", "structlog", "logrus", "zap", "zerolog", "serilog", "nlog", "log4j",
           "slf4j", "logback", "tracing"}
ERROR_TRACKING = {"sentry", "bugsnag", "rollbar", "honeybadger", "datadog", "newrelic", "raygun", "crashlytics"}
CI_MARKERS = {".github/workflows": "github-actions", ".gitlab-ci.yml": "gitlab-ci", "Jenkinsfile": "jenkins",
              ".circleci": "circleci", "azure-pipelines.yml": "azure-pipelines", "bitbucket-pipelines.yml": "bitbucket",
              ".travis.yml": "travis", ".buildkite": "buildkite", "codemagic.yaml": "codemagic", "appveyor.yml": "appveyor"}
MANIFESTS = {
    "package.json": "npm", "pnpm-lock.yaml": "pnpm", "yarn.lock": "yarn", "bun.lockb": "bun",
    "pyproject.toml": "python", "setup.py": "python", "requirements.txt": "python", "Pipfile": "python",
    "go.mod": "go", "Cargo.toml": "cargo", "pom.xml": "maven", "build.gradle": "gradle",
    "build.gradle.kts": "gradle", "CMakeLists.txt": "cmake", "Makefile": "make", "meson.build": "meson",
    "Gemfile": "bundler", "composer.json": "composer", "pubspec.yaml": "flutter", "mix.exs": "mix",
    "project.godot": "godot", "Dockerfile": "docker", "docker-compose.yml": "docker-compose",
    "compose.yaml": "docker-compose",
}
LOCKFILES = {"package-lock.json", "yarn.lock", "pnpm-lock.yaml", "poetry.lock", "Pipfile.lock", "Cargo.lock", "go.sum",
             "Gemfile.lock", "composer.lock", "uv.lock", "packages.lock.json", "bun.lockb", "pubspec.lock"}
LINT_FILES = {".eslintrc": "eslint", ".eslintrc.js": "eslint", ".eslintrc.json": "eslint", ".eslintrc.cjs": "eslint",
              "eslint.config.js": "eslint", "eslint.config.mjs": "eslint", ".prettierrc": "prettier",
              ".prettierrc.json": "prettier", "prettier.config.js": "prettier", "ruff.toml": "ruff", ".ruff.toml": "ruff",
              ".flake8": "flake8", ".pylintrc": "pylint", "mypy.ini": "mypy", ".golangci.yml": "golangci-lint",
              ".golangci.yaml": "golangci-lint", "rustfmt.toml": "rustfmt", "clippy.toml": "clippy",
              ".stylelintrc": "stylelint", ".editorconfig": "editorconfig", ".clang-format": "clang-format",
              ".clang-tidy": "clang-tidy", ".rubocop.yml": "rubocop", "checkstyle.xml": "checkstyle",
              "biome.json": "biome", ".swiftlint.yml": "swiftlint", "tsconfig.json": "typescript"}
CONVENTIONAL_RX = re.compile(r"^(feat|fix|chore|docs|refactor|test|tests|perf|build|ci|style|revert)(\([^)]*\))?!?:")
SEED_RX = re.compile(r"(^|/)(seeds?|seeders?)(/|$)|(seed|seeder|sample[-_]?data|demo[-_]?data|fixtures?[-_]data)[^/]*\.(sql|json|csv|ya?ml|js|ts|py|rb|php)$", re.I)


def is_test_path(p: str) -> bool:
    return any(rx.search(p) for rx in TEST_PATTERNS)


BUILD_WRAPPERS = {"gradlew", "gradlew.bat", "mvnw", "mvnw.cmd", "sbtw", "sbtw.bat"}  # generated by Gradle, Maven, sbt


def vendor_kind(p: str) -> str | None:
    if p.rsplit("/", 1)[-1].lower() in BUILD_WRAPPERS:
        return "generated"  # build-tool wrapper scripts: never own code, never the primary language
    parts = p.split("/")[:-1]
    if any(part in VENDOR_DIRS for part in parts):
        return "third_party"
    if any(part in GENERATED_DIRS for part in parts) or p.endswith(GENERATED_SUFFIXES):
        return "generated"
    return None


FAMILIES = {
    "image": {".png", ".jpg", ".jpeg", ".gif", ".tga", ".tif", ".tiff", ".bmp", ".psd", ".exr", ".hdr", ".webp", ".svg", ".dds", ".ktx"},
    "3d": {".fbx", ".obj", ".blend", ".gltf", ".glb", ".dae", ".3ds", ".max", ".ma", ".mb", ".stl", ".usd", ".usdz"},
    "audio": {".wav", ".mp3", ".ogg", ".flac", ".aif", ".aiff", ".bank", ".wem"},
    "video": {".mp4", ".mov", ".webm", ".avi", ".mkv"},
    "engine_asset": {".unity", ".prefab", ".mat", ".asset", ".anim", ".controller", ".meta", ".uasset", ".umap", ".tscn", ".tres", ".scn"},
    "font": {".ttf", ".otf", ".woff", ".woff2"},
    "archive": {".zip", ".7z", ".rar", ".tar", ".gz", ".unitypackage"},
    "document": {".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".csv"},
    "notebook": {".ipynb"},
}


def family_of(ext: str) -> str:
    for fam, exts in FAMILIES.items():
        if ext in exts:
            return fam
    return "other"


# --------------------------------------------------------------------------
# stage: git history
# --------------------------------------------------------------------------

BOT_RX = re.compile(r"(\[bot\]|^bot@|-bot@|^dependabot|^renovate|github-actions|gitlab-ci|^noreply@.*\bci\b|snyk-bot|^greenkeeper|^mergify|^pre-commit-ci)", re.I)
# Fix detection: a fix verb after any tracker prefix ("Bug 123 -", "[ABC-12]", "#45:") is stripped,
# and the diff must corroborate it (lines deleted in first-party source). "Bug 123 - add X" is not a fix.
TRACKER_PREFIX_RX = re.compile(r"^\s*(?:\[[^\]]{1,40}\]\s*|(?:bug|issue|ticket|task)\s*#?\d+\s*[-:.]?\s*|[A-Z][A-Z0-9]{1,9}-\d+\s*[-:.]?\s*|#\d+\s*[-:.]?\s*)+", re.I)
FIX_RX = re.compile(r"\b(fix(?:es|ed|ing)?|bug ?fix(?:es)?|hot ?fix(?:es)?|crash(?:es|ed|ing)?|regression|resolve[sd]? (?:a |the )?(?:bug|crash|issue|leak)|patch(?:es|ed)? (?:a |the )?(?:bug|crash|leak|hole))\b", re.I)
FEAT_RX = re.compile(r"\b(feat|feature|add|adds|added|implement|implements|introduce|support)\b", re.I)
REFAC_RX = re.compile(r"\b(refactor|cleanup|clean up|rename|restructure|migrate|upgrade|deprecate)\b", re.I)
PERF_RX = re.compile(r"\b(perf|performance|optimi[sz]e|speed ?up|faster|cache)\b", re.I)
# Chores that are never mineable work, whatever files they touch.
NOISE_RX = re.compile(r"^\s*(merge\b|revert\b|wip\b|initial commit\b)|\b(bump|chore|typos?|whitespace|formatting|reformat|format code|lint(?:ing)? fix|prettier|"
                      r"version bump|release v?\d|changelog|update (?:the )?readme|update dependenc|dependency update|deps\b|"
                      r"auto-?generated|regenerate|sync(?:ed)? with upstream)\b", re.I)
# AI tools: known agent addresses match anywhere; product names match only the NAME part of an identity.
# A bare first name (Claude, Cursor, Gemini, Devin, Jules) is never enough on its own.
AI_EMAIL_RX = re.compile(
    r"^(noreply@anthropic\.com|claude@anthropic\.com|copilot@github\.com|cursoragent@cursor\.com|agent@cursor\.com|"
    r"codex@openai\.com|aider@aider\.chat|openhands@all-hands\.dev|"
    r"\d+\+(claude|copilot|copilot-swe-agent|devin-ai-integration|gemini-code-assist|google-labs-jules|openhands-agent|"
    r"sweep-ai|chatgpt-codex-connector|cursor)(\[bot\])?@users\.noreply\.github\.com)$", re.I)
AI_NAME_RX = re.compile(
    r"^(claude (code|opus|sonnet|haiku|\d)[\w .-]*|claude\[bot\]|github copilot|copilot|copilot-swe-agent(\[bot\])?|"
    r"cursor agent|cursoragent|cursor-agent|openai codex|codex( cli| agent)?|chatgpt( codex)?|chatgpt-codex-connector(\[bot\])?|"
    r"gemini code assist|gemini-code-assist(\[bot\])?|google-labs-jules(\[bot\])?|devin ai|devin-ai-integration(\[bot\])?|"
    r"aider( \([^)]*\))?|openhands(-agent)?|sweep(-ai)?(\[bot\])?|windsurf( agent)?|codeium)$", re.I)
IDENT_RX = re.compile(r"^\s*(.*?)\s*<([^>]*)>\s*$")
PR_SUBJECT_RX = re.compile(r"^Merge pull request #(\d+)\b|^Merged in .*\(pull request #(\d+)\)")
PR_SQUASH_RX = re.compile(r"\(#(\d+)\)\s*$")
MR_BODY_RX = re.compile(r"See merge request \S+!(\d+)")


def ai_identity(name: str, email: str) -> bool:
    return bool(AI_EMAIL_RX.match((email or "").strip()) or AI_NAME_RX.match((name or "").strip()))


def ai_trailer(value: str) -> bool:
    for part in (value or "").split("\x1d"):
        m = IDENT_RX.match(part)
        name, email = (m.group(1), m.group(2)) if m else (part, "")
        if ai_identity(name, email):
            return True
    return False


def commit_kind(subject: str, impl_deleted: int = 0, impl_files: int = 0) -> str:
    """Strict kinds. A fix needs a fix verb (after tracker prefixes) AND deleted lines in first-party source."""
    s = TRACKER_PREFIX_RX.sub("", subject or "")
    if FIX_RX.search(s) and impl_files and impl_deleted > 0:
        return "bugfix"
    if PERF_RX.search(s) or REFAC_RX.search(s):
        return "restructure"
    if FEAT_RX.search(s):
        return "feature"
    return "exploratory"


# Capacity: one mineable commit = non-merge, non-bot, not a chore, 2+ first-party non-test source files,
# 20-8,000 lines changed in first-party source, at most 40 files and 5 directories.
CAPACITY_RULE = {"min_impl_files": 2, "max_files": 40, "max_dirs": 5, "min_churn": 20, "max_churn": 8000}
TASK_RULE = {"max_files": 30, "max_dirs": 4, "min_churn": 10, "max_churn": 8000}


def repo_state(repo: Path) -> dict:
    """is_git, has_commits, bare (no work tree: a bare or mirror clone), subtree (repo is a folder inside a larger work
    tree) and prefix (that folder's path inside it)."""
    st = {"is_git": False, "has_commits": False, "subtree": False, "bare": False, "prefix": ""}
    try:
        git(repo, "rev-parse", "--git-dir")
    except (RuntimeError, OSError):
        return st
    st["is_git"] = True
    try:
        st["bare"] = git(repo, "rev-parse", "--is-bare-repository").strip() == "true"
    except RuntimeError:
        pass
    if not st["bare"]:
        try:
            # --show-prefix is empty at the top of the work tree; comparing paths would misread a differently-cased path
            # on a case-insensitive disk as a subfolder
            st["prefix"] = git(repo, "rev-parse", "--show-prefix").strip().rstrip("/")
            st["subtree"] = bool(st["prefix"])
        except RuntimeError:
            pass
    try:
        git(repo, "rev-parse", "--verify", "-q", "HEAD^{commit}")
        st["has_commits"] = True
    except RuntimeError:
        pass
    return st


NET_TIMEOUT = 1800  # seconds per remote for a fetch


def net_env() -> dict:
    """Never wait for a person: no terminal or GUI credential prompts, SSH in batch mode with a connect timeout."""
    env = {**GIT_ENV, "GCM_INTERACTIVE": "never"}
    if not os.environ.get("GIT_SSH_COMMAND") and not os.environ.get("GIT_SSH"):
        env["GIT_SSH_COMMAND"] = "ssh -o BatchMode=yes -o ConnectTimeout=20 -o ServerAliveInterval=30"
    return env


NET_OPTS = ("-c", "http.lowSpeedLimit=1000", "-c", "http.lowSpeedTime=120", "-c", "credential.interactive=false")


def git_net(repo: Path, *args: str, timeout: int = NET_TIMEOUT) -> str:
    try:
        out = subprocess.run(["git", *NET_OPTS, "-C", str(repo), *args], capture_output=True, check=False,
                             env=net_env(), timeout=timeout)
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"git {args[0]} timed out")
    if out.returncode != 0:
        raise RuntimeError(f"git {args[0]} failed")
    return out.stdout.decode("utf-8", "replace")


def counted_remotes(repo: Path, extra: list) -> tuple:
    """The studio's own remote is counted: origin, else the remote the checked-out branch tracks, else the remote most
    local branches track, else the only remote. Others (an engine's upstream, a fork source) only with --remote."""
    try:
        remotes = sorted(r for r in git(repo, "remote").split() if r)
    except RuntimeError:
        remotes = []
    base, why = None, None
    try:  # the remote the checked-out branch tracks is the studio's own (an engine clone may call upstream "origin")
        up = git(repo, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}").strip()
        if up.split("/")[0] in remotes:
            base, why = up.split("/")[0], "upstream_of_checkout"
    except RuntimeError:
        pass
    if not base and "origin" in remotes:
        base, why = "origin", "origin"
    if not base:
        if remotes:
            try:
                tracked = Counter(x.split("/")[0] for x in git(repo, "for-each-ref", "--format=%(upstream:short)",
                                                               "refs/heads").split() if x)
            except RuntimeError:
                tracked = Counter()
            best = [r for r, _ in tracked.most_common() if r in remotes]
            base, why = (best[0], "most_tracked") if best else (remotes[0] if len(remotes) == 1 else sorted(remotes)[0],
                                                                 "only_remote" if len(remotes) == 1 else "first_by_name")
    counted = ([base] if base else []) + [r for r in extra if r in remotes and r != base]
    return counted, remotes, why


def union_revs(head_sha, counted: list, remotes: list, repo: Path | None = None, exclude: list | tuple = ()) -> list:
    """Every local branch, the counted remotes' branches, the checked-out commit (even when detached) and, when every
    remote is counted, the tags. Each commit once. Other remotes are not counted but never subtracted: a backup mirror,
    a teammate's fork or the old host shares the studio's own history. Only remotes named with --exclude-remote (an
    engine's upstream) have the history they hold left out, as inherited rather than written by the studio."""
    revs = ([head_sha] if head_sha else []) + ["--branches"] + [f"--remotes={r}" for r in counted]
    if set(counted) == set(remotes):
        revs.append("--tags")
    if repo is not None:
        for r in sorted(set(exclude) & set(remotes)):
            try:
                tips = {x for x in git(repo, "for-each-ref", "--format=%(objectname)", f"refs/remotes/{r}").split() if x}
            except RuntimeError:
                tips = set()
            revs += [f"^{t}" for t in sorted(tips)]
    return revs


def sync_repo(repo: Path, enabled: bool, counted: list, remotes: list, timeout: int = NET_TIMEOUT) -> dict:
    """Bring the local copy up to date before measuring: fetch every branch and tag of the counted remotes (whatever
    refspec the clone was made with, so single-branch clones get all branches) and complete a shallow clone. Nothing is
    pruned, the working tree, the checked-out branch and local commits are never touched, and nothing is pushed."""
    out = {"status": "skipped", "remotes": len(remotes), "remotes_counted": len(counted), "remotes_fetched": 0,
           "was_shallow": False, "unshallowed": False, "commits_before": None, "commits_after": None,
           "commits_fetched": None, "local_branches_behind_remote": None, "note": None, "_default": None}
    def total():
        try:
            return int(git(repo, "rev-list", "--count", "--branches", *[f"--remotes={r}" for r in counted]).strip() or 0)
        except RuntimeError:
            return None
    try:
        out["was_shallow"] = git(repo, "rev-parse", "--is-shallow-repository").strip() == "true"
    except RuntimeError:
        pass
    if not enabled:
        out["note"] = "--no-sync: local refs measured as they are; they may be behind the remote"
    elif not counted:
        out["status"] = "no_remote"
        out["note"] = "no remote configured: local branches measured as they are"
    else:
        out["commits_before"] = total()
        for r in counted:
            args = ["fetch", "--tags", "--no-recurse-submodules", "--quiet"]
            if out["was_shallow"] and not out["unshallowed"]:
                args.append("--unshallow")
            args += [r, f"+refs/heads/*:refs/remotes/{r}/*"]
            try:
                git_net(repo, *args, timeout=timeout)
                out["remotes_fetched"] += 1
                out["unshallowed"] |= "--unshallow" in args
            except RuntimeError:
                if "--unshallow" in args:
                    try:
                        git_net(repo, *[x for x in args if x != "--unshallow"], timeout=timeout)
                        out["remotes_fetched"] += 1
                    except RuntimeError:
                        pass
        out["commits_after"] = total()
        if out["commits_before"] is not None and out["commits_after"] is not None:
            out["commits_fetched"] = max(0, out["commits_after"] - out["commits_before"])
        out["status"] = "fetched" if out["remotes_fetched"] == len(counted) else (
            "partly_fetched" if out["remotes_fetched"] else "failed")
        if out["status"] != "fetched":
            out["note"] = "a remote could not be reached (offline, no access or no credentials): the remote may hold commits not measured"
        try:  # the remote's default branch, asked over the network
            for line in git_net(repo, "ls-remote", "--symref", counted[0], "HEAD", timeout=120).splitlines():
                if line.startswith("ref: refs/heads/") and line.endswith("\tHEAD"):
                    name = line[len("ref: refs/heads/"):-len("\tHEAD")]
                    out["_default"] = git(repo, "rev-parse", "--verify", "-q", f"refs/remotes/{counted[0]}/{name}^{{commit}}").strip()
                    try:  # record it (a ref only), so offline runs and --verify pick the same branch
                        git(repo, "symbolic-ref", f"refs/remotes/{counted[0]}/HEAD", f"refs/remotes/{counted[0]}/{name}")
                    except RuntimeError:
                        pass
        except RuntimeError:
            pass
    if not out["_default"] and counted:  # offline: the remote HEAD recorded at clone time
        try:
            out["_default"] = git(repo, "rev-parse", "--verify", "-q", f"refs/remotes/{counted[0]}/HEAD^{{commit}}").strip()
        except RuntimeError:
            pass
    try:
        track = git(repo, "for-each-ref", "--format=%(upstream:track)", "refs/heads")
        out["local_branches_behind_remote"] = sum(1 for t in track.splitlines() if "behind" in t)
    except RuntimeError:
        pass
    return out


def source_size(repo: Path, sha: str) -> tuple:
    """(source files, source bytes) in a commit's tree, third-party, generated and test files left out. Relative to the
    measured folder."""
    files = size = 0
    try:
        raw = git(repo, "ls-tree", "-r", "-l", "-z", sha)
    except RuntimeError:
        return 0, 0
    for entry in raw.split("\0"):
        meta, _, path = entry.partition("\t")
        f = meta.split()
        if len(f) < 4 or f[1] != "blob" or not f[3].isdigit():
            continue
        if Path(path).suffix.lower() in LANG_BY_EXT and not vendor_kind(path) and not is_test_path(path):
            files += 1
            size += int(f[3])
    return files, size


MAX_TIPS = 5000


def branch_tips(repo: Path, counted: list, head_sha, pathspec: list, max_tips: int = MAX_TIPS) -> list:
    """Distinct commit tips of local branches, the counted remotes' branches and the checkout (detached included), with
    commit and source counts (no names kept)."""
    pats = ["refs/heads"] + [f"refs/remotes/{r}" for r in counted]
    try:
        raw = git(repo, "for-each-ref", "--sort=-committerdate", "--format=%(objectname) %(objecttype) %(refname)", *pats)
    except RuntimeError:
        raw = ""
    order = [head_sha] if head_sha else []
    for line in raw.splitlines():
        sha, typ, name = (line.split(" ", 2) + ["", ""])[:3]
        if typ == "commit" and not name.endswith("/HEAD") and sha not in order:
            order.append(sha)
    tips = []
    for sha in order[:max_tips]:
        try:
            n = int(git(repo, "rev-list", "--count", sha, *pathspec).strip() or 0)
        except RuntimeError:
            n = 0
        sf, sb = source_size(repo, sha)
        tips.append({"sha": sha, "commits": n, "source_files": sf, "source_bytes": sb})
    return tips


def pick_primary(tips: list, default_sha, head_sha, contains=None) -> tuple:
    """The branch whose files are measured. The remote's default branch (or, with no remote, the checkout) wins unless
    it holds no source or is trivially small: under 20% of the largest branch's source and under 20% of its commits.
    Otherwise the branch with the most source, then the most commits; ties broken by commit id, so runs agree."""
    if not tips:
        return head_sha, "no_branches"
    with_src = [t for t in tips if t["source_files"]] or tips
    best = max(with_src, key=lambda t: (t["source_bytes"], t["commits"], t["sha"] == default_sha, t["sha"] == head_sha, t["sha"]))
    pref_sha, pref_why = (default_sha, "remote_default") if default_sha else (head_sha, "checkout")
    if default_sha and head_sha and head_sha != default_sha and contains and contains(default_sha, head_sha):
        pref_sha, pref_why = head_sha, "checkout_ahead_of_remote_default"  # local commits not pushed yet
    pref = next((t for t in tips if t["sha"] == pref_sha), None)
    if pref and pref["source_files"] and not (pref["source_bytes"] < 0.2 * best["source_bytes"]
                                              and pref["commits"] < 0.2 * best["commits"]):
        return pref["sha"], pref_why
    return best["sha"], ("largest_source_tree" if pref is None else f"largest_source_tree ({pref_why.replace('_', ' ')} is empty or trivially small)")


def rev_list(repo: Path, *args: str) -> list:
    try:
        return [x for x in git(repo, "rev-list", *args).split() if x]
    except RuntimeError:
        return []


def patch_ids(repo: Path, args: list, timeout: int) -> dict:
    """{commit: stable patch id} for the non-merge commits `git log args` lists."""
    t0 = time.time()
    p1 = subprocess.Popen(["git", "-C", str(repo), "log", "-p", "--no-merges", "--no-color", "--no-ext-diff",
                           "--no-renames", "--format=commit %H", *args], stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, env=GIT_ENV)
    p2 = subprocess.Popen(["git", "-C", str(repo), "patch-id", "--stable"], stdin=p1.stdout, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, env=GIT_ENV)
    p1.stdout.close()
    try:
        raw, _ = p2.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        p1.kill()
        p2.kill()
        raise RuntimeError("git patch-id timed out")
    p1.wait()
    out = {}
    for line in raw.decode("utf-8", "replace").splitlines():
        pid, _, sha = line.partition(" ")
        if sha:
            out[sha.strip()] = pid
    return out


NEAR_DUP_BUDGET = int(os.environ.get("MEASURE_CODE_NEAR_DUP_SECONDS", "900"))


def duplicate_patches(repo: Path, union: list, primary: str, timeout: int = 3600) -> dict:
    """Cherry-picked copies (a platform port carrying the same change, a rebased branch): non-merge commits outside the
    measured branch whose patch already exists on it, or on another branch, are counted once."""
    res = {"status": "none", "duplicates": 0, "_skip": []}
    extras = rev_list(repo, "--no-merges", *union, "--not", primary)
    if not extras:
        return res
    try:
        xid = patch_ids(repo, [*union, "--not", primary], timeout)
        ats = {}
        for line in git(repo, "log", "--no-merges", "--format=%H %at", *union, "--not", primary).splitlines():
            s, _, t = line.partition(" ")
            ats[s] = int(t) if t.strip().isdigit() else 0
        since = min(ats.values() or [0]) - 86400
        # every commit of the measured branch from that date on, filtered here rather than with --since, which stops
        # walking at the first old-dated commit and would miss the rest
        recent = []
        for line in git(repo, "log", "--no-merges", "--format=%H %ct %at", primary).splitlines():
            f_ = line.split()
            if len(f_) == 3 and max(int(f_[1]), int(f_[2])) >= since:
                recent.append(f_[0])
        pid = patch_ids_of(repo, recent, timeout)
    except RuntimeError:
        res["status"] = "timed_out"
        return res
    seen = set(pid.values())
    skip = []
    for sha in sorted(xid, key=lambda s: (ats.get(s, 0), s)):
        p = xid[sha]
        if p in seen:
            skip.append(sha)
        else:
            seen.add(p)
    # near-duplicates: a port that copies a change with a small edit has a different patch id. A commit is a copy only
    # with an explicit cherry-pick trailer, or when it has the same author and subject as a kept commit within 30 days
    # AND touches the same files AND at least 80% of its changed lines match. A repeated subject alone ("Address review
    # comments" on different files) is never enough.
    near = []
    sigs = {}
    budget_hit = False
    t_start = time.time()

    def parse_diff(text):
        files, lines, cur = set(), Counter(), None
        for ln in text.splitlines():
            if ln.startswith("+++ ") or ln.startswith("--- "):
                pth = ln[4:].strip()
                if pth != "/dev/null":
                    cur = pth[2:] if pth[:2] in ("a/", "b/") else pth
                    files.add(cur)
            elif ln[:1] in "+-" and not ln.startswith(("+++", "---")):
                body_ = re.sub(r"\s+", "", ln[1:])
                if body_:
                    lines[(cur, ln[0], body_)] += 1
        return frozenset(files), lines

    def prefetch(shas):
        """One `git log -p` for many commits instead of one `git show` each."""
        for i in range(0, len(shas), 500):
            chunk = [c for c in shas[i:i + 500] if c not in sigs]
            if not chunk:
                continue
            try:
                p1 = subprocess.run(["git", "-C", str(repo), "log", "-p", "--no-walk=unsorted", "--no-merges", "--no-color",
                                     "--no-ext-diff", "--no-renames", "--unified=0", "--format=\x1e%H", "--stdin"],
                                    input=("\n".join(chunk) + "\n").encode(), capture_output=True, env=GIT_ENV,
                                    timeout=max(30, NEAR_DUP_BUDGET - (time.time() - t_start)))
            except subprocess.TimeoutExpired:
                return False
            for rec in p1.stdout.decode("utf-8", "replace").split("\x1e"):
                head, _, body = rec.partition("\n")
                if head.strip():
                    sigs[head.strip()] = parse_diff(body)
            if time.time() - t_start > NEAR_DUP_BUDGET:
                return False
        return True

    def sig(c):
        if c not in sigs:
            files, lines = set(), Counter()
            try:
                cur = None
                for ln in git(repo, "show", "--format=", "--no-renames", "--no-color", "--no-ext-diff", "--unified=0", c,
                              timeout=600).splitlines():
                    if ln.startswith("+++ ") or ln.startswith("--- "):
                        pth = ln[4:].strip()
                        if pth != "/dev/null":
                            cur = pth[2:] if pth[:2] in ("a/", "b/") else pth
                            files.add(cur)
                    elif ln[:1] in "+-" and not ln.startswith(("+++", "---")):
                        body_ = re.sub(r"\s+", "", ln[1:])
                        if body_:
                            lines[(cur, ln[0], body_)] += 1
            except RuntimeError:
                pass
            sigs[c] = (frozenset(files), lines)
        return sigs[c]
    def same_change(c1, c2):
        f1, l1 = sig(c1)
        f2, l2 = sig(c2)
        if not f1 or f1 != f2:
            return False
        n1, n2 = sum(l1.values()), sum(l2.values())
        if not n1 and not n2:
            return True
        return sum((l1 & l2).values()) >= 0.8 * max(n1, n2)
    try:
        meta = {}
        for rec in git_records(repo, "\x1e", "log", "--no-merges", "--format=%x1e%H%x1f%ae%x1f%at%x1f%s%x1f%b", *union):
            f_ = rec.split("\x1f")
            if len(f_) >= 5:
                meta[f_[0].strip()] = (f_[1].lower(), int(f_[2]) if f_[2].isdigit() else 0, f_[3].strip(), f_[4])
        on_primary = set(rev_list(repo, "--no-merges", primary))
        kept = {}
        skipped = set(skip)
        groups = Counter((m_[0], re.sub(r"\s+", " ", m_[2].lower())) for m_ in meta.values())
        cands = [x for x, m_ in meta.items() if x not in skipped and groups[(m_[0], re.sub(r"\s+", " ", m_[2].lower()))] > 1]
        if not prefetch(cands):
            budget_hit = True
        for sha in sorted(meta, key=lambda x: (x not in on_primary, meta[x][1], x)):
            if sha in skipped:
                continue
            if budget_hit or time.time() - t_start > NEAR_DUP_BUDGET:
                budget_hit = True
                break
            em, at, subj, body = meta[sha]
            key = (em, re.sub(r"\s+", " ", subj.lower()))
            if sha not in on_primary and ("cherry picked from commit" in body
                                          or any(abs(at - t) <= 30 * 86400 and same_change(sha, k)
                                                 for k, t in kept.get(key, ()))):
                near.append(sha)
                continue
            kept.setdefault(key, []).append((sha, at))
    except RuntimeError:
        near = []
    res.update(status="checked_partial" if budget_hit else "checked", duplicates=len(skip) + len(near),
               exact_duplicates=len(skip), near_duplicates=len(near), near_duplicate_budget_hit=budget_hit,
               near_duplicate_seconds=round(time.time() - t_start, 1), _skip=skip + near)
    return res


def patch_ids_of(repo: Path, shas: list, timeout: int) -> dict:
    """{commit: stable patch id} for exactly these commits (fed on stdin, no history walk)."""
    if not shas:
        return {}
    p1 = subprocess.Popen(["git", "-C", str(repo), "log", "-p", "--no-walk=unsorted", "--no-merges", "--no-color",
                           "--no-ext-diff", "--no-renames", "--format=commit %H", "--stdin"], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=GIT_ENV)
    p2 = subprocess.Popen(["git", "-C", str(repo), "patch-id", "--stable"], stdin=p1.stdout, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, env=GIT_ENV)
    p1.stdout.close()
    import threading
    def feed():
        try:
            p1.stdin.write(("\n".join(shas) + "\n").encode())
            p1.stdin.close()
        except (BrokenPipeError, OSError):
            pass
    th = threading.Thread(target=feed, daemon=True)
    th.start()
    try:
        raw, _ = p2.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        p1.kill()
        p2.kill()
        raise RuntimeError("git patch-id timed out")
    p1.wait()
    out = {}
    for line in raw.decode("utf-8", "replace").splitlines():
        pid, _, sha = line.partition(" ")
        if sha:
            out[sha.strip()] = pid
    return out


WT_LFS: dict = {}


def cleanup_worktrees(repo: Path, out: Path) -> None:
    """Remove temporary worktrees a killed earlier run left in <out>/.state, and git's record of them."""
    for d in list((out / ".state").glob("wt-*")) + list((out / ".state").glob("worktree-*")):
        subprocess.run(["git", "-C", str(repo), "worktree", "remove", "--force", str(d)], capture_output=True, env=GIT_ENV)
        shutil.rmtree(d, ignore_errors=True)
    subprocess.run(["git", "-C", str(repo), "worktree", "prune"], capture_output=True, env=GIT_ENV)


def make_worktree(repo: Path, out: Path, sha: str, state: dict) -> tuple:
    """A temporary, detached checkout of the measured branch inside <out>/.state, removed on exit, Ctrl-C, SIGTERM or
    SIGHUP (and at the start of the next run if the process was killed). The user's checkout is never changed. LFS files
    are fetched for Unreal and Unity projects when git-lfs is installed."""
    import atexit
    import signal
    wt = out / ".state" / f"wt-{sha[:8]}"
    wt.parent.mkdir(parents=True, exist_ok=True)
    env = {**GIT_ENV, "GIT_LFS_SKIP_SMUDGE": "1"}
    try:
        r = subprocess.run(["git", "-c", "core.longpaths=true", "-C", str(repo), "worktree", "add", "--detach", "--force",
                            str(wt), sha], capture_output=True, env=env, timeout=7200)
    except subprocess.TimeoutExpired:
        shutil.rmtree(wt, ignore_errors=True)
        return None, "checkout timed out"
    if r.returncode != 0:
        shutil.rmtree(wt, ignore_errors=True)
        subprocess.run(["git", "-C", str(repo), "worktree", "prune"], capture_output=True, env=GIT_ENV)
        return None, "git worktree add failed (disk space, permissions or path length)"
    def remove(*_a):
        subprocess.run(["git", "-C", str(repo), "worktree", "remove", "--force", str(wt)], capture_output=True, env=GIT_ENV)
        shutil.rmtree(wt, ignore_errors=True)
        subprocess.run(["git", "-C", str(repo), "worktree", "prune"], capture_output=True, env=GIT_ENV)
    atexit.register(remove)
    for sig in ("SIGTERM", "SIGINT", "SIGHUP"):
        if hasattr(signal, sig):
            try:
                signal.signal(getattr(signal, sig), lambda signum, frame: (remove(), sys.exit(128 + signum)))
            except (ValueError, OSError):
                pass
    try:
        names = set(git(wt, "ls-files").splitlines())
        attrs = (wt / ".gitattributes").read_text("utf-8", "replace") if (wt / ".gitattributes").exists() else ""
    except (RuntimeError, OSError):
        names, attrs = set(), ""
    engine = any(n.endswith(".uproject") for n in names) or any(n.startswith("ProjectSettings/") for n in names)
    if engine and "filter=lfs" in attrs:
        if shutil.which("git-lfs"):
            try:
                subprocess.run(["git", *NET_OPTS, "-C", str(wt), "lfs", "pull"], capture_output=True, env=net_env(),
                               timeout=7200, check=True)
                WT_LFS["status"] = "pulled"
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
                WT_LFS["status"] = "pull_failed"
        else:
            WT_LFS["status"] = "git_lfs_missing"
    return wt, None


SKIP_COMMITS: set = set()  # patch-equivalent copies left out of every count (filled before the history stages)
LINE_OF: dict = {}  # commit -> branch line (first-parent chain of a tip, measured branch first) for the pace check
MAX_LINES = 300


def shared_history(repo: Path, union: list, others: list) -> dict:
    """Does an uncounted remote hold most of the counted history, written mostly by other people? That is an engine or
    template fork (inherited history), not a backup mirror (same people) - a hint to pass --exclude-remote."""
    res = {"share": None, "flag": False}
    pos = [x for x in union if not x.startswith("^")]
    neg = [x[1:] for x in union if x.startswith("^")]
    try:
        total = int(git(repo, "rev-list", "--count", *pos, *(["--not", *neg] if neg else [])).strip() or 0)
    except RuntimeError:
        return res
    if not total:
        return res
    for r in others:
        try:
            inside = set(git(repo, "rev-list", *pos, *(["--not", *neg] if neg else [])).split())
            theirs = set(git(repo, "rev-list", f"--remotes={r}").split())
        except RuntimeError:
            continue
        both = inside & theirs
        share = len(both) / total
        res["share"] = round(max(res["share"] or 0, share), 3)
        own = inside - theirs
        if share <= 0.5 or not own:
            continue  # a mirror holds everything and the studio wrote nothing apart from it: same people, nothing to do
        def authors(shas):
            try:
                raw = git(repo, "show", "-s", "--format=%ae", *sorted(shas)[:2000])
            except RuntimeError:
                return set()
            return {x.strip().lower() for x in raw.splitlines() if x.strip()}
        a_both, a_own = authors(both), authors(own)
        if a_both and len(a_both & a_own) / len(a_both) < 0.5:
            res["flag"] = True
    return res


def branch_lines(repo: Path, primary, tips: list) -> dict:
    """Each commit's branch line: the first-parent chain of the measured branch first, then of every other tip (most
    commits first). Commits only reachable through a merge belong to the line that merged them (no line: 0)."""
    order = ([primary] if primary else []) + [t["sha"] for t in sorted(tips, key=lambda t: -(t.get("commits") or 0))
                                             if t["sha"] != primary]
    line_of = {}
    for i, tip in enumerate(order[:MAX_LINES], start=1):
        try:
            for sha in git(repo, "rev-list", "--first-parent", tip).split():
                line_of.setdefault(sha, i)
        except RuntimeError:
            continue
    return line_of
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"


def other_branches(repo: Path, primary: str, tips: list, union: list, pathspec: list, max_branches: int = 60,
                   max_files: int = 5000) -> dict:
    """Work that lives only on other branches (platform ports, console branches): per branch, commits not on the
    measured branch (cherry-picked copies left out) and source lines it adds that the measured branch does not already
    hold at the same path. Each added line is counted once across branches, so squash-merged and copied work is not
    counted again."""
    rows, seen, primary_lines, files_read = [], set(), {}, 0
    for t in sorted(tips, key=lambda t: (-t["commits"], t["sha"])):
        if t["sha"] == primary:
            continue
        only = [c for c in rev_list(repo, "--no-merges", f"{primary}..{t['sha']}", *pathspec) if c not in SKIP_COMMITS]
        if not only:
            continue
        row = {"commits_not_in_measured_branch": len(only), "source_lines_added": None, "last_commit": None}
        if len(rows) < max_branches:
            try:
                try:
                    base = git(repo, "merge-base", primary, t["sha"]).strip()
                except RuntimeError:  # unrelated history (an orphan branch): everything on it is its own
                    base = EMPTY_TREE
                diff = git(repo, "diff", "-U0", "--no-renames", "--no-color", "--no-ext-diff", base, t["sha"], *pathspec,
                           timeout=1800)
                added, path = 0, None
                for line in diff.splitlines():
                    if line.startswith("+++ "):
                        p = line[4:]
                        path = p[2:] if p.startswith("b/") else None
                        if path and (Path(path).suffix.lower() not in LANG_BY_EXT or vendor_kind(path) or is_test_path(path)):
                            path = None
                        if path and path not in primary_lines and files_read < max_files:
                            files_read += 1
                            try:
                                primary_lines[path] = {x.strip() for x in git(repo, "show", f"{primary}:{path}").splitlines()}
                            except RuntimeError:
                                primary_lines[path] = set()
                        continue
                    if path and line.startswith("+"):
                        s = line[1:].strip()
                        if s and s not in primary_lines.get(path, ()) and (path, s) not in seen:
                            seen.add((path, s))
                            added += 1
                row["source_lines_added"] = added
            except RuntimeError:
                pass
        try:
            row["last_commit"] = iso_day(int(git(repo, "log", "-1", "--format=%ct", t["sha"]).strip()))
        except (RuntimeError, ValueError):
            pass
        rows.append(row)
    only_total = len([c for c in rev_list(repo, "--no-merges", *union, "--not", primary, *pathspec) if c not in SKIP_COMMITS])
    lines = [r["source_lines_added"] for r in rows if r["source_lines_added"] is not None]
    return {"branches_with_own_work": len(rows), "commits_only_on_other_branches": only_total,
            "source_lines_added_on_other_branches": sum(lines) if rows else 0,
            "source_lines_label": "estimated", "source_lines_method":
                "non-blank lines added in source files on each branch since its branch point with the measured branch, "
                "minus lines the measured branch already holds at the same path, each line counted once across branches; "
                "third-party, generated and test files left out",
            "per_branch": rows}


def choose_ref(repo: Path, policy: str, pathspec: list, union: list, tips: list, head_sha, skip: int = 0) -> dict:
    """History to count. all (default) = the union of every counted branch, the checkout and tags, each commit once
    and cherry-picked copies once; auto = the deepest single branch; head = the checkout only."""
    def count(*rev):
        try:
            return int(git(repo, "rev-list", "--count", *rev, *pathspec).strip() or 0)
        except RuntimeError:
            return 0
    head = count(head_sha or "HEAD")
    best = max(tips, key=lambda t: (t["commits"], t["sha"]), default=None)
    out = {"policy": policy, "refs_considered": len(tips), "head_commits": head,
           "deepest_ref_commits": best["commits"] if best else head, "measured": "head", "measured_commits": head,
           "_rev": [head_sha or "HEAD"]}
    out["deeper_ref_exists"] = bool(best and best["commits"] >= head * 1.25 and best["commits"] - head >= 10)
    if policy == "all":
        raw = count(*union)
        out.update(measured="all_refs", _rev=list(union), commits_raw=raw, duplicate_patch_commits=skip,
                   measured_commits=raw - skip)
    elif policy == "auto" and out["deeper_ref_exists"]:
        out.update(measured="deepest_branch", measured_commits=best["commits"], _rev=[best["sha"]])
    return out



HISTORY_KEYS_KEPT_WHEN_SHALLOW = {"commits", "merge_commits", "non_merge_commits", "last_commit", "recency_days", "tags",
                                  "semver_tags", "branches", "history_shallow", "history_single_commit", "history_complete",
                                  "history_note"}


def null_history(g: dict, note: str) -> dict:
    """Shallow clones: history-derived counts and shares would describe a truncated history, so they are nulled."""
    for k in list(g):
        if k.startswith("_") or k in HISTORY_KEYS_KEPT_WHEN_SHALLOW:
            continue
        g[k] = None
    g["history_complete"] = False
    g["history_note"] = note
    g["_task_signals"] = None
    return g


def empty_history(reason: str) -> dict:
    keys = ("merge_commits", "non_merge_commits", "authors_human", "authors_bot", "bot_commits", "authors_with_10plus_commits",
            "top1_author_share", "top5_author_share", "first_commit", "last_commit", "span_days", "recency_days", "active_days",
            "active_months", "commits_by_year", "commits_by_month", "pre_cutoff_commits", "pre_cutoff_share",
            "commits_last_12_months", "tags", "semver_tags", "branches", "root_commit_count", "history_shallow",
            "conventional_commit_share_last_200", "pr_merged_count", "ai_coauthored_commits", "ai_agent_commits", "ai_assisted_share")
    g = {k: None for k in keys}
    g.update(commits=0 if reason == "no_commits" else None, history_single_commit=False, history_complete=False,
             history_note=reason, _root_commit_files=None, _fingerprints={"root_commits": [], "commit_sketch": []},
             _task_signals=None)
    return g


def count_prs(repo: Path, rev: list, pathspec: list):
    """Merged PRs on first-parent history only. A trailing (#N) counts only when the hosting service committed it."""
    sep, rec = "\x1f", "\x1e"
    try:
        raw = git(repo, "log", "--first-parent", f"--format={rec}%s{sep}%cn{sep}%ce{sep}%b", *rev, *pathspec)
    except RuntimeError:
        return None
    prs = set()
    for block in raw.split(rec):
        f = block.split(sep)
        if len(f) < 4:
            continue
        subject, cname, cemail, body = f[0], f[1], f[2].strip().lower(), f[3]
        m = PR_SUBJECT_RX.search(subject)
        if m:
            prs.add(next(x for x in m.groups() if x))
            continue
        m = PR_SQUASH_RX.search(subject)
        if m and (cemail == "noreply@github.com" or cname.strip() == "GitHub"):
            prs.add(m.group(1))
            continue
        m = MR_BODY_RX.search(body)
        if m:
            prs.add("mr" + m.group(1))
    return len(prs)


def stage_git(repo: Path, cutoff: str, rev: list, with_files: bool, pathspec: list) -> dict:
    """with_files=False is the simple-mode path: no per-commit line counts, so no task census or capacity."""
    sep, rec = "\x1f", "\x1e"
    fmt = rec + sep.join(["%H", "%P", "%ae", "%an", "%at", "%ct", "%ce", "%cn", "%s",
                          "%(trailers:key=Co-authored-by,valueonly,separator=%x1d)"])
    args = ["log", f"--format={fmt}", "--date-order"]
    if with_files:
        args += ["--numstat", "--no-renames"]
    raw = git_records(repo, rec, *args, *rev, *pathspec)
    cutoff_ts = dt.datetime.strptime(cutoff, "%Y-%m-%d").replace(tzinfo=dt.timezone.utc).timestamp()
    commits = merges = bot_commits = pre_cutoff = 0
    roots, shas, root_files = [], [], 0
    per_author = Counter()
    bot_authors = set()
    by_year, by_month = Counter(), Counter()
    days = set()
    first_ts = last_ts = None
    task = Counter()
    ai_coauthored = ai_agent = 0
    conventional = recent_subjects = 0
    for block in raw:
        if not block.strip():
            continue
        head, _, files_blob = block.partition("\n")
        fields = head.split(sep)
        if len(fields) < 10:
            continue
        sha, parents, email, name, at, ct, cemail, cname, subject, trailers = fields[:10]
        if sha in SKIP_COMMITS:
            continue
        commits += 1
        shas.append(sha)
        plist = parents.split()
        changes = []
        if with_files:
            for line in files_blob.splitlines():
                parts = line.split("\t", 2)
                if len(parts) == 3:
                    a_, d_, path = parts
                    changes.append((path, int(a_) if a_.isdigit() else 0, int(d_) if d_.isdigit() else 0))
        if not plist:
            roots.append(sha)
            root_files += len(changes)
        is_merge = len(plist) > 1
        merges += is_merge
        ts = float(at or ct or 0)
        first_ts = ts if first_ts is None else min(first_ts, ts)
        last_ts = ts if last_ts is None else max(last_ts, ts)
        d = dt.datetime.fromtimestamp(ts, tz=dt.timezone.utc)
        by_year[str(d.year)] += 1
        by_month[d.strftime("%Y-%m")] += 1
        days.add(d.strftime("%Y-%m-%d"))
        pre_cutoff += ts < cutoff_ts
        if trailers and ai_trailer(trailers):
            ai_coauthored += 1
        if ai_identity(name, email) or ai_identity(cname, cemail):
            ai_agent += 1
        if not is_merge and recent_subjects < 200:
            recent_subjects += 1
            conventional += bool(CONVENTIONAL_RX.match(subject))
        if BOT_RX.search(email) or BOT_RX.search(name):
            bot_commits += 1
            bot_authors.add(h(email.lower()))
            continue
        per_author[h(email.strip().lower() or name.strip().lower())] += 1
        if is_merge or not with_files:
            continue
        src = [c for c in changes if Path(c[0]).suffix.lower() in LANG_BY_EXT and not vendor_kind(c[0])]
        tests = [c for c in src if is_test_path(c[0])]
        impl = [c for c in src if not is_test_path(c[0])]
        churn = sum(c[1] + c[2] for c in src)
        dirs = len({str(Path(c[0]).parent) for c in src})
        noise = bool(NOISE_RX.search(subject))
        kind = commit_kind(subject, sum(c[2] for c in impl), len(impl))
        task[f"{kind}_commits"] += 1
        task["lines_changed_first_party"] += churn
        if FIX_RX.search(TRACKER_PREFIX_RX.sub("", subject)) and kind != "bugfix":
            task["fix_subject_not_corroborated"] += 1
        if noise:
            task["chore_commits"] += 1
            continue
        if len(tests) >= 5 and len(impl) < 3:
            task["bulk_test_commits"] += 1
        cr = CAPACITY_RULE
        if (len(impl) >= cr["min_impl_files"] and len(src) <= cr["max_files"] and dirs <= cr["max_dirs"]
                and cr["min_churn"] <= churn <= cr["max_churn"]):
            task["mineable_commits"] += 1
            task[f"{kind}_mineable"] += 1
        elif len(src) > cr["max_files"] or dirs > cr["max_dirs"]:
            task["too_spread_commits"] += 1
        tr = TASK_RULE
        in_band = impl and len(src) <= tr["max_files"] and dirs <= tr["max_dirs"] and tr["min_churn"] <= churn <= tr["max_churn"]
        if in_band and tests:
            task["with_tests_total"] += 1
            task[f"{kind}_with_tests"] += 1
            if kind == "bugfix":
                task["bugfix_with_regression_test"] += 1
        elif in_band:
            task[f"{kind}_source_only"] += 1
    counts = sorted(per_author.values(), reverse=True)
    total_h = sum(counts) or 1
    try:
        shallow = git(repo, "rev-parse", "--is-shallow-repository").strip() == "true"
    except RuntimeError:
        shallow = None
    try:
        tag_names = [t for t in git(repo, "tag", "--list").splitlines() if t.strip()]
        branches = len([b for b in git(repo, "branch", "--all", "--format=%(refname)").splitlines() if b.strip()])
        since = (dt.datetime.fromtimestamp(last_ts or time.time(), tz=dt.timezone.utc) - dt.timedelta(days=365)).timestamp()
        last12 = int(git(repo, "rev-list", "--count", f"--since={int(since)}", *rev, *pathspec).strip() or 0)
    except RuntimeError:
        tag_names, branches, last12 = [], None, None
    today = dt.datetime.now(dt.timezone.utc)
    single = commits == 1
    g = {
        "commits": commits, "merge_commits": merges, "non_merge_commits": commits - merges,
        "authors_human": len(counts), "authors_bot": len(bot_authors), "bot_commits": bot_commits,
        "authors_with_10plus_commits": sum(1 for c in counts if c >= 10),
        "top1_author_share": round(counts[0] / total_h, 3) if counts else None,
        "top5_author_share": round(sum(counts[:5]) / total_h, 3) if counts else None,
        "first_commit": iso_day(first_ts), "last_commit": iso_day(last_ts),
        "span_days": int((last_ts - first_ts) / 86400) if commits else 0,
        "recency_days": int((today.timestamp() - last_ts) / 86400) if last_ts else None,
        "active_days": len(days), "active_months": len(by_month),
        "commits_by_year": dict(sorted(by_year.items())), "commits_by_month": dict(sorted(by_month.items())),
        "pre_cutoff_commits": pre_cutoff, "pre_cutoff_share": round(pre_cutoff / commits, 3) if commits and not single else None,
        "commits_last_12_months": last12, "tags": len(tag_names),
        "semver_tags": sum(1 for t in tag_names if re.match(r"^v?\d+\.\d+(\.\d+)?", t)), "branches": branches,
        "root_commit_count": len(roots), "history_shallow": shallow, "history_single_commit": single,
        "history_complete": not shallow and not single, "history_note": "single-commit snapshot" if single else None,
        "conventional_commit_share_last_200": round(conventional / recent_subjects, 3) if recent_subjects else None,
        "pr_merged_count": count_prs(repo, rev, pathspec),
        "ai_coauthored_commits": ai_coauthored, "ai_agent_commits": ai_agent,
        "ai_assisted_share": round((ai_coauthored + ai_agent) / commits, 3) if commits and not single else None,
        "_root_commit_files": root_files if with_files else None,
        "_fingerprints": {"root_commits": sorted(h("root:" + r) for r in roots), "commit_sketch": bottom_k(shas)},
        "_task_signals": dict(task) if with_files else None,
    }
    if shallow:
        null_history(g, "shallow clone: history is truncated, so history-derived counts and shares are not reported")
    return g


# --------------------------------------------------------------------------
# stage: tree (every file in full mode, a sample in simple mode)
# --------------------------------------------------------------------------


def list_files(repo: Path) -> list:
    """Tracked files with blob ids and sizes."""
    try:
        raw = git(repo, "ls-files", "-s", "-z")
    except RuntimeError:
        raw = ""
    out = []
    for entry in raw.split("\0"):
        if not entry:
            continue
        meta, _, path = entry.partition("\t")
        parts = meta.split()
        if len(parts) >= 2 and parts[0] != "160000":
            out.append((path, parts[1]))
    if not out:
        for root, dirs, files in os.walk(repo):
            dirs[:] = [d for d in dirs if d not in VENDOR_DIRS and not d.startswith(".")]
            for f in files:
                out.append((Path(root, f).relative_to(repo).as_posix(), ""))
    return out


BRANCH_RX = re.compile(r"\b(if|elif|else if|for|foreach|while|case|catch|except|switch|match)\b|&&|\|\||\?\?")
FUNC_RX = {
    "Python": re.compile(r"^\s*(async\s+)?def\s+\w+", re.M),
    "GDScript": re.compile(r"^\s*func\s+\w+", re.M),
    "Go": re.compile(r"^func\s", re.M),
    "Rust": re.compile(r"\bfn\s+\w+"),
    "Ruby": re.compile(r"^\s*def\s+", re.M),
    "Lua": re.compile(r"\bfunction\b"),
    "JavaScript": re.compile(r"\bfunction\b|=>|^\s*(async\s+)?\w+\s*\([^)]*\)\s*\{", re.M),
    "TypeScript": re.compile(r"\bfunction\b|=>|^\s*(public|private|protected|static|async|\s)*\w+\s*\([^)]*\)\s*(:\s*[\w<>\[\], |]+)?\s*\{", re.M),
    "_default": re.compile(r"^\s*(?:(?:public|private|protected|internal|static|virtual|override|async|final|inline|const|unsafe|extern)\s+)*[\w:<>\[\],*&]+\s+\**\w+\s*\([^;{)]*\)\s*(?:const\s*)?(?:->\s*[\w:<>]+\s*)?\{?\s*$", re.M),
}


def read_text(path: Path, limit: int = 4_000_000) -> str | None:
    try:
        with path.open("rb") as f:
            data = f.read(limit)
    except OSError:
        return None
    if b"\0" in data[:8192]:
        return None
    return data.decode("utf-8", "replace")


def analyse_file(text: str, lang: str) -> dict:
    prefixes = LINE_COMMENT.get(lang, ("//",))
    code = comment = blank = 0
    in_block = False
    indents = []
    unit = 0
    for line in text.splitlines():
        s = line.strip()
        if not s:
            blank += 1
            continue
        if in_block:
            comment += 1
            in_block = "*/" not in s
            continue
        if prefixes == ("//",) and s.startswith("/*"):
            comment += 1
            in_block = "*/" not in s
            continue
        if s.startswith(prefixes):
            comment += 1
            continue
        code += 1
        lead = len(line[: len(line) - len(line.lstrip(" \t"))].expandtabs(4))
        if lead and (unit == 0 or lead < unit):
            unit = max(2, lead)
        indents.append(lead)
    indents.sort()
    p98 = pct(indents, 0.98) or 0
    return {"code": code, "comment": comment, "blank": blank, "nesting": (p98 // unit) if unit else 0,
            "branches": len(BRANCH_RX.findall(text)), "functions": len(FUNC_RX.get(lang, FUNC_RX["_default"]).findall(text))}


def stage_tree(repo: Path, sample: int | None, seed: int = 7) -> dict:
    """sample=None reads every file; otherwise reads `sample` source files and scales by bytes."""
    files = list_files(repo)
    langs = defaultdict(Counter)
    other, families = Counter(), Counter()
    loc_split = Counter()
    blobs = []
    src_sizes, comment_ratios = [], []
    big500 = big1000 = deep = 0
    branches = functions = 0
    test_files = test_code = tests_declared = mocks = asserts = 0
    llm_markers = generated_markers = health = metrics = 0
    nestings = []
    top_dirs = set()
    seeds = notebooks = 0
    candidates = []
    for rel, blob in files:
        if blob:
            blobs.append(blob)
        ext = Path(rel).suffix.lower()
        if ext == ".ipynb":
            notebooks += 1
        if SEED_RX.search(rel) and not is_test_path(rel) and "migration" not in rel.lower():
            seeds += 1
        vk = vendor_kind(rel)
        lang = LANG_BY_EXT.get(ext)
        if lang is None:
            if ext in NON_CODE_LANGS:
                other[NON_CODE_LANGS[ext]] += 1
            else:
                families[family_of(ext)] += 1
            continue
        candidates.append((rel, lang, vk))
    sampled = candidates
    scale_note = None
    if sample is not None and len(candidates) > sample:
        rnd = random.Random(seed)
        sampled = rnd.sample(candidates, sample)
        scale_note = f"{sample} of {len(candidates)} source files read; totals scaled by file size"
    bytes_by_lang, sampled_bytes_by_lang = Counter(), Counter()
    if sample is not None:
        for rel, lang, vk in candidates:
            if vk is None:
                try:
                    bytes_by_lang[lang] += (repo / rel).stat().st_size
                except OSError:
                    pass
    for rel, lang, vk in sampled:
        text = read_text(repo / rel)
        if text is None:
            continue
        head = text[:600]
        if vk is None and GENERATED_MARKER.search(head):
            vk = "generated"
            generated_markers += 1
        a = analyse_file(text, lang)
        if vk:
            loc_split[vk] += a["code"]
            continue
        loc_split["first_party"] += a["code"]
        if sample is not None:
            sampled_bytes_by_lang[lang] += len(text.encode("utf-8", "replace"))
        L = langs[lang]
        L["files"] += 1
        L["code_lines"] += a["code"]
        L["comment_lines"] += a["comment"]
        L["blank_lines"] += a["blank"]
        if a["code"] + a["comment"]:
            comment_ratios.append(a["comment"] / (a["code"] + a["comment"]))
        if is_test_path(rel):
            test_files += 1
            test_code += a["code"]
            L["test_files"] += 1
            tests_declared += len(TEST_CASE_RX.findall(text))
            mocks += len(MOCK_RX.findall(text))
            asserts += len(ASSERT_RX.findall(text))
            continue
        src_sizes.append(a["code"])
        branches += a["branches"]
        functions += a["functions"]
        nestings.append(a["nesting"])
        deep += a["nesting"] >= 5
        big500 += a["code"] > 500
        big1000 += a["code"] > 1000
        llm_markers += len(LLM_MARKER_RX.findall(text))
        health += bool(HEALTH_RX.search(text))
        metrics += bool(METRICS_RX.search(text))
        if "/" in rel:
            top_dirs.add(h(rel.split("/")[0]))
    if sample is not None:  # scale sampled counts to the whole tree by bytes per language
        for lang, L in langs.items():
            f = bytes_by_lang[lang] / sampled_bytes_by_lang[lang] if sampled_bytes_by_lang[lang] else 1.0
            for k in list(L):
                L[k] = int(round(L[k] * f))
    src_sizes.sort()
    nestings.sort()
    code_total = sum(v["code_lines"] for v in langs.values())
    if sample is not None and loc_split["first_party"]:
        f_all = code_total / loc_split["first_party"]
        test_code = int(test_code * f_all)
        tests_declared = int(tests_declared * f_all)
    src_code = code_total - test_code
    sourcing = {
        "loc_first_party": code_total,
        "loc_third_party": loc_split["third_party"] if sample is None else None,
        "loc_generated": loc_split["generated"] if sample is None else None,
        "seed_data_files": seeds, "notebooks": notebooks,
    }
    return {
        "mode_note": scale_note,
        "languages": {k: dict(v) for k, v in sorted(langs.items(), key=lambda kv: -kv[1]["code_lines"])},
        "code_lines_total": code_total,
        "code_lines_definition": "non-blank lines that are not comments, tracked first-party files",
        "nonblank_lines_total": code_total + sum(v["comment_lines"] for v in langs.values()),
        "comment_lines_total": sum(v["comment_lines"] for v in langs.values()),
        "source_files": sum(v["files"] for v in langs.values()) - sum(v.get("test_files", 0) for v in langs.values()),
        "tracked_files": len(files),
        "vendored_or_generated_files_skipped": sum(1 for _, _, vk in candidates if vk),
        "config_and_docs_files": dict(other.most_common()),
        "other_files_by_family": dict(families.most_common()),
        "median_file_lines": pct(src_sizes, 0.5), "p90_file_lines": pct(src_sizes, 0.9),
        "files_over_500_lines": big500 if sample is None else None,
        "files_over_1000_lines": big1000 if sample is None else None,
        "jvm_dotnet_share": round(sum(langs[x]["code_lines"] for x in ("Java", "Kotlin", "Scala", "C#") if x in langs) / code_total, 3) if code_total else None,
        "_tests": {"test_files": sum(v.get("test_files", 0) for v in langs.values()), "test_code_lines": test_code,
                   "test_to_source_line_ratio": round(test_code / src_code, 3) if src_code else None,
                   "tests_declared": tests_declared,
                   "mock_calls": mocks if sample is None else None, "assertions": asserts if sample is None else None},
        "_logic": {"functions_estimate": functions, "branch_points": branches,
                   "branches_per_kloc": round(branches / (sum(src_sizes) / 1000), 1) if sum(src_sizes) else None,
                   "max_nesting_levels": pct(nestings, 0.95) or 0, "files_nesting_5plus": deep,
                   "files_nesting_5plus_share": round(deep / len(nestings), 3) if nestings else None,
                   "top_level_modules": len(top_dirs), "source_code_lines": src_code},
        "_authenticity": {"comment_ratio_median": round(pct(sorted(comment_ratios), 0.5), 3) if comment_ratios else None,
                          "llm_phrase_hits": llm_markers, "generated_marker_files": generated_markers},
        "_observability": {"health_endpoint": health > 0, "metrics": metrics > 0},
        "_sourcing": sourcing,
        "_content_sketch": bottom_k(blobs),
    }


# --------------------------------------------------------------------------
# stage: repository signals (docs, hygiene, CI, dependencies, frameworks)
# --------------------------------------------------------------------------


DEMO_PHRASES = {  # explicit statements in the README, not single words
    "generator_boilerplate": r"bootstrapped with \[?create[- ]react[- ]app|this template should help|generated by create-next-app|"
                             r"this project was generated with \[?angular cli",
    "template_or_starter": r"\bthis (?:is an? )?(?:project |repo(?:sitory)? )?(?:is )?(?:a |an )?(?:simple )?(?:template|starter|boilerplate)\b|"
                           r"\b(?:starter|template) (?:kit|project|repo(?:sitory)?) for\b|use this template",
    "tutorial_or_course": r"\b(?:follow(?:ing)? (?:along )?(?:with )?(?:the|this|a) tutorial|tutorial series|course project|"
                          r"homework|class assignment|bootcamp)\b",
    "hello_world": r"\bhello,? world\b",
}


def stage_signals(repo: Path) -> dict:
    names = [p for p, _ in list_files(repo)]
    base = Counter(Path(p).name for p in names)
    lower = {p.lower() for p in names}
    root_files = {p for p in names if "/" not in p}

    def read(p, limit=300_000):
        return read_text(repo / p, limit) or ""

    readme = next((p for p in sorted(root_files) if p.lower().startswith("readme")), None)
    readme_text = read(readme) if readme else ""
    manifests_text = ""
    for p in names:
        if Path(p).name in ("package.json", "pyproject.toml", "requirements.txt", "go.mod", "Cargo.toml", "pom.xml",
                            "build.gradle", "build.gradle.kts", "Gemfile", "composer.json", "pubspec.yaml", "Pipfile",
                            "setup.py", "setup.cfg", "manifest.json") and not vendor_kind(p):
            manifests_text += read(p, 200_000) + "\n"
    deps_runtime = deps_dev = 0
    for p in names:
        if Path(p).name == "package.json" and not vendor_kind(p):
            try:
                pkg = json.loads(read(p))
                deps_runtime += len(pkg.get("dependencies") or {})
                deps_dev += len(pkg.get("devDependencies") or {})
            except ValueError:
                pass
        elif Path(p).name == "requirements.txt" and not vendor_kind(p):
            deps_runtime += sum(1 for line in read(p).splitlines() if line.strip() and not line.startswith(("#", "-")))
        elif Path(p).name == "go.mod":
            deps_runtime += len(re.findall(r"^\s+[\w.\-/]+\s+v\d", read(p), re.M))
        elif Path(p).name == "Cargo.toml":
            m = re.search(r"\[dependencies\](.*?)(\n\[|\Z)", read(p), re.S)
            deps_runtime += len(re.findall(r"^\w[\w-]*\s*=", m.group(1), re.M)) if m else 0
    ci_files = [p for p in names if any(p == m or p.startswith(m + "/") for m in CI_MARKERS)]
    ci_text = "\n".join(read(p, 100_000) for p in ci_files[:50]).lower()
    ci = sorted({tool for m, tool in CI_MARKERS.items() if any(p == m or p.startswith(m + "/") for p in names)})
    lint = sorted({tool for f, tool in LINT_FILES.items() if base.get(f)})
    if re.search(r"\[tool\.(ruff|black|isort|mypy|pylint)\]", manifests_text):
        lint = sorted(set(lint) | set(re.findall(r"\[tool\.(ruff|black|isort|mypy|pylint)\]", manifests_text)))
    frameworks = sorted(k for k, rx in FRAMEWORKS.items() if re.search(rx, manifests_text, re.I))
    deps_lower = manifests_text.lower()
    return {
        "docs": {"readme": readme is not None, "readme_lines": len(readme_text.splitlines()) if readme else 0,
                 "readme_sections": len(re.findall(r"^#{1,3} ", readme_text, re.M)),
                 "changelog": any(p.lower().startswith(("changelog", "history.md", "changes")) for p in root_files),
                 "contributing": any(p.lower().startswith("contributing") for p in names),
                 "license": any(p.lower().startswith(("license", "licence", "copying")) for p in root_files),
                 "pr_template": any("pull_request_template" in p for p in lower),
                 "issue_templates": any("issue_template" in p for p in lower),
                 "docs_folder_files": sum(1 for p in names if p.lower().startswith("docs/"))},
        "environment": {"dockerfiles": sum(1 for p in names if Path(p).name.lower().startswith("dockerfile")),
                        "compose": any(Path(p).name in ("docker-compose.yml", "docker-compose.yaml", "compose.yaml", "compose.yml") for p in names),
                        "devcontainer": any(p.startswith(".devcontainer") for p in names),
                        "nix": any(Path(p).name in ("flake.nix", "shell.nix", "default.nix") for p in names),
                        "env_example": any(Path(p).name in (".env.example", ".env.sample", ".env.template", "env.example") for p in names),
                        "env_files_committed": sum(1 for p in names if Path(p).name in (".env", ".env.local", ".env.production"))},
        "hygiene": {"linters_and_formatters": lint, "dep_update_tooling": sorted(
                        {t for t, f in (("dependabot", ".github/dependabot.yml"), ("renovate", "renovate.json")) if f in names}
                        | ({"renovate"} if base.get(".renovaterc") or base.get(".renovaterc.json") else set())),
                    "coverage_tooling": sorted({t for t, f in (("codecov", "codecov.yml"), ("coveralls", ".coveralls.yml"),
                                                               ("nyc", ".nycrc"), ("coverage.py", ".coveragerc")) if base.get(f)}
                                               | ({"jest"} if "coveragethreshold" in deps_lower else set())),
                    "coverage_threshold_set": bool(re.search(r"coverageThreshold|fail_under|--cov-fail-under|minimum_coverage", manifests_text + ci_text, re.I))},
        "ci": {"systems": ci, "config_files": len(ci_files),
               "runs_tests": bool(re.search(r"\b(test|pytest|jest|vitest|go test|cargo test|rspec|phpunit|dotnet test|gradle\w* test|mvn\w* test)\b", ci_text)),
               "runs_lint": bool(re.search(r"\b(lint|eslint|ruff|flake8|golangci|clippy|rubocop|prettier --check)\b", ci_text)),
               "runs_typecheck": bool(re.search(r"\b(tsc|mypy|pyright|typecheck|type-check)\b", ci_text)),
               "deploys": bool(re.search(r"\b(deploy|publish|release)\b", ci_text)),
               "dependency_audit": bool(re.search(r"(npm audit|pip-audit|safety check|snyk|trivy|osv-scanner|cargo audit|govulncheck)", ci_text))},
        "dependencies": {"package_managers": sorted({t for f, t in MANIFESTS.items() if base.get(f) and t not in ("docker", "docker-compose", "make", "cmake")}),
                         "manifests": sum(1 for p in names if Path(p).name in MANIFESTS and not vendor_kind(p)),
                         "lockfiles": sorted(f for f in base if f in LOCKFILES),
                         "direct_runtime": deps_runtime, "direct_dev": deps_dev},
        "frameworks": frameworks,
        "observability": {"logging": sorted(x for x in LOGGING if re.search(rf"[\"'\s/]{re.escape(x)}[\"'@\s=<>~^]", deps_lower)),
                          "error_tracking": sorted(x for x in ERROR_TRACKING if x in deps_lower)},
        "iac": {"terraform_files": sum(1 for p in names if p.endswith(".tf")),
                "kubernetes_manifests": sum(1 for p in names if p.endswith((".yaml", ".yml")) and re.search(r"(^|/)(k8s|kubernetes|manifests|deploy)(/|$)", p)),
                "helm_charts": sum(1 for p in names if Path(p).name == "Chart.yaml"),
                "ansible": any(re.search(r"(^|/)(playbooks?|roles)/", p) for p in names),
                "pulumi": any(Path(p).name.startswith("Pulumi.") for p in names),
                "cloudformation": sum(1 for p in names if re.search(r"(cloudformation|cfn).*\.(ya?ml|json)$", p, re.I))},
        "workspaces": {"monorepo_tooling": sorted({t for t, f in (("pnpm", "pnpm-workspace.yaml"), ("lerna", "lerna.json"), ("nx", "nx.json"),
                                                                ("turbo", "turbo.json"), ("rush", "rush.json"), ("go-work", "go.work")) if f in names}
                                                  | ({"npm-workspaces"} if '"workspaces"' in manifests_text else set())),
                       "package_roots": len({str(Path(p).parent) for p in names if Path(p).name in ("package.json", "pyproject.toml", "go.mod", "Cargo.toml", "pom.xml") and not vendor_kind(p)})},
        "demo_words": {k: True for k, rx in DEMO_PHRASES.items() if re.search(rx, readme_text, re.I)},
        "scaffolds": scaffold_hits(names),
    }


# Test runners only (never app frameworks): (name, manifest regex, config file names)
TEST_RUNNERS = [
    ("pytest", r"\bpytest\b", ("pytest.ini", "conftest.py")),
    ("jest", r"[\"']jest[\"']\s*:", ("jest.config.js", "jest.config.ts", "jest.config.cjs", "jest.config.mjs")),
    ("vitest", r"[\"']vitest[\"']\s*:", ("vitest.config.ts", "vitest.config.js", "vitest.config.mts")),
    ("mocha", r"[\"']mocha[\"']\s*:", (".mocharc.json", ".mocharc.js", ".mocharc.yml")),
    ("jasmine", r"[\"']jasmine[\"']\s*:", ("jasmine.json",)),
    ("karma", r"[\"']karma[\"']\s*:", ("karma.conf.js",)),
    ("playwright", r"@playwright/test", ("playwright.config.ts", "playwright.config.js")),
    ("cypress", r"[\"']cypress[\"']\s*:", ("cypress.config.ts", "cypress.config.js", "cypress.json")),
    ("junit", r"junit-jupiter|<artifactId>junit</artifactId>|junit:junit|org\.junit", ()),
    ("testng", r"\btestng\b", ("testng.xml",)),
    ("nunit", r"\bNUnit\b", ()),
    ("xunit", r"\bxunit\b", ()),
    ("mstest", r"MSTest\.TestFramework", ()),
    ("unity-test-framework", r"com\.unity\.test-framework", ()),
    ("phpunit", r"phpunit/phpunit", ("phpunit.xml", "phpunit.xml.dist")),
    ("rspec", r"\brspec\b", (".rspec",)),
    ("minitest", r"\bminitest\b", ()),
    ("gut", r"", ("addons/gut/plugin.cfg",)),
    ("googletest", r"\bgtest\b|GTest::|googletest", ()),
    ("catch2", r"\bCatch2\b", ()),
    ("flutter_test", r"flutter_test:", ()),
]


def detect_test_frameworks(repo: Path, names: list) -> list:
    """Test tools named by manifests, config files or test-file conventions. App frameworks never appear here."""
    first_party = [p for p in names if not vendor_kind(p)]
    base = {Path(p).name for p in first_party}
    text = ""
    for p in first_party:
        n = Path(p).name
        if n in ("package.json", "pyproject.toml", "requirements.txt", "requirements-dev.txt", "setup.cfg", "setup.py", "tox.ini",
                 "Pipfile", "pom.xml", "build.gradle", "build.gradle.kts", "Gemfile", "composer.json", "pubspec.yaml",
                 "CMakeLists.txt", "manifest.json", "packages.config") or n.endswith(".csproj"):
            text += (read_text(repo / p, 200_000) or "") + "\n"
    found = set()
    for name, rx, cfgs in TEST_RUNNERS:
        if (rx and re.search(rx, text)) or any(c in base or c in first_party for c in cfgs):
            found.add(name)
    tests = [p for p in first_party if is_test_path(p)]
    if any(p.endswith("_test.go") for p in tests):
        found.add("go-test")
    if "Cargo.toml" in base and (any(p.endswith(".rs") for p in tests) or "#[test]" in "".join(
            (read_text(repo / p, 100_000) or "") for p in first_party if p.endswith(".rs"))[:5_000_000]):
        found.add("cargo-test")
    if "mix.exs" in base and any(p.endswith("_test.exs") for p in tests):
        found.add("exunit")
    py_tests = [p for p in tests if p.endswith(".py")]
    if py_tests and "pytest" not in found:
        if any(re.search(r"^\s*(import unittest|from unittest)", read_text(repo / p, 50_000) or "", re.M) for p in py_tests[:50]):
            found.add("unittest")
    return sorted(found)


# --------------------------------------------------------------------------
# stage: build probe
# --------------------------------------------------------------------------

OFFLINE_ENV = {"CI": "1", "GOFLAGS": "-mod=mod", "GOPROXY": "off", "CARGO_NET_OFFLINE": "true", "npm_config_offline": "true",
               "PIP_NO_INDEX": "1", "DOTNET_CLI_TELEMETRY_OPTOUT": "1", "NUGET_PACKAGES": os.environ.get("NUGET_PACKAGES", "")}
CREDENTIAL_ENV_RX = re.compile(r"(TOKEN|SECRET|PASSWORD|PASSWD|API_KEY|ACCESS_KEY|PRIVATE_KEY|CREDENTIAL|^AWS_|^GH_|^GITHUB_|^NPM_|^PYPI_|^AZURE_|^GOOGLE_APPLICATION)", re.I)
RUNNER_ORDER = ("npm", "python", "go", "cargo", "dotnet", "maven", "gradle")
RUNNER_MANIFESTS = {"package.json": "npm", "pyproject.toml": "python", "setup.py": "python", "requirements.txt": "python",
                    "go.mod": "go", "Cargo.toml": "cargo", "pom.xml": "maven", "build.gradle": "gradle", "build.gradle.kts": "gradle"}
BUILD_CMDS = {  # (build, test, list tests)
    "npm": (["npm", "run", "build", "--if-present"], ["npm", "test", "--silent"], None),
    "python": (["{py}", "-m", "compileall", "-q", "-x", r"[/\\](tests?|testing|test_?data|fixtures?)[/\\]", "."], ["{py}", "-m", "pytest", "-q", "-p", "no:cacheprovider"],
               ["{py}", "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider"]),
    "go": (["go", "build", "./..."], ["go", "test", "-v", "./..."], ["go", "test", "-list", ".", "./..."]),
    "cargo": (["cargo", "build", "--offline"], ["cargo", "test", "--offline"], ["cargo", "test", "--offline", "--", "--list"]),
    "maven": (["mvn", "-o", "-q", "compile"], ["mvn", "-o", "test"], None),
    "gradle": (["./gradlew", "--offline", "assemble"], ["./gradlew", "--offline", "test"], None),
    "dotnet": (["dotnet", "build", "--no-restore"], ["dotnet", "test", "--no-restore", "--no-build"],
               ["dotnet", "test", "--no-restore", "--no-build", "--list-tests"]),
}
RESULT_PARSERS = [  # (passed, failed) from a test runner's summary, counts only
    (re.compile(r"(\d+) passed"), re.compile(r"(\d+) failed")),                                  # pytest, jest, vitest
    (re.compile(r"test result: \w+\. (\d+) passed"), re.compile(r"; (\d+) failed")),            # cargo
    (re.compile(r"Passed:\s+(\d+)"), re.compile(r"Failed:\s+(\d+)")),                             # dotnet
]
# Failure attribution. ENVIRONMENT = this machine lacks a tool, package, SDK or network; the repo is not blamed.
ENV_FAILURE_RX = re.compile(
    r"(command not found|is not recognized as an internal|No module named|ModuleNotFoundError|Cannot find module|MODULE_NOT_FOUND|"
    r"ERR_MODULE_NOT_FOUND|ENOTFOUND|EAI_AGAIN|ECONNREFUSED|getaddrinfo|network is unreachable|could not resolve host|"
    r"module lookup disabled|GOPROXY=off|cannot find module providing|no required module provides|missing go\.sum entry|"
    r"no matching package named|failed to download|attempting to make an HTTP request, but --offline|Could not resolve dependencies|"
    r"Could not resolve all|Cannot access .* in offline mode|JAVA_HOME|No Java runtime|Unable to locate a Java|"
    r"compatible \.NET SDK was not found|Unable to find package|NU1101|NU1301|assets file .* not found|pkg-config|"
    r"EBADENGINE|Unsupported engine|requires a different Python|xcrun: error|cannot open shared object file|"
    r"fatal error: [^\n]*: No such file or directory|ImportError: lib|sh: \S+: not found|env: \S+: No such file|"
    r"dyld\[\d+\]: |dyld: Library not loaded|Bad CPU type in executable)", re.I)
REPO_FAILURE_RX = re.compile(
    r"(SyntaxError|IndentationError|TabError|error TS\d+|error\[E\d+\]|cannot find symbol|COMPILATION ERROR|BUILD FAILED|"
    r"undefined: |syntax error|error CS\d+|TypeError|ReferenceError|NameError|AssertionError|AttributeError|--- FAIL|"
    r"\bFAILED\b|Tests? failed|\d+ failed|error: could not compile)", re.I)
NO_TEST_SCRIPT_RX = re.compile(r"(Missing script: \"?test|no test specified|no tests ran|collected 0 items|no test files)", re.I)


def classify_failure(text: str, timed_out: bool) -> str:
    if timed_out:
        return "timeout"
    if ENV_FAILURE_RX.search(text or ""):
        return "environment"
    if REPO_FAILURE_RX.search(text or ""):
        return "repo"
    return "unknown"


def parse_results(text: str, runner: str):
    if runner == "go":
        p, f = len(re.findall(r"^\s*--- PASS", text, re.M)), len(re.findall(r"^\s*--- FAIL", text, re.M))
        return (p, f) if p or f else (None, None)
    if runner in ("maven", "gradle"):
        runs = re.findall(r"Tests run: (\d+), Failures: (\d+), Errors: (\d+)", text)
        if runs:
            r = runs[-1]
            failed = int(r[1]) + int(r[2])
            return int(r[0]) - failed, failed
    for prx, frx in RESULT_PARSERS:
        ps = [int(x) for x in prx.findall(text)]
        if ps:
            return sum(ps) if runner == "cargo" else ps[-1], sum(int(x) for x in frx.findall(text)) if runner == "cargo" else int((frx.findall(text) or [0])[-1])
    if runner == "python":
        fs = re.findall(r"(\d+) failed", text)
        if fs:
            return 0, int(fs[-1])
    return None, None


def parse_listed(text: str, runner: str):
    """Number of tests a runner lists without running them."""
    if runner == "python":
        m = re.findall(r"(\d+) tests? collected|collected (\d+) items?", text)
        if m:
            return int(next(x for x in m[-1] if x))
        n = len(re.findall(r"^\S+::\S+", text, re.M))
        return n if n else (0 if "no tests collected" in text.lower() else None)
    if runner == "go":
        return len(re.findall(r"^(Test|Benchmark|Example|Fuzz)\w*$", text, re.M))
    if runner == "cargo":
        return len(re.findall(r": (test|bench)$", text, re.M))
    if runner == "dotnet":
        _, _, tail = text.partition("The following Tests are available:")
        return len([x for x in tail.splitlines() if x.startswith((" ", "\t")) and x.strip()]) if tail else None
    return None


RUNNER_EXTS = {"npm": {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".mts", ".vue", ".svelte"}, "python": {".py"},
               "go": {".go"}, "cargo": {".rs"}, "dotnet": {".cs", ".fs", ".vb"}, "maven": {".java", ".kt", ".scala", ".groovy"},
               "gradle": {".java", ".kt", ".scala", ".groovy"}}


def project_roots(names: list) -> list:
    """(folder, runner, source files under it), largest first. Nested roots of the same runner are left to their parent."""
    by_dir = defaultdict(set)
    for p in names:
        if vendor_kind(p):
            continue
        n = Path(p).name
        runner = RUNNER_MANIFESTS.get(n) or ("dotnet" if n.endswith((".sln", ".csproj")) else None)
        if runner:
            by_dir[Path(p).parent.as_posix()].add(runner)
    roots = []
    for d, runners in by_dir.items():
        prefix = "" if d == "." else d + "/"
        for runner in (r for r in RUNNER_ORDER if r in runners):
            if runner == "gradle" and "maven" in runners:
                continue
            if any(o != d and (o == "." or d.startswith(o + "/")) and runner in rs for o, rs in by_dir.items()):
                continue  # a nested project of the same kind is built by its parent
            exts = RUNNER_EXTS[runner]
            weight = sum(1 for p in names if p.startswith(prefix) and Path(p).suffix.lower() in exts and not vendor_kind(p))
            roots.append((d, runner, weight))
    roots.sort(key=lambda r: (-r[2], r[0].count("/"), r[0]))
    return roots


def build_env(scratch_home: str | None) -> dict:
    env = {k: v for k, v in os.environ.items() if not CREDENTIAL_ENV_RX.search(k)}
    env.update(OFFLINE_ENV)
    if scratch_home:
        env.update(HOME=scratch_home, XDG_CACHE_HOME=os.path.join(scratch_home, ".cache"), npm_config_userconfig=os.path.join(scratch_home, ".npmrc"))
    return env


def probe_root(repo: Path, rel: str, runner: str, level: str, timeout: int, install: bool, scratch: str | None,
               test_tools: list) -> dict:
    cwd = repo if rel == "." else repo / rel
    r = {"runner": runner, "depth": 0 if rel == "." else rel.count("/") + 1, "status": None, "failure_class": None,
         "dependencies_present": None, "install_attempted": False, "install_ok": None, "build_ok": None,
         "tests_collected": None, "tests_ran": None, "tests_passed": None, "tests_failed": None, "timed_out": False, "seconds": 0}
    t0 = time.time()
    py = sys.executable
    env = build_env(scratch)

    def run(cmd, extra_env=None, t=timeout):
        cmd = [py if c == "{py}" else c for c in cmd]
        try:
            e = {k: v for k, v in {**env, **(extra_env or {})}.items() if v is not None}
            pr = subprocess.run(cmd, cwd=cwd, capture_output=True, timeout=t, check=False, env=e)
            return pr.returncode, (pr.stdout + pr.stderr).decode("utf-8", "replace")[-200_000:]
        except subprocess.TimeoutExpired:
            r["timed_out"] = True
            return None, ""
        except OSError as e:
            return None, f"command not found: {type(e).__name__}"

    build_cmd, test_cmd, list_cmd = BUILD_CMDS[runner]
    tool = build_cmd[0]
    if runner == "gradle" and not (cwd / "gradlew").exists():
        build_cmd, test_cmd = (["gradle", "--offline", "assemble"], ["gradle", "--offline", "test"])
        tool = "gradle"
    if tool not in ("{py}",) and not tool.startswith("./") and shutil.which(tool) is None:
        r.update(status="environment_missing", failure_class="environment")
        return r
    if install:
        net = {k: None for k in ("GOPROXY", "GOFLAGS", "CARGO_NET_OFFLINE", "npm_config_offline", "PIP_NO_INDEX")}  # unset: network on
        cmds = []
        if runner == "npm":
            if (cwd / "pnpm-lock.yaml").exists() and shutil.which("pnpm"):
                cmds = [["pnpm", "install", "--frozen-lockfile"]]
            elif (cwd / "yarn.lock").exists() and shutil.which("yarn"):
                cmds = [["yarn", "install", "--frozen-lockfile"]]
            elif (cwd / "package-lock.json").exists():
                cmds = [["npm", "ci", "--no-audit", "--no-fund"]]
            else:
                cmds = [["npm", "install", "--no-audit", "--no-fund"]]
        elif runner == "python":
            venv = os.path.join(scratch, f"venv-{h(rel, 8)}")
            code, _ = run([sys.executable, "-m", "venv", venv], net)
            target = []
            if code == 0:
                py = os.path.join(venv, "Scripts" if os.name == "nt" else "bin", "python")
            else:  # some interpreters cannot build a venv with pip; install into a scratch folder instead
                tdir = os.path.join(scratch, f"site-{h(rel, 8)}")
                target = ["--target", tdir]
                env["PYTHONPATH"] = tdir + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
            pip = ["{py}", "-m", "pip", "install", "-q", "--disable-pip-version-check", *target]
            for req in ("requirements.txt", "requirements-dev.txt", "requirements_dev.txt", "requirements-test.txt",
                        "requirements/dev.txt", "requirements/tests.txt", "requirements/test.txt"):
                if (cwd / req).exists():
                    cmds.append([*pip, "-r", req])
            if (cwd / "pyproject.toml").exists() or (cwd / "setup.py").exists():
                cmds.append([[*pip, "."]] if target else [[*pip, "-e", "."], [*pip, "."]])  # alternatives, first that works
            if "pytest" in test_tools or "unittest" not in test_tools:
                cmds.append([*pip, "pytest"])
        elif runner == "go":
            cmds = [["go", "mod", "download"]]
        elif runner == "cargo":
            cmds = [["cargo", "fetch"]]
        elif runner == "dotnet":
            cmds = [["dotnet", "restore"]]
        elif runner == "maven":
            cmds = [["mvn", "-q", "dependency:go-offline"]]
        elif runner == "gradle":
            cmds = [[build_cmd[0], "dependencies", "-q"]]
        r["install_attempted"] = True
        ok, text = True, ""
        for c in cmds:
            for alt in (c if isinstance(c[0], list) else [c]):
                code, text = run(alt, net)
                if code == 0:
                    break
            if code != 0:
                ok = False
                break
        r["install_ok"] = ok
        if not ok:
            r.update(status="timed_out" if r["timed_out"] else "environment_missing",
                     failure_class="timeout" if r["timed_out"] else "environment", seconds=round(time.time() - t0, 1))
            return r
    if runner == "npm":
        r["dependencies_present"] = (cwd / "node_modules").is_dir() or (repo / "node_modules").is_dir()
        if not r["dependencies_present"]:
            r.update(status="environment_missing", failure_class="environment")
            return r
    code, text = run(build_cmd)
    if code is None and not r["timed_out"]:
        r.update(status="environment_missing", failure_class="environment", seconds=round(time.time() - t0, 1))
        return r
    r["build_ok"] = None if code is None else code == 0
    if not r["build_ok"]:
        fc = classify_failure(text, r["timed_out"])
        r.update(failure_class=fc, status={"environment": "environment_missing", "timeout": "timed_out"}.get(fc, "build_failed"))
        if fc in ("environment", "timeout"):
            r["build_ok"] = None
        r["seconds"] = round(time.time() - t0, 1)
        return r
    if list_cmd:
        code, text = run(list_cmd)
        if code is not None and not ENV_FAILURE_RX.search(text):
            r["tests_collected"] = parse_listed(text, runner)
            if r["dependencies_present"] is None:
                r["dependencies_present"] = True
        elif ENV_FAILURE_RX.search(text or ""):
            r["dependencies_present"] = False
    elif r["dependencies_present"] is None:
        r["dependencies_present"] = True
    r["status"] = "built"
    if level == "full":
        code, text = run(test_cmd)
        passed, failed = parse_results(text, runner)
        if passed is None and (code is None or code != 0):
            fc = classify_failure(text, r["timed_out"])
            if NO_TEST_SCRIPT_RX.search(text):
                r.update(tests_ran=False, status="built_no_test_command")
            elif fc in ("environment", "timeout"):
                r.update(tests_ran=False, failure_class=fc, status="environment_missing" if fc == "environment" else "timed_out")
            else:
                r.update(tests_ran=True, failure_class=fc, status="tests_failed")
        else:
            r.update(tests_ran=True, tests_passed=passed, tests_failed=failed,
                     status="tests_passed" if code == 0 else "tests_failed")
            if code != 0:
                r["failure_class"] = classify_failure(text, r["timed_out"]) if not failed else "repo"
                if r["failure_class"] == "environment" and not failed:
                    r["status"] = "environment_missing"
    r["seconds"] = round(time.time() - t0, 1)
    return r


def stage_build(repo: Path, level: str, timeout: int, tests: dict, install: bool = False, max_roots: int = 3,
                test_tools: list | None = None) -> dict:
    names = [p for p, _ in list_files(repo)]
    base = {Path(p).name for p in names}
    systems = sorted({tool for f, tool in MANIFESTS.items() if f in base})
    if any(p.endswith((".sln", ".csproj")) for p in names):
        systems.append("dotnet")
    engine = engine_version = None
    pv = next((p for p in names if p.endswith("ProjectSettings/ProjectVersion.txt")), None)
    if pv:
        engine = "unity"
        m = re.search(r"m_EditorVersion:\s*([\w.]+)", (repo / pv).read_text("utf-8", "replace"))
        m = re.match(r"\d{4}\.\d+\.\d+[abfpx]?\d*", m.group(1)) if m else None  # a Unity version, nothing else
        engine_version = m.group(0) if m else None
    elif any(p.endswith(".uproject") for p in names):
        engine = "unreal"
        up = next(p for p in names if p.endswith(".uproject"))
        try:
            ev = json.loads((repo / up).read_text("utf-8", "replace")).get("EngineAssociation")
            engine_version = ev if isinstance(ev, str) and re.fullmatch(r"\d+\.\d+", ev) else None
        except ValueError:
            pass
    elif "godot" in systems:
        engine = "godot"
    roots = project_roots(names)
    out = {
        "level": level, "install": bool(install), "network_used": False,
        "build_systems": systems, "engine": engine, "engine_version": engine_version,
        "host_os": {"Darwin": "darwin", "Linux": "linux", "Windows": "windows"}.get(platform.system(), "other"),
        "tests_found": tests.get("tests_declared"), "tests_declared": tests.get("tests_declared"),
        "roots_found": len(roots), "roots_probed": 0, "roots_skipped": 0, "roots": [],
        "status": "not_requested" if level == "detect" else "not_run", "failure_class": None, "repo_intrinsic_failure": None,
        "dependencies_present": None, "build_ok": None, "tests_collected": None, "tests_ran": None, "tests_passed": None,
        "tests_failed": None, "test_pass_rate": None, "discover_index": None, "runnability": None, "reason": None,
        "timed_out": False, "seconds": 0,
    }
    if level == "detect":
        out["reason"] = "detect level reads manifests only; no build was requested"
        return out
    if engine in ("unity", "unreal") and not any(r[1] != "dotnet" for r in roots):
        out.update(status="environment_missing", failure_class="environment",
                   reason="engine projects need the engine editor; the repo is not blamed")
        return out
    if not roots:
        out.update(status="unsupported", reason="no supported build system")
        return out
    scratch = None
    if install:
        import tempfile
        scratch = tempfile.mkdtemp(prefix="measure-code-build-")
        out["network_used"] = True
    t0 = time.time()
    results = []
    try:
        for rel, runner, _ in roots[:max_roots]:
            if time.time() - t0 > 3 * timeout:
                break
            results.append(probe_root(repo, rel, runner, level, timeout, install, scratch, test_tools or []))
    finally:
        if scratch:
            shutil.rmtree(scratch, ignore_errors=True)
    out["roots"] = results
    out["roots_probed"] = len(results)
    out["roots_skipped"] = len(roots) - len(results)
    out["seconds"] = round(time.time() - t0, 1)
    out["timed_out"] = any(r["timed_out"] for r in results)
    definite = [r for r in results if r["build_ok"] is not None]
    deps = [r["dependencies_present"] for r in results if r["dependencies_present"] is not None]
    out["dependencies_present"] = all(deps) if deps else None
    out["build_ok"] = all(r["build_ok"] for r in definite) if definite else None
    listed = [r["tests_collected"] for r in results if r["tests_collected"] is not None]
    out["tests_collected"] = sum(listed) if listed else None
    ran = [r for r in results if r["tests_ran"]]
    out["tests_ran"] = bool(ran) if level == "full" and definite else None
    if ran:
        ps = [r["tests_passed"] for r in ran if r["tests_passed"] is not None]
        fs = [r["tests_failed"] for r in ran if r["tests_failed"] is not None]
        out["tests_passed"] = sum(ps) if ps else None
        out["tests_failed"] = sum(fs) if fs else None
        if out["tests_passed"] is not None and out["tests_passed"] + (out["tests_failed"] or 0):
            out["test_pass_rate"] = round(out["tests_passed"] / (out["tests_passed"] + (out["tests_failed"] or 0)), 3)
    classes = [r["failure_class"] for r in results if r["failure_class"]]
    out["failure_class"] = ("repo" if "repo" in classes else "environment" if "environment" in classes else
                            "timeout" if "timeout" in classes else "unknown" if classes else "none")
    out["repo_intrinsic_failure"] = "repo" in classes
    if not definite:
        st = {r["status"] for r in results}
        out["status"] = "timed_out" if st == {"timed_out"} else "environment_missing"
        out["reason"] = ("the build timed out" if out["status"] == "timed_out" else
                         "the toolchain, dependencies or network this repo needs are missing here; the repo is not blamed. "
                         "Install dependencies in the clone or pass --install (uses the network), then re-run")
        return out
    out["status"] = ("build_failed" if not out["build_ok"] else "built" if level == "discover" else
                     "tests_failed" if any(r["status"] == "tests_failed" for r in results) else
                     "environment_missing" if not ran and any(r["status"] == "environment_missing" for r in results) else
                     "built_no_tests_run" if not ran else "tests_passed")
    # discover index 0-3: dependencies present, build ok, runner lists 1+ tests
    out["discover_index"] = (int(bool(out["dependencies_present"])) + int(bool(out["build_ok"]))
                             + int(bool(out["tests_collected"])))
    if level == "full" and out["status"] != "environment_missing":
        # executed runnability 0-4: build ok, a suite ran, any test passed, 90%+ passed. Executed terms only.
        out["runnability"] = (int(bool(out["build_ok"])) + int(bool(ran)) + int(bool(out["tests_passed"]))
                              + int((out["test_pass_rate"] or 0) >= 0.9))
    elif level == "full":
        out["reason"] = "the build ran but the test suite could not start here (missing tool or package); the repo is not blamed"
    else:
        out["reason"] = "discover level builds and lists tests only; runnability needs --build full"
    return out


# --------------------------------------------------------------------------
# stage: code age by blame (how much of today's code was written before the cutoff)
# --------------------------------------------------------------------------


BLAME_HEADER_RX = re.compile(r"^([0-9a-f]{40}) \d+ \d+(?: \d+)?$")


def stage_blame(repo: Path, cutoff: str, budget: int) -> dict:
    """Blame date of every line of first-party, non-test source at HEAD. Largest files go first. The share is
    reported only when every file was blamed; otherwise the result is marked partial with its line coverage."""
    cutoff_ts = dt.datetime.strptime(cutoff, "%Y-%m-%d").replace(tzinfo=dt.timezone.utc).timestamp()
    files = []
    for rel, _ in list_files(repo):
        lang = LANG_BY_EXT.get(Path(rel).suffix.lower())
        if lang and not vendor_kind(rel) and not is_test_path(rel):
            try:
                with (repo / rel).open("rb") as f:
                    n = f.read().count(b"\n")
                files.append((n, rel))
            except OSError:
                pass
    files.sort(reverse=True)  # biggest first, so a cut-off budget still covers most lines
    lines_total = sum(n for n, _ in files)
    t0 = time.time()
    blamed = after = done = failed = 0
    by_file = {}
    budget_hit = False
    for _, rel in files:
        if time.time() - t0 > budget:
            budget_hit = True
            break
        try:
            raw = git(repo, "blame", "--line-porcelain", "-w", "HEAD", "--", rel, timeout=max(5, int(budget - (time.time() - t0))))
        except (RuntimeError, subprocess.TimeoutExpired):
            failed += 1
            continue
        times = [int(x) for x in re.findall(r"^author-time (\d+)$", raw, re.M)]
        per_sha, cur = Counter(), None
        for bl in raw.splitlines():
            if bl.startswith("\t"):
                if cur and bl.strip():
                    per_sha[cur] += 1
            else:
                mm = BLAME_HEADER_RX.match(bl)
                if mm:
                    cur = mm.group(1)[:12]
        by_file[rel] = dict(per_sha)
        blamed += len(times)
        after += sum(1 for t in times if t >= cutoff_ts)
        done += 1
    complete = done == len(files)
    coverage = round(min(1.0, blamed / lines_total), 3) if lines_total else None
    return {"status": "complete" if complete else "partial",
            "partial_reason": None if complete else ("budget_exhausted" if budget_hit else "blame_failed_on_some_files"),
            "files_blamed": done, "files_failed": failed, "files_total": len(files), "lines_total": lines_total,
            "lines_blamed": blamed, "coverage_share": coverage,
            "lines_written_since_cutoff": after,
            "share_written_since_cutoff": round(after / blamed, 3) if blamed and complete else None,
            "share_in_blamed_lines": round(after / blamed, 3) if blamed else None,
            "complete": complete, "budget_seconds": budget, "cutoff": cutoff, "_by_file": by_file}


# --------------------------------------------------------------------------
# stage: people by year, ticket references, early cutoff (one extra pass over the history)
# --------------------------------------------------------------------------

LABELS_VOCAB = ("verified", "estimated", "self_reported", "unknown", "not_applicable")
RESTRICTION_FLAGS = ("client_owned", "platform_nda", "third_party_middleware", "player_personal_data",
                     "staff_personal_data", "secrets")
GH_NOREPLY_RX = re.compile(r"^(?:\d+\+)?([^@]+)@users\.noreply\.github\.com$", re.I)
PROJECT_KEY_RX = re.compile(r"(?<![A-Za-z0-9_-])([A-Z][A-Z0-9]+-\d+)(?![A-Za-z0-9_])")
HASH_NUMBER_RX = re.compile(r"(?<![\w&/#])#(\d+)\b")
NOT_TICKET_PREFIXES = {"UTF", "SHA", "ISO", "RFC", "CVE", "MD", "AES", "RSA", "TLS", "SSL", "HTTP", "GPT", "PEP", "ES",
                       "ECMA", "WIN", "X86", "X64", "ARM", "IPV", "CP", "LATIN", "COVID", "DDR", "PCI", "USB", "HDMI"}
GENERIC_NAMES = {"root", "admin", "administrator", "user", "unknown", "ubuntu", "developer", "github", "gitlab", "your name",
                 "runner", "build", "jenkins", "local", "none", "test", "default"}
KEY_HASH_CAP = 50_000


def link_hash(kind: str, value: str, salt: str = "") -> str:
    """One-way key shared with measure-data and the overview, so the same email, login, name or ticket key
    links across repositories and runs without being written down. A studio can pass --link-salt to every run."""
    return hashlib.sha256(f"{salt}|{kind}|{value}".encode("utf-8", "replace")).hexdigest()[:16]


COMMIT_IDS_FILE = "commits.sha256.txt"
OWN_FILES_FILE = "own_files.sha256.txt"
ID_HASH_NOTE = "first 16 hex characters of sha256(salt|kind|id); the salt never leaves this machine"


def load_salt(path: Path) -> tuple:
    """The commit-id salt: read from the studio's salt file, or created there (random, owner-only) on first use.
    Returns (salt, how): how is 'file' when it already existed, 'created' when this run made it."""
    if path.is_file():
        s = path.read_text(encoding="utf-8").strip()
        if s:
            return s, "file"
    path.parent.mkdir(parents=True, exist_ok=True)
    s = secrets.token_hex(16)
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(s + "\n")
    return s, "created"


def id_hash(salt: str, kind: str, value: str) -> str:
    return hashlib.sha256(f"{salt}|{kind}|{value}".encode("utf-8", "replace")).hexdigest()[:16]


def salt_fingerprint(salt: str) -> str:
    """Lets studio.py check that every repo of a studio used the same salt, without revealing it."""
    return hashlib.sha256(f"fingerprint|{salt}".encode("utf-8")).hexdigest()[:12]


def commit_ids(repo: Path, rev: list, pathspec: list, salt: str) -> list:
    """[(id, author day)] for every commit in the measured history: the same commit gets the same id in a fork, copy
    or mirror measured with the same salt, so a studio can count it once."""
    out = []
    for line in git_records(repo, "\n", "log", "--format=%H %at", *rev, *pathspec):
        sha, _, at = line.partition(" ")
        if sha and sha not in SKIP_COMMITS:
            out.append((id_hash(salt, "commit", sha), iso_day(int(at)) if at.strip().isdigit() else "unknown"))
    return out


def write_id_file(path: Path, kind: str, fp: str, rows: list, line_note: str) -> None:
    head = [f"# measure-code {kind} v1", f"# salt-fingerprint: {fp}", f"# line: {line_note}",
            "# safe to send: hashes only; the salt stays on the studio's machine, so a line cannot be turned back into "
            "a commit or file, or matched to another studio's list"]
    atomic_write(path, "\n".join(head + [f"{a} {b}" for a, b in sorted(set(rows))]) + "\n")


def norm_name(name: str) -> str | None:
    import unicodedata
    s = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode().lower()
    s = re.sub(r"[^a-z0-9]+", " ", s).strip()
    if len(s) < 4 or s in GENERIC_NAMES:
        return None
    return s


def identity_tokens(name: str, email: str, salt: str) -> list:
    out = []
    e = (email or "").strip().lower()
    m = GH_NOREPLY_RX.match(e)
    if m:
        out.append(link_hash("gh", m.group(1).lower(), salt))
    elif e and "@" in e and "noreply" not in e:
        out.append(link_hash("email", e, salt))
    n = norm_name(name)
    if n:
        out.append(link_hash("name", n, salt))
    return out


def stage_people(repo: Path, rev: list, pathspec: list, cutoff: str, cutoff_early: str, salt: str) -> dict:
    """Unique people per year with identities merged (same email, a GitHub noreply login, or the same normalised name),
    active person-months, commits naming ticket keys, and the pre-ChatGPT count. Only hashed keys and counts leave."""
    sep, rec = "\x1f", "\x1e"
    raw = git_records(repo, rec, "log", f"--format={rec}%H{sep}%P{sep}%ae{sep}%an{sep}%at{sep}%ct{sep}%s{sep}%b", *rev, *pathspec)
    ts_of = lambda d: dt.datetime.strptime(d, "%Y-%m-%d").replace(tzinfo=dt.timezone.utc).timestamp()  # noqa: E731
    c25, c22 = ts_of(cutoff), ts_of(cutoff_early)
    parent = {}

    def find(x):
        while parent.setdefault(x, x) != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    ident_months, ident_commits, ident_tokens = defaultdict(set), Counter(), {}
    commits = pre25 = pre22 = 0
    with_ref = fix_with_ref = 0
    pat_commits, pat_keys = Counter(), defaultdict(set)
    key_hashes = set()
    for block in raw:
        if not block.strip():
            continue
        f = block.split(sep, 7)
        if len(f) < 8:
            continue
        sha, parents, email, name, at, ct, subject, body = f
        if sha in SKIP_COMMITS:
            continue
        commits += 1
        ts = float(at or ct or 0)
        pre25 += ts < c25
        pre22 += ts < c22
        merge = len(parents.split()) > 1
        if not merge:
            text = PR_SQUASH_RX.sub("", subject) + "\n" + body
            pk = {k for k in PROJECT_KEY_RX.findall(text) if k.split("-")[0] not in NOT_TICKET_PREFIXES}
            hn = {"#" + n for n in HASH_NUMBER_RX.findall(text)}
            if pk or hn:
                with_ref += 1
                if FIX_RX.search(subject):
                    fix_with_ref += 1
            for kind, keys in (("project_key", pk), ("hash_number", hn)):
                if keys:
                    pat_commits[kind] += 1
                    pat_keys[kind].update(keys)
            for k in pk | hn:
                if len(key_hashes) < KEY_HASH_CAP:
                    key_hashes.add(link_hash("ticket", k.upper(), salt))
        if BOT_RX.search(email) or BOT_RX.search(name) or ai_identity(name, email):
            continue
        ident = (email.strip().lower(), name.strip())
        toks = ident_tokens.get(ident)
        if toks is None:
            toks = identity_tokens(name, email, salt) or [link_hash("email", ident[0] or ident[1].lower(), salt)]
            ident_tokens[ident] = toks
            for t in toks[1:]:
                parent[find(toks[0])] = find(t)
            find(toks[0])
        month = dt.datetime.fromtimestamp(ts, tz=dt.timezone.utc).strftime("%Y-%m")
        ident_months[ident].add(month)
        ident_commits[ident] += 1
    persons = defaultdict(lambda: {"tokens": set(), "months": set(), "commits": 0})
    for ident, toks in ident_tokens.items():
        p = persons[find(toks[0])]
        p["tokens"].update(toks)
        p["months"] |= ident_months[ident]
        p["commits"] += ident_commits[ident]
    by_year = defaultdict(lambda: {"unique_people": 0, "active_person_months": 0})
    out_persons = []
    for p in persons.values():
        years = Counter(m[:4] for m in p["months"])
        for y, n in years.items():
            by_year[y]["unique_people"] += 1
            by_year[y]["active_person_months"] += n
        toks = sorted(p["tokens"])
        out_persons.append({"key": toks[0], "tokens": toks, "months": sorted(p["months"]), "commits": p["commits"]})
    out_persons.sort(key=lambda x: (x["months"][0] if x["months"] else "", x["key"]))
    return {
        "commits": commits, "pre_2025": pre25, "pre_chatgpt": pre22,
        "people": {"merged_people": len(out_persons), "identities": len(ident_tokens),
                   "by_year": {y: by_year[y] for y in sorted(by_year)}, "persons": out_persons},
        "tickets": {"commits_with_ref": with_ref, "share": round(with_ref / commits, 3) if commits else None,
                    "fix_commits_with_ref": fix_with_ref,
                    "by_pattern": {k: {"commits": pat_commits.get(k, 0), "distinct_keys": len(pat_keys.get(k, ()))}
                                   for k in ("project_key", "hash_number")},
                    "distinct_project_prefixes": len({k.split("-")[0] for k in pat_keys.get("project_key", ())}),
                    "key_hashes": sorted(key_hashes), "key_hashes_capped": len(key_hashes) >= KEY_HASH_CAP},
    }


# --------------------------------------------------------------------------
# AI-authorship check and the three commit buckets (one more pass over the history)
# --------------------------------------------------------------------------

# Tool names, matched only inside AI-specific trailers (Assisted-by: ...) and whole "Generated with <tool>" marker lines.
# Commit subjects and free text are never read for tool names, so an in-game "codex" or "copilot" never counts.
AI_TOOL_RX = (r"(?:claude(?:[ -](?:code|opus|sonnet|haiku|\d)[\w .-]*)?|anthropic(?: claude)?|github copilot(?: \w+)?|"
              r"copilot(?:[ -](?:chat|agent|workspace|swe-agent))?|cursor(?:[ -](?:agent|ai|composer))?|openai codex|"
              r"codex(?:[ -](?:cli|agent|cloud))?|chatgpt(?: codex)?|gpt-?[345o][\w.-]*|gemini(?:[ -](?:cli|code assist|\d[\w.-]*))?|"
              r"google jules|jules|devin(?: ai)?|aider|openhands|windsurf|codeium|sweep(?: ai)?|amazon q(?: developer)?|"
              r"codewhisperer|tabnine|cline|roo code|kiro|junie|sourcegraph cody|replit agent|lovable|opencode|grok(?: code)?)")
AI_TOOL_IN_RX = re.compile(r"(?<![\w-])" + AI_TOOL_RX + r"(?![\w-])", re.I)
AI_MARKER_LINE_RX = re.compile(r"^\W{0,6}(?:generated|created|written|made|built|authored|co-?authored|assisted|produced)\s+"
                               r"(?:with|by|using|via|in)\s+\[?" + AI_TOOL_RX + r"\]?(?:\s*\([^)\s]*\))?[\s.!]*$", re.I)
TRAILER_RX = re.compile(r"^([A-Za-z][A-Za-z0-9-]{1,40}):\s*(.+?)\s*$")
IDENTITY_TRAILERS = {"co-authored-by", "co-author", "signed-off-by", "reviewed-by", "committed-by", "helped-by"}
AI_TRAILERS = {"assisted-by", "ai-assisted-by", "ai-assisted", "ai-generated", "generated-by", "generated-with", "made-with",
               "created-with", "written-with", "ai-tool", "ai-tools", "ai-agent", "ai-model", "agent", "model", "x-ai-tool",
               "x-ai-agent", "x-generated-by"}
AI_STRICT_TRAILERS = {"agent", "model", "tool"}  # generic keys: the whole value must be a tool name
AI_TOOL_FULL_RX = re.compile(r"^\[?" + AI_TOOL_RX + r"\]?(?:[ /@:-]v?\d[\w.-]*)?$", re.I)
AI_YES_RX = re.compile(r"^(yes|true|y|1)$", re.I)
AI_MARK_KINDS = ("coauthor_trailer", "ai_trailer", "generated_marker", "agent_author", "agent_committer")
# AI tool config files: when each was first added to the measured history
AI_CONFIG_KINDS = (
    ("agents_md", r"(^|/)AGENTS\.md$"), ("claude_md", r"(^|/)CLAUDE(\.local)?\.md$"), ("claude_dir", r"(^|/)\.claude/"),
    ("gemini_md", r"(^|/)GEMINI\.md$"), ("gemini_dir", r"(^|/)\.gemini/"), ("cursorrules", r"(^|/)\.cursorrules$"),
    ("cursor_dir", r"(^|/)\.cursor/"), ("copilot_instructions", r"(^|/)\.github/(copilot-instructions\.md|instructions/|prompts/)"),
    ("windsurfrules", r"(^|/)(\.windsurfrules$|\.windsurf/)"), ("clinerules", r"(^|/)(\.clinerules|\.roo/|\.roomodes$)"),
    ("aider_conf", r"(^|/)\.aider[^/]*$"), ("codex_dir", r"(^|/)\.codex/"), ("junie_dir", r"(^|/)\.junie/"),
    ("kiro_dir", r"(^|/)\.kiro/"),
)
AI_CONFIG_RX = [(k, re.compile(p)) for k, p in AI_CONFIG_KINDS]
AI_CONFIG_GLOBS = [":(glob)**/AGENTS.md", ":(glob)**/CLAUDE.md", ":(glob)**/CLAUDE.local.md", ":(glob)**/.claude/**",
                   ":(glob)**/GEMINI.md", ":(glob)**/.gemini/**", ":(glob)**/.cursorrules", ":(glob)**/.cursor/**",
                   ":(glob)**/.github/copilot-instructions.md", ":(glob)**/.github/instructions/**", ":(glob)**/.github/prompts/**",
                   ":(glob)**/.windsurfrules", ":(glob)**/.windsurf/**", ":(glob)**/.clinerules", ":(glob)**/.clinerules/**",
                   ":(glob)**/.roo/**", ":(glob)**/.roomodes", ":(glob)**/.aider*", ":(glob)**/.codex/**", ":(glob)**/.junie/**",
                   ":(glob)**/.kiro/**"]
PACE_THRESHOLD = 25
BUCKETS = ("pre_2025", "human_2025_26", "ai_assisted")
VERDICTS = ("ai_marked", "high_pace", "high_pace_before_ai_tools", "no_ai_signal")


def ai_marks(body: str) -> set:
    """Explicit AI marks in a commit message body: identity trailers naming an AI tool or agent address, AI-specific
    trailers naming a tool (or saying yes), and whole 'Generated with <tool>' marker lines. Nothing else is read."""
    marks = set()
    for line in (body or "").splitlines():
        s = line.strip()
        if not s:
            continue
        m = TRAILER_RX.match(s)
        if m:
            key, value = m.group(1).lower(), m.group(2)
            if key in IDENTITY_TRAILERS and ai_trailer(value):
                marks.add("coauthor_trailer")
                continue
            if ((key in AI_TRAILERS and (AI_TOOL_IN_RX.search(value) or (key.startswith("ai-") and AI_YES_RX.match(value))))
                    or (key in AI_STRICT_TRAILERS and AI_TOOL_FULL_RX.match(value))):
                marks.add("ai_trailer")
                continue
        if AI_MARKER_LINE_RX.match(s):
            marks.add("generated_marker")
    return marks


def ai_config_kind(path: str) -> str | None:
    for k, rx in AI_CONFIG_RX:
        if rx.search(path):
            return k
    return None


def pace_stats(counts: list) -> dict:
    s = sorted(counts)
    return {"person_days": len(s), "median_commits_per_person_day": pct(s, 0.5) if s else None,
            "p90_commits_per_person_day": pct(s, 0.9) if s else None, "max_commits_per_person_day": s[-1] if s else None}


def stage_dates(repo: Path, rev: list, pathspec: list, max_skew_days: int = 30) -> dict:
    """Author dates are set by the committer's machine and can be backdated. A commit is suspect when its author date is
    more than a day before a parent's commit date, or more than max_skew_days away from its own commit date (old work
    rebased or imported). Cutoff shares and buckets that rely on author dates become estimated when any is found."""
    rows = {}
    for line in git_records(repo, "\n", "log", "--format=%H %at %ct %P", *rev, *pathspec):
        f = line.split()
        if len(f) >= 3 and f[0] not in SKIP_COMMITS:
            rows[f[0]] = (int(f[1]), int(f[2]), f[3:])
    ct_of = {}
    try:
        for line in git_records(repo, "\n", "log", "--format=%H %ct", *rev):
            sha, _, ct = line.partition(" ")
            if ct.strip().isdigit():
                ct_of[sha] = int(ct)
    except RuntimeError:
        pass
    skew = before_parent = 0
    for sha, (at, ct, parents) in rows.items():
        if abs(at - ct) > max_skew_days * 86400:
            skew += 1
        elif any(at < ct_of.get(p_, 0) - 86400 for p_ in parents):
            before_parent += 1
    return {"commits_checked": len(rows), "suspect_commits": skew + before_parent, "author_commit_gap_over_limit": skew,
            "author_date_before_parent": before_parent, "max_skew_days": max_skew_days}


def stage_ai(repo: Path, rev: list, pathspec: list, cutoff: str, cutoff_early: str, threshold: int = PACE_THRESHOLD) -> dict:
    """Per commit: explicit AI marks, the author's person-day pace and the bucket. Per repo: counts, shares, pace
    statistics, first signals, AI config files by first-added date, and a verdict per month and year."""
    sep, rec = "\x1f", "\x1e"
    raw = git_records(repo, rec, "log", f"--format={rec}%H{sep}%P{sep}%ae{sep}%an{sep}%ce{sep}%cn{sep}%at{sep}%ct{sep}%ai{sep}%B",
                      *rev, *pathspec)
    ts_of = lambda d: dt.datetime.strptime(d, "%Y-%m-%d").replace(tzinfo=dt.timezone.utc).timestamp()  # noqa: E731
    c25, c22 = ts_of(cutoff), ts_of(cutoff_early)
    parent = {}

    def find(x):
        while parent.setdefault(x, x) != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    commits = []  # (sha, ts, local day, person root or None, merge, bot, marks)
    ident_root = {}
    for block in raw:
        if not block.strip():
            continue
        f = block.split(sep, 9)
        if len(f) < 10:
            continue
        sha, parents, email, name, cemail, cname, at, ct, local, body = f
        if sha in SKIP_COMMITS:
            continue
        ts = float(at or ct or 0)
        marks = ai_marks(body)
        if ai_identity(name, email):
            marks.add("agent_author")
        if ai_identity(cname, cemail):
            marks.add("agent_committer")
        bot = bool(BOT_RX.search(email) or BOT_RX.search(name))
        person = None
        if not bot and "agent_author" not in marks:
            ident = (email.strip().lower(), name.strip())
            if ident not in ident_root:
                toks = identity_tokens(name, email, "") or [link_hash("email", ident[0] or ident[1].lower(), "")]
                for t in toks[1:]:
                    parent[find(toks[0])] = find(t)
                ident_root[ident] = toks[0]
            person = ident_root[ident]
        day = local[:10] if re.match(r"^\d{4}-\d{2}-\d{2}", local or "") else iso_day(ts)
        commits.append((sha, ts, day, person, len(parents.split()) > 1, bot, marks))
    # pace: non-merge commits per merged person per local day per branch line (a port of the same day's work to a
    # platform branch is another line, so edited ports never add up to a high-pace day; one line keeps old behaviour)
    pday = Counter()
    for sha, ts, day, person, merge, bot, marks in commits:
        if person is not None and not merge:
            pday[(find(person), day, LINE_OF.get(sha, 0))] += 1
    high_days = {k for k, n in pday.items() if n > threshold}
    month_counts, month_high = defaultdict(list), Counter()
    for (p, day, _ln), n in pday.items():
        month_counts[day[:7]].append(n)
        month_high[day[:7]] += (p, day, _ln) in high_days
    buckets = {b: Counter() for b in BUCKETS}
    by_sha = {}
    per_month = defaultdict(Counter)
    kinds = Counter()
    first = {"ai_mark": None, "high_pace_day": None}
    n = marked_n = high_n = high_only_n = 0
    for sha, ts, day, person, merge, bot, marks in commits:
        n += 1
        high = person is not None and (find(person), day, LINE_OF.get(sha, 0)) in high_days
        marked = bool(marks)
        kinds.update(marks)
        marked_n += marked
        high_n += high
        high_only_n += high and not marked
        if marked and (first["ai_mark"] is None or day < first["ai_mark"]):
            first["ai_mark"] = day
        if high and ts >= c22 and (first["high_pace_day"] is None or day < first["high_pace_day"]):
            first["high_pace_day"] = day
        b = "pre_2025" if ts < c25 else ("ai_assisted" if marked or high else "human_2025_26")
        by_sha[sha[:12]] = b[0]  # p, h, a
        bc = buckets[b]
        bc["commits"] += 1
        bc["ai_marked"] += marked
        bc["high_pace_only"] += high and not marked
        bc["bot"] += bot
        bc["pre_chatgpt"] += ts < c22
        mo = per_month[day[:7]]
        mo["commits"] += 1
        mo["explicit_ai_commits"] += marked
        mo["high_pace_commits"] += high
        mo["high_pace_only_commits"] += high and not marked
        mo["pre_chatgpt"] += ts < c22
    # AI tool config files: first added
    cfg = {}
    try:
        raw_cfg = git(repo, "log", "--diff-filter=A", "--name-only", "--no-renames", f"--format={rec}%at", *rev, "--", *AI_CONFIG_GLOBS)
    except RuntimeError:
        raw_cfg = ""
    for block in raw_cfg.split(rec):
        lines = [x for x in block.splitlines() if x.strip()]
        if not lines or not lines[0].strip().isdigit():
            continue
        day = iso_day(float(lines[0]))
        for p in lines[1:]:
            k = ai_config_kind(p.strip())
            if not k:
                continue
            e = cfg.setdefault(k, {"first_added": day, "files_added": 0})
            e["first_added"] = min(e["first_added"], day)
            e["files_added"] += 1
    first_cfg = min((e["first_added"] for e in cfg.values()), default=None)

    def verdict(m: dict, month: str | None) -> str:
        if m.get("explicit_ai_commits"):
            return "ai_marked"
        if m.get("high_pace_commits"):
            return "high_pace_before_ai_tools" if month and month < cutoff_early[:7] else "high_pace"
        return "no_ai_signal"

    def period(m: Counter, counts: list, highs: int, key: str | None) -> dict:
        v = verdict(m, key)
        return dict({"commits": m["commits"], "explicit_ai_commits": m["explicit_ai_commits"],
                     "high_pace_commits": m["high_pace_commits"], "high_pace_only_commits": m["high_pace_only_commits"],
                     "high_pace_person_days": highs}, **pace_stats(counts), verdict=v,
                    label={"ai_marked": "verified", "no_ai_signal": "estimated"}.get(v, "estimated"))

    by_month = {mo: period(per_month[mo], month_counts.get(mo, []), month_high.get(mo, 0), mo) for mo in sorted(per_month)}
    years = defaultdict(lambda: (Counter(), [], 0))
    by_year = {}
    for mo in sorted(per_month):
        y = mo[:4]
        c, lst, hd = years[y]
        c.update(per_month[mo])
        years[y] = (c, lst + month_counts.get(mo, []), hd + month_high.get(mo, 0))
    for y, (c, lst, hd) in sorted(years.items()):
        by_year[y] = period(c, lst, hd, y + "-12")
    share = lambda x: round(x / n, 3) if n else None  # noqa: E731
    signals = [d for d in (first["ai_mark"], first_cfg) if d]
    overall = Counter(commits=n, explicit_ai_commits=marked_n, high_pace_commits=high_n, high_pace_only_commits=high_only_n)
    v_all = verdict(overall, None)
    return {
        "commits": n, "explicit_ai_commits": marked_n, "explicit_ai_share": share(marked_n),
        "high_pace_commits": high_n, "high_pace_share": share(high_n),
        "high_pace_only_commits": high_only_n, "high_pace_only_share": share(high_only_n),
        "marks_by_kind": {k: kinds.get(k, 0) for k in AI_MARK_KINDS},
        "pace": dict(pace_stats(list(pday.values())), threshold=threshold, high_pace_person_days=len(high_days),
                     people=len({k[0] for k in pday}), branch_lines=len({k[2] for k in pday}) or None),
        "first_ai_mark": first["ai_mark"], "first_config_file": first_cfg, "first_high_pace_day": first["high_pace_day"],
        "first_signal": min(signals) if signals else None,
        "config_files": dict(sorted(cfg.items())),
        "verdict": v_all, "by_year": by_year, "by_month": by_month,
        "_buckets": {b: dict(c) for b, c in buckets.items()},
        "_by_sha": by_sha,
        "_dates": sorted((ts, by_sha[sha[:12]], bot) for sha, ts, day, person, merge, bot, marks in commits),
    }


def bucket_block(ai: dict | None, cutoff: str, cutoff_early: str, ai_from: str | None, total_commits) -> dict:
    """The three buckets: every commit in exactly one. pre_2025 = before the cutoff; ai_assisted = from the cutoff on,
    with an explicit AI mark or in a high-pace person-day; human_2025_26 = the rest from the cutoff on."""
    if not ai:
        return {"cutoff": cutoff, "cutoff_early": cutoff_early, "status": "not_run", "total": None,
                **{b: None for b in BUCKETS}, "ai_from": ai_from, "likely_ai_assisted_after_ai_from": None,
                "label": "unknown", "method": "no complete history (folder without git, empty or shallow clone)"}
    n = ai["commits"]
    out = {"cutoff": cutoff, "cutoff_early": cutoff_early, "status": "counted", "total": n}
    for b in BUCKETS:
        c = ai["_buckets"].get(b) or {}
        e = {"commits": c.get("commits", 0), "share": round(c.get("commits", 0) / n, 3) if n else None,
             "bot_commits": c.get("bot", 0)}
        if b == "pre_2025":
            e.update(pre_chatgpt=c.get("pre_chatgpt", 0), ai_marked=c.get("ai_marked", 0), label="verified",
                     method=f"author date before {cutoff}; AI-marked commits before it are counted here and shown as ai_marked")
        elif b == "ai_assisted":
            e.update(ai_marked=c.get("ai_marked", 0), high_pace_only=c.get("high_pace_only", 0),
                     label="estimated" if c.get("high_pace_only") else "verified",
                     method=f"from {cutoff}: an explicit AI mark (verified) or a person-day above the pace threshold (estimated)")
        else:
            e.update(label="estimated", method=f"from {cutoff}, no explicit AI mark and normal pace; tools that leave no "
                                               "trace are invisible, so this is an upper bound on human-only work")
        out[b] = e
    assert sum(out[b]["commits"] for b in BUCKETS) == n
    out["ai_from"] = ai_from
    if ai_from:
        t0 = dt.datetime.strptime(ai_from, "%Y-%m-%d").replace(tzinfo=dt.timezone.utc).timestamp()
        after = [(b, bot) for ts, b, bot in ai["_dates"] if ts >= t0 and not bot]
        out["likely_ai_assisted_after_ai_from"] = {
            "commits": len(after), "of_which_pre_2025": sum(1 for b, _ in after if b == "p"),
            "of_which_human_2025_26": sum(1 for b, _ in after if b == "h"),
            "of_which_ai_assisted": sum(1 for b, _ in after if b == "a"), "label": "self_reported",
            "method": f"non-bot commits on or after {ai_from}, the date the owner states the team began using AI heavily; "
                      "the verified buckets above are unchanged"}
    else:
        out["likely_ai_assisted_after_ai_from"] = None
    out["label"] = "estimated" if n else "verified"
    out["method"] = "every commit of the measured history in exactly one bucket, so a repo that straddles the cutoff splits per commit"
    return out


def blame_shas(repo: Path, paths: list, budget: float) -> tuple:
    """Non-blank lines per last-writing commit (first 12 hex) for each file, within a time budget."""
    out, t0, hit = {}, time.time(), False
    for rel in paths:
        if time.time() - t0 > budget:
            hit = True
            break
        try:
            raw = git(repo, "blame", "--line-porcelain", "-w", "HEAD", "--", rel, timeout=max(5, int(budget - (time.time() - t0))))
        except (RuntimeError, subprocess.TimeoutExpired):
            continue
        per_sha, cur = Counter(), None
        for bl in raw.splitlines():
            if bl.startswith("\t"):
                if cur and bl.strip():
                    per_sha[cur] += 1
            else:
                mm = BLAME_HEADER_RX.match(bl)
                if mm:
                    cur = mm.group(1)[:12]
        out[rel] = dict(per_sha)
    return out, not hit and len(out) == len(paths)


def own_lines_by_bucket(blame: dict | None, by_sha: dict, own_paths: set) -> dict | None:
    """Own lines of code by the bucket of the commit that last wrote them (git blame), where code age exists."""
    if not blame or not blame.get("_by_file"):
        return None
    counts = Counter()
    for path, shas in blame["_by_file"].items():
        if path not in own_paths:
            continue
        for sha, k in shas.items():
            counts[{"p": "pre_2025", "h": "human_2025_26", "a": "ai_assisted"}.get(by_sha.get(sha[:12]), "outside_measured_history")] += k
    tot = sum(counts.values())
    complete = blame.get("complete") and own_paths <= set(blame["_by_file"])
    return {"lines_blamed": tot, **{b: counts.get(b, 0) for b in BUCKETS},
            "outside_measured_history": counts.get("outside_measured_history", 0),
            "shares": {b: round(counts.get(b, 0) / tot, 3) if tot else None for b in BUCKETS},
            "status": "complete" if complete else "partial",
            "label": "verified" if complete else "estimated",
            "method": "git blame of own-code files at HEAD (non-blank lines; engine modifications not included), each line in "
                      "the bucket of the commit that last changed it" + ("" if complete else "; blame did not cover every own file")}


CREDENTIAL_NAME_RX = re.compile(r"(^|/)(\.env(\.[a-z]+)?|id_rsa[^/]*|id_ed25519[^/]*|[^/]*\.(pem|key|p12|pfx|keystore|jks|ppk)|"
                                r"[^/]*credentials[^/]*\.json|service[-_]?account[^/]*\.json)$", re.I)
CREDENTIAL_OK_RX = re.compile(r"\.(example|sample|template|dist)$|\.pub$", re.I)
PLATFORM_RX = re.compile(r"(^|/)(ps4|ps5|orbis|prospero|xboxone|xbox_one|xboxseries|scarlett|gdk|gamecore|xdk|switch|nx64|"
                         r"nintendo|nintendoswitch|nnsdk)(/|$|\.)", re.I)
MIDDLEWARE_RX = re.compile(r"(^|/)(thirdparty|third_party|3rdparty|plugins/marketplace|assetstoretools|wwise|fmod|"
                           r"assets/plugins)(/|$)|\.unitypackage$", re.I)
ENGINE_CONTENT_EXTS = (".uasset", ".umap", ".unity", ".prefab", ".tscn")


def flag(value, label, method=None, count=None) -> dict:
    out = {"value": value, "label": label}
    if method:
        out["method"] = method
    if count is not None:
        out["count"] = count
    return out


def code_restrictions(names: list, sourcing: dict | None, self_flags: dict, ownership: str | None) -> dict:
    """Restriction flags for one repository. Recorded, not ruled on: a raised flag says where to look."""
    creds = sum(1 for p in names if CREDENTIAL_NAME_RX.search(p) and not CREDENTIAL_OK_RX.search(p))
    plat = sum(1 for p in names if PLATFORM_RX.search(p))
    mid = sum(1 for p in names if MIDDLEWARE_RX.search(p))
    third = (sourcing or {}).get("loc_third_party") or 0
    flags = {
        "client_owned": flag(None, "unknown", "ownership is a contract question; set --ownership or --flag client_owned"),
        "platform_nda": (flag(True, "estimated", "console-platform folder or file names tracked", plat) if plat else
                         flag(False, "estimated", "no console-platform folder or file names tracked")),
        "third_party_middleware": (flag(True, "verified", "third-party, plugin or middleware paths tracked", mid + (1 if third else 0))
                                   if mid or third else flag(False, "estimated", "no vendored, plugin or middleware paths tracked")),
        "player_personal_data": flag(None, "unknown", "code is not read for player records"),
        "staff_personal_data": flag(None, "unknown", "author identities are hashed, never written"),
        "secrets": (flag(True, "verified", "credential-like file names tracked (contents never read)", creds) if creds else
                    flag(False, "estimated", "no credential-like file names tracked; file contents are not scanned")),
    }
    for k, v in self_flags.items():
        flags[k] = flag(v, "self_reported", "stated by the seller")
    return {"ownership": ownership or "own",
            "ownership_basis": "self_reported" if ownership else "default (the seller owns its data)", "flags": flags}


def labels_for(doc: dict, simple: bool) -> dict:
    """The label of every material number. Unknown is null, never zero."""
    g = doc["git"]
    hist_ok = g.get("commits") is not None and not g.get("history_shallow")
    L = {}

    def put(path, label, method=None, scope=None):
        e = {"label": label}
        if method:
            e["method"] = method
        if scope:
            e["scope"] = scope
        L[path] = e

    hl, hm = ("verified", None) if hist_ok else ("unknown", "history missing or truncated (shallow clone or no git)")
    for p in ("git.commits", "git.first_commit", "git.last_commit", "git.pre_cutoff_commits", "git.pre_chatgpt_commits",
              "git.authors_human", "cutoffs.pre_2025", "cutoffs.pre_chatgpt"):
        put(p, hl, hm, "history of the measured ref" if hist_ok else None)
    if g.get("commits") == 0:
        put("git.commits", "verified", None, "repository has no commits")
    put("people.merged_people", "estimated" if hist_ok else "unknown",
        "commit authors merged on email, GitHub noreply login and normalised name" if hist_ok else hm)
    put("people.by_year", "estimated" if hist_ok else "unknown",
        "unique merged commit authors per year; active person-months = months with a commit" if hist_ok else hm)
    put("ticket_refs.commits_with_ref", hl, "commit messages naming a project key (ABC-123) or #123" if hist_ok else hm)
    if simple:
        put("tree.code_lines_total", "estimated", "a seeded file sample scaled by file size")
        put("tests.test_files", "estimated", "path-based count in simple mode")
    else:
        put("tree.code_lines_total", "verified", None, "tracked first-party files at the checked-out commit")
        put("tests.test_files", "verified", None, "tracked test files")
    put("logic.logic_depth", "estimated", "reviewer census band" if doc["logic"]["authoritative"] == "reviewer_census"
        else "deterministic band from size, branching, nesting, tests and modularity")
    cap = ((doc.get("tasks") or {}).get("capacity") or {}).get("mineable_commits")
    put("tasks.capacity.mineable_commits", "estimated" if cap is not None else "unknown",
        "commit filters on size, spread and message keywords" if cap is not None else "not run")
    ca = doc.get("code_age") or {}
    if ca.get("share_written_since_cutoff") is not None:
        put("code_age.share_written_since_cutoff", "verified", None, "git blame of every first-party source line")
    elif ca:
        put("code_age.share_written_since_cutoff", "unknown", "blame did not cover every file")
    else:
        put("code_age.share_written_since_cutoff", "unknown", "code age lane not run")
    ec, oc = doc.get("engine_content") or {}, doc.get("own_code") or {}
    for f_ in ("blueprints", "blueprint_nodes"):
        put(f"engine_content.{f_}", ec.get("label", "unknown"), ec.get("method"))
    put("own_code.own_loc", oc.get("label", "unknown"), oc.get("method") if oc.get("label") != "verified" else None,
        "own code at the checked-out commit" if oc.get("label") == "verified" else None)
    put("own_code.assets_own", "estimated" if oc.get("assets_own") is not None else "unknown",
        "asset files outside template, bought, plugin, Asset Store, engine and vendored folders" if oc.get("assets_own") is not None else "not run")
    ct = doc.get("code_table") or {}
    put("code_table.type", ct.get("type_label", "unknown"), "from ownership and classification" if ct.get("type_label") == "estimated" else None)
    put("code_table.prs_total", "unknown", "only merged PRs are visible in git history")
    put("code_table.pct_merged", "unknown", "needs the hosting service's PR list")
    pf = doc.get("perforce") or {}
    if pf.get("status") == "counted":
        put("perforce.submitted_changes", "verified", None, "submitted changelists on the given depot paths")
    if oc.get("loc_total_tree") is not None:
        put("own_code.loc_total_tree", "verified", None, "every code file in the checked-out tree, engine, SDK and vendored code included")
        put("own_code.removed_loc_total", "verified", None, "lines removed from the tree total by the own-code rules, per reason in own_code.excluded")
    else:
        put("own_code.loc_total_tree", "unknown", "not run in simple mode")
    em = oc.get("own_engine_modifications") or {}
    put("own_code.own_engine_modifications", em.get("label", "unknown"), em.get("method") if em.get("label") != "verified" else None,
        em.get("method") if em.get("label") == "verified" else None)
    ai = doc.get("ai_check") or {}
    if ai.get("status") == "counted":
        put("ai_check.explicit_ai_commits", "verified", None, "commit trailers, agent accounts and marker lines of the measured history")
        put("ai_check.high_pace_commits", "estimated", "commits in person-days above the pace threshold; a pace signal, not proof")
        put("ai_check.first_signal", "verified", None, "first explicit AI mark or AI tool config file added")
    else:
        for f_ in ("ai_check.explicit_ai_commits", "ai_check.high_pace_commits", "ai_check.first_signal"):
            put(f_, "unknown", ai.get("method") or "not run")
    cb = doc.get("commit_buckets") or {}
    for b_ in BUCKETS:
        e = cb.get(b_)
        put(f"commit_buckets.{b_}", e["label"] if e else "unknown", e["method"] if e else cb.get("method"))
    if cb.get("likely_ai_assisted_after_ai_from"):
        put("commit_buckets.likely_ai_assisted_after_ai_from", "self_reported", cb["likely_ai_assisted_after_ai_from"]["method"])
    ol = cb.get("own_lines")
    put("commit_buckets.own_lines", ol["label"] if ol else "unknown", ol["method"] if ol else "needs the code-age lane (git blame) in full mode")
    return L


# --------------------------------------------------------------------------
# own code (section 8 rules), Unreal Blueprints, Perforce, the block-E code table
# --------------------------------------------------------------------------

OWN_SKIP_DIRS = {"Intermediate", "Binaries", "Saved", "DerivedDataCache", "Library", "node_modules", "obj", "Temp", "Logs"} | GENERATED_DIRS
OWN_VENDOR_DIRS = {"ThirdParty", "thirdparty", "third_party", "3rdparty", "External", "external", "vendor", "Vendor", "Pods",
                   "Carthage", "bower_components", "site-packages", ".venv", "venv"}
TEMPLATE_DIRS = {"StarterContent", "ThirdPerson", "ThirdPersonBP", "FirstPerson", "FirstPersonBP", "Mannequin", "Mannequins",
                 "LevelPrototyping", "Megascans", "MSPresets", "TopDown", "TopDownBP", "VehicleTemplate", "Characters/Mannequins"}
ASSET_STORE_RX = re.compile(r"^(Assets/(Plugins|AssetStoreTools|Standard Assets|TextMesh Pro|Samples|ThirdParty|Third Party)/)", re.I)
GENERATED_OWN_RX = re.compile(r"(\.generated\.h|\.gen\.cpp|\.designer\.cs|\.min\.js|\.min\.css)$", re.I)
BUILD_RULES_RX = re.compile(r"\.(Build|Target)\.cs$")
COPYRIGHT_RX = re.compile(r"copyright\s*(?:\(c\)|©)?\s*(?:\d{4}(?:\s*[-–,]\s*\d{2,4})*)?\s*,?\s*(?:by\s+)?([^\n*/]{2,80})", re.I)
UE_DEFAULT_NOTICE = "fill out your copyright notice"
ASSET_FAMILIES = {"image", "3d", "audio", "video", "engine_asset"}
OWN_REASONS = ("build_output_or_cache", "engine_source", "generated", "build_rules", "vendored", "third_party_plugin",
               "unsettled_plugin", "asset_store_package", "template_content", "bought_content", "engine_template_code",
               "foreign_copyright", "duplicate_content", "settled_excluded")
BP_FIELDS = ("blueprints", "blueprint_nodes", "level_blueprints", "level_blueprint_nodes", "duplicate_blueprints",
             "lfs_pointer", "cooked", "unreadable", "files")
BP_LINE_RX = re.compile(r"([A-Za-z][A-Za-z ]*?) (\d{1,3}(?:,\d{3})*|\d+)(?=, [A-Za-z]|\s*$)")


def parse_bp_line(text: str) -> dict:
    """One line of count_blueprints.py output ('TOTAL: blueprint nodes 1,234, blueprints 12, ...') -> {key: int}."""
    body = text.split(":", 1)[1] if ":" in text else text
    out = {}
    for k, v in BP_LINE_RX.findall(body.strip()):
        out[re.sub(r"[^a-z0-9]+", "_", k.strip().lower()).strip("_")] = int(v.replace(",", ""))
    return out


def bp_summary(c: dict) -> dict:
    other = {}
    for k, v in c.items():
        m = re.match(r"(.+)_(graphs|nodes)$", k)
        if m and m.group(1) not in ("blueprint", "level_blueprint"):
            other.setdefault(m.group(1), {"graphs": 0, "nodes": 0})[m.group(2)] += v
    out = {f: c.get(f, 0) for f in BP_FIELDS}
    out["other_graphs"] = other
    return out


def is_lfs_pointer(data: bytes) -> bool:
    return data.startswith(b"version https://git-lfs")


def unreal_roots(names: list) -> list:
    roots = sorted({str(Path(p).parent) for p in names if p.lower().endswith(".uproject")})
    if roots:
        return ["" if r == "." else r for r in roots]
    content = sorted({p.split("/Content/")[0] if "/Content/" in p else "" for p in names
                      if p.lower().endswith((".uasset", ".umap")) and (p.startswith("Content/") or "/Content/" in p)})
    return content[:1]


def read_uplugins(repo: Path, names: list) -> dict:
    """Plugin folder ('<prefix>Plugins/<Name>') -> CreatedBy from its .uplugin (kept in memory only)."""
    out = {}
    for p in names:
        if p.lower().endswith(".uplugin") and "Plugins/" in p:
            try:
                created = (json.loads((repo / p).read_text("utf-8-sig", "replace")).get("CreatedBy") or "").strip()
            except (OSError, ValueError, AttributeError):
                created = ""
            out[str(Path(p).parent)] = created
    return out


def plugin_of(p: str) -> str | None:
    parts = p.split("/")
    if "Plugins" in parts:
        i = parts.index("Plugins")
        if i + 1 < len(parts) - 1:
            return "/".join(parts[:i + 2])
    return None


def content_folder_of(p: str, roots: list) -> str | None:
    for r in roots:
        pre = (r + "/") if r else ""
        if p.startswith(pre + "Content/"):
            rest = p[len(pre + "Content/"):].split("/")
            return (pre + "Content/" + rest[0]) if len(rest) > 1 else (pre + "Content (top level)")
    return None


def studio_match(holder: str, studio: list) -> bool:
    low = holder.lower()
    return any(s.lower() in low for s in studio if s)


def plugin_class(created: str, studio: list, settle: dict, name: str) -> str:
    dec = (settle.get("plugins") or {}).get(name.split("/")[-1])
    if dec:
        return "own" if dec == "own" else "third_party_plugin"
    if not created:
        return "own"
    if "epic games" in created.lower():
        return "third_party_plugin"
    if studio:
        return "own" if studio_match(created, studio) else "third_party_plugin"
    return "unsettled_plugin"


def content_class(folder: str, settle: dict) -> str:
    leaf = folder.split("/")[-1]
    dec = (settle.get("content") or {}).get(leaf)
    if dec in ("own", "template", "bought"):
        return dec
    if leaf in TEMPLATE_DIRS:
        return "template"
    if leaf == "Content (top level)":
        return "own"
    return "unsettled"


def run_blueprints(repo: Path, roots: list, timeout: int = 1800) -> tuple:
    """Run the vendored counter on each Unreal project root. Returns (total counts, {group: counts}, status)."""
    total, groups, status = Counter(), {}, "counted"
    for r in roots:
        try:
            out = subprocess.run([sys.executable, str(SCRIPT_DIR_BP / "count_blueprints.py"), str(repo / r) if r else str(repo)],
                                 capture_output=True, timeout=timeout, check=False).stdout.decode("utf-8", "replace")
        except (subprocess.TimeoutExpired, OSError):
            status = "failed"
            continue
        for line in out.splitlines():
            if line.startswith("TOTAL:"):
                total.update(parse_bp_line(line))
            elif ": " in line:
                g, _, _ = line.partition(": ")
                groups[((r + "/") if r else "") + g] = parse_bp_line(line)
    return dict(total), groups, status


SCRIPT_DIR_BP = Path(__file__).resolve().parent


# --------------------------------------------------------------------------
# engine sources, forks and modifications; Cocos projects
# --------------------------------------------------------------------------

COCOS_CACHE_DIRS = {"library", "temp", "local", "build", "profiles"}  # Cocos Creator caches and build output (lowercase)
COCOS_ENGINE_DIRS = ("engine", "engine-native", "cocos2d-x", "frameworks/cocos2d-x", "native")
COCOS_BUNDLED_RX = re.compile(r"(^|/)(cocos2d-js(-min)?\.js|cocos2d-jsb(-min)?\.js|cocos2d-x/|cocos-js/|jsb-adapter/|jsb-default/|"
                              r"jsb-link/|creator\.d\.ts$|cc\.d\.ts$)", re.I)
ENGINE_FOLDER_VOCAB = {"Engine", "engine", "engine-native", "cocos2d-x", "native", "godot"}
VERSION_RX = re.compile(r"^\d+(\.\d+){0,3}$")
UE_INSTALL_DIRS = ("/Users/Shared/Epic Games/UE_{v}", "C:/Program Files/Epic Games/UE_{v}", "D:/Program Files/Epic Games/UE_{v}")
ENGINE_IMPORT_FILES = 200  # a commit touching this many engine files (or 20% of them, 50 at least) is an import or an upgrade


def read_json(path: Path):
    try:
        return json.loads(path.read_text("utf-8-sig", "replace"))
    except (OSError, ValueError):
        return None


def clean_version(v) -> str | None:
    v = str(v or "").strip().lstrip("v")
    m = re.match(r"^(\d+(?:\.\d+){0,3})", v)
    return m.group(1) if m and VERSION_RX.match(m.group(1)) else None


def cocos_roots(repo: Path, names: list) -> dict:
    """Cocos project roots -> creator/engine version: Creator 2.x project.json, Creator 3.x package.json 'creator',
    cocos2d-x .cocos-project.json."""
    out = {}
    for p in names:
        base = p.rsplit("/", 1)[-1]
        parent = p.rsplit("/", 1)[0] if "/" in p else ""
        if base == "project.json":
            d = read_json(repo / p)
            if isinstance(d, dict) and "cocos" in str(d.get("engine", "")).lower():
                out[parent] = clean_version(d.get("version"))
        elif base == "package.json":
            d = read_json(repo / p)
            if isinstance(d, dict) and isinstance(d.get("creator"), dict):
                out[parent] = clean_version(d["creator"].get("version"))
        elif base in (".cocos-project.json", "cocos-project.json"):
            d = read_json(repo / p)
            out[parent] = clean_version((d or {}).get("engine_version")) if isinstance(d, dict) else None
    return out


def under(p: str, root: str) -> bool:
    return not root or p == root or p.startswith(root + "/")


def rel_to(p: str, root: str) -> str:
    return p[len(root) + 1:] if root else p


def cocos_reason(p: str, croots: dict) -> str | None:
    """build_output_or_cache for a Cocos project's lowercase caches; engine_source for its engine copies."""
    for r in croots:
        if not under(p, r):
            continue
        rel = rel_to(p, r)
        first = rel.split("/", 1)[0]
        if first in COCOS_CACHE_DIRS and "/" in rel:
            return "build_output_or_cache"
        if any(rel.startswith(d + "/") for d in COCOS_ENGINE_DIRS):
            return "engine_source"
    if COCOS_BUNDLED_RX.search(p):
        return "engine_source"
    return None


def engine_roots(repo: Path, names: list, croots: dict) -> list:
    """Engine sources in the tree: Unreal Engine folders, embedded Unity packages (com.unity.*), Cocos engine copies,
    Godot source. Each: root (private), kind, folder name (fixed vocabulary), upstream version and its source."""
    roots = {}
    nameset = set(names)
    for p in names:
        if p.endswith("Engine/Build/Build.version") and (p == "Engine/Build/Build.version" or p.endswith("/Engine/Build/Build.version")):
            r = p[: -len("/Build/Build.version")]
            d = read_json(repo / p) or {}
            ver = ".".join(str(d[k]) for k in ("MajorVersion", "MinorVersion", "PatchVersion") if isinstance(d.get(k), int)) or None
            roots[r] = {"kind": "unreal_engine", "upstream_version": clean_version(ver), "version_source": "build_version" if ver else None}
        if "/Source/Runtime/" in p:
            r = p.split("/Source/Runtime/")[0]
            if r.rsplit("/", 1)[-1] == "Engine" and r not in roots:
                roots[r] = {"kind": "unreal_engine", "upstream_version": None, "version_source": None}
        m = re.match(r"^((?:.*/)?Packages/(com\.unity\.[^/]+))/package\.json$", p)
        if m:
            d = read_json(repo / p) or {}
            roots[m.group(1)] = {"kind": "unity_package", "upstream_version": clean_version(d.get("version")),
                                 "version_source": "package_json" if d.get("version") else None, "_package": m.group(2)}
        if p.endswith("SConstruct"):
            r = p.rsplit("/", 1)[0] if "/" in p else ""
            pre = (r + "/") if r else ""
            if pre + "version.py" in nameset and any(x.startswith(pre + "core/") for x in names):
                txt = read_text(repo / (pre + "version.py")) or ""
                parts = [re.search(rf"^{k}\s*=\s*(\d+)", txt, re.M) for k in ("major", "minor", "patch")]
                ver = ".".join(x.group(1) for x in parts if x) or None
                roots[r] = {"kind": "godot_engine", "upstream_version": clean_version(ver), "version_source": "version_py" if ver else None}
    for cr, cver in croots.items():
        pre = (cr + "/") if cr else ""
        for d in COCOS_ENGINE_DIRS:
            if any(x.startswith(pre + d + "/") for x in names) and (pre + d) not in roots:
                ver, src = None, None
                pj = read_json(repo / (pre + d) / "package.json")
                if isinstance(pj, dict) and pj.get("version"):
                    ver, src = clean_version(pj.get("version")), "package_json"
                txt = read_text(repo / (pre + d) / "cocos" / "cocos2d.cpp") or ""
                mm = re.search(r"cocos2d-x[- ]?(\d+(?:\.\d+)+)", txt)
                if mm:
                    ver, src = clean_version(mm.group(1)), "version_file"
                if not ver and cver:
                    ver, src = cver, "project_file"
                roots[pre + d] = {"kind": "cocos_native" if d == "native" else "cocos_engine", "upstream_version": ver, "version_source": src}
    for p in names:  # a cocos2d-x copy outside a detected Cocos project
        if "cocos2d-x/" in p and "/cocos/" in p:
            r = p.split("cocos2d-x/")[0] + "cocos2d-x"
            if r not in roots:
                txt = read_text(repo / r / "cocos" / "cocos2d.cpp") or ""
                mm = re.search(r"cocos2d-x[- ]?(\d+(?:\.\d+)+)", txt)
                roots[r] = {"kind": "cocos_engine", "upstream_version": clean_version(mm.group(1)) if mm else None,
                            "version_source": "version_file" if mm else None}
    final = sorted(r for r in roots if not any(o != r and under(r, o) for o in roots))  # nested roots: the outermost
    out = []
    for r in final:
        e = dict(roots[r], root=r)
        leaf = r.rsplit("/", 1)[-1] if r else ""
        e["folder"] = leaf if leaf in ENGINE_FOLDER_VOCAB else ("repository_root" if not r else
                                                                 "unity_package" if e["kind"] == "unity_package" else "other")
        out.append(e)
    return out


def uproject_associations(repo: Path, names: list) -> dict:
    """EngineAssociation of each .uproject: a launcher version, a registered source build (GUID), empty (engine in the
    tree or unset) or a custom build name (counted, never named)."""
    out = Counter()
    versions = set()
    for p in names:
        if p.lower().endswith(".uproject"):
            d = read_json(repo / p) or {}
            a = str(d.get("EngineAssociation", "") or "").strip()
            if not a:
                out["empty_or_in_tree"] += 1
            elif VERSION_RX.match(a):
                out["launcher_version"] += 1
                versions.add(a)
            elif re.match(r"^\{?[0-9A-Fa-f-]{32,38}\}?$", a):
                out["source_build_registered"] += 1
            else:
                out["custom_build_name"] += 1
    return {"projects": sum(out.values()), **{k: out.get(k, 0) for k in ("launcher_version", "source_build_registered",
                                                                        "custom_build_name", "empty_or_in_tree")},
            "launcher_versions": sorted(versions)}


def parse_unified_added(stream, keep, strip_prefix: str = "") -> tuple:
    """From `git diff -U0` output: non-blank added lines per (repo-relative) path, and the set of new files."""
    added, new_files, cur, from_null = Counter(), set(), None, False
    for raw in stream:
        line = raw.rstrip("\n")
        if line.startswith("--- "):
            from_null = line[4:].strip() == "/dev/null"
            continue
        if line.startswith("+++ "):
            t = line[4:].strip().strip('"')
            cur = None
            if t != "/dev/null":
                t = t[2:] if t.startswith("b/") else t
                t = os.path.normpath(t).replace(os.sep, "/")
                if strip_prefix and t.startswith(strip_prefix):
                    t = t[len(strip_prefix):]
                cur = t if t in keep else None
                if cur and from_null:
                    new_files.add(cur)
            continue
        if cur and line.startswith("+") and line[1:].strip():
            added[cur] += 1
    return added, new_files


def diff_against(repo: Path, args: list, keep: set, strip_prefix: str = "", timeout: int = 7200) -> tuple:
    try:
        proc = subprocess.Popen(["git", "-c", "core.quotePath=false", *args], cwd=str(repo), stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, env=GIT_ENV, text=True, encoding="utf-8", errors="replace")
    except OSError:
        return None, None
    added, new_files = parse_unified_added(proc.stdout, keep, strip_prefix)
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        return None, None
    return (added, new_files) if proc.returncode in (0, 1) else (None, None)


def pick_baseline(root: str, rows: list, baselines: list) -> Path | None:
    """The supplied baseline folder whose layout matches this engine root best (at least 30% of a sample)."""
    rels = [rel_to(r[0], root) for r in rows][:400]
    best, score = None, 0.0
    for b in baselines:
        for cand in ([b, b / Path(root).name] if root else [b]):
            if not cand.is_dir() or not rels:
                continue
            hit = sum(1 for x in rels if (cand / x).exists()) / len(rels)
            if hit > score:
                best, score = cand, hit
    return best if score >= 0.3 else None


def local_baseline(repo: Path, e: dict) -> tuple:
    """A pristine copy already on this machine: Unity's package cache for an embedded package, or an installed Unreal
    Engine of the same version."""
    v = e.get("upstream_version")
    if e["kind"] == "unity_package" and v:
        proj = e["root"].rsplit("/Packages/", 1)[0] if "/Packages/" in e["root"] else ""
        cache = repo / proj / "Library" / "PackageCache"
        for c in sorted(cache.glob(e.get("_package", "") + "@*")) if cache.is_dir() else []:
            if clean_version((read_json(c / "package.json") or {}).get("version")) == v:
                return c, "package_cache", "verified"
    if e["kind"] == "unreal_engine" and v:
        mm = ".".join(v.split(".")[:2])
        for t in UE_INSTALL_DIRS:
            c = Path(t.format(v=mm)) / "Engine"
            if c.is_dir():
                return c, "local_install", "estimated"
    return None, None, None


def upstream_tag(repo: Path, version: str | None) -> str | None:
    if not version:
        return None
    try:
        tags = [t for t in git(repo, "tag", "--list").splitlines() if t.strip()]
    except RuntimeError:
        return None
    rx = re.compile(r"(?<![\d.])" + re.escape(version) + r"(?![\d.])")
    for t in sorted(tags, key=len):
        if rx.search(t):
            try:
                git(repo, "merge-base", "--is-ancestor", t, "HEAD")
                return t
            except RuntimeError:
                continue
    return None


def history_mods(repo: Path, root: str, keep: set, n_files: int) -> tuple:
    """Estimate without a baseline: non-blank lines added by commits after the engine import, on files still in the tree.
    The first commit touching the folder, and any commit touching 200+ engine files (or 20% of them, 50 at least),
    count as imports or upgrades."""
    try:
        raw = git(repo, "log", "--reverse", "--no-renames", "--relative", "--numstat", "--format=\x1e%H", "HEAD", "--", root or ".")
    except RuntimeError:
        return None, None, None
    blocks = [b for b in raw.split("\x1e") if b.strip()]
    if not blocks:
        return None, None, None
    limit = min(ENGINE_IMPORT_FILES, max(50, int(0.2 * n_files)))
    studio, imports = [], 0
    for i, b in enumerate(blocks):
        lines = b.splitlines()
        rows = [ln for ln in lines[1:] if ln.count("\t") >= 2]
        if i == 0 or len(rows) >= limit:
            imports += 1
        elif any(ln.split("\t", 2)[2] in keep for ln in rows):
            studio.append(lines[0].strip())
    added = Counter()
    for k in range(0, len(studio), 200):
        part, _ = diff_against(repo, ["show", "-U0", "--no-color", "--no-renames", "--relative", "--format=", *studio[k:k + 200],
                                      "--", root or "."], keep)
        if part is None:
            return None, None, None
        added.update(part)
    return added, imports, len(studio)


def engine_modifications(repo: Path, roots: list, rows: list, baselines: list, has_history: bool) -> tuple:
    """Changed and added lines in engine sources versus a pristine upstream copy (verified), or the lines studio commits
    added after the engine import (estimated). Untouched engine source never counts. Returns (public, per-path, private)."""
    per_path, public, private = {}, [], []
    for e in roots:
        er = [r for r in rows if under(r[0], e["root"]) and r[3] == "engine_source"]
        keep = {r[0]: r[2] for r in er}
        loc = sum(keep.values())
        files = len(keep)
        mods, how, label, method, baseline = None, "none", "unknown", None, None
        base = pick_baseline(e["root"], er, baselines) if baselines else None
        src = "provided" if base else None
        if not base:
            base, src, _lab = local_baseline(repo, e)
        stat = {"files_changed": None, "files_added": None, "files_touched": None, "files_touched_loc": None}
        if base:
            our = e["root"] or "."
            added, new_files = diff_against(repo, ["diff", "--no-index", "-U0", "--no-color", "--ignore-cr-at-eol", str(base), our],
                                            set(keep))
            if added is not None:
                mods = {p: min(n, keep[p]) for p, n in added.items()}
                stat.update(files_changed=len([p for p in mods if p not in new_files]), files_added=len(new_files))
                how = src
                label = "verified" if src in ("provided", "package_cache") else "estimated"
                method = ("changed and added non-blank lines versus the pristine upstream copy supplied with --engine-baseline"
                          if src == "provided" else "changed and added non-blank lines versus Unity's cached copy of the same "
                          "package version" if src == "package_cache" else "changed and added non-blank lines versus an installed "
                          "engine of the same version; files an installed build lacks count as added, so this is an upper bound")
                baseline = str(base)
        if mods is None and has_history:
            tag = upstream_tag(repo, e.get("upstream_version"))
            if tag:
                added, new_files = diff_against(repo, ["diff", "-U0", "--relative", "--no-color", "--no-renames", "--ignore-cr-at-eol", tag,
                                                       "HEAD", "--", e["root"] or "."], set(keep))
                if added is not None:
                    mods = {p: min(n, keep[p]) for p, n in added.items()}
                    stat.update(files_changed=len([p for p in mods if p not in new_files]), files_added=len(new_files))
                    how, label, baseline = "upstream_tag", "verified", "tag"
                    method = "changed and added non-blank lines versus the upstream release tag of the same version in this history"
            if mods is None:
                added, imports, studio_commits = history_mods(repo, e["root"], set(keep), files)
                if added is not None:
                    mods = {p: min(n, keep[p]) for p, n in added.items() if n}
                    stat.update(files_touched=len(mods), files_touched_loc=sum(keep[p] for p in mods),
                                import_commits=imports, studio_commits=studio_commits)
                    how, label = "history", "estimated"
                    method = ("no pristine upstream copy: lines added by studio commits after the engine import (the first "
                              f"commit, and commits touching {ENGINE_IMPORT_FILES}+ engine files, or 20% of them and at least 50, count as imports "
                              "or upgrades), capped at each file's current lines, on files still in the tree")
        if mods is None:
            method = ("no pristine upstream copy and no history: engine folder listed with its size only; pass "
                      "--engine-baseline PATH to count modifications")
        m_loc = sum(mods.values()) if mods is not None else None
        for p, n in (mods or {}).items():
            if n:
                per_path[p] = n
        public.append({"kind": e["kind"], "folder": e["folder"], "upstream_version": e.get("upstream_version"),
                       "version_source": e.get("version_source"), "files": files, "loc": loc, "baseline": how,
                       "modified_loc": m_loc, "modified_files": len([1 for n in (mods or {}).values() if n]) if mods is not None else None,
                       **stat, "label": label, "method": method})
        private.append({"root": e["root"] or "(repository root)", "kind": e["kind"], "upstream_version": e.get("upstream_version"),
                        "files": files, "loc": loc, "baseline": how, "baseline_path": baseline, "modified_loc": m_loc,
                        "top_modified_files": sorted(((p, n) for p, n in (mods or {}).items() if n), key=lambda x: -x[1])[:50]})
    return public, per_path, private


def stage_own_code(repo: Path, studio: list, settle: dict, bp: bool = True, baselines: list | None = None,
                   has_history: bool = False) -> dict:
    """Own lines of code under the section 8 rules: non-blank lines including comments, after the exclusions, each
    distinct file content once. Returns public counts plus a private settling list (names, kept out of measure.json)."""
    files = list_files(repo)
    names = [p for p, _ in files]
    roots = unreal_roots(names)
    plugins = read_uplugins(repo, names)
    engine_fork = any(p.startswith("Engine/Build/Build.version") or p == "Engine/Build/Build.version" for p in names)
    croots = cocos_roots(repo, names)
    eroots = engine_roots(repo, names, croots)
    file_settle = settle.get("files") or {}
    rows = []  # (path, lang, loc, reason, holder, blob)
    holders = Counter()
    for p, blob in files:
        ext = Path(p).suffix.lower()
        lang = LANG_BY_EXT.get(ext)
        if not lang:
            continue
        parts = p.split("/")
        reason = holder = None
        cr = cocos_reason(p, croots)
        if any(x in OWN_SKIP_DIRS for x in parts[:-1]) or cr == "build_output_or_cache":
            reason = "build_output_or_cache"
        elif (parts[0] == "Engine" and (engine_fork or len(parts) > 2) or "/Engine/Source/" in "/" + p or cr == "engine_source"
              or any(under(p, e["root"]) for e in eroots)):
            reason = "engine_source"
        elif GENERATED_OWN_RX.search(p) or vendor_kind(p) == "generated":
            reason = "generated"
        elif BUILD_RULES_RX.search(p):
            reason = "build_rules"
        elif any(x in OWN_VENDOR_DIRS for x in parts[:-1]):
            reason = "vendored"
        elif ASSET_STORE_RX.search(p):
            reason = "asset_store_package"
        else:
            pl = plugin_of(p)
            if pl and pl in plugins:
                cls = plugin_class(plugins[pl], studio, settle, pl)
                reason = None if cls == "own" else cls
            if reason is None and any(x in TEMPLATE_DIRS for x in parts[:-1]):
                reason = "template_content"
        text = None
        if reason is None or reason == "duplicate_content":
            text = read_text(repo / p)
            if text is None:
                continue
            head = "\n".join(text.splitlines()[:20])
            if GENERATED_MARKER.search("\n".join(text.splitlines()[:5])):
                reason = "generated"
            elif UE_DEFAULT_NOTICE not in head.lower():
                m = COPYRIGHT_RX.search(head)
                if m:
                    holder = re.sub(r"\s+", " ", m.group(1)).strip(" .,;:-")
                    holder = re.sub(r"(?i)\s*all rights reserved.*$", "", holder).strip(" .,;:-") or None
        else:
            text = read_text(repo / p)
            if text is None:
                continue
        loc = sum(1 for line in text.splitlines() if line.strip())
        if holder and not reason:
            if "epic games" in holder.lower():
                reason = "engine_template_code"
            else:
                holders[holder.lower()] += 1
        rows.append([p, lang, loc, reason, holder, blob or h(text)])
    presumed = None
    if not studio and holders:
        presumed = holders.most_common(1)[0][0]
    unsettled_copyright = 0
    for r in rows:
        if r[3] is None and r[4]:
            if studio:
                if not studio_match(r[4], studio):
                    r[3] = "foreign_copyright"
            elif r[4].lower() != presumed:
                r[3] = "foreign_copyright"
                unsettled_copyright += 1
        dec = file_settle.get(r[0])
        if dec == "own":
            r[3] = None
        elif dec == "excluded":
            r[3] = r[3] or "settled_excluded"
        if dec in ("own", "excluded") and r[4] and not studio and r[4].lower() != presumed:
            unsettled_copyright -= 1  # the studio settled this file
    seen = set()
    for r in rows:
        if r[3] is None:
            if r[5] in seen:
                r[3] = "duplicate_content"
            seen.add(r[5])
    own = [r for r in rows if r[3] is None]
    # engine modifications count as own code; untouched engine source never does
    eng_public, eng_mods, eng_private = engine_modifications(repo, eroots, rows, baselines or [], has_history)
    by_lang = Counter()
    for r in own:
        by_lang[r[1]] += r[2]
    excluded = {}
    eng_seen = set()
    for r in rows:
        if r[3]:
            e = excluded.setdefault(r[3], {"files": 0, "loc": 0})
            e["files"] += 1
            e["loc"] += r[2]
            m_ = eng_mods.get(r[0]) if r[3] == "engine_source" else None
            if m_:
                e["loc"] -= m_
                if r[5] not in eng_seen:  # each distinct engine file content once
                    eng_seen.add(r[5])
                    by_lang[r[1]] += m_
                else:
                    e["loc"] += m_
                    eng_mods[r[0]] = 0
    eng_mods = {k: v for k, v in eng_mods.items() if v}
    mod_loc = sum(eng_mods.values())
    known = [x for x in eng_public if x["modified_loc"] is not None]
    if not eng_public:
        eng_label, eng_method = "not_applicable", "no engine source in the tree"
    elif len(known) < len(eng_public):
        eng_label, eng_method = "unknown" if not known else "estimated", "modifications of some engine folders could not be counted"
    elif all(x["label"] == "verified" for x in eng_public):
        eng_label, eng_method = "verified", "changed and added lines versus a pristine upstream copy"
    else:
        eng_label, eng_method = "estimated", "; ".join(sorted({x["method"] for x in eng_public if x["label"] != "verified"}))
    # content folders, assets own/excluded, Blueprints per group
    folders = defaultdict(lambda: {"files": 0})
    assets_own = assets_excluded = 0
    for p in names:
        fam = family_of(Path(p).suffix.lower())
        if fam not in ASSET_FAMILIES or p.endswith(".meta"):
            continue
        parts = p.split("/")
        cf = content_folder_of(p, roots)
        if cf:
            folders[cf]["files"] += 1
        pl = plugin_of(p)
        excl = (any(x in TEMPLATE_DIRS for x in parts[:-1]) or ASSET_STORE_RX.search(p) or parts[0] == "Engine"
                or cocos_reason(p, croots) or any(under(p, e["root"]) for e in eroots)
                or any(x in OWN_VENDOR_DIRS for x in parts[:-1])
                or (pl in plugins and plugin_class(plugins[pl], studio, settle, pl) != "own")
                or (cf is not None and content_class(cf, settle) in ("template", "bought")))
        if excl:
            assets_excluded += 1
        else:
            assets_own += 1
    lfs = 0
    for p in names:
        if p.lower().endswith((".uasset", ".umap")):
            try:
                with (repo / p).open("rb") as f:
                    lfs += is_lfs_pointer(f.read(64))
            except OSError:
                pass
    bp_total, bp_groups, bp_status = ({}, {}, "not_unreal") if not roots else (run_blueprints(repo, roots) if bp else ({}, {}, "not_run"))
    split = {"own": Counter(), "excluded": Counter()}
    private_groups = []
    for g, c in bp_groups.items():
        if "/Plugins/" in "/" + g or g.startswith("Plugins/"):
            pl = g if g in plugins else next((k for k in plugins if k.endswith(g.split("Plugins/", 1)[1])), None)
            cls = plugin_class(plugins.get(pl, ""), studio, settle, g) if pl else "unsettled_plugin"
        else:
            cls = content_class(g, settle)
        split["excluded" if cls in ("template", "bought", "third_party_plugin") else "own"].update(c)
        private_groups.append({"group": g, "class": cls, "files": c.get("files", 0),
                               "blueprints": c.get("blueprints", 0) + c.get("level_blueprints", 0),
                               "blueprint_nodes": c.get("blueprint_nodes", 0) + c.get("level_blueprint_nodes", 0)})
    for g, v in folders.items():
        if g not in bp_groups:
            private_groups.append({"group": g, "class": content_class(g, settle), "files": v["files"], "blueprints": 0, "blueprint_nodes": 0})
    cf_classes = Counter(content_class(g, settle) for g in folders)
    plugin_rows = [{"plugin": k, "created_by": v, "class": plugin_class(v, studio, settle, k),
                    "loc": sum(r[2] for r in rows if plugin_of(r[0]) == k)} for k, v in sorted(plugins.items())]
    non_cpp = Counter()
    if roots:
        for r in own:
            if r[1] not in ("C++", "C/C++ header", "C", "Shader"):
                non_cpp[(r[0].split("/")[0], r[1])] += r[2]
    private = {
        "content_folders": sorted(private_groups, key=lambda x: x["group"]),
        "plugins": plugin_rows,
        "foreign_copyright_files": [{"path": r[0], "holder": r[4], "loc": r[2]} for r in rows if r[3] == "foreign_copyright"],
        "non_cpp_code_in_unreal": [{"top_folder": k[0], "language": k[1], "loc": v} for k, v in sorted(non_cpp.items())],
        "presumed_studio_holder": presumed,
        "engine_folders": eng_private,
    }
    unsettled = {"content_folders": cf_classes.get("unsettled", 0),
                 "plugins": sum(1 for x in plugin_rows if x["class"] == "unsettled_plugin"),
                 "copyright_holders_presumed": bool(presumed) and unsettled_copyright > 0,
                 "foreign_copyright_files": max(0, unsettled_copyright),
                 "non_cpp_code_in_unreal_loc": sum(non_cpp.values())}
    own_plain = sum(r[2] for r in own)
    return {
        "own_loc": own_plain + mod_loc, "own_files": len(own), "by_language": dict(by_lang.most_common()),
        "loc_total_tree": sum(r[2] for r in rows), "own_loc_without_engine_modifications": own_plain,
        "own_engine_modifications": {"loc": mod_loc if eng_label in ("verified", "estimated") else None,
                                     "files": len(eng_mods), "label": eng_label, "method": eng_method},
        "engine_sources": eng_public, "engine_association": uproject_associations(repo, names),
        "cocos_projects": len(croots),
        "excluded": {k: excluded[k] for k in OWN_REASONS if k in excluded},
        "excluded_loc": sum(e["loc"] for e in excluded.values()),
        "unreal_projects": len(roots), "engine_fork": engine_fork, "studio_names_given": bool(studio), "settled": bool(settle),
        "content_folders": {"total": len(folders), "own": cf_classes.get("own", 0), "template": cf_classes.get("template", 0),
                            "bought": cf_classes.get("bought", 0), "unsettled": cf_classes.get("unsettled", 0)},
        "assets_own": assets_own, "assets_excluded": assets_excluded, "lfs_pointer_assets": lfs,
        "unsettled": unsettled,
        "_bp": {"status": bp_status, "total": bp_total, "own": dict(split["own"]), "excluded": dict(split["excluded"])},
        "_own_ids": [[r[5], r[2]] for r in own] + [[r[5], eng_mods[r[0]]] for r in rows if r[0] in eng_mods],
        "_own_paths": sorted({r[0] for r in own}),
        "_private": private,
    }


def blueprint_block(own: dict, names: list) -> dict:
    """engine_content: Unreal Blueprints and nodes from the vendored counter, plus engine file counts."""
    counts = Counter(Path(p).suffix.lower() for p in names if Path(p).suffix.lower() in ENGINE_CONTENT_EXTS)
    bp = own["_bp"]
    base = {"files_by_type": {e[1:]: counts.get(e, 0) for e in ENGINE_CONTENT_EXTS}, "files_label": "verified",
            "counter": "count_blueprints.py (studio data assessment skill)", "status": bp["status"]}
    if bp["status"] == "not_unreal":
        return dict(base, blueprints=None, blueprint_nodes=None, level_blueprints=None, level_blueprint_nodes=None,
                    other_graphs={}, label="not_applicable", method="no Unreal project in this repository")
    if bp["status"] != "counted" or not bp["total"]:
        return dict(base, blueprints=None, blueprint_nodes=None, level_blueprints=None, level_blueprint_nodes=None,
                    other_graphs={}, label="unknown", method="the Blueprint counter did not run or failed")
    t = bp_summary(bp["total"])
    incomplete = t["lfs_pointer"] + t["cooked"] + t["unreadable"]
    out = dict(base, **t)
    out["own"] = {k: bp_summary(bp["own"])[k] for k in ("blueprints", "blueprint_nodes", "level_blueprints", "level_blueprint_nodes")}
    out["excluded"] = {k: bp_summary(bp["excluded"])[k] for k in ("blueprints", "blueprint_nodes", "level_blueprints", "level_blueprint_nodes")}
    if incomplete:
        out.update(label="estimated", partial=True, partial_reason="counts incomplete",
                   method=f"{t['lfs_pointer']} LFS pointers, {t['cooked']} cooked and {t['unreadable']} unreadable assets were not counted; "
                          "pull LFS content for Content/ and measure the editor project, not a packaged build")
    else:
        out.update(label="verified", partial=False, partial_reason=None,
                   method="Blueprint graph nodes counted from package headers; identical Blueprints counted once")
    return out


def stage_p4(paths: list) -> dict:
    """Perforce history, read-only: submitted changelists across the given depot paths or streams (each changelist
    once, so every stream's history is added without double counting), dates, submitting accounts, server users.
    This contacts the configured Perforce server with the user's existing login."""
    if not paths:
        return {"status": "not_requested"}
    if not shutil.which("p4"):
        return {"status": "cli_missing", "label": "unknown", "method": "p4 command not found"}
    changes, times, users, change_days = set(), [], set(), {}
    try:
        for path in paths:
            out = subprocess.run(["p4", "-ztag", "changes", "-s", "submitted", path], capture_output=True, timeout=1800,
                                 check=False).stdout.decode("utf-8", "replace")
            cur = {}
            for line in out.splitlines() + ["... change END"]:
                m = re.match(r"^\.\.\. (\w+) (.*)$", line)
                if not m:
                    continue
                k, v = m.groups()
                if k == "change":
                    if cur.get("change"):
                        changes.add(cur["change"])
                        if cur.get("time", "").isdigit():
                            times.append(int(cur["time"]))
                            change_days[cur["change"]] = iso_day(int(cur["time"]))
                        if cur.get("user"):
                            users.add(h(cur["user"].lower()))
                    cur = {"change": v.strip()}
                else:
                    cur[k] = v.strip()
        uout = subprocess.run(["p4", "-ztag", "users"], capture_output=True, timeout=600, check=False).stdout.decode("utf-8", "replace")
        server_users = sum(1 for line in uout.splitlines() if line.startswith("... User "))
        iout = subprocess.run(["p4", "-ztag", "info"], capture_output=True, timeout=120, check=False).stdout.decode("utf-8", "replace")
        sid = re.search(r"^\.\.\. (?:serverID|serverAddress) (.+)$", iout, re.M)
    except (subprocess.TimeoutExpired, OSError):
        return {"status": "failed", "label": "unknown", "method": "p4 did not answer"}
    return {"_changes": sorted(change_days.items()), "_server": h("p4server:" + sid.group(1).strip()) if sid else "default",
            "status": "counted", "paths": len(paths), "submitted_changes": len(changes),
            "first_change": iso_day(min(times)) if times else None, "last_change": iso_day(max(times)) if times else None,
            "submitting_accounts": len(users), "server_users": server_users, "label": "verified",
            "method": "p4 changes -s submitted per path (each changelist once) and p4 users; accounts, not people; "
                      "code is counted once from the working copy"}


PROJECT_TYPES = ("own_game", "client_game", "prototype", "tool", "engine")


def code_table(doc: dict, own: dict, project_type: str | None) -> dict:
    g, b, ec, cl = doc["git"], doc.get("build") or {}, doc.get("engine_content") or {}, doc.get("classification") or {}
    rs, pf = doc.get("restrictions") or {}, doc.get("perforce") or {}
    if project_type:
        typ, tlab = project_type, "self_reported"
    else:
        typ = ("client_game" if rs.get("ownership") == "client_owned" else "prototype" if cl.get("is_likely_demo")
               else "own_game" if cl.get("primary_class") == "game" else "tool")
        tlab = "estimated"
    vcs = "+".join(x for x, ok in (("git", g.get("commits") is not None), ("perforce", pf.get("status") == "counted")) if ok) or "none"
    eng = b.get("engine") or ("unreal" if own.get("unreal_projects") else None)
    return {
        "project": doc["label"], "type": typ, "type_label": tlab,
        "engine": (eng + (" " + b["engine_version"] if b.get("engine_version") else "")) if eng else None, "vcs": vcs,
        "own_loc": own["own_loc"], "primary_language": next(iter(own["by_language"]), None),
        "blueprints": ec.get("blueprints"), "blueprint_nodes": ec.get("blueprint_nodes"),
        "commits": g.get("commits") if g.get("commits") is not None else pf.get("submitted_changes"),
        "contributors_people": (doc.get("people") or {}).get("merged_people"),
        "prs_merged": g.get("pr_merged_count"), "prs_total": None, "pct_merged": None,
        "source_files": doc["tree"].get("source_files"), "test_files": doc["tests"].get("test_files"),
        "first_commit": g.get("first_commit") or pf.get("first_change"), "last_commit": g.get("last_commit") or pf.get("last_change"),
        "assets_own": own["assets_own"], "assets_excluded": own["assets_excluded"],
    }


def write_private(out: Path, own: dict, label: str) -> None:
    """The settling list holds folder, plugin and file names for the studio to confirm. It stays on this machine,
    under <out>/.private/, and never enters measure.json or report.md."""
    pv = own.get("_private") or {}
    d = out / ".private"
    d.mkdir(parents=True, exist_ok=True)
    atomic_write(d / "settling.json", json.dumps(pv, indent=1))
    L = [f"# Settling list for {label} (PRIVATE: names and paths; never share; delete before handing anything over)", "",
         "Mark each item own / template / bought (Content folders), own / third_party (plugins) or own / excluded (files) in a "
         "settle.json and re-run measure_code.py with --settle settle.json. --studio-name sets who counts as the studio.", "",
         "## Top-level Content folders and plugin content", "", "| group | current class | asset files | Blueprints (incl. Level) | nodes |", "|---|---|---|---|---|"]
    L += [f"| {x['group']} | {x['class']} | {x.get('files', 0):,} | {x.get('blueprints', 0):,} | {x.get('blueprint_nodes', 0):,} |"
          for x in pv.get("content_folders", [])] or ["| none | | | | |"]
    L += ["", "## Plugins", "", "| plugin | CreatedBy | class | LOC |", "|---|---|---|---|"]
    L += [f"| {x['plugin']} | {x['created_by'] or '(empty)'} | {x['class']} | {x['loc']:,} |" for x in pv.get("plugins", [])] or ["| none | | | |"]
    L += ["", "## Files excluded for a copyright header naming another holder", "",
          f"Presumed studio holder (no --studio-name given): {pv.get('presumed_studio_holder') or 'n/a'}", "",
          "| file | holder | LOC |", "|---|---|---|"]
    L += [f"| {x['path']} | {x['holder']} | {x['loc']:,} |" for x in pv.get("foreign_copyright_files", [])] or ["| none | | |"]
    L += ["", "## Non-C++ code inside Unreal projects (often Android/iOS template or SDK glue: confirm it is the studio's own)", "",
          "| top folder | language | LOC |", "|---|---|---|"]
    L += [f"| {x['top_folder']} | {x['language']} | {x['loc']:,} |" for x in pv.get("non_cpp_code_in_unreal", [])] or ["| none | | |"]
    L += ["", "## Engine folders (untouched engine source is excluded; changed and added lines count as own engine modifications)", "",
          "| folder | engine | upstream version | files | LOC | baseline | baseline path | modified LOC |", "|---|---|---|---|---|---|---|---|"]
    L += [f"| {x['root']} | {x['kind']} | {x.get('upstream_version') or 'unknown'} | {x['files']:,} | {x['loc']:,} | {x['baseline']} | "
          f"{x.get('baseline_path') or ''} | {'n/a' if x.get('modified_loc') is None else format(x['modified_loc'], ',')} |"
          for x in pv.get("engine_folders", [])] or ["| none | | | | | | | |"]
    for x in pv.get("engine_folders", []):
        if x.get("top_modified_files"):
            L += ["", f"Most-modified files in {x['root']}:", ""] + [f"- {p_}: {n:,} lines" for p_, n in x["top_modified_files"]]
    atomic_write(d / "settling.md", "\n".join(L) + "\n")


# --------------------------------------------------------------------------
# derived: classification, logic band, tasks, recommendation
# --------------------------------------------------------------------------


SCAFFOLDS = {  # file sets an untouched project generator leaves behind
    "create-react-app": ("src/logo.svg", "src/reportWebVitals.js"),
    "create-react-app-ts": ("src/logo.svg", "src/react-app-env.d.ts"),
    "vite-react": ("src/assets/react.svg", "public/vite.svg"),
    "vite-vue": ("src/assets/vue.svg", "public/vite.svg"),
    "create-next-app": ("public/next.svg", "public/vercel.svg"),
    "angular-cli": ("src/app/app.component.spec.ts", "src/favicon.ico"),
}


def scaffold_hits(names) -> list:
    ns = set(names)
    return sorted(k for k, files in SCAFFOLDS.items() if all(f in ns for f in files))


def classify(langs: dict, signals: dict, build: dict, git_: dict) -> dict:
    fw = set(signals.get("frameworks", []))
    loc = {k: v.get("code_lines", 0) for k, v in langs.items()}
    total = sum(loc.values()) or 1
    share = lambda *names: sum(loc.get(n, 0) for n in names) / total  # noqa: E731
    score = Counter()
    if build.get("engine") or fw & {"phaser", "three.js", "babylon.js", "pygame", "bevy"} or share("Shader", "GDScript") > 0.05:
        score["game"] += 3
    score["frontend"] += 2 * bool(fw & {"react", "next", "vue", "nuxt", "svelte", "angular"}) + 3 * share("CSS", "SCSS", "Less", "HTML", "Vue", "Svelte", "Astro")
    score["backend"] += 2 * bool(fw & {"express", "fastify", "nestjs", "django", "flask", "fastapi", "rails", "spring", "laravel", "gin", "echo", "actix", "axum"}) \
        + bool(signals.get("environment", {}).get("dockerfiles")) + share("Go", "Java", "PHP", "Ruby", "Elixir")
    score["mobile"] += 3 * bool(fw & {"react-native", "flutter"}) + 3 * share("Swift", "Kotlin", "Dart", "Objective-C")
    score["ml"] += 2 * bool(fw & {"pytorch", "tensorflow", "jax", "scikit-learn"}) + min(2, signals.get("_notebooks", 0) / 5)
    score["data"] += 2 * bool(fw & {"airflow", "dbt", "spark"}) + 3 * share("SQL")
    iac = signals.get("iac", {})
    score["infra"] += 3 * share("Terraform", "HCL", "Nix") + min(2, (iac.get("terraform_files", 0) + iac.get("helm_charts", 0)) / 10)
    if score["frontend"] >= 1 and score["backend"] >= 1:
        score["fullstack"] = score["frontend"] + score["backend"]
    best = score.most_common(1)
    primary = best[0][0] if best and best[0][1] >= 1 else "library_or_tool"
    tot = sum(v for v in score.values() if v > 0) or 1
    ws = signals.get("workspaces", {})
    # Strong signals decide; weak ones are recorded but only decide together. Truncated history is never evidence.
    strong, weak = [], []
    if signals.get("demo_words"):
        strong.append("readme describes a tutorial, template or starter")
    if signals.get("scaffolds"):
        strong.append("project generator files left as generated")
    commits = git_.get("commits") or 0
    history_ok = git_.get("history_complete") is not False or git_.get("history_single_commit")
    if history_ok and not git_.get("history_shallow") and git_.get("commits") is not None:
        if commits < 15:
            weak.append("fewer than 15 commits")
        if git_.get("history_single_commit"):
            weak.append("single-commit snapshot")
    if total < 1500:
        weak.append("under 1,500 lines of code")
    demo = (bool(strong) and (total < 5000 or commits < 30)) or len(weak) >= 3
    return {"primary_class": primary,
            "class_scores": {k: round(v / tot, 2) for k, v in score.most_common() if v > 0},
            "is_monorepo": bool(ws.get("monorepo_tooling")) or ws.get("package_roots", 0) >= 4,
            "is_likely_demo": demo, "demo_reasons": strong + weak,
            "demo_strong_signals": len(strong), "demo_weak_signals": len(weak)}


def logic_band(logic: dict, tests: dict) -> tuple:
    """Deterministic 0-6 band from densities, not size steps, so large repos do not all saturate.
    size (log scale, max 1) + branching density (max 1.5) + share of deeply nested files (max 1.5)
    + test/source line ratio (max 1) + modularity (max 1)."""
    import math
    loc = logic.get("source_code_lines") or 0
    bpk = logic.get("branches_per_kloc") or 0
    nest = logic.get("files_nesting_5plus_share") or 0
    tr = tests.get("test_to_source_line_ratio") or 0
    mods = logic.get("top_level_modules") or 0
    parts = {
        "size": min(1.0, max(0.0, math.log10(loc / 1000) / 2)) if loc > 1000 else 0.0,   # 1k lines -> 0, 100k -> 1
        "branching density": 1.5 * min(1.0, max(0.0, (bpk - 60) / 180)),                  # 60/kloc -> 0, 240 -> 1.5
        "deep nesting": 1.5 * min(1.0, nest / 0.4),                                       # 40% of files nested 5+ -> 1.5
        "tests": min(1.0, tr / 0.4),                                                      # test lines 40% of source -> 1
        "modularity": min(1.0, max(0, mods - 1) / 9),                                     # 10+ top-level modules -> 1
    }
    total = sum(parts.values())
    band = int(min(6, round(total)))
    reasons = [f"{k} {v:.2f}" for k, v in parts.items()]
    return band, reasons, round(total, 2)


def task_block(sig: dict | None, reason: str = "not run in simple mode") -> dict:
    if sig is None:
        return {"method": reason, "candidates": None, "candidates_total": None,
                "source_only_candidates": None, "commit_kinds": None, "capacity": None}
    g = lambda k: sig.get(k, 0)  # noqa: E731
    return {
        "method": "deterministic commit census (strict message kinds, lines changed, files and folders touched); counts only",
        "candidates": {k: g(f"{k}_with_tests") for k in TASK_KINDS},
        "candidates_total": g("with_tests_total"),
        "source_only_candidates": {k: g(f"{k}_source_only") for k in TASK_KINDS},
        "commit_kinds": {k: g(f"{k}_commits") for k in TASK_KINDS},
        "capacity": {
            "mineable_commits": g("mineable_commits"),
            "mineable_by_kind": {k: g(f"{k}_mineable") for k in TASK_KINDS},
            "rule": dict(CAPACITY_RULE),
            "chore_commits_excluded": g("chore_commits"), "too_spread_commits_excluded": g("too_spread_commits"),
            "bulk_test_commits": g("bulk_test_commits"),
            "fix_subjects_not_corroborated": g("fix_subject_not_corroborated"),
            "bugfix_with_regression_test": g("bugfix_with_regression_test"),
            "lines_changed_first_party": g("lines_changed_first_party"),
        },
    }


# Reasons a full run is `partial`: something failed, timed out or was skipped. A build the user did not ask for
# (the default --build detect) is not one of them; it is recorded as status_info.build = "not_requested".
STATUS_REASONS = ("simple_mode", "not_a_git_repository", "no_commits", "shallow_clone", "census_not_run",
                  "task_mining_skipped", "build_failed", "build_environment_missing", "build_timed_out",
                  "build_unsupported", "code_age_partial", "code_age_not_run", "sync_failed", "tree_not_primary",
                  "census_sentences_dropped", "uncounted_remote_shares_history")
BUILD_REASON = {"build_failed": "build_failed", "environment_missing": "build_environment_missing",
                "timed_out": "build_timed_out", "unsupported": "build_unsupported"}


def recommend(doc: dict) -> dict:
    g, t = doc["git"], doc["tree"]
    reasons, score = [], 0
    commits = g.get("commits") or 0
    for cond, why in ((commits >= 200, "200+ commits of history"),
                      ((t["code_lines_total"] or 0) >= 10_000, "10k+ lines of code"),
                      ((g.get("pre_cutoff_share") or 0) >= 0.3, "30%+ of history predates the cutoff"),
                      ((g.get("authors_human") or 0) >= 2, "more than one human author"),
                      ((doc["tests"]["test_files"] or 0) > 0, "has tests"),
                      (not doc["classification"]["is_likely_demo"], "not a demo or template")):
        if cond:
            score += 1
            reasons.append(why)
    verdict = "recommended" if score >= 5 else "optional" if score >= 3 else "not worth it"
    minutes = 1 + (t["code_lines_total"] or 0) / 150_000 + commits / 40_000 + 5
    return {"full_run": verdict, "reasons": reasons, "estimated_full_run_minutes": int(round(minutes))}


# --------------------------------------------------------------------------
# output boundary: every string must sit in a declared field
# --------------------------------------------------------------------------

STRING_FIELDS = [re.compile(p) for p in (
    r"^schema$", r"^kind$", r"^tool$", r"^tool_version$", r"^mode$", r"^status$", r"^status_reasons\[\d+\]$", r"^skip_reason$",
    r"^status_info\.\w+$", r"^dream\.(title|status|text|basis|skip_reason)$",
    r"^measured_at$", r"^label$", r"^tags\[\d+\]$", r"^cutoff$", r"^span\.(first|last)$", r"^git\.(first|last)_commit$",
    r"^git\.history_note$", r"^history_ref\.(policy|measured)$", r"^sync\.(status|note|remote_choice)$", r"^branches\.(tree_measured_on|measured_branch_reason|lfs|source_lines_label|source_lines_method)$", r"^branches\.duplicate_patches\.status$", r"^branches\.per_branch\[\d+\]\.last_commit$", r"^date_check\.\w+$",
    r"^fingerprints\.\w+\[\d+\]$", r"^tree\.(mode_note|code_lines_definition)$", r"^lanes\.\w+$", r"^tests\.frameworks\[\d+\]$",
    r"^build\.(level|build_systems\[\d+\]|engine|engine_version|host_os|reason|status|failure_class)$",
    r"^build\.roots\[\d+\]\.(runner|status|failure_class)$",
    r"^code_age\.(status|partial_reason|cutoff)$",
    r"^signals\.(frameworks|scaffolds|ci\.systems|hygiene\.\w+|dependencies\.(package_managers|lockfiles)|observability\.\w+|workspaces\.monorepo_tooling)\[\d+\]$",
    r"^classification\.(primary_class|demo_reasons\[\d+\])$", r"^logic\.(reasons\[\d+\]|authoritative)$", r"^tasks\.method$",
    r"^task_mining\.(status|skip_reason|kinds_note)$",
    r"^census\.(themes\[\d+\]|ideas\[\d+\]\.(kind|text)|categories\.\w+\[\d+\]|summary|reviewer|model|weights_version|"
    r"task_mining\.(status|skip_reason)|what_could_not_be_assessed\[\d+\])$",
    r"^recommendation\.(full_run|reasons\[\d+\])$", r"^privacy\.\w+$", r"^provenance\.\w+$", r"^cutoffs\.\w+\.method$",
    r"^cutoff_early$", r"^cutoffs\.\w+\.(date|label|unit)$", r"^labels\.[a-z0-9_.]+\.(label|method|scope)$",
    r"^restrictions\.(ownership|ownership_basis)$", r"^restrictions\.flags\.\w+\.(label|method)$",
    r"^people\.(label|method)$", r"^people\.persons\[\d+\]\.(key|tokens\[\d+\]|months\[\d+\])$",
    r"^ticket_refs\.(label|method|key_hashes\[\d+\])$",
    r"^engine_content\.(label|todo|files_label|counter|status|method|partial_reason)$", r"^own_code\.(label|method)$",
    r"^perforce\.(status|label|method|first_change|last_change)$",
    r"^commit_ids\.(status|reason|file|own_files_file|salt_fingerprint|salt_source|hash|label|method|ids_sha256)$",
    r"^code_table\.(project|type|type_label|engine|vcs|primary_language|first_commit|last_commit)$",
    r"^own_code\.engine_sources\[\d+\]\.(kind|folder|upstream_version|version_source|baseline|label|method)$",
    r"^own_code\.own_engine_modifications\.(label|method)$", r"^own_code\.engine_association\.launcher_versions\[\d+\]$",
    r"^ai_check\.(status|label|method|verdict|first_ai_mark|first_config_file|first_high_pace_day|first_signal)$",
    r"^ai_check\.config_files\.\w+\.first_added$", r"^ai_check\.by_(month|year)\.\d{4}(-\d{2})?\.(verdict|label)$",
    r"^commit_buckets\.(cutoff|cutoff_early|status|ai_from|label|method)$",
    r"^commit_buckets\.(pre_2025|human_2025_26|ai_assisted|likely_ai_assisted_after_ai_from|own_lines)\.(label|method|status)$",
)]
EMAIL_RX = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
ABS_PATH_RX = re.compile(r"(^|[\s\"'(=])(/(Users|home|Volumes|mnt|var|tmp|opt|private|root|srv|data|media|workspace|builds?)/"
                         r"|[A-Za-z]:[\\/]|\\\\[A-Za-z0-9._-]+\\|~/)")
SECRET_RX = re.compile(r"\b(AKIA|ASIA)[0-9A-Z]{16}\b|\bgh[pousr]_[A-Za-z0-9]{30,}|\bgithub_pat_\w{20,}|\bglpat-[\w-]{20,}|"
                       r"\bxox[abprs]-[\w-]{10,}|\bsk-[A-Za-z0-9_-]{20,}|\bAIza[0-9A-Za-z_-]{35}|-----BEGIN [A-Z ]*PRIVATE KEY")
LONG_TOKEN_RX = re.compile(r"(?<![A-Za-z0-9])[A-Za-z0-9+/_=-]{32,}(?![A-Za-z0-9])")
FILE_NAME_RX = re.compile(r"\b[\w-]+\.(py|js|jsx|ts|tsx|cs|cpp|cc|c|h|hpp|go|rs|java|kt|swift|m|mm|lua|gd|dart|php|rb|json|"
                          r"ya?ml|md|txt|unity|prefab|asset|uasset|umap|sql|shader|hlsl|glsl|xml|ini|cfg|toml|sh|bat|ps1)\b", re.I)
REL_PATH_RX = re.compile(r"\b[\w.-]+[/\\][\w.-]+[/\\][\w.-]+")
URL_RX = re.compile(r"\b(?:https?|ssh|git|ftp)://\S+|\bwww\.\S+|\b[\w.-]+@[\w.-]+:[\w./-]+", re.I)
PERSON_PAIR_RX = re.compile(r"\b[A-Z][a-z]{1,20}\.? [A-Z][a-z]{1,20}\b|\b[A-Z]\. ?[A-Z][a-z]{1,20}\b")
# Common given names: a single lowercase word counts as a person only when it is one of these (or a word of an author's
# name) AND something marks it as a person: "by x", "credit: x", "thanks to x", a role word before it, "x's", or
# "x fixed / wrote / rewrote / built ...". Ordinary words ("physics and rendering code", "run by jenkins") never match.
GIVEN_NAMES = set("""aarav aarti abhi abhishek abigail aditi aditya ahmed aisha aishwarya ajay akash akhil akshay alex alexei ali alice
amar amelia amit amy ana anand andrea andrew angela anil anita anja anjali ankit ankur anna anne anuj anushka anya
arjun arnav arun asha ashok astrid ayesha benjamin bob brian camille carlos carol charlotte chris claire daniel david
deepak deepika devi dhruv diego divya dmitri elias elijah emily emma eric ethan evelyn fatima fatma felix freya george
hana hannah hao harper harry haruto hassan henry hiro hong huang hugo hussein hyun ibrahim ingrid irina isabella
ishaan ivan jacob jake james jane jason jean jen jenny jessica jim jisoo jiwoo joe john jonas jose josh juan julia jun
kabir karan karthik kate katya kavya kenji kevin khalid kiran krishna kunal lars laura layla liam lin linda ling lisa
liu logan luc lucas lucy lukas manish manoj maria mariam marie mary mateo matt meera mei mia michael mike min ming
mohammed mohit mukesh mustafa nadia natasha neha nina nisha noah noor olga oliver olivia omar owen pablo pierre pooja
pradeep prakash pranav priya priyanka priyanshu radha rahul raj rajesh ravi rekha rishabh rita riya rohan rohit sachin
sahil sakura sameer samuel sanjay sara sarah satish sebastian seo sergei shalini shreya siddharth simran sneha sofia
sonia sophia steve sumit sunil suresh sven svetlana swati takeshi tanvi tanya tom tony tushar utkarsh varun vidya
vijay vikas vikram vinay vishal vivek wang wei william xin yang yash yogesh yuki yusuf zain zainab zara zhang zoe""".split())
NAME_SIGNAL_RX = re.compile(
    r"\b(?:by|credit(?:s|ed)?(?: to)?:?|thanks to|thank you|courtesy of|with help from)\s+([a-z]{3,14})\b|"
    r"\b(?:lead|owner|artist|designer|developer|programmer|engineer|producer|founder|intern|contractor|freelancer|"
    r"animator|modeller|modeler|tester|qa|cto|ceo|manager)\s+([a-z]{3,14})\b|"
    r"\b([a-z]{3,14})'s\b|"
    r"\b([a-z]{3,14})\s+(?:fixed|rewrote|wrote|built|made|designed|coded|added|implemented|refactored|owns|owned|led|"
    r"drew|created|ported|shipped|maintains|maintained)\b")
NOT_A_NAME = set("""the a an our their his her its this that these those one two each every all both team studio
engine tool tools script scripts hand hands players player users user people staff someone contractors contributors
developers designers artists engineers several many most some few others other external outside internal multiple
default design code game games build builds server client mobile console platform platforms port ports tests test unit
integration data assets art level levels using adding with for from into new old main core shared same different
separate small large single whole real more less previous later early first last next""".split())
TAG_KEYS_OPEN = {"engine", "genre", "project", "platform", "platforms", "team", "lang", "language", "studio", "type",
                 "kind", "status", "stage", "year", "store", "region", "product", "game", "title", "series", "tech",
                 "framework", "category", "tool", "tools", "software", "app", "service", "pipeline", "library", "sdk"}
PERSON_TAG_KEYS = {"by", "owner", "lead", "credit", "credits", "author", "client", "contact", "maintainer", "artist",
                   "designer", "developer", "dev", "person", "who"}
KEY_RX = re.compile(r"^[a-z0-9_]+$|^\d{4}(-\d{2})?$")


def revalidate_census(census: dict, repo: Path) -> dict:
    """census.json is written by add_census.py, which checks every sentence; a hand-edited file skips that, so every
    sentence is checked again here and any that fails is dropped (counted, never shown)."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("add_census_check", str(Path(__file__).resolve().parent / "add_census.py"))
    ac = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ac)
    rwords = ac.repo_words(repo)
    dropped = 0
    deny = author_denylist(repo)
    toks = name_tokens(deny)
    full = full_names(deny)

    def ok(t):
        nonlocal dropped
        good = (isinstance(t, str) and ac.check(t, rwords) is None and not SECRET_RX.search(t)
                and not person_like(t, toks) and not URL_RX.search(t) and not ABS_PATH_RX.search(t)
                and not EMAIL_RX.search(t) and not any(has_phrase(t, n) for n in full))
        dropped += not good
        return good
    if not isinstance(census, dict):
        return {}
    for k in ("themes", "what_could_not_be_assessed"):
        if isinstance(census.get(k), list):
            census[k] = [t for t in census[k] if ok(t)]
    if census.get("summary") is not None and not ok(census["summary"]):
        census["summary"] = None
    if isinstance(census.get("ideas"), list):
        census["ideas"] = [i for i in census["ideas"] if isinstance(i, dict) and ok(i.get("text"))
                           and (i.get("kind") is None or i.get("kind") in IDEA_KINDS)]
        census["ideas_by_kind"] = {k: sum(1 for i in census["ideas"] if i.get("kind") == k) for k in IDEA_KINDS}
    if isinstance(census.get("categories"), dict):
        census["categories"] = {k: [t for t in (v if isinstance(v, list) else []) if ok(t)]
                                for k, v in census["categories"].items() if KEY_RX.match(str(k))}
    for k in ("reviewer", "model", "weights_version"):
        v = census.get(k)
        if v is not None and (not isinstance(v, str) or len(v) > 60 or not re.match(r"^[A-Za-z0-9 ._:+()/-]*$", v) or ABS_PATH_RX.search(v)):
            census[k] = None
            dropped += 1
    census["revalidated_dropped"] = dropped
    return census


def leaves(obj, path=""):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield from leaves(v, f"{path}.{k}" if path else str(k))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from leaves(v, f"{path}[{i}]")
    else:
        yield path, obj


def keys_ok(obj, path="") -> list:
    bad = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            if path == "labels" and re.match(r"^[a-z0-9_.]+$", str(k)):
                bad += keys_ok(v, f"{path}.{k}")
                continue
            vocab = k in LANGUAGES or path.endswith(("config_and_docs_files", "class_scores")) or k in NON_CODE_LANGS.values()
            if not (KEY_RX.match(str(k)) or vocab):
                bad.append(f"{path}.{k}: undeclared key")
            bad += keys_ok(v, f"{path}.{k}" if path else str(k))
    elif isinstance(obj, list):
        for v in obj:
            bad += keys_ok(v, path)
    return bad


def free_text(path: str) -> bool:
    """Fields whose text comes from the user, the repo or the agent rather than from this script's fixed wording."""
    return (path.startswith(("census", "tags")) or path in ("label", "dream.text", "dream.title", "build.engine_version", "code_table.project",
                                                                      "code_table.engine_version"))


def text_problems(path: str, v: str, deny: set, check_names: bool = True) -> list:
    out = []
    if EMAIL_RX.search(v):
        out.append(f"{path}: looks like an email address")
    if ABS_PATH_RX.search(v):
        out.append(f"{path}: looks like an absolute path")
    if SECRET_RX.search(v):
        out.append(f"{path}: looks like a key or token")
    if free_text(path):
        if LONG_TOKEN_RX.search(v):
            out.append(f"{path}: looks like a key or token")
        if FILE_NAME_RX.search(v) or REL_PATH_RX.search(v):
            out.append(f"{path}: looks like a file name or path")
        if URL_RX.search(v):
            out.append(f"{path}: looks like a URL or remote address")
        if check_names and any(has_phrase(v, d) for d in deny if " " in d or "@" in d or len(d) >= 6):
            out.append(f"{path}: contains an author name or email from the history")
        if path.startswith("tags"):
            key, sep, val = v.partition(":")
            if sep and key.strip().lower() in PERSON_TAG_KEYS and (PERSON_PAIR_RX.search(val) or
                                                                     re.search(r"[a-z]{2,}\s+[a-z]{2,}", val.lower())):
                out.append(f"{path}: looks like a person's name")  # owner:/client:/by: a first and last name
            elif not (sep and key.strip().lower() in TAG_KEYS_OPEN):
                # an open-vocabulary key (owner:, by:, lead:) or a bare tag: a person's name is not allowed
                if person_like(val if sep else v, extra=set(), loose=True):
                    out.append(f"{path}: looks like a person's name")
        elif person_like(v, name_tokens(deny)):
            out.append(f"{path}: looks like a person's name")
    return out


def has_phrase(text: str, phrase: str) -> bool:
    return bool(re.search(r"(?<![a-z0-9])" + re.escape(phrase.lower()) + r"(?![a-z0-9])", text.lower()))


def full_names(deny: set) -> set:
    """Authors' names as whole phrases (first and last name together), lowercased."""
    return {d.lower() for d in deny if "@" not in d and " " in d.strip() and len(d) >= 5}


def person_like(v: str, extra: set | None = None, loose: bool = False) -> bool:
    """A person's name in free text. A word counts as a name when it is a common given name or a word of an author's
    name (`extra`) AND something marks it as a person ("by jane", "credit: rahul", "artist rahul", "jane's", "jane
    fixed"). `loose` (tag values after an open key such as owner:) also flags a bare given name followed by another
    word ("jane roe") and a capitalised first and last name."""
    names = GIVEN_NAMES | set(extra or ())
    low = v.lower()
    for m in NAME_SIGNAL_RX.finditer(low):
        if any(g and g in names and g not in NOT_A_NAME for g in m.groups()):
            return True
    if loose:
        if PERSON_PAIR_RX.search(v):
            return True
        ws = re.findall(r"[a-z]+", low)
        if any(w in GIVEN_NAMES for w in ws):
            return True
    return False


def name_tokens(deny: set) -> set:
    """Single words of the authors' names (4+ letters), for lowercase mentions in free text."""
    out = set()
    for d in deny:
        if "@" in d:
            continue
        for w in re.findall(r"[a-z]{4,}", d.lower()):
            if w not in NOT_A_NAME and w not in SERVICE_IDENTITIES:
                out.add(w)
    return out


def boundary(doc: dict, denylist: set, label_explicit: bool = False) -> list:
    """Every string is checked: emails, absolute paths and keys anywhere; file names, paths and authors' names in the
    free-text fields. A label or tag the user chose is not checked against author names (it is theirs to choose)."""
    problems = keys_ok(doc)
    deny = {d.lower() for d in denylist if d and len(d) >= 4}
    for path, v in leaves(doc):
        if not isinstance(v, str):
            continue
        if not any(rx.match(path) for rx in STRING_FIELDS):
            problems.append(f"{path}: text in an undeclared field")
            continue
        chosen = path.startswith("tags") or (label_explicit and path in ("label", "code_table.project"))
        problems += text_problems(path, v, deny, check_names=not chosen)
    return problems


def author_denylist(repo: Path) -> set:
    out = set()
    try:
        for line in git(repo, "log", "--all", "--format=%ae%x1f%an%x1f%ce%x1f%cn").splitlines():
            out.update(p.lower() for p in line.split("\x1f") if len(p) >= 4)
    except RuntimeError:
        pass
    # hosting services and bots commit too; they are not people, and "GitHub" must stay usable in sentences
    return {d for d in out if d not in SERVICE_IDENTITIES and "[bot]" not in d and "noreply" not in d}


SERVICE_IDENTITIES = {"github", "gitlab", "bitbucket", "web-flow", "github enterprise", "azure devops", "gitea", "codeberg"}


# --------------------------------------------------------------------------
# report and flat row
# --------------------------------------------------------------------------


def fmt(n) -> str:
    if n is None:
        return "n/a"
    if isinstance(n, bool):
        return "yes" if n else "no"
    if isinstance(n, float):
        return f"{n:.1%}" if n <= 1 else f"{n:,.1f}"
    return f"{n:,}"


def of(x, top) -> str:
    return "n/a" if x is None else f"{x}/{top}"


def ratio(x) -> str:
    return "n/a" if x is None else f"{x:.2f}"


def summary_row(doc: dict) -> dict:
    g, t, ts, b, lg, tk, c = doc["git"], doc["tree"], doc["tests"], doc["build"], doc["logic"], doc["tasks"], doc["classification"]
    s = doc.get("signals") or {}
    ca = doc.get("code_age") or {}
    tm = doc.get("task_mining") or {}
    cap = tk.get("capacity") or {}
    row = {
        "label": doc["label"], "mode": doc["mode"], "status": doc["status"], "estimate": doc["estimate"],
        "status_reasons": ";".join(doc["status_reasons"]) or None, "skip_reason": doc["skip_reason"],
        "status_info": ";".join(f"{k}:{v}" for k, v in (doc.get("status_info") or {}).items()) or None,
        "measured_at": doc["measured_at"],
        "primary_language": next(iter(t["languages"]), None), "languages": len(t["languages"]),
        "code_lines": t["code_lines_total"], "nonblank_lines": t.get("nonblank_lines_total"), "source_files": t["source_files"],
        "test_files": ts["test_files"], "test_code_lines": ts["test_code_lines"], "test_ratio": ts["test_to_source_line_ratio"],
        "tests_declared": ts.get("tests_declared"), "test_frameworks": ";".join(ts.get("frameworks") or []) or None,
        "frameworks": ";".join(s.get("frameworks", [])) or None, "ci_present": bool(s.get("ci", {}).get("systems")) if s else None,
        "ci_runs_tests": s.get("ci", {}).get("runs_tests") if s else None,
        "commits": g["commits"], "authors_human": g["authors_human"], "first_commit": g["first_commit"],
        "last_commit": g["last_commit"], "span_days": g["span_days"], "active_days": g["active_days"],
        "active_months": g["active_months"], "history_shallow": g.get("history_shallow"), "history_complete": g.get("history_complete"),
        "history_ref": (doc.get("history_ref") or {}).get("measured"),
        "pre_cutoff_share": g["pre_cutoff_share"], "pre_chatgpt_share": g.get("pre_chatgpt_share"),
        "people_merged": (doc.get("people") or {}).get("merged_people"),
        "commits_with_ticket_ref": (doc.get("ticket_refs") or {}).get("commits_with_ref"),
        "ownership": (doc.get("restrictions") or {}).get("ownership"),
        "own_loc": (doc.get("own_code") or {}).get("own_loc"), "own_loc_label": (doc.get("own_code") or {}).get("label"),
        "blueprints": (doc.get("engine_content") or {}).get("blueprints"),
        "blueprint_nodes": (doc.get("engine_content") or {}).get("blueprint_nodes"),
        "fresh_upload": doc["git"].get("fresh_upload"),
        "restriction_flags": ";".join(k for k, v in ((doc.get("restrictions") or {}).get("flags") or {}).items() if v.get("value")) or None,
        "code_written_since_cutoff_share": ca.get("share_written_since_cutoff"),
        "code_age_status": ca.get("status"), "code_age_coverage": ca.get("coverage_share"),
        "pr_merged_count": g.get("pr_merged_count"), "ai_assisted_share": g.get("ai_assisted_share"),
        "primary_class": c["primary_class"], "is_monorepo": c["is_monorepo"], "is_likely_demo": c["is_likely_demo"],
        "build_status": b.get("status"), "build_failure_class": b.get("failure_class"), "build_ok": b.get("build_ok"),
        "tests_found": b.get("tests_found"), "tests_collected": b.get("tests_collected"), "tests_ran": b.get("tests_ran"),
        "discover_index": b.get("discover_index"), "runnability": b.get("runnability"),
        "logic_depth": lg["logic_depth"], "logic_depth_authoritative": lg["authoritative"],
        "deterministic_logic_depth": lg["deterministic_depth"], "reviewer_logic_depth": lg["reviewer_depth"],
        "capacity": cap.get("mineable_commits"), "task_candidates": tk["candidates_total"],
        "task_mining_status": tm.get("status"), "mined_ideas": tm.get("ideas_total"),
        "dream_status": (doc.get("dream") or {}).get("status"),
    }
    for k in IDEA_KINDS:
        row[f"mined_{k}"] = (tm.get("ideas_by_kind") or {}).get(k) if tm.get("ideas_by_kind") else None
    for k in TASK_KINDS:
        row[f"tasks_{k}"] = (tk["candidates"] or {}).get(k) if tk["candidates"] else None
    # v0.7: two LOC figures, engine modifications, the AI check and the three buckets (appended, so older readers still work)
    oc, ai, cb = doc.get("own_code") or {}, doc.get("ai_check") or {}, doc.get("commit_buckets") or {}
    em = oc.get("own_engine_modifications") or {}
    ol = cb.get("own_lines") or {}
    la = cb.get("likely_ai_assisted_after_ai_from") or {}
    row.update({
        "loc_total_tree": oc.get("loc_total_tree"), "own_loc_removed": oc.get("removed_loc_total"),
        "own_engine_modifications": em.get("loc"), "own_engine_modifications_label": em.get("label"),
        "engine_sources": len(oc.get("engine_sources") or []) if oc.get("loc_total_tree") is not None else None,
        "ai_explicit_commits": ai.get("explicit_ai_commits"), "ai_explicit_share": ai.get("explicit_ai_share"),
        "ai_high_pace_commits": ai.get("high_pace_commits"), "ai_high_pace_share": ai.get("high_pace_share"),
        "ai_first_signal": ai.get("first_signal"), "ai_verdict": ai.get("verdict"),
        "ai_pace_median": (ai.get("pace") or {}).get("median_commits_per_person_day"),
        "ai_pace_p90": (ai.get("pace") or {}).get("p90_commits_per_person_day"),
        "ai_high_pace_person_days": (ai.get("pace") or {}).get("high_pace_person_days"),
    })
    for b in BUCKETS:
        e = cb.get(b) or {}
        row[f"bucket_{b}_commits"] = e.get("commits")
        row[f"bucket_{b}_share"] = e.get("share")
    for b in BUCKETS:
        row[f"own_lines_{b}"] = ol.get(b)
    row["own_lines_by_bucket_label"] = ol.get("label")
    row["ai_from"] = cb.get("ai_from")
    row["likely_ai_assisted_after_ai_from"] = la.get("commits")
    return row


AUTH_LABEL = {"deterministic": "deterministic band", "reviewer_census": "reviewer census"}


def own_code_section(doc: dict) -> list:
    oc, ec, ct, pf = doc.get("own_code") or {}, doc.get("engine_content") or {}, doc.get("code_table") or {}, doc.get("perforce") or {}
    L = ["", "## 12. Own code, Blueprints and the code table", ""]
    if oc.get("own_loc") is None:
        L.append("Own code was not counted (simple mode).")
    else:
        L += [f"Own lines of code (label {oc['label']}): **{fmt(oc['own_loc'])}** in {fmt(oc['own_files'])} files "
              f"(non-blank lines including comments, each distinct file once); excluded {fmt(oc['excluded_loc'])} lines:", "",
              "| excluded because | files | lines |", "|---|---|---|"]
        L += [f"| {k.replace('_', ' ')} | {fmt(v['files'])} | {fmt(v['loc'])} |" for k, v in oc["excluded"].items()] or ["| nothing excluded | | |"]
        L += ["", f"Whole tree: {fmt(oc.get('loc_total_tree'))} lines of code (engine, SDK and vendored code included) = "
                  f"{fmt(oc['own_loc'])} own + {fmt(oc.get('removed_loc_total'))} removed above."]
        em = oc.get("own_engine_modifications") or {}
        if oc.get("engine_sources"):
            L += ["", f"Engine sources in the tree: {fmt(len(oc['engine_sources']))}. Untouched engine source is never own code; "
                      f"changed and added lines are (own engine modifications {fmt(em.get('loc'))}, label {em.get('label')}).", "",
                  "| engine | folder | upstream version | files | lines | baseline | modified lines | label |", "|---|---|---|---|---|---|---|---|"]
            L += [f"| {e['kind'].replace('_', ' ')} | {e['folder']} | {e.get('upstream_version') or 'unknown'} | {fmt(e['files'])} | "
                  f"{fmt(e['loc'])} | {e['baseline'].replace('_', ' ')} | {fmt(e.get('modified_loc'))} | {e['label']} |"
                  for e in oc["engine_sources"]]
            L += [f"_{e['kind'].replace('_', ' ')}: {e['method']}._" for e in oc["engine_sources"] if e.get("method") and e["label"] != "verified"]
        ea = oc.get("engine_association") or {}
        if ea.get("projects"):
            L += ["", f"Unreal projects' EngineAssociation: {fmt(ea['launcher_version'])} launcher version"
                      + (f" ({', '.join(ea['launcher_versions'])})" if ea.get("launcher_versions") else "")
                      + f", {fmt(ea['source_build_registered'])} registered source build, {fmt(ea['custom_build_name'])} custom build name, "
                      f"{fmt(ea['empty_or_in_tree'])} empty (engine in the tree or unset)."]
        if oc.get("cocos_projects"):
            L += ["", f"Cocos projects: {fmt(oc['cocos_projects'])}; their library, temp, local, build and profiles folders and bundled "
                      "engine copies are excluded (build output or engine source)."]
        cf = oc.get("content_folders") or {}
        if cf.get("total"):
            L += ["", f"Top-level Content folders: {fmt(cf['total'])} ({fmt(cf['own'])} own, {fmt(cf['template'])} template, "
                      f"{fmt(cf['bought'])} bought, {fmt(cf['unsettled'])} to settle with the studio)."]
        if oc["label"] != "verified":
            L += ["", f"_To settle: {oc['method'].split('; to settle: ')[-1]}. The names are in the private settling list on this machine._"]
    if ec.get("label") == "not_applicable":
        L += ["", "Blueprints: not applicable (no Unreal project in this repository)."]
    else:
        L += ["", f"Blueprints ({ec.get('label')}{', ' + ec['partial_reason'] if ec.get('partial_reason') else ''}): {fmt(ec.get('blueprints'))} Blueprints, {fmt(ec.get('blueprint_nodes'))} nodes; "
                f"Level Blueprints {fmt(ec.get('level_blueprints'))} with {fmt(ec.get('level_blueprint_nodes'))} nodes"
                + (f"; other graphs: " + ", ".join(f"{k.replace('_', ' ')} {fmt(v['graphs'])} ({fmt(v['nodes'])} nodes)"
                                                   for k, v in (ec.get('other_graphs') or {}).items()) if ec.get("other_graphs") else "")
                + (f". {ec['method']}" if ec.get("method") else "") + "."]
    if ec.get("own"):
        L.append(f"Own Blueprints {fmt(ec['own']['blueprints'])} ({fmt(ec['own']['blueprint_nodes'])} nodes); excluded "
                 f"{fmt(ec['excluded']['blueprints'])} ({fmt(ec['excluded']['blueprint_nodes'])} nodes).")
    if pf.get("status") not in (None, "not_requested"):
        L += ["", f"Perforce: {pf['status'].replace('_', ' ')}" + (f"; {fmt(pf['submitted_changes'])} submitted changelists, "
              f"{pf['first_change']} to {pf['last_change']}, {fmt(pf['submitting_accounts'])} submitting accounts, "
              f"{fmt(pf['server_users'])} server users" if pf["status"] == "counted" else "") + "."]
    if doc["git"].get("fresh_upload"):
        L += ["", "**Fresh upload:** few commits over a few days. The real history is missing or lives elsewhere (an old server, "
                  "another host); find it or state that it is missing."]
    cols = ("project", "type", "engine", "vcs", "own_loc", "primary_language", "blueprints", "blueprint_nodes", "commits",
            "contributors_people", "prs_merged", "pct_merged", "source_files", "test_files")
    L += ["", "Code table (block E):", "", "| " + " | ".join(c.replace("_", " ") for c in cols) + " | first / last commit | assets own / excluded |",
          "|" + "---|" * (len(cols) + 2),
          "| " + " | ".join(str(ct.get(c)) if isinstance(ct.get(c), str) else fmt(ct.get(c)) for c in cols)
          + f" | {ct.get('first_commit') or 'n/a'} / {ct.get('last_commit') or 'n/a'} | {fmt(ct.get('assets_own'))} / {fmt(ct.get('assets_excluded'))} |"]
    return L


def ai_headline(doc: dict) -> list:
    ai, cb = doc.get("ai_check") or {}, doc.get("commit_buckets") or {}
    if ai.get("status") != "counted":
        return []
    L = [f"- AI check: {fmt(ai['explicit_ai_commits'])} commits ({fmt(ai['explicit_ai_share'])}) carry explicit AI marks (verified); "
         f"{fmt(ai['high_pace_commits'])} ({fmt(ai['high_pace_share'])}) fall in person-days above {ai['pace']['threshold']} commits "
         f"(estimated); first AI signal {ai.get('first_signal') or 'none'}; verdict {ai['verdict'].replace('_', ' ')}",
         f"- Commit buckets: pre-2025 {fmt(cb['pre_2025']['commits'])} ({fmt(cb['pre_2025']['share'])}), human 2025-26 "
         f"{fmt(cb['human_2025_26']['commits'])} ({fmt(cb['human_2025_26']['share'])}), AI-assisted {fmt(cb['ai_assisted']['commits'])} "
         f"({fmt(cb['ai_assisted']['share'])})"]
    la = cb.get("likely_ai_assisted_after_ai_from")
    if la:
        L[-1] += f"; self-reported: {fmt(la['commits'])} commits on or after {cb['ai_from']}, when the owner says heavy AI use began"
    return L


def ai_section(doc: dict) -> list:
    ai, cb = doc.get("ai_check") or {}, doc.get("commit_buckets") or {}
    L = ["", "## 13. AI check and commit buckets", ""]
    if ai.get("status") != "counted":
        return L + [f"Not run: {ai.get('method') or 'no history'}."]
    pc = ai["pace"]
    mk = ai["marks_by_kind"]
    L += [f"Explicit AI marks (label verified): **{fmt(ai['explicit_ai_commits'])}** commits ({fmt(ai['explicit_ai_share'])}): "
          f"co-author trailers {fmt(mk['coauthor_trailer'])}, AI trailers {fmt(mk['ai_trailer'])}, 'Generated with' lines "
          f"{fmt(mk['generated_marker'])}, agent authors {fmt(mk['agent_author'])}, agent committers {fmt(mk['agent_committer'])} "
          "(a commit can carry several). Subjects and free text are never searched, so a word such as codex in a game does not count.",
          "",
          f"Pace (label estimated): {fmt(pc['person_days'])} person-days by {fmt(pc['people'])} people; median "
          f"{fmt(pc['median_commits_per_person_day'])} and 90th percentile {fmt(pc['p90_commits_per_person_day'])} non-merge commits per "
          f"person-day, maximum {fmt(pc['max_commits_per_person_day'])}. {fmt(pc['high_pace_person_days'])} person-days exceed "
          f"{pc['threshold']}, holding {fmt(ai['high_pace_commits'])} commits ({fmt(ai['high_pace_only_commits'])} of them with no explicit mark).",
          "",
          f"First explicit AI mark {ai.get('first_ai_mark') or 'none'}; first AI tool config file {ai.get('first_config_file') or 'none'}; "
          f"first high-pace day after {doc.get('cutoff_early')} {ai.get('first_high_pace_day') or 'none'}."]
    if ai.get("config_files"):
        L += ["", "| AI tool config | first added | files added |", "|---|---|---|"]
        L += [f"| {k.replace('_', ' ')} | {v['first_added']} | {fmt(v['files_added'])} |" for k, v in ai["config_files"].items()]
    L += ["", "Buckets (every commit in exactly one; a repo that straddles the cutoff splits per commit):", "",
          "| bucket | commits | share | of which | label |", "|---|---|---|---|---|",
          f"| pre-2025 (before {cb['cutoff']}) | {fmt(cb['pre_2025']['commits'])} | {fmt(cb['pre_2025']['share'])} | "
          f"pre-ChatGPT {fmt(cb['pre_2025']['pre_chatgpt'])}; AI-marked {fmt(cb['pre_2025']['ai_marked'])} | {cb['pre_2025']['label']} |",
          f"| human 2025-26 | {fmt(cb['human_2025_26']['commits'])} | {fmt(cb['human_2025_26']['share'])} | bots "
          f"{fmt(cb['human_2025_26']['bot_commits'])} | {cb['human_2025_26']['label']} |",
          f"| AI-assisted | {fmt(cb['ai_assisted']['commits'])} | {fmt(cb['ai_assisted']['share'])} | AI-marked "
          f"{fmt(cb['ai_assisted']['ai_marked'])}; pace only {fmt(cb['ai_assisted']['high_pace_only'])} | {cb['ai_assisted']['label']} |"]
    la = cb.get("likely_ai_assisted_after_ai_from")
    if la:
        L += ["", f"Self-reported (--ai-from {cb['ai_from']}): {fmt(la['commits'])} non-bot commits on or after that date "
                  f"(pre-2025 {fmt(la['of_which_pre_2025'])}, human 2025-26 {fmt(la['of_which_human_2025_26'])}, AI-assisted "
                  f"{fmt(la['of_which_ai_assisted'])}) are likely AI-assisted by the owner's statement. The buckets above are unchanged."]
    ol = cb.get("own_lines")
    if ol:
        L += ["", f"Own lines by bucket ({ol['status']}, label {ol['label']}, {fmt(ol.get('coverage_share'))} of own lines blamed): "
                  f"pre-2025 {fmt(ol['pre_2025'])}, human 2025-26 {fmt(ol['human_2025_26'])}, AI-assisted {fmt(ol['ai_assisted'])}, "
                  f"outside the measured history {fmt(ol['outside_measured_history'])}."]
    L += ["", "| period | commits | AI-marked | high pace | median / p90 per person-day | verdict |", "|---|---|---|---|---|---|"]
    L += [f"| {y} | {fmt(v['commits'])} | {fmt(v['explicit_ai_commits'])} | {fmt(v['high_pace_commits'])} | "
          f"{fmt(v['median_commits_per_person_day'])} / {fmt(v['p90_commits_per_person_day'])} | {v['verdict'].replace('_', ' ')} ({v['label']}) |"
          for y, v in ai["by_year"].items()]
    L += ["", "Per month the same fields are in measure.json (`ai_check.by_month`)."]
    return L


def people_section(doc: dict) -> list:
    pe, tr, rs, ec = doc.get("people") or {}, doc.get("ticket_refs") or {}, doc.get("restrictions") or {}, doc.get("engine_content") or {}
    L = ["", "## 11. People by year, ticket references and restrictions", "",
         f"People (merged identities, label {pe.get('label', 'unknown')}): {fmt(pe.get('merged_people'))} from "
         f"{fmt(pe.get('identities'))} author identities. Only hashed keys are kept."]
    if pe.get("by_year"):
        L += ["", "| year | unique people | active person-months |", "|---|---|---|"]
        L += [f"| {y} | {fmt(v['unique_people'])} | {fmt(v['active_person_months'])} |" for y, v in pe["by_year"].items()]
    bp = tr.get("by_pattern") or {}
    L += ["", f"Commits naming a ticket (label {tr.get('label', 'unknown')}): {fmt(tr.get('commits_with_ref'))} "
              f"({fmt(tr.get('share'))}); of them fixes {fmt(tr.get('fix_commits_with_ref'))}. Project keys (ABC-123): "
              f"{fmt((bp.get('project_key') or {}).get('commits'))} commits, {fmt((bp.get('project_key') or {}).get('distinct_keys'))} keys; "
              f"#123 references: {fmt((bp.get('hash_number') or {}).get('commits'))} commits, "
              f"{fmt((bp.get('hash_number') or {}).get('distinct_keys'))} keys. Hashed keys let resolved bugs be linked to fixes."]
    ci = doc.get("commit_ids") or {}
    if ci.get("status") == "written":
        L += ["", f"Commit ids: {fmt(ci.get('count'))} hashed commit ids in `commits.sha256.txt`"
                  + (f" and {fmt(ci.get('own_files'))} own-code file ids in `own_files.sha256.txt`" if ci.get("own_files") is not None else "")
                  + f" (salt fingerprint {ci.get('salt_fingerprint')}, {ci.get('salt_source')}). A studio counts distinct "
                    "commits and files across its repos from these lists; they hold hashes only and are safe to send."]
    elif ci:
        L += ["", f"Commit ids: not written ({ci.get('reason')})."]
    fb = ec.get("files_by_type") or {}
    L += ["", "Engine content tracked: " + ", ".join(f"{k} {fmt(v)}" for k, v in fb.items()) + "."]
    if rs:
        L += ["", f"Ownership: {rs.get('ownership')}; basis: {rs.get('ownership_basis')}. Restriction flags (recorded, not ruled on):", "",
              "| flag | value | label | basis |", "|---|---|---|---|"]
        for k, v in rs.get("flags", {}).items():
            val = "unknown" if v.get("value") is None else ("yes" if v["value"] else "no")
            L.append(f"| {k.replace('_', ' ')} | {val}{' (' + fmt(v['count']) + ')' if v.get('count') else ''} | {v['label']} | {v.get('method', '')} |")
    return L


def render_report(doc: dict) -> str:
    g, t, tests, b, lg, tk, cl = doc["git"], doc["tree"], doc["tests"], doc["build"], doc["logic"], doc["tasks"], doc["classification"]
    simple = doc["mode"] == "simple"
    rec = doc["recommendation"]
    est = " (estimate)" if simple else ""
    L = [f"# Code measurement: {doc['label']}" + (" (simple mode)" if simple else ""), "",
         f"Measured {doc['measured_at'][:10]} with {TOOL} {VERSION}, {doc['mode']} mode. Counts only: no names, paths or messages.",
         "", f"**Status: {doc['status']}**" + (f" ({', '.join(doc['status_reasons'])})" if doc["status_reasons"] else
                                              " (every lane ran, including the reviewer census and task mining)")
         + "".join(f"; info: {k} {v}" for k, v in (doc.get("status_info") or {}).items())]
    if simple:
        L += ["", "_Every figure in this report is an estimate from metadata and a file sample. Run full mode for measured numbers._"]
    if t.get("mode_note"):
        L += ["", f"_Estimate: {t['mode_note']}._"]
    if g.get("history_note"):
        L += ["", f"_History: {g['history_note']}._"]
    ref = doc.get("history_ref") or {}
    sy, br = doc.get("sync") or {}, doc.get("branches") or {}
    if sy:
        L += ["", {"fetched": f"_Synced with the remote first: every branch and tag fetched ({fmt(sy.get('commits_fetched'))} commits were "
                              f"missing locally){', shallow clone completed' if sy.get('unshallowed') else ''}._",
                   "partly_fetched": "_Sync: some remotes could not be reached; the remote may hold commits not measured._",
                   "failed": "_Sync failed (offline or no access): local branches measured as they are; the remote may hold more._",
                   "no_remote": "_No remote configured: local branches measured as they are._",
                   "skipped": "_Sync skipped (--no-sync): local branches measured as they are._"}.get(sy.get("status"), "")]
    if "uncounted_remote_shares_history" in (doc.get("status_reasons") or []):
        L += ["", f"_A remote that is not counted holds {sy.get('uncounted_remote_shared_share', 0):.0%} of the counted history, "
                  "written mostly by other people: this looks like an engine or template fork. If that history was inherited, "
                  "re-run with --exclude-remote <that remote>._"]
    if br.get("tree_measured_on") == "measured_branch_worktree":
        L += ["", f"_Files and lines were measured on the {'remote default branch' if br.get('measured_branch_reason') == 'remote_default' else 'branch with the most source'} "
                  f"({fmt(br.get('measured_branch_commits'))} commits), not the checked-out one ({fmt(br.get('head_commits'))}); "
                  f"it was checked out temporarily and removed afterwards._"]
    elif "tree_not_primary" in (doc.get("status_reasons") or []):
        L += ["", "_The measured branch could not be checked out, so files and lines describe the checkout instead: re-run "
                  "with more disk space or a shorter output path._"]
    dp = br.get("duplicate_patches") or {}
    if dp.get("duplicates"):
        L += ["", f"_{fmt(dp['duplicates'])} commits are copies of changes already counted (cherry-picks to platform branches, "
                  "rebases) and are counted once._"]
    if dp.get("near_duplicate_budget_hit"):
        L += ["", f"_The copy check stopped at its time limit ({fmt(dp.get('near_duplicate_seconds'))} s): some edited copies may be "
                  "counted twice. Re-run with MEASURE_CODE_NEAR_DUP_SECONDS set higher._"]
    if br.get("lfs") in ("pull_failed", "git_lfs_missing"):
        L += ["", "_LFS files of the measured branch could not be fetched, so engine content and Blueprint counts are incomplete._"]
    dc = doc.get("date_check") or {}
    if dc.get("suspect_commits"):
        L += ["", f"_{fmt(dc['suspect_commits'])} commits carry author dates far from their commit dates or before a parent's; "
                  "date-based counts are labelled estimated._"]
    if br.get("branches_with_own_work"):
        L += ["", f"_{fmt(br['branches_with_own_work'])} other branches hold work not on the measured branch: "
                  f"{fmt(br.get('commits_only_on_other_branches'))} commits and about {fmt(br.get('source_lines_added_on_other_branches'))} "
                  f"source lines not already on it (estimated; platform ports and similar). Commits on every branch are in the history counts._"]
    if ref.get("measured") == "deepest_branch":
        L += ["", f"_History was measured on the deepest branch ({fmt(ref['measured_commits'])} commits) because HEAD holds only "
                  f"{fmt(ref['head_commits'])}. Lines of code and tests describe the checked-out tree; check that branch out to measure its tree._"]
    elif ref.get("deeper_ref_exists"):
        L += ["", f"_A branch holds {fmt(ref['deepest_ref_commits'])} commits against {fmt(ref['head_commits'])} on HEAD; "
                  "re-run with --ref auto to measure it._"]
    L += ["", "## 1. Headline", "",
          f"- {fmt(g['commits'])} commits by {fmt(g['authors_human'])} people (+{fmt(g['authors_bot'])} bots), "
          f"{g['first_commit'] or 'n/a'} to {g['last_commit'] or 'n/a'} ({fmt(g['active_months'])} active months, {fmt(g['active_days'])} active days)",
          f"- {fmt(t['code_lines_total'])} lines of code{', estimated' if simple else ''} (comments and blank lines excluded; {fmt(t.get('nonblank_lines_total'))} "
          f"non-blank lines with comments) in {fmt(t['source_files'])} source files; main language {next(iter(t['languages']), 'n/a')}; "
          f"class {cl['primary_class']}",
          *([] if (doc.get("own_code") or {}).get("loc_total_tree") is None else [
              f"- Two LOC figures: **{fmt(doc['own_code']['loc_total_tree'])}** lines in the whole tree (engine, SDK and vendored "
              f"code included) and **{fmt(doc['own_code']['own_loc'])}** own lines (label {doc['own_code']['label']}; "
              f"{fmt(doc['own_code']['removed_loc_total'])} removed by the own-code rules, by reason in section 12"
              + (f"; {fmt(doc['own_code']['own_engine_modifications']['loc'])} of the own lines are engine modifications, "
                 f"label {doc['own_code']['own_engine_modifications']['label']}" if doc['own_code']['own_engine_modifications'].get('loc') else "")
              + ")"]),
          *ai_headline(doc),
          f"- Tests{est}: {fmt(tests['test_files'])} files, {fmt(tests.get('tests_declared'))} test cases declared, "
          f"test/source line ratio {ratio(tests['test_to_source_line_ratio'])}; test tools {', '.join(tests.get('frameworks') or []) or 'none detected'}",
          f"- {fmt(g['pre_cutoff_share'])} of commits are dated before {doc['cutoff']}"
          + (f"; {fmt(doc['code_age']['share_written_since_cutoff'])} of today's code lines were written after it"
             if doc.get("code_age") and doc["code_age"].get("share_written_since_cutoff") is not None else ""),
          f"- {fmt(g.get('pre_chatgpt_share'))} ({fmt(g.get('pre_chatgpt_commits'))} commits) are dated before "
          f"{doc.get('cutoff_early', '2022-11-30')} (pre-ChatGPT)",
          f"- Logic depth **{lg['logic_depth']}/6** (from the {AUTH_LABEL.get(lg['authoritative'], lg['authoritative'])}"
          + (f"; deterministic band {lg['deterministic_depth']}/6" if lg["authoritative"] != "deterministic" else "") + ")",
          *([] if simple else [f"- Capacity: {fmt((tk.get('capacity') or {}).get('mineable_commits'))} mineable commits; "
                               f"{fmt(tk['candidates_total'])} commits change source and tests together; "
                               f"{fmt((doc.get('task_mining') or {}).get('ideas_total'))} mined task ideas"]),
          *([f"- Full run: **{rec['full_run']}** ({'; '.join(rec['reasons']) or 'little to measure'}); about {rec['estimated_full_run_minutes']} minutes"]
            if simple else []), "",
          "## 2. History", "", "| metric | value |", "|---|---|"]
    for k in ("commits", "merge_commits", "authors_human", "authors_bot", "bot_commits", "authors_with_10plus_commits",
              "top1_author_share", "top5_author_share", "span_days", "recency_days", "active_days", "active_months",
              "commits_last_12_months", "pre_cutoff_commits", "pre_cutoff_share", "tags", "semver_tags", "branches",
              "pr_merged_count", "conventional_commit_share_last_200", "ai_coauthored_commits", "ai_agent_commits",
              "history_shallow", "history_complete"):
        L.append(f"| {k.replace('_', ' ')} | {fmt(g.get(k))} |")
    if ref:
        L.append(f"| history measured on | {ref.get('measured', 'n/a').replace('_', ' ')} ({fmt(ref.get('refs_considered'))} branches compared) |")
    L += ["", "| year | commits |", "|---|---|"] + [f"| {y} | {fmt(n)} |" for y, n in (g.get("commits_by_year") or {}).items()]
    L += ["", "## 3. Lines by language" + est, "", "| language | files | code | comments | blank |", "|---|---|---|---|---|"]
    for name, v in t["languages"].items():
        L.append(f"| {name} | {fmt(v.get('files', 0))} | {fmt(v.get('code_lines', 0))} | {fmt(v.get('comment_lines', 0))} | {fmt(v.get('blank_lines', 0))} |")
    L += ["", f"Median source file {fmt(t['median_file_lines'])} lines, 90th percentile {fmt(t['p90_file_lines'])}. "
          f"Vendored or generated files skipped: {fmt(t['vendored_or_generated_files_skipped'])}."]
    if doc.get("sourcing"):
        s = doc["sourcing"]
        L += [f"Lines of code: first-party {fmt(s['loc_first_party'])}, third-party {fmt(s['loc_third_party'])}, "
              f"generated {fmt(s['loc_generated'])}. Seed-data files {fmt(s['seed_data_files'])}; notebooks {fmt(s['notebooks'])}."]
    if t["other_files_by_family"]:
        L += ["", "Non-code files: " + ", ".join(f"{k} {fmt(v)}" for k, v in t["other_files_by_family"].items())]
    L += ["", "## 4. Classification", "", f"- primary class: **{cl['primary_class']}** "
          f"({', '.join(f'{k} {v:.0%}' for k, v in cl['class_scores'].items()) or 'no strong signal'})",
          f"- monorepo: {fmt(cl['is_monorepo'])}; likely demo: {fmt(cl['is_likely_demo'])}"
          + (f" ({'; '.join(cl['demo_reasons'])})" if cl["demo_reasons"] else "")]
    s = doc.get("signals")
    if s:
        L += ["", "## 5. Engineering signals", "", "| area | signal |", "|---|---|",
              f"| frameworks | {', '.join(s['frameworks']) or 'none detected'} |",
              f"| CI | {', '.join(s['ci']['systems']) or 'none'}; runs tests {fmt(s['ci']['runs_tests'])}, lint {fmt(s['ci']['runs_lint'])}, "
              f"typecheck {fmt(s['ci']['runs_typecheck'])}, deploys {fmt(s['ci']['deploys'])}, dependency audit {fmt(s['ci']['dependency_audit'])} |",
              f"| lint and format | {', '.join(s['hygiene']['linters_and_formatters']) or 'none'} |",
              f"| coverage | {', '.join(s['hygiene']['coverage_tooling']) or 'none'}; threshold set {fmt(s['hygiene']['coverage_threshold_set'])} |",
              f"| dependencies | {fmt(s['dependencies']['direct_runtime'])} runtime, {fmt(s['dependencies']['direct_dev'])} dev; "
              f"lockfiles {', '.join(s['dependencies']['lockfiles']) or 'none'}; update bot {', '.join(s['hygiene']['dep_update_tooling']) or 'none'} |",
              f"| docs | readme {fmt(s['docs']['readme'])} ({fmt(s['docs']['readme_lines'])} lines, {fmt(s['docs']['readme_sections'])} sections); "
              f"changelog {fmt(s['docs']['changelog'])}; contributing {fmt(s['docs']['contributing'])}; licence {fmt(s['docs']['license'])} |",
              f"| environment | dockerfiles {fmt(s['environment']['dockerfiles'])}; devcontainer {fmt(s['environment']['devcontainer'])}; "
              f"env example {fmt(s['environment']['env_example'])}; env files committed {fmt(s['environment']['env_files_committed'])} |",
              f"| observability | logging {', '.join(s['observability']['logging']) or 'none'}; error tracking "
              f"{', '.join(s['observability']['error_tracking']) or 'none'}; health endpoint {fmt(s.get('health_endpoint'))}; metrics {fmt(s.get('metrics'))} |",
              f"| infrastructure as code | terraform files {fmt(s['iac']['terraform_files'])}; kubernetes manifests {fmt(s['iac']['kubernetes_manifests'])}; helm charts {fmt(s['iac']['helm_charts'])} |"]
    if doc.get("authenticity"):
        a = doc["authenticity"]
        L += ["", f"Authenticity signals: median comment ratio {fmt(a['comment_ratio_median'])}; "
              f"assistant-phrase hits {fmt(a['llm_phrase_hits'])}; generated-marker files {fmt(a['generated_marker_files'])}; "
              f"mock calls {fmt(a.get('mock_calls'))} vs assertions {fmt(a.get('assertions'))} in tests."]
    L += ["", "## 6. Build probe", "",
          f"- level: {b['level']}{' with dependency install (network used)' if b.get('install') else ''}; status **{b.get('status')}**"
          f"{'; failure attributed to: ' + b['failure_class'] if b.get('failure_class') not in (None, 'none') else ''}",
          f"- build systems: {', '.join(b['build_systems']) or 'none'}; engine: {b['engine'] or 'none'} {b['engine_version'] or ''}".rstrip()
          + f"; project roots probed {fmt(b.get('roots_probed'))} of {fmt(b.get('roots_found'))}",
          f"- build ok: {fmt(b.get('build_ok'))}; tests found in files {fmt(b.get('tests_found'))}, listed by the runner "
          f"{fmt(b.get('tests_collected'))}, suite ran {fmt(b.get('tests_ran'))}; passed {fmt(b.get('tests_passed'))}, failed {fmt(b.get('tests_failed'))}",
          f"- discover index {of(b.get('discover_index'), 3)}; executed runnability {of(b.get('runnability'), 4)}"
          + (f"; note: {b['reason']}" if b.get("reason") else "")]
    ca = doc.get("code_age")
    if ca:
        L += ["", "## 7. Code age", "",
              f"Blame {ca['status']}: {fmt(ca['files_blamed'])} of {fmt(ca['files_total'])} source files, "
              f"{fmt(ca['coverage_share'])} of their lines. "
              + (f"{fmt(ca['share_written_since_cutoff'])} of today's lines were written after {ca['cutoff']}."
                 if ca.get("share_written_since_cutoff") is not None else
                 f"No whole-repo share is reported ({(ca.get('partial_reason') or '').replace('_', ' ')}); in the blamed lines "
                 f"{fmt(ca.get('share_in_blamed_lines'))} were written after {ca['cutoff']}.")]
    L += ["", "## 8. Logic depth", "",
          f"Authoritative value **{lg['logic_depth']}/6** from the {AUTH_LABEL.get(lg['authoritative'], lg['authoritative'])}.",
          f"Deterministic band {lg['deterministic_depth']}/6 (score {lg['deterministic_score']}: {'; '.join(lg['reasons'])})."]
    if not simple:
        L += [f"Functions (estimate) {fmt(lg['functions_estimate'])}; branch points per 1,000 lines {fmt(lg['branches_per_kloc'])}; "
              f"nesting depth (95th percentile) {fmt(lg['max_nesting_levels'])}; files nested 5+ deep {fmt(lg['files_nesting_5plus'])}."]
    c = doc.get("census")
    if c:
        L += ["", f"Reviewer census: weighted total {fmt(c.get('weighted_total'))} gives logic depth **{c['logic_depth']}/6**"
              + (f" (the reviewer's own judgement was {c['reviewer_judgement']}/6)" if c.get("reviewer_judgement") is not None else "")
              + f"; self-contained {c['self_contained']}/4" + (f"; model {c['model']}" if c.get("model") else "") + ".", "",
              "| category | count | weight |", "|---|---|---|"] + [
                  f"| {k.replace('_', ' ')} | {fmt(len(v))} | {CENSUS_WEIGHTS.get(k, '')} |" for k, v in c["categories"].items()]
        if c.get("defect_repairs_with_test") is not None:
            L.append(f"| defect repairs shipped with a test (bonus) | {fmt(c['defect_repairs_with_test'])} | {CENSUS_WEIGHTS['defect_repairs_with_test']} |")
        if c.get("themes"):
            L += ["", "Themes: " + "; ".join(c["themes"])]
    if not simple:
        cap = tk.get("capacity") or {}
        L += ["", "## 9. Capacity and task candidates", ""]
        if cap:
            r_ = cap["rule"]
            L += [f"Mineable commits (capacity): **{fmt(cap['mineable_commits'])}**: non-merge, non-bot, not a chore, "
                  f"{r_['min_impl_files']}+ first-party non-test source files, {r_['min_churn']:,}-{r_['max_churn']:,} lines changed, "
                  f"at most {r_['max_files']} files in {r_['max_dirs']} folders. Excluded: {fmt(cap['chore_commits_excluded'])} chores, "
                  f"{fmt(cap['too_spread_commits_excluded'])} too spread out. Fix subjects without deleted lines (not counted as fixes): "
                  f"{fmt(cap['fix_subjects_not_corroborated'])}. Fixes shipped with a test: {fmt(cap['bugfix_with_regression_test'])}. "
                  f"Bulk test-add commits: {fmt(cap['bulk_test_commits'])}.", ""]
        L += ["| kind | mineable | with tests | source only | all commits |", "|---|---|---|---|---|"]
        for k in TASK_KINDS:
            L.append(f"| {k} | {fmt((cap.get('mineable_by_kind') or {}).get(k))} | {fmt((tk['candidates'] or {}).get(k))} | "
                     f"{fmt((tk['source_only_candidates'] or {}).get(k))} | {fmt((tk['commit_kinds'] or {}).get(k))} |")
        tm = doc.get("task_mining") or {}
        L += ["", "## 10. Task mining", "", f"Status: **{tm.get('status')}**" + (f" ({tm['skip_reason'].replace('_', ' ')})" if tm.get("skip_reason") else "")]
        if tm.get("ideas_by_kind"):
            L += ["", "| kind | ideas |", "|---|---|"] + [f"| {k.replace('_', ' ')} | {fmt(v)} |" for k, v in tm["ideas_by_kind"].items()]
            L += [f"| total (cap {tm.get('cap')}) | {fmt(tm.get('ideas_total'))} |"]
        if c and c.get("ideas"):
            L += ["", "Generic task ideas:", ""] + [f"- {i['kind'].replace('_', ' ')}: {i['text']}" for i in c["ideas"]]
    L += people_section(doc)
    L += own_code_section(doc)
    L += ai_section(doc)
    L += ["", "## Lanes", ""] + [f"- {k}: {v}" for k, v in doc["lanes"].items()]
    pv = doc.get("provenance") or {}
    if pv:
        L += ["", "## Provenance", "", f"- head commit fingerprint `{pv.get('head_commit_fingerprint')}`; scripts digest `{pv.get('scripts_digest')}`; "
              f"payload digest `{pv.get('payload_digest')}`",
              "- A buyer can check these numbers on their own copy: `measure_code.py <repo> --verify measure.json`."]
    L += ["", "## Caveats", "",
          "- `authors_human` is keyed on email; `people.merged_people` merges emails, GitHub noreply logins and normalised names, "
          "so it can also merge two different people who share a name.",
          "- Commit kinds come from message keywords plus the diff shape (a fix must delete lines); they are signals, not verified labels.",
          "- Functions and nesting come from regexes and indentation, not a parser.",
          "- AI-assisted counts see only known agent addresses and product names in trailers and accounts, AI-specific trailers, "
          "'Generated with <tool>' lines and AI tool config files; tools that leave no trace are invisible, so human_2025_26 is an "
          "upper bound. High pace is a signal, not proof: imports, rebases and squash-merges can also bunch commits into one day.",
          "- Dates are author dates and can be rewritten by rebases or imports.", ""]
    L += dream_mod().section(doc.get("dream"))
    return "\n".join(L)


# --------------------------------------------------------------------------
# provenance and verification
# --------------------------------------------------------------------------

SCRIPT_DIR = Path(__file__).resolve().parent


def dream_mod():
    """add_dream.py next to this script: the dream slot, its validation and its report section."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("add_dream", SCRIPT_DIR / "add_dream.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def scripts_digest() -> str:
    hh = hashlib.sha256()
    for name in ("measure_code.py", "add_census.py", "add_dream.py", "count_blueprints.py"):
        f = SCRIPT_DIR / name
        if f.exists():
            hh.update(f.read_bytes())
    return hh.hexdigest()[:32]


def payload_digest(doc: dict) -> str:
    d = json.loads(json.dumps(doc))
    (d.get("provenance") or {}).pop("payload_digest", None)
    return hashlib.sha256(json.dumps(d, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:32]


STABLE_FIELDS = ("git.commits", "git.merge_commits", "git.authors_human", "git.authors_bot", "git.first_commit", "git.last_commit",
                 "git.pre_cutoff_commits", "git.pre_chatgpt_commits", "people.merged_people",
                 "ticket_refs.commits_with_ref", "own_code.own_loc", "engine_content.blueprints",
                 "engine_content.blueprint_nodes", "git.pr_merged_count", "git.ai_coauthored_commits", "tree.code_lines_total",
                 "tree.source_files", "tree.tracked_files", "tests.test_files", "tests.tests_declared", "tasks.candidates_total",
                 "tasks.capacity.mineable_commits", "fingerprints.root_commits", "fingerprints.commit_sketch",
                 "fingerprints.content_sketch", "provenance.head_commit_fingerprint", "provenance.measured_commit_fingerprint",
                 "code_age.share_written_since_cutoff", "own_code.loc_total_tree", "ai_check.explicit_ai_commits",
                 "ai_check.high_pace_commits", "commit_buckets.pre_2025.commits", "commit_buckets.human_2025_26.commits",
                 "commit_buckets.ai_assisted.commits")


def dig(doc, path):
    cur = doc
    for k in path.split("."):
        if not isinstance(cur, dict):
            return None
        cur = cur.get(k)
    return cur


def verify(claimed_path: Path, repo: Path, a) -> int:
    claimed = json.loads(claimed_path.read_text("utf-8"))
    pv = claimed.get("provenance") or {}
    lines, ok = [], True
    integ = pv.get("payload_digest") == payload_digest(claimed)
    lines.append(("payload digest (file unchanged since it was written)", "match" if integ else "MISMATCH"))
    ok &= integ
    same_tool = pv.get("scripts_digest") == scripts_digest()
    lines.append(("scripts digest (same measure-code scripts)", "match" if same_tool else
                  f"different scripts (file made with {claimed.get('tool_version')}, this copy is {VERSION}); figures may differ for that reason"))
    import tempfile
    tmp = Path(tempfile.mkdtemp(prefix="measure-code-verify-"))
    try:
        argv = [str(repo), "--out", str(tmp / "out"), "--mode", claimed.get("mode", "full"), "--cutoff", claimed.get("cutoff", "2025-01-01"),
                "--cutoff-early", claimed.get("cutoff_early") or "2022-11-30",
                "--label", claimed.get("label") or "verify", "--build", "detect", "--force", "--no-sync",
                "--blame-seconds", str((claimed.get("code_age") or {}).get("budget_seconds") or 0)]
        cb_ = claimed.get("commit_buckets") or {}
        if cb_.get("ai_from"):
            argv += ["--ai-from", cb_["ai_from"]]
        thr = ((claimed.get("ai_check") or {}).get("pace") or {}).get("threshold")
        if thr:
            argv += ["--pace-threshold", str(thr)]
        if pv.get("tree_commit_fingerprint"):
            argv += ["--tree-commit-fp", pv["tree_commit_fingerprint"]]
        policy = (claimed.get("history_ref") or {}).get("policy")
        if policy == "all":
            argv.append("--all-refs")
        elif policy in ("auto", "head"):
            argv += ["--ref", policy]
        rc = main(argv)
        if rc != 0:
            print("verify: re-measurement failed")
            return 2
        fresh = json.loads((tmp / "out" / "measure.json").read_text("utf-8"))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    for f in STABLE_FIELDS:
        x, y = dig(claimed, f), dig(fresh, f)
        oc_ = claimed.get("own_code") or {}
        if f == "own_code.own_loc" and (oc_.get("studio_names_given") or oc_.get("settled")
                                        or any(e.get("baseline") in ("provided", "local_install", "package_cache")
                                               for e in oc_.get("engine_sources") or [])):
            lines.append((f, "skipped (counted with --studio-name, --settle or an engine baseline; re-run with the same inputs to compare)"))
            continue
        if f == "code_age.share_written_since_cutoff" and (x is None or y is None):
            lines.append((f, "skipped (blame incomplete on one side)"))
            continue
        if x is None and f.split(".")[0] in ("ai_check", "commit_buckets") or (x is None and f == "own_code.loc_total_tree"):
            lines.append((f, "skipped (not in this file: made by an older measure-code)"))
            continue
        same = x == y
        ok &= same
        lines.append((f, "match" if same else f"MISMATCH (file {str(x)[:40]}, re-measured {str(y)[:40]})"))
    lines.append(("census and task mining", "not re-derivable: judgement lane, check the sentences by reading the code"))
    if (claimed.get("dream") or {}).get("status") == "written":
        lines.append(("why this is special", "not re-derivable: a labelled pitch written by the agent, not a measurement"))
    print(f"VERIFY {claimed_path.name} against a fresh measurement")
    for k, v in lines:
        print(f"  {k}: {v}")
    print(f"verify: measure.json sha256 {hashlib.sha256(claimed_path.read_bytes()).hexdigest()}")
    print(f"verify: payload digest {pv.get('payload_digest')}")
    print("verify: " + ("all stable figures match" if ok else "differences found"))
    return 0 if ok else 1


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------

IDEA_KINDS = ("net_new", "bug_repair", "repo_evolution", "long_horizon")
CENSUS_WEIGHTS = {"complex_logic": 3.0, "substantial_features": 2.5, "work_units": 2.0, "integrations": 1.5,
                  "performance_work": 1.5, "hardening_work": 1.0, "net_new_capabilities": 1.0, "defect_repairs": 0.75,
                  "repo_evolutions": 0.75, "defect_repairs_with_test": 0.5}


def main(argv=None) -> int:
    for _stream in (sys.stdout, sys.stderr):  # a Windows console in cp1252 must never crash a run on a character
        try:
            _stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    ap = argparse.ArgumentParser(description="Measure one git repository privately (counts only).")
    ap.add_argument("repo", type=Path)
    ap.add_argument("--out", type=Path, help="output folder (outside the repo); required unless --verify")
    ap.add_argument("--mode", choices=["simple", "full"], default="full",
                    help="full = every lane (default); simple (optional) = a fast sampled pass, every figure an estimate, used only when asked to do a quick look")
    ap.add_argument("--label", help="name shown in the output (default: folder name)")
    ap.add_argument("--tag", action="append", default=[], help="cross-linking tag, e.g. project:alpha (repeatable)")
    ap.add_argument("--cutoff", default="2025-01-01",
                    help="date for pre-cutoff shares (default 2025-01-01: buyers price work written before 2025)")
    ap.add_argument("--cutoff-early", default="2022-11-30",
                    help="second cutoff (default 2022-11-30, the public ChatGPT launch): pre-ChatGPT counts and shares")
    ap.add_argument("--link-salt", default="",
                    help="secret mixed into the hashed person and ticket keys; pass the same value to every run of a studio")
    ap.add_argument("--commit-salt-file", type=Path,
                    help="file holding the salt for the hashed commit and file ids (created if missing). Pass the same file to "
                         "every repo of one studio so forks, copies and mirrors are counted once; default <out>/.state/commit-salt")
    ap.add_argument("--flag", action="append", default=[], metavar="NAME[=no]",
                    help="self-reported restriction flag: " + ", ".join(RESTRICTION_FLAGS) + " (repeatable; NAME=no records false)")
    ap.add_argument("--ownership", choices=["own", "client_owned", "unclear"],
                    help="self-reported ownership of this repository (default: own)")
    ap.add_argument("--studio-name", action="append", default=[],
                    help="the studio's name or a former name (repeatable): plugins whose CreatedBy and files whose copyright "
                         "header name it count as own code; without it, the most common copyright holder is presumed the studio")
    ap.add_argument("--settle", type=Path, help="settle.json from the studio: {content: {folder: own|template|bought}, "
                                                "plugins: {name: own|third_party}, files: {path: own|excluded}}")
    ap.add_argument("--p4-path", action="append", default=[], metavar="//depot/path/...",
                    help="also count Perforce history read-only for this depot path or stream (repeatable; contacts the "
                         "configured Perforce server with the user's login; each changelist counted once)")
    ap.add_argument("--project-type", choices=PROJECT_TYPES, help="self-reported project type for the code table")
    ap.add_argument("--ref", choices=["all", "auto", "head"], default="all",
                    help="all (default) = history is the union of every local branch, remote branch and tag, each commit once; "
                         "auto = the deepest single branch; head = HEAD only")
    ap.add_argument("--all-refs", action="store_true", help="same as --ref all (kept for older runbooks)")
    ap.add_argument("--no-sync", action="store_true",
                    help="do not fetch from the remote first (offline runs); by default every branch and tag is fetched and a "
                         "shallow clone is unshallowed before measuring (refs only: the working tree is never changed)")
    ap.add_argument("--tree-commit-fp", help=argparse.SUPPRESS)
    ap.add_argument("--tree", choices=["primary", "head"], default="primary",
                    help="primary (default) = measure the files of the remote's default branch (or, if that is empty or "
                         "trivially small, the branch with the most source), in a temporary worktree when it is not the "
                         "checkout; head = the checked-out files")
    ap.add_argument("--remote", action="append", default=[], metavar="NAME",
                    help="also fetch and count this remote (repeatable). By default only the studio's own remote is "
                         "counted (origin, else the one the checkout tracks); an engine's upstream or a fork source is not")
    ap.add_argument("--exclude-remote", action="append", default=[], metavar="NAME",
                    help="leave out the history this remote holds (repeatable): use it for an engine fork's upstream, so "
                         "the engine's own commits and people are not counted as the studio's. Other remotes are never "
                         "subtracted by default")
    ap.add_argument("--sample-files", type=int, default=400, help="simple mode: source files to read")
    ap.add_argument("--build", choices=["detect", "discover", "full"], default="detect",
                    help="full mode: detect = read manifests (default); discover = build and list tests; full = build and run tests. "
                         "discover/full EXECUTE repo code: use a disposable clone")
    ap.add_argument("--install", action="store_true",
                    help="with --build discover/full: install dependencies from the lockfile first. USES THE NETWORK and runs "
                         "install scripts, with a scratch HOME and credential-like environment variables removed")
    ap.add_argument("--max-roots", type=int, default=3, help="build probe: project roots to probe, largest first")
    ap.add_argument("--test-timeout", type=int, default=900)
    ap.add_argument("--blame-seconds", type=int, default=300, help="full mode: time budget for the code-age lane (0 = skip)")
    ap.add_argument("--verify", type=Path, metavar="MEASURE_JSON",
                    help="re-measure the repo and check an existing measure.json (digests, fingerprints, stable counts)")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--review", action="store_true", help="print every value in the output")
    ap.add_argument("--ai-from", metavar="YYYY-MM-DD",
                    help="the owner's statement of when the team began using AI heavily: adds a self-reported "
                         "likely_ai_assisted_after_ai_from count; the verified buckets do not change")
    ap.add_argument("--pace-threshold", type=int, default=PACE_THRESHOLD,
                    help=f"AI check: a person-day with more non-merge commits than this is high pace (default {PACE_THRESHOLD})")
    ap.add_argument("--engine-baseline", action="append", default=[], type=Path, metavar="PATH",
                    help="a pristine upstream copy of an engine in the tree (an Unreal Engine folder, a Unity package, a Cocos "
                         "engine) of the same version; changed and added lines versus it count as own engine modifications (repeatable)")
    ap.add_argument("--no-dream", action="store_true",
                    help="skip dream mode: no 'Why this is special' pitch is written after the audit")
    a = ap.parse_args(argv)

    repo = a.repo.expanduser().resolve()
    if not repo.is_dir():
        ap.error("repository folder not found")
    self_flags = {}
    for f_ in a.flag:
        k_, _, v_ = f_.partition("=")
        if k_ not in RESTRICTION_FLAGS:
            ap.error(f"--flag must be one of {', '.join(RESTRICTION_FLAGS)}")
        self_flags[k_] = v_.strip().lower() not in ("no", "false", "0")
    if a.ai_from:
        try:
            dt.datetime.strptime(a.ai_from, "%Y-%m-%d")
        except ValueError:
            ap.error("--ai-from must be a date, YYYY-MM-DD")
    for b_ in a.engine_baseline:
        if not b_.expanduser().is_dir():
            ap.error("--engine-baseline must be a folder")
    a.engine_baseline = [b_.expanduser().resolve() for b_ in a.engine_baseline]
    if self_flags.get("client_owned") and not a.ownership:
        a.ownership = "client_owned"
    if a.verify:
        return verify(a.verify.expanduser().resolve(), repo, a)
    if not a.out:
        ap.error("--out is required")
    out = a.out.expanduser().resolve()
    if out == repo or repo in out.parents:
        ap.error("--out must be outside the repository")
    out.mkdir(parents=True, exist_ok=True)
    simple = a.mode == "simple"
    opt_key = h("|".join([a.cutoff, a.cutoff_early, str(a.ai_from), str(a.pace_threshold), h(a.link_salt, 8),
                          ",".join(sorted(a.studio_name)), str(a.settle), ",".join(map(str, a.engine_baseline)),
                          str(a.blame_seconds), str(a.sample_files)]), 10)
    st = Stages(out, a.force, f"{a.mode}-{VERSION}-{opt_key}")
    lanes, reasons, info = {}, [], {}
    ppl = aires = datecheck = None
    state = repo_state(repo)
    try:
        roots = git(repo, "rev-list", "--max-parents=0", "HEAD").split()
    except RuntimeError:
        roots = []
    label_default = "repo-" + h("label:" + (sorted(roots)[0] if roots else str(repo)), 8)  # never the folder name
    sync = None
    branches_block = None
    dupres = None
    union, tips, head_sha, primary = [], [], None, None
    git_top = repo
    if state["is_git"]:
        cleanup_worktrees(repo, out)
        counted, remotes, remote_why = counted_remotes(repo, [r for r in a.remote if r not in a.exclude_remote])
        unknown = sorted(set(a.exclude_remote) - set(remotes))
        if unknown:
            log(f"refused: --exclude-remote names no remote of this repository ({len(unknown)} unknown); "
                f"its remotes are listed by `git remote`")
            return 2
        counted = [r for r in counted if r not in a.exclude_remote] or counted
        sync = sync_repo(repo, not a.no_sync, counted, remotes)
        sync["remote_choice"] = remote_why
        sync["remotes_not_counted"] = len(set(remotes) - set(counted))
        sync["remotes_excluded"] = len(set(a.exclude_remote) & set(remotes))
        if sync["status"] in ("failed", "partly_fetched"):
            reasons.append("sync_failed")
        state = repo_state(repo)
    pathspec = ["--", "."] if state["subtree"] else []
    if state["is_git"] and state["has_commits"]:
        try:
            head_sha = git(repo, "rev-parse", "HEAD").strip()
        except RuntimeError:
            head_sha = None
        union = union_revs(head_sha, counted, remotes, repo, a.exclude_remote)
        others = sorted(set(remotes) - set(counted) - set(a.exclude_remote))
        if others:  # info only: what other remotes hold that the counted history does not
            try:
                sync["other_remotes_extra_commits"] = int(git(repo, "rev-list", "--count",
                                                              *[f"--remotes={r}" for r in others], "--not", *union).strip() or 0)
            except RuntimeError:
                sync["other_remotes_extra_commits"] = None
            sh = shared_history(repo, union, others)
            sync["uncounted_remote_shared_share"] = sh["share"]
            if sh["flag"]:
                reasons.append("uncounted_remote_shares_history")
        tips = branch_tips(repo, counted, head_sha, pathspec)
        def contains(anc, desc):
            return subprocess.run(["git", "-C", str(repo), "merge-base", "--is-ancestor", anc, desc],
                                  capture_output=True, env=GIT_ENV).returncode == 0
        primary, primary_why = pick_primary(tips, sync.get("_default"), head_sha, contains)
        if a.tree_commit_fp:  # --verify: the commit the earlier run measured, whatever the branch choice says now
            hit = next((t["sha"] for t in tips if h("head:" + t["sha"], 32) == a.tree_commit_fp), None)
            if hit:
                primary, primary_why = hit, "same_commit_as_verified_result"
        if a.tree == "head" and not state["bare"]:
            primary, primary_why = head_sha, "checkout (--tree head)"
        tree_on = "checkout"
        if primary and (primary != head_sha or state["bare"]):
            sub = state.get("prefix") or ""
            wt, why = make_worktree(repo, out, primary, state)
            if wt is None:
                if state["bare"]:
                    log(f"refused: could not check out the measured branch of a bare repository ({why})")
                    return 2
                reasons.append("tree_not_primary")
                tree_on = "checkout (the measured branch could not be checked out: " + why + ")"
            else:
                repo = wt / sub if sub else wt
                tree_on = "measured_branch_worktree"
                state = dict(repo_state(repo), bare=False)
        if a.ref == "all" or a.all_refs:
            dupres = duplicate_patches(repo, union, primary or head_sha)
            SKIP_COMMITS.update(dupres.pop("_skip"))
        LINE_OF.clear()
        LINE_OF.update(branch_lines(repo, primary or head_sha, tips))
        tip_counts = {t["sha"]: t["commits"] for t in tips}
        branches_block = {"branch_tips": len(tips), "tree_measured_on": tree_on, "measured_branch_reason": primary_why,
                          "measured_branch_commits": tip_counts.get(primary), "head_commits": tip_counts.get(head_sha),
                          "head_was_not_the_measured_branch": bool(primary and head_sha and primary != head_sha),
                          "duplicate_patches": dupres, "lfs": WT_LFS.get("status")}
        if primary:
            branches_block.update(other_branches(repo, primary, tips, union, pathspec))
        # cache key: every counted ref, the checkout, the measured branch, and local edits when the checkout is measured
        refs_now = git(repo, "for-each-ref", "--format=%(objectname)", "refs/heads", "refs/tags",
                       *[f"refs/remotes/{r}" for r in counted])
        dirty = ""
        if tree_on == "checkout":
            try:
                dirty = git(repo, "status", "--porcelain", "-uall", timeout=600)
            except RuntimeError:
                dirty = "unknown"
        st.prefix = f"{a.mode}-{VERSION}-{opt_key}-" + h("|".join([refs_now, str(head_sha), str(primary), ",".join(counted),
                                                            a.ref, str(a.all_refs), a.tree, dirty]), 12)
    ref = None
    head_fp = measured_fp = None
    if not state["is_git"]:
        gitres = empty_history("not_a_git_repository")
        reasons.append("not_a_git_repository")
        lanes["history"] = "not run: the folder is not a git repository; only the file tree was measured"
    elif not state["has_commits"]:
        gitres = empty_history("no_commits")
        reasons.append("no_commits")
        lanes["history"] = "not run: the repository has no commits yet"
    else:
        nskip = len(SKIP_COMMITS & set(rev_list(repo, *union, *pathspec))) if SKIP_COMMITS else 0
        ref = st.run("ref", lambda: choose_ref(repo, "all" if a.all_refs else a.ref, pathspec, union, tips, head_sha, nskip))
        gitres = st.run("git", lambda: stage_git(repo, a.cutoff, ref["_rev"], not simple, pathspec))
        lanes["history"] = ("metadata only" if simple else "full census with lines changed") + (
            "; folder inside a larger repository, history limited to this folder" if state["subtree"] else "")
        if gitres.get("history_shallow"):
            reasons.append("shallow_clone")
        else:
            ppl = st.run(f"people-{a.cutoff}-{a.cutoff_early}-{h(a.link_salt, 8)}",
                         lambda: stage_people(repo, ref["_rev"], pathspec, a.cutoff, a.cutoff_early, a.link_salt))
            aires = st.run(f"ai-{a.cutoff}-{a.cutoff_early}-{a.pace_threshold}",
                           lambda: stage_ai(repo, ref["_rev"], pathspec, a.cutoff, a.cutoff_early, a.pace_threshold))
            lanes["ai_check"] = "every commit: trailers, agent accounts, marker lines, AI config files and pace"
            datecheck = st.run("dates", lambda: stage_dates(repo, ref["_rev"], pathspec))
        try:
            head_fp = h("head:" + (head_sha or git(repo, "rev-parse", "HEAD").strip()), 32)
            measured_fp = h("head:" + git(repo, "rev-parse", ref["_rev"][0]).strip(), 32) if ref["measured"] != "all_refs" else None
        except RuntimeError:
            pass
    tree = st.run("tree", lambda: stage_tree(repo, a.sample_files if simple else None))
    lanes["tree"] = "sampled (estimate)" if simple else "every file read"
    tests = dict(tree["_tests"])
    names = [p_ for p_, _ in list_files(repo)]
    tests["frameworks"] = detect_test_frameworks(repo, names)
    if simple:
        signals = None
        build = stage_build(repo, "detect", 0, tests)
        build["reason"] = "simple mode: no build probe"
        lanes["build"] = "not run (simple mode)"
        code_age = None
        lanes["code_age"] = "not run (simple mode)"
    else:
        signals = st.run("signals", lambda: stage_signals(repo))
        signals["_notebooks"] = tree["_sourcing"]["notebooks"]
        build = st.run(f"build-{a.build}{'-install' if a.install else ''}",
                       lambda: stage_build(repo, a.build, a.test_timeout, tests, a.install, a.max_roots, tests["frameworks"]))
        lanes["build"] = a.build + (" with dependency install (network used)" if a.install else "")
        if a.build == "detect":
            info["build"] = "not_requested"
        elif build["status"] in BUILD_REASON:
            reasons.append(BUILD_REASON[build["status"]])
        elif build["status"] == "tests_failed":
            info["tests"] = "some_failed"  # a pass rate is a measurement, not a failure of the run
        if a.blame_seconds > 0 and state["has_commits"] and not gitres.get("history_shallow"):
            code_age = st.run("blame", lambda: stage_blame(repo, a.cutoff, a.blame_seconds))
            lanes["code_age"] = "complete" if code_age["complete"] else \
                f"partial ({code_age['partial_reason'].replace('_', ' ')}; {code_age['coverage_share']:.0%} of lines blamed; no whole-repo share)"
            if not code_age["complete"]:
                reasons.append("code_age_partial")
        else:
            code_age = None
            lanes["code_age"] = "skipped"
            if state["has_commits"] and not gitres.get("history_shallow"):
                reasons.append("code_age_not_run")
    logic = dict(tree["_logic"])
    band, lreasons, lscore = logic_band(logic, tests)
    census = None
    if not simple:
        cp = out / "census.json"
        if cp.exists():
            census = revalidate_census(json.loads(cp.read_text("utf-8")), repo)
            lanes["review"] = "census recorded (the session's AI model read the source)"
            if census.get("revalidated_dropped"):
                reasons.append("census_sentences_dropped")
                log(f"ERROR: {census['revalidated_dropped']} census sentence(s) failed the privacy check and were dropped; "
                    "rewrite them without names, file names, paths or links and re-run add_census.py")
        else:
            lanes["review"] = "not run: a full run needs the reviewer census and task mining (see add_census.py)"
            reasons.append("census_not_run")
    reviewer = census.get("logic_depth") if census else None
    logic.update(logic_depth=reviewer if reviewer is not None else band,
                 authoritative="reviewer_census" if reviewer is not None else "deterministic",
                 deterministic_depth=band, deterministic_score=lscore, reasons=lreasons,
                 reviewer_depth=reviewer, reviewer_judgement=census.get("reviewer_judgement") if census else None)
    if simple:
        task_mining = {"status": "not_run", "skip_reason": "simple_mode", "ideas_total": None, "ideas_by_kind": None, "cap": 150}
    elif census:
        tmc = census.get("task_mining") or {}
        task_mining = {"status": tmc.get("status", "done" if census.get("ideas") else "skipped"),
                       "skip_reason": tmc.get("skip_reason"), "ideas_total": len(census.get("ideas") or []),
                       "ideas_by_kind": census.get("ideas_by_kind") or {k: sum(1 for i in census.get("ideas") or [] if i.get("kind") == k) for k in IDEA_KINDS},
                       "cap": 150, "grounded_ideas": tmc.get("grounded_ideas"), "dropped_ideas": tmc.get("dropped_ideas"),
                       "kinds_note": "net_new = new capability; bug_repair = a defect fix; repo_evolution = refactor, migration or "
                                     "performance; long_horizon = multi-step work across modules"}
        if task_mining["status"] != "done":
            reasons.append("task_mining_skipped")
    else:
        task_mining = {"status": "not_run", "skip_reason": "census_not_run", "ideas_total": None, "ideas_by_kind": None, "cap": 150}
    lanes["task_mining"] = task_mining["status"] + (f" ({task_mining['skip_reason'].replace('_', ' ')})" if task_mining.get("skip_reason") else "")
    cl = classify(tree["languages"], signals or {"frameworks": []}, build, gitres)
    reasons = [r for r in STATUS_REASONS if r in reasons or (r == "simple_mode" and simple)]
    status = "estimate" if simple else ("measured" if not reasons else "partial")
    ref_block = {k: v for k, v in ref.items() if not k.startswith("_")} if ref else None

    doc = {
        "schema": SCHEMA, "kind": "code", "tool": TOOL, "tool_version": VERSION, "mode": a.mode,
        "status": status, "estimate": simple, "status_reasons": reasons, "skip_reason": reasons[0] if reasons else None,
        "status_info": info,
        "measured_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "label": a.label or label_default, "tags": a.tag, "cutoff": a.cutoff,
        "span": {"first": gitres["first_commit"], "last": gitres["last_commit"]},
        "lanes": lanes, "history_ref": ref_block,
        "sync": {k: v for k, v in sync.items() if not k.startswith("_")} if sync else None, "branches": branches_block,
        "fingerprints": dict(gitres["_fingerprints"], content_sketch=tree["_content_sketch"]),
        "git": {k: v for k, v in gitres.items() if not k.startswith("_")},
        "tree": {k: v for k, v in tree.items() if not k.startswith("_")},
        "tests": tests, "build": build, "logic": logic, "classification": cl,
        "tasks": task_block(gitres["_task_signals"], "not run in simple mode" if simple else
                            "not run: history is truncated or missing" if not state["has_commits"] or gitres.get("history_shallow") else ""),
        "task_mining": task_mining,
    }
    n_commits = gitres.get("commits")
    single = gitres.get("history_single_commit")
    if ppl:
        doc["git"]["pre_chatgpt_commits"] = ppl["pre_chatgpt"]
        doc["git"]["pre_chatgpt_share"] = round(ppl["pre_chatgpt"] / n_commits, 3) if n_commits and not single else None
    else:
        doc["git"]["pre_chatgpt_commits"] = 0 if n_commits == 0 else None
        doc["git"]["pre_chatgpt_share"] = None
    doc["cutoff_early"] = a.cutoff_early
    lab = "verified" if ppl else "unknown"
    doc["cutoffs"] = {
        "pre_2025": {"date": a.cutoff, "count": gitres.get("pre_cutoff_commits"), "share": gitres.get("pre_cutoff_share"),
                     "label": lab, "unit": "commits"},
        "pre_chatgpt": {"date": a.cutoff_early, "count": doc["git"]["pre_chatgpt_commits"],
                        "share": doc["git"]["pre_chatgpt_share"], "label": lab, "unit": "commits"},
    }
    names_all = [p_ for p_, _ in list_files(repo)]
    if ppl:
        doc["people"] = dict(ppl["people"], label="estimated", link_salt_used=bool(a.link_salt),
                             method="commit authors without bots or agents, merged on email, GitHub noreply login and "
                                    "normalised name; active person-months are months with at least one commit")
        tk_ = dict(ppl["tickets"], label="verified", link_salt_used=bool(a.link_salt),
                   method="non-merge commit messages naming a project key (ABC-123) or #123; keys are hashed")
        doc["ticket_refs"] = tk_
    else:
        why = "no history (folder without git, empty or shallow clone)"
        doc["people"] = {"merged_people": 0 if n_commits == 0 else None, "identities": None, "by_year": {}, "persons": [],
                         "label": "verified" if n_commits == 0 else "unknown", "method": why, "link_salt_used": bool(a.link_salt)}
        doc["ticket_refs"] = {"commits_with_ref": 0 if n_commits == 0 else None, "share": None, "fix_commits_with_ref": None,
                              "by_pattern": {}, "key_hashes": [], "key_hashes_capped": False,
                              "label": "verified" if n_commits == 0 else "unknown", "method": why, "link_salt_used": bool(a.link_salt)}
    settle = json.loads(a.settle.read_text("utf-8")) if a.settle else {}
    if simple:
        roots_ = unreal_roots(names_all)
        own = {"own_loc": None, "own_files": None, "by_language": {}, "excluded": {}, "excluded_loc": None,
               "unreal_projects": len(roots_), "engine_fork": None, "studio_names_given": bool(a.studio_name),
               "content_folders": {}, "assets_own": None, "assets_excluded": None, "lfs_pointer_assets": None, "unsettled": {},
               "loc_total_tree": None, "own_loc_without_engine_modifications": None,
               "own_engine_modifications": {"loc": None, "files": None, "label": "unknown", "method": "not run in simple mode"},
               "engine_sources": [], "engine_association": None, "cocos_projects": None,
               "_bp": {"status": "not_run" if roots_ else "not_unreal", "total": {}, "own": {}, "excluded": {}}}
        lanes["own_code"] = "not run (simple mode)"
    else:
        has_hist = bool(state["has_commits"] and not gitres.get("history_shallow"))
        own = st.run(f"own-{h(json.dumps([a.studio_name, settle, [str(x) for x in a.engine_baseline], has_hist], sort_keys=True), 8)}",
                     lambda: stage_own_code(repo, a.studio_name, settle, baselines=a.engine_baseline, has_history=has_hist))
        lanes["own_code"] = "every code file read under the own-code rules" + (
            f"; Blueprint counter {own['_bp']['status'].replace('_', ' ')}" if own["unreal_projects"] else "")
    un = own.get("unsettled") or {}
    phr = {"content_folders": "top-level Content folders to mark own, template or bought",
           "plugins": "plugins whose CreatedBy is not settled", "foreign_copyright_files": "files with another copyright holder to confirm",
           "non_cpp_code_in_unreal_loc": "lines of non-C++ code inside Unreal projects to confirm"}
    open_items = [f"{v:,} {phr.get(k, k.replace('_', ' '))}" for k, v in un.items() if v and not isinstance(v, bool)]
    if un.get("copyright_holders_presumed"):
        open_items.append("the studio's copyright holder presumed (pass --studio-name)")
    em = own.get("own_engine_modifications") or {}
    if own["own_loc"] is not None and em.get("label") in ("estimated", "unknown"):
        open_items.append("engine modifications " + ("estimated from history (pass --engine-baseline PATH for a verified count)"
                                                     if em["label"] == "estimated" else "not counted (pass --engine-baseline PATH)"))
    doc["own_code"] = {k: v for k, v in own.items() if not k.startswith("_")}
    doc["own_code"].update(
        label="unknown" if own["own_loc"] is None else ("estimated" if open_items else "verified"),
        method=("not run in simple mode" if own["own_loc"] is None else
                "non-blank lines including comments in code files, each distinct file content once, after excluding engine "
                "source, third-party and unsettled plugins, Asset Store packages, template and bought content, build rules, "
                "vendored and generated code and files whose copyright header names another holder; changed and added "
                "lines in engine sources count back as own engine modifications"
                + ("; to settle: " + "; ".join(open_items) if open_items else "")))
    if own["own_loc"] is not None:
        doc["own_code"]["removed_loc_total"] = own["excluded_loc"]
        doc["own_code"]["reconciles"] = own["loc_total_tree"] == own["own_loc"] + own["excluded_loc"]
    doc["engine_content"] = blueprint_block(own, names_all)
    doc["ai_check"] = ({k: v for k, v in aires.items() if not k.startswith("_")} if aires else
                       {"commits": 0 if n_commits == 0 else None, "verdict": None, "status": "not_run"})
    if aires:
        doc["ai_check"].update(status="counted", label="estimated" if aires["high_pace_only_commits"] else "verified",
                               method="explicit AI marks (verified): co-author and AI trailers naming an AI tool or agent address, "
                                      "agent author or committer accounts, whole 'Generated with <tool>' lines; pace (estimated): "
                                      f"non-merge commits per merged person per local day, high above {a.pace_threshold}. Subjects "
                                      "and free text are never searched for tool names")
    else:
        doc["ai_check"].update(label="verified" if n_commits == 0 else "unknown",
                               method="no complete history (folder without git, empty or shallow clone)")
    doc["commit_buckets"] = bucket_block(aires, a.cutoff, a.cutoff_early, a.ai_from, n_commits)
    if aires and not simple:
        own_paths = set(own.get("_own_paths") or [])
        ca_ = code_age
        if code_age and code_age.get("_by_file") is not None:
            missing = sorted(own_paths - set(code_age["_by_file"]))
            if missing:  # own files the code-age lane does not blame (tests and so on)
                extra = st.run("blame-own", lambda: dict(zip(("by_file", "complete"), blame_shas(repo, missing, max(30, a.blame_seconds)))))
                ca_ = dict(code_age, _by_file={**code_age["_by_file"], **extra["by_file"]},
                           complete=code_age.get("complete") and extra["complete"])
        ol = own_lines_by_bucket(ca_, aires["_by_sha"], own_paths)
        if ol is not None:
            base_loc = own.get("own_loc_without_engine_modifications") or own["own_loc"]
            ol["coverage_share"] = round(min(1.0, ol["lines_blamed"] / base_loc), 3) if base_loc else None
        doc["commit_buckets"]["own_lines"] = ol
    else:
        doc["commit_buckets"]["own_lines"] = None
    doc["perforce"] = stage_p4(a.p4_path)
    p4_changes, p4_server = doc["perforce"].pop("_changes", []), doc["perforce"].pop("_server", "default")
    if doc["perforce"]["status"] != "not_requested":
        lanes["perforce"] = doc["perforce"]["status"].replace("_", " ")
    fresh = bool(n_commits and n_commits <= 20 and (gitres.get("span_days") or 0) <= 14)
    doc["git"]["fresh_upload"] = fresh if n_commits else None
    if fresh:
        info["history"] = "fresh_upload"
    doc["restrictions"] = code_restrictions(names_all, tree.get("_sourcing"), self_flags, a.ownership)
    if not simple:
        sig = {k: v for k, v in signals.items() if not k.startswith("_")}
        sig.update(tree["_observability"] and {"health_endpoint": tree["_observability"]["health_endpoint"],
                                               "metrics": tree["_observability"]["metrics"]})
        doc["signals"] = sig
        doc["sourcing"] = tree["_sourcing"]
        doc["authenticity"] = dict(tree["_authenticity"], mock_calls=tests.pop("mock_calls"), assertions=tests.pop("assertions"))
        if gitres["_root_commit_files"] is not None and tree["tracked_files"] and gitres.get("history_complete") is not False:
            share = round(min(1.0, gitres["_root_commit_files"] / tree["tracked_files"]), 3)
            doc["authenticity"]["initial_commit_file_share"] = share
            doc["authenticity"]["looks_like_bulk_import"] = share >= 0.8 and (gitres["commits"] or 0) < 30
        doc["code_age"] = {k: v for k, v in code_age.items() if not k.startswith("_")} if code_age else None
        doc["census"] = census
    else:
        tests.pop("mock_calls", None)
        tests.pop("assertions", None)
    doc["recommendation"] = recommend(doc)
    doc["code_table"] = code_table(doc, own, a.project_type)
    doc["labels"] = labels_for(doc, simple)
    doc["date_check"] = datecheck
    if datecheck and datecheck.get("suspect_commits"):
        why = (f"{datecheck['suspect_commits']} commits carry author dates far from their commit dates or before a "
               "parent's, so date-based counts rest partly on dates the committer chose")
        for k_ in ("git.pre_cutoff_commits", "git.pre_chatgpt_commits", "cutoffs.pre_2025", "cutoffs.pre_chatgpt",
                   "git.first_commit"):
            if k_ in doc["labels"] and doc["labels"][k_]["label"] == "verified":
                doc["labels"][k_] = {"label": "estimated", "method": why}
        def soften(o):
            if isinstance(o, dict):
                if o.get("label") == "verified":
                    o["label"] = "estimated"
                    o["method"] = (o.get("method") + "; " if o.get("method") else "") + why
                for v_ in o.values():
                    soften(v_)
            elif isinstance(o, list):
                for v_ in o:
                    soften(v_)
        soften(doc.get("commit_buckets"))
        soften(doc.get("cutoffs"))
    doc["privacy"] = {"authors": "counted, never named", "paths": "not emitted", "messages": "not emitted",
                      "review_lane": "the reviewer census is written by the AI model of the session running the skill, "
                                     "which reads the source under the user's own account; the script's only network use is a read-only git "
                                     "fetch from the repo's own remote (and, if asked, --install and LFS downloads); "
                                     "it uploads nothing"}
    deny = author_denylist(repo) if state["is_git"] else set()
    if not a.label and text_problems("label", doc["label"], {d.lower() for d in deny if d and len(d) >= 4}):
        if (doc.get("code_table") or {}).get("project") == doc["label"]:
            doc["code_table"]["project"] = "repo"
        doc["label"] = "repo"  # the folder name would leak a name, path or key
    dm = dream_mod()
    doc["dream"] = dm.pending()
    doc["dream"] = dm.resolve(out, dm.ground_text(doc, render_report(doc)), a.no_dream, deny)
    lanes["dream"] = {"written": "why this is special written by the agent after the audit (not a measurement)",
                      "skipped": "skipped (--no-dream)", "pending": "pending: the agent writes it after the audit (add_dream.py)",
                      "needs_rewrite": "the saved pitch no longer matches these numbers; write it again"}[doc["dream"]["status"]]
    salt, salt_how = load_salt((a.commit_salt_file.expanduser().resolve() if a.commit_salt_file else out / ".state" / "commit-salt"))
    fp = salt_fingerprint(salt)
    cids, why_not = [], None
    if not state["is_git"] and not p4_changes:
        why_not = "not a git repository"
    elif state["is_git"] and not state["has_commits"] and not p4_changes:
        why_not = "no commits"
    elif gitres.get("history_shallow"):
        why_not = "shallow clone: history incomplete"
    else:
        if state["is_git"] and state["has_commits"]:
            cids = commit_ids(repo, ref["_rev"], pathspec, salt)
        cids += [(id_hash(salt, "p4", f"{p4_server}|{c}"), day or "unknown") for c, day in p4_changes]
    own_ids = own.get("_own_ids")
    fids = [(id_hash(salt, "file", b), n) for b, n in own_ids] if own_ids is not None and own["own_loc"] is not None else None
    doc["commit_ids"] = {
        "status": "not_written" if why_not else "written", "reason": why_not,
        "file": None if why_not else COMMIT_IDS_FILE, "count": None if why_not else len(set(cids)),
        "p4_changes": len(p4_changes), "own_files_file": OWN_FILES_FILE if fids is not None else None,
        "own_files": len({x for x, _ in fids}) if fids is not None else None,
        "ids_sha256": None if why_not else hashlib.sha256("\n".join(sorted({x for x, _ in cids})).encode()).hexdigest(),
        "salt_fingerprint": fp, "salt_source": "studio salt file" if a.commit_salt_file else "this run only",
        "hash": ID_HASH_NOTE, "label": "unknown" if why_not else "verified",
        "method": "one line per commit in the measured history (git log of the measured ref) and per submitted Perforce "
                  "changelist, each hashed with the salt; the studio counts distinct lines across its repos"}
    doc["provenance"] = {"head_commit_fingerprint": head_fp, "measured_commit_fingerprint": measured_fp,
                         "tree_commit_fingerprint": h("head:" + primary, 32) if primary else None,
                         "scripts_digest": scripts_digest(), "payload_digest": None}
    doc["provenance"]["payload_digest"] = payload_digest(doc)

    problems = boundary(doc, deny, label_explicit=bool(a.label))
    if problems:
        log("output boundary refused the document, nothing written:")
        for p_ in problems[:20]:
            log("  " + p_)
        return 2
    row = summary_row(doc)
    atomic_write(out / "measure.json", json.dumps(doc, indent=2))
    atomic_write(out / "summary_row.json", json.dumps(row, indent=2))
    with (out / "summary_row.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(row))
        w.writeheader()
        w.writerow(row)
    atomic_write(out / "report.md", render_report(doc))
    for stale, keep in ((COMMIT_IDS_FILE, not why_not), (OWN_FILES_FILE, fids is not None)):
        if not keep and (out / stale).exists():
            (out / stale).unlink()
    if not why_not:
        write_id_file(out / COMMIT_IDS_FILE, "commit ids", fp, cids,
                      "<id> <author day, UTC>; id = first 16 hex of sha256(salt|commit|<commit sha>) or "
                      "sha256(salt|p4|<server>|<changelist>)")
    if fids is not None:
        write_id_file(out / OWN_FILES_FILE, "own-code file ids", fp, fids,
                      "<id> <own lines of code in that file>; id = first 16 hex of sha256(salt|file|<content id>)")
    if salt_how == "created" and not a.commit_salt_file:
        log("commit ids hashed with a salt made for this run only; to count shared history once across a studio's repos, "
            "pass the same --commit-salt-file to every run")
    if own.get("_private"):
        write_private(out, own, doc["label"])
        log(f"settling list (names, PRIVATE, stays on this machine): {out / '.private' / 'settling.md'}")
    log(f"wrote measure.json, summary_row.json/.csv and report.md to {out}")
    log(f"status: {status}" + (f" ({', '.join(reasons)})" if reasons else ""))
    log(f"full run: {doc['recommendation']['full_run']}")
    kinds = Counter(type(v).__name__ for _, v in leaves(doc))
    print(f"REVIEW: {sum(kinds.values())} values ({', '.join(f'{k} {n}' for k, n in kinds.items())}); "
          f"never collected: author names and emails, file paths and names, commit messages, branch and tag names, "
          f"environment variable names, secrets, source code")
    if doc["dream"]["status"] == "written":
        print(f"  model-written: dream.text = {doc['dream']['text']}")
    if census:
        for path, v in leaves(doc):
            if path.startswith("census") and isinstance(v, str) and path not in ("census.reviewer", "census.model", "census.weights_version"):
                print(f"  model-written: {path} = {v}")
    if a.review:
        for path, v in leaves(doc):
            if not path.startswith("fingerprints"):
                print(f"{path} = {v}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
