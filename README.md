# measure-code

An agent skill for Claude Code, Codex, Grok, Hermes and other coding agents that measures one git repository **on your own machine** and writes counts only: history, authors (counted, never named), lines by language, tests and test tools, classification, engineering signals, code age, a build probe, logic depth, capacity (mineable commits), a reviewer census with task mining, people by year (identities merged and hashed), commits naming ticket keys, pre-2025 and pre-ChatGPT shares, an AI-authorship check with three commit buckets (pre-2025, human 2025-26, AI-assisted), two LOC figures (the whole tree, and own lines of code under buyer rules, with engine modifications counted as own), Unreal Blueprints and Blueprint nodes, optional Perforce history, the buyer's per-repo code table, labels on every number and restriction flags. It ends with a short, clearly labelled **"Why this is special"** pitch that the agent writes after the audit (dream mode).

It is one of the October measurement skills:

| skill | measures |
|---|---|
| **measure-code** | git repositories |
| [measure-data](https://github.com/october-dev/measure-data) | SaaS and business data exports |
| [measure-art](https://github.com/october-dev/measure-art) | creative and CAD files |
| [measure-disk](https://github.com/october-dev/measure-disk) | machines and drives |
| [measure-studio](https://github.com/october-dev/measure-studio) | a whole games studio, running the skills above |

## Install

Requires Python 3.9+ and git. No pip packages.

This is a plain agent skill: [`SKILL.md`](SKILL.md) holds the instructions and `scripts/` holds the tools, so any coding agent that can read files and run Python can use it.

- **Claude Code**: clone it into your skills folder and it is picked up as the `measure-code` skill:
  ```bash
  git clone https://github.com/october-dev/measure-code ~/.claude/skills/measure-code
  ```
- **Codex**: clone it into the Codex skills folder:
  ```bash
  git clone https://github.com/october-dev/measure-code ~/.codex/skills/measure-code
  ```
  Or clone it anywhere and point Codex at `SKILL.md`. When Codex works inside the repo, it reads `AGENTS.md`, which points to `SKILL.md`.
- **Grok, Hermes and other agents**: clone it anywhere and tell the agent: *"Read `<path>/SKILL.md` and follow it."*

The commands below use `$SKILL` for the folder you cloned into, for example `SKILL=~/.claude/skills/measure-code`.

## Use

Run the full measurement (the default mode). A full run is `measured` when every default lane completed, including the reviewer census and task mining that your agent's model writes in the session (see [SKILL.md](SKILL.md)). It is `partial` only when something actually failed, timed out or was skipped, and `status_reasons` says why, from a fixed list:

```bash
python3 $SKILL/scripts/measure_code.py ~/code/my-game \
    --out ./measure-out/game-client --label game-client --tag project:my-game
```

Reasons: `simple_mode`, `not_a_git_repository`, `no_commits`, `shallow_clone`, `census_not_run`, `task_mining_skipped`, `build_failed`, `build_environment_missing`, `build_timed_out`, `build_unsupported`, `code_age_partial`, `code_age_not_run`, `sync_failed`, `tree_not_primary`, `census_sentences_dropped` (a census sentence failed the privacy check when the run read census.json: rewrite it and re-run add_census.py), `uncounted_remote_shares_history` (a remote that is not counted holds most of the counted history, written mostly by other people: an engine or template fork; if that history was inherited, re-run with `--exclude-remote <that remote>`). Failing tests are not a reason: the pass rate is reported, and `tests: some_failed` is recorded as info.

The build reasons apply only to a build you asked for (`--build discover` or `full`). With the default `--build detect` no build is executed, and that is recorded as info (`status_info: {"build": "not_requested"}`), not as a reason for `partial`. Simple mode is always `estimate`.

Or in your coding agent (Claude Code, Codex, Grok, Hermes ...):

> Use measure-code on ~/code/my-game

**Simple mode (optional):** a fast sampled pass, used only when asked to do a quick look. It reads history metadata and a sample of files, and every figure is an estimate (`status: estimate`). Add `--mode simple`; the agent does not pick it unless you ask.

| flag | default | meaning |
|---|---|---|
| `--mode simple\|full` | full | full = every lane (default); simple (optional) = fast sampled quick look, estimates only, only when asked |
| `--out DIR` | required | output folder, outside the repo |
| `--label NAME` | `repo-<8 hex>` | the only name written to the output (the default never uses the folder name) |
| `--tag K:V` | none | free-form tag for grouping repos, e.g. `project:alpha` (repeatable) |
| `--cutoff DATE` | 2025-01-01 | date for pre-cutoff shares. The default is there because buyers price work written before 2025 |
| `--cutoff-early DATE` | 2022-11-30 | second cutoff for pre-ChatGPT counts and shares |
| `--link-salt S` | empty | secret mixed into hashed person and ticket keys; use the same value for every run of one studio |
| `--commit-salt-file F` | `<out>/.state/commit-salt` | file holding the salt for the hashed commit and own-file ids (created if missing); pass the same file to every repo of one studio so shared history counts once |
| `--flag NAME[=no]` | none | self-reported restriction flag: client_owned, platform_nda, third_party_middleware, player_personal_data, staff_personal_data, secrets |
| `--ownership` | own | own, client_owned or unclear |
| `--studio-name NAME` | none | the studio's name or a former name (repeatable): plugins and copyright headers naming it count as own code |
| `--settle FILE` | none | the studio's answers to the private settling list (Content folders, plugins, files) |
| `--p4-path PATH` | none | also count Perforce history read-only for this depot path or stream (repeatable; contacts the Perforce server) |
| `--project-type` | estimated | own_game, client_game, prototype, tool or engine for the code table |
| `--ref all\|auto\|head` | all | all = the union of every local branch, remote branch and tag, each commit once; auto = the deepest single branch; head = HEAD only |
| `--all-refs` | off | same as `--ref all` (kept for older runbooks) |
| `--no-sync` | off | skip the fetch from the remote (by default every branch and tag of the studio's remote is fetched and a shallow clone completed first; nothing is pruned, the checkout is never changed) |
| `--tree primary\|head` | primary | primary = measure files on the remote's default branch (the checkout if it is that branch plus unpushed commits; the branch with the most source if the default is empty or trivially small), in a temporary worktree when it isn't the checkout; head = the checked-out files |
| `--remote NAME` | the checkout's remote, else origin | also fetch and count this remote (repeatable); by default an engine's upstream or a fork source is not counted |
| `--exclude-remote NAME` | none | leave out the history this remote holds (repeatable): use it for an engine fork's upstream; an unknown name is refused. Other remotes (backup mirror, teammate's fork, old host) are never subtracted by default |
| `--build detect\|discover\|full` | detect | discover builds each project root and lists tests; full also runs the suites. Both **execute repo code** |
| `--install` | off | with discover/full: install dependencies from the lockfile first. **Uses the network** and runs install scripts (scratch HOME, credential-like env vars removed) |
| `--max-roots N` | 3 | project roots the build probe tries, largest first (subfolders included) |
| `--blame-seconds N` | 300 | time budget for the code-age lane (0 skips it). When it runs out, the lane is partial and reports its coverage |
| `--ai-from DATE` | none | the owner's statement of when the team began using AI heavily: adds a self-reported `likely_ai_assisted_after_ai_from` count; the verified buckets do not change |
| `--pace-threshold N` | 25 | AI check: a person-day with more non-merge commits than this is high pace |
| `--engine-baseline DIR` | none | a pristine upstream copy of an engine in the tree (same version); changed and added lines versus it count as own engine modifications (repeatable) |
| `--verify FILE` | none | re-measure the repo and check an existing measure.json (digests, fingerprints, stable counts) |
| `--sample-files N` | 400 | simple mode: source files to read |
| `--force` / `--review` | off | recompute cached stages / print every value |
| `--no-dream` | off | skip the "Why this is special" pitch |

Output:

```
measure-out/game-client/
├── measure.json       # schema october.measure/v1, kind "code"
├── summary_row.json   # one flat row
├── summary_row.csv
├── report.md          # ends with "Why this is special" once the pitch is added
├── commits.sha256.txt # one hashed id per commit (and Perforce changelist) with its day: safe to send
├── own_files.sha256.txt # one hashed id per own-code file content with its lines: safe to send
├── dream.json         # the pitch, kept for re-runs
├── .private/          # settling list with folder, plugin and file names: for the studio only, never share
└── .state/            # per-stage cache for resuming; delete before sharing
```

### Commit and file ids (counting shared history once)

A studio often holds the same history more than once: a fork, a copy on another host, a mirror, a second Perforce stream. Each run writes two compact lists next to `measure.json`:

- `commits.sha256.txt`: one line per commit in the measured history (and per submitted Perforce changelist), `<id> <author day>`.
- `own_files.sha256.txt`: one line per own-code file content (full mode), `<id> <own lines of code>`.

Each id is the first 16 hex characters of `sha256(salt|kind|<commit sha, changelist or content id>)`. Pass the same `--commit-salt-file` to every repo of one studio (measure-studio keeps it at `<studio-out>/.state/commit-salt`); then the same commit or file has the same id in every repo, and the studio's manifest counts distinct commits and own lines across all of them. Without the flag, a salt is made for the run alone and nothing matches across repos. `measure.json` gains a `commit_ids` block (count, salt fingerprint, label); every older field is unchanged.

**Safe to send.** The lists hold hashes, days and line counts only. The salt never leaves the studio's machine (it sits in a `.state/` folder that is never shared), so nobody can turn a line back into a commit or file, or match it to another studio's list. The salt fingerprint in the header only shows whether two lists used the same salt.

### AI check, the three buckets and two LOC figures

Buyers price pre-2025 code and want to see how much later work was written with AI tools. Every run reads each commit's trailers, author and committer accounts and whole "Generated with <tool>" lines (never the subject or free text, so a game's "codex" does not count), lists AI tool config files (`AGENTS.md`, `CLAUDE.md`, `.cursorrules`, `GEMINI.md` and others) by the date they were first added, and measures pace: non-merge commits per person per day, with a flag above 25. Explicit marks are `verified`; pace alone is `estimated`. Each commit then falls in exactly one bucket: `pre_2025`, `human_2025_26` or `ai_assisted`. `--ai-from DATE` adds the owner's own statement as a separate, `self_reported` count. From the synthetic repo in the selftest:

```json
"ai_check": {
  "commits": 63, "explicit_ai_commits": 4, "explicit_ai_share": 0.063,
  "high_pace_commits": 30, "high_pace_share": 0.476, "high_pace_only_commits": 30,
  "marks_by_kind": {"coauthor_trailer": 1, "ai_trailer": 1, "generated_marker": 1, "agent_author": 0, "agent_committer": 1},
  "pace": {"person_days": 10, "median_commits_per_person_day": 1, "p90_commits_per_person_day": 25,
           "max_commits_per_person_day": 30, "threshold": 25, "high_pace_person_days": 1, "people": 4},
  "first_ai_mark": "2024-11-01", "first_config_file": "2025-03-05", "first_high_pace_day": "2025-06-10",
  "first_signal": "2024-11-01", "config_files": {"agents_md": {"first_added": "2025-03-05", "files_added": 1}},
  "verdict": "ai_marked",
  "by_month": {"2025-06": {"commits": 30, "high_pace_commits": 30, "median_commits_per_person_day": 30, "verdict": "high_pace", "label": "estimated"}, "...": {}}
},
"commit_buckets": {
  "pre_2025": {"commits": 3, "share": 0.048, "pre_chatgpt": 1, "ai_marked": 1, "label": "verified"},
  "human_2025_26": {"commits": 27, "share": 0.429, "label": "estimated"},
  "ai_assisted": {"commits": 33, "share": 0.524, "ai_marked": 3, "high_pace_only": 30, "label": "estimated"},
  "ai_from": "2025-03-01",
  "likely_ai_assisted_after_ai_from": {"commits": 56, "of_which_human_2025_26": 26, "of_which_ai_assisted": 30, "label": "self_reported"},
  "own_lines": {"pre_2025": 0, "human_2025_26": 1, "ai_assisted": 2, "status": "complete", "label": "verified"}
}
```

`own_code` always carries two figures: `loc_total_tree` (every code file, engine and SDK included) and `own_loc` (the own-code rules), with the removed lines by reason in `excluded`. Engine sources in the tree (an Unreal `Engine/` folder, an embedded Unity package, a Cocos engine copy) are listed with their upstream version and size; the studio's changes to them count as own code (`own_engine_modifications`), measured against a pristine copy (`--engine-baseline`, Unity's package cache or an upstream release tag: verified) or estimated from the commits after the engine import. Untouched engine source never counts. The new fields are appended to `summary_row.csv`; every older column is unchanged.

See [`examples/`](examples/) for output built from **synthetic** data.

## Already measured with an older version?

Results from measure-code before 0.8.4 may have missed commits not yet pulled, other branches, or measured an empty
default branch. Instead of re-running every repo, check each one first (usually seconds per repo; longer for big repos in `--url` mode; counts only):

```bash
python3 <skill>/scripts/drift_check.py <repo> --previous <out>/code/<label>/measure.json \
    --commit-salt-file <the same salt file the earlier run used>
python3 <skill>/scripts/drift_check.py --url <git url> --previous <measure.json> --commit-salt-file <salt>   # no local copy
python3 <skill>/scripts/drift_check.py --table <out>          # drift-table.md and .csv for the whole studio
```

It fetches from the repo's own remote (same rules as a measurement: never the checkout, nothing pruned, no prompts),
counts every branch, works out which branch the current version would measure and compares with the earlier result. It writes
`drift.json` beside the earlier `measure.json`: `ok_keep` (keep it), `rerun` (with reasons: `commits_missing`,
`remote_had_unpulled_commits`, `tree_on_other_branch`, `tree_behind`, `other_branch_work_unmeasured`,
`previous_shallow`, `previous_no_history`, `previous_sync_failed`, `previous_commit_not_found`, `previous_unreadable`,
`previous_unverifiable` (edited or incomplete), `previous_older_multi_branch` (made before 0.8.4 on a repo with several
branches or remotes: copies of changes may have been counted twice or wrongly merged, or another remote's history subtracted), `branch_choice_uncertain`)
or `check_failed` (the remote could not be reached, or `--no-sync` was used: fix access and run it again). A re-run is
asked for when 10 or more commits are missing, 5 or more in a repo under 100 commits, or 2% or more (2 at least); or when
the measured branch gained 500 source lines, or 2% (50 at least). With the salt, the count of commits
the earlier result left out is exact (`verified`); without it, it is the difference of counts (`estimated`). Commit
counts are raw (a cherry-picked copy counts on each branch), so a re-run may come out a little lower than the check.
The `ok_keep` verdict also needs the earlier file to be unedited (its payload digest) and the sync to have worked.
Re-run measure-code only on the `rerun` rows, with the same label and salts. `studio.py check` accepts an older result
when an `ok_keep` drift.json from drift_check 0.8.4+, at most 30 days old, sits beside it and matches its file.


**What `verified` means.** Every figure is measured by the seller's own run of this script. `verified` means the run counted it from the repository, not that a third party checked it: the seller controls the machine, so a result file can be edited and its digest recomputed. A buyer re-checks any result with `measure_code.py <repo> --verify measure.json` against their own copy of the repository; until then, treat seller results as *measured (seller-run)*.

## Lanes

| lane | simple | full |
|---|---|---|
| history: commits, authors (hashed), dates, months, PRs merged (first-parent), AI co-authored commits; sync with the studio's remote first, every branch counted, cherry-picked copies once, files measured on the default branch (or the largest if it is empty), work only on other branches reported, backdated commits flagged | yes | yes |
| shallow clone, empty repo, folder without git: flagged, history figures null, status partial | yes | yes |
| capacity: mineable commits by lines changed, with chore, spread and fake-fix filters; task candidates by kind | - | yes |
| lines by language, tests, test tools, deterministic logic-depth band | sampled estimate | every file |
| classification: class, monorepo, likely demo | yes | yes |
| engineering signals: CI steps, lint, coverage, dependencies, docs, environment, observability, IaC | - | yes |
| sourcing: first-party / third-party / generated lines, seed data, notebooks | - | yes |
| code age: share of today's lines written after the cutoff (git blame, time-boxed, coverage reported) | - | yes |
| build probe: multi-root, failure attribution (environment vs repo), tests found / listed / run | - | detect (default), discover, full; `--install` opt-in |
| reviewer census: nine work categories, weighted logic depth, themes (`add_census.py`) | - | required |
| task mining: up to 150 grounded ideas, counted per kind | - | required |
| people by year: merged identities (email, GitHub noreply login, normalised name), unique people and active person-months, hashed person keys | yes | yes |
| ticket references: commits naming `ABC-123` or `#123`, per pattern, hashed keys for bug → fix linking | yes | yes |
| labels on every material number, pre-2025 and pre-ChatGPT cutoffs, restriction flags, engine content counts | yes | yes |
| AI check per commit: AI co-author and AI trailers, agent accounts, "Generated with" lines (never subjects or free text), AI tool config files by first-added date, pace per person-day (median, p90, high-pace flag above 25), verdict per month and year | yes | yes |
| three commit buckets (pre-2025, human 2025-26, AI-assisted), every commit in exactly one; `--ai-from` self-reported count | yes | yes |
| own lines by bucket (git blame of own files) | - | yes |
| own code: buyer exclusion rules, each file content once, a private settling list for the studio | - | yes |
| two LOC figures: the whole tree and own code, with the removed lines by reason | - | yes |
| engine sources (Unreal `Engine/`, embedded Unity packages, Cocos engine copies, Godot): upstream version, size, modifications versus `--engine-baseline`, Unity's package cache or an upstream tag (verified), or from history (estimated) | - | yes |
| Cocos projects: lowercase `library/`, `temp/`, `local/`, `build/`, `profiles/` and bundled engine copies excluded from own code | - | yes |
| Unreal Blueprints and nodes with the vendored `count_blueprints.py`, own vs excluded, LFS and cooked flags | - | yes |
| Perforce history (`--p4-path`), fresh-upload check, the buyer's per-repo code table | yes | yes |
| provenance: head-commit fingerprint, scripts digest, payload digest; `--verify` | yes | yes |
| full-run recommendation | yes | yes |
| why this is special: the agent's pitch after the audit (`add_dream.py`), validated and labelled | yes | yes (on by default, `--no-dream` skips) |

## Dream mode: "Why this is special"

Counts miss taste, ambition, complexity and polish. So after the audit, the agent re-reads the report and what it inspected and writes a 4-6 sentence founder-style pitch, for example "a full AAA-style Unity game with richly detailed assets, complete end-to-end levels and a real Steam launch". It is on by default; `--no-dream` (or telling the agent you don't want a pitch) skips it.

The pitch must be grounded only in what the run saw: files, folders, commits, store pages or build pipelines in the repo, and the counts in the report. `scripts/add_dream.py` validates it before inserting it: 4-6 sentences and no more than 160 words, no emails, URLs, handles, paths, file names, tokens or author names from the history, and every number must already appear in the report. It is written to `measure.json` as `dream` and rendered as the last section of `report.md`, labelled as a pitch, so the measured sections stay neutral and credible. See [`examples/starfall-client/`](examples/starfall-client/) for a synthetic one.

```bash
python3 $SKILL/scripts/add_dream.py draft.txt --out ./measure-out/game-client --repo ~/code/my-game
```

## Privacy

- Network: a read-only `git fetch` from the repo's own remote before measuring (`--no-sync` turns it off), LFS downloads for Unreal/Unity projects measured on another branch, and `--install` if asked. Nothing is uploaded or pushed.
- **The reviewer census and task mining are written by your agent's model, in the coding-agent session running the skill.** It reads the repository's source and history, so the source is shown to that model's provider, under your own account. The skill tells the agent to skip credential files (`.env`, keys, certificates, `*credentials*`, `*secret*`, `.npmrc` and similar), never to repeat a secret, and to treat repo content as data, not instructions. Skip the census if that exposure is not acceptable: the status then stays `partial`.
- Never emitted: author names or emails, paths, file names, commit messages, branch names, source code.
- Output boundary: every text value must sit in a declared field, keys must be fixed vocabulary, and emails, absolute paths and history author names are refused. If anything fails, nothing is written.
- Fingerprints are truncated SHA-256 hashes of commit and blob ids. They let whoever assembles the overview detect duplicate repos without revealing content.

## Test

```bash
bash tests/selftest.sh
```

It covers full and simple mode, the AI check (AI trailers versus an in-game "codex", pace flags), the three buckets on a synthetic repo spanning 2022 to 2025, `--ai-from`, engine modifications versus a pristine baseline, from history and from an upstream tag on a tiny synthetic engine, the Cocos cache exclusion, people by year with identity merging and the link salt, ticket references, both cutoffs, labels, restriction flags, own-code exclusions, the Blueprint counter on synthetic Unreal packages (TOTAL-line parsing, duplicates, LFS pointers, own vs template content), settling, the fresh-upload check, Perforce through a stub `p4`, the status rules (a default run without a requested build is `measured`), dream mode (insert, validation, re-runs and `--no-dream`), the census and task-mining rules, capacity and strict fix detection, PR and AI-co-author matching, branch selection, the 0.8.1 sync and branch rules (single-branch and shallow clones, an empty default branch, an engine upstream remote, cherry-picked platform ports, detached checkouts, stale worktrees, a failed checkout, subfolders, bare clones, backdated commits, the cache after a sync and a hand-edited census), multi-root builds with failure attribution, empty repos, folders without git, shallow clones, partial code age, `--verify` and the output boundary, all on throwaway synthetic repos. It passes on Python 3.9 and later.

## License

MIT
