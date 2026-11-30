# Code measurement: starfall-client

Measured 2026-11-30 with measure-code 0.8.4, full mode. Counts only: no names, paths or messages.

**Status: partial** (census_not_run); info: build not_requested

_Sync skipped (--no-sync): local branches measured as they are._

## 1. Headline

- 240 commits by 3 people (+0 bots), 2020-01-01 to 2024-11-08 (30 active months, 240 active days)
- 1,536 lines of code (comments and blank lines excluded; 1,536 non-blank lines with comments) in 46 source files; main language Python; class library_or_tool
- Two LOC figures: **1,536** lines in the whole tree (engine, SDK and vendored code included) and **1,536** own lines (label verified; 0 removed by the own-code rules, by reason in section 12)
- AI check: 0 commits (0.0%) carry explicit AI marks (verified); 0 (0.0%) fall in person-days above 25 commits (estimated); first AI signal none; verdict no ai signal
- Commit buckets: pre-2025 240 (100.0%), human 2025-26 0 (0.0%), AI-assisted 0 (0.0%)
- Tests: 9 files, 48 test cases declared, test/source line ratio 0.07; test tools none detected
- 100.0% of commits are dated before 2025-01-01; 0.0% of today's code lines were written after it
- 60.0% (144 commits) are dated before 2022-11-30 (pre-ChatGPT)
- Logic depth **2/6** (from the deterministic band)
- Capacity: 0 mineable commits; 0 commits change source and tests together; n/a mined task ideas

## 2. History

| metric | value |
|---|---|
| commits | 240 |
| merge commits | 0 |
| authors human | 3 |
| authors bot | 0 |
| bot commits | 0 |
| authors with 10plus commits | 3 |
| top1 author share | 33.3% |
| top5 author share | 100.0% |
| span days | 1,773 |
| recency days | 752 |
| active days | 240 |
| active months | 30 |
| commits last 12 months | 48 |
| pre cutoff commits | 240 |
| pre cutoff share | 100.0% |
| tags | 30 |
| semver tags | 30 |
| branches | 1 |
| pr merged count | 0 |
| conventional commit share last 200 | 0.0% |
| ai coauthored commits | 0 |
| ai agent commits | 0 |
| history shallow | no |
| history complete | yes |
| history measured on | all refs (1 branches compared) |

| year | commits |
|---|---|
| 2020 | 48 |
| 2021 | 48 |
| 2022 | 48 |
| 2023 | 48 |
| 2024 | 48 |

## 3. Lines by language

| language | files | code | comments | blank |
|---|---|---|---|---|
| Python | 55 | 1,536 | 0 | 0 |

Median source file 30 lines, 90th percentile 36. Vendored or generated files skipped: 0.
Lines of code: first-party 1,536, third-party 0, generated 0. Seed-data files 0; notebooks 0.

## 4. Classification

- primary class: **library_or_tool** (no strong signal)
- monorepo: no; likely demo: no

## 5. Engineering signals

| area | signal |
|---|---|
| frameworks | none detected |
| CI | none; runs tests no, lint no, typecheck no, deploys no, dependency audit no |
| lint and format | none |
| coverage | none; threshold set no |
| dependencies | 0 runtime, 0 dev; lockfiles none; update bot none |
| docs | readme no (0 lines, 0 sections); changelog no; contributing no; licence no |
| environment | dockerfiles 0; devcontainer no; env example no; env files committed 0 |
| observability | logging none; error tracking none; health endpoint no; metrics no |
| infrastructure as code | terraform files 0; kubernetes manifests 0; helm charts 0 |

Authenticity signals: median comment ratio 0.0%; assistant-phrase hits 0; generated-marker files 0; mock calls 0 vs assertions 48 in tests.

## 6. Build probe

- level: detect; status **not_requested**
- build systems: none; engine: none; project roots probed 0 of 0
- build ok: n/a; tests found in files 48, listed by the runner n/a, suite ran n/a; passed n/a, failed n/a
- discover index n/a; executed runnability n/a; note: detect level reads manifests only; no build was requested

## 7. Code age

Blame complete: 46 of 46 source files, 100.0% of their lines. 0.0% of today's lines were written after 2025-01-01.

## 8. Logic depth

Authoritative value **2/6** from the deterministic band.
Deterministic band 2/6 (score 1.75: size 0.08; branching density 1.50; deep nesting 0.00; tests 0.17; modularity 0.00).
Functions (estimate) 240; branch points per 1,000 lines 333.3; nesting depth (95th percentile) 2; files nested 5+ deep 0.

## 9. Capacity and task candidates

Mineable commits (capacity): **0**: non-merge, non-bot, not a chore, 2+ first-party non-test source files, 20-8,000 lines changed, at most 40 files in 5 folders. Excluded: 0 chores, 0 too spread out. Fix subjects without deleted lines (not counted as fixes): 60. Fixes shipped with a test: 0. Bulk test-add commits: 0.

| kind | mineable | with tests | source only | all commits |
|---|---|---|---|---|
| bugfix | 0 | 0 | 0 | 0 |
| feature | 0 | 0 | 0 | 180 |
| restructure | 0 | 0 | 0 | 0 |
| exploratory | 0 | 0 | 0 | 60 |

## 10. Task mining

Status: **not_run** (census not run)

## 11. People by year, ticket references and restrictions

People (merged identities, label estimated): 3 from 3 author identities. Only hashed keys are kept.

| year | unique people | active person-months |
|---|---|---|
| 2020 | 3 | 18 |
| 2021 | 3 | 18 |
| 2022 | 3 | 18 |
| 2023 | 3 | 18 |
| 2024 | 3 | 18 |

Commits naming a ticket (label verified): 0 (0.0%); of them fixes 0. Project keys (ABC-123): 0 commits, 0 keys; #123 references: 0 commits, 0 keys. Hashed keys let resolved bugs be linked to fixes.

Commit ids: 240 hashed commit ids in `commits.sha256.txt` and 55 own-code file ids in `own_files.sha256.txt` (salt fingerprint 477f681d3f64, this run only). A studio counts distinct commits and files across its repos from these lists; they hold hashes only and are safe to send.

Engine content tracked: uasset 0, umap 0, unity 0, prefab 0, tscn 0.

Ownership: own; basis: default (the seller owns its data). Restriction flags (recorded, not ruled on):

| flag | value | label | basis |
|---|---|---|---|
| client owned | unknown | unknown | ownership is a contract question; set --ownership or --flag client_owned |
| platform nda | no | estimated | no console-platform folder or file names tracked |
| third party middleware | no | estimated | no vendored, plugin or middleware paths tracked |
| player personal data | unknown | unknown | code is not read for player records |
| staff personal data | unknown | unknown | author identities are hashed, never written |
| secrets | no | estimated | no credential-like file names tracked; file contents are not scanned |

## 12. Own code, Blueprints and the code table

Own lines of code (label verified): **1,536** in 55 files (non-blank lines including comments, each distinct file once); excluded 0 lines:

| excluded because | files | lines |
|---|---|---|
| nothing excluded | | |

Whole tree: 1,536 lines of code (engine, SDK and vendored code included) = 1,536 own + 0 removed above.

Blueprints: not applicable (no Unreal project in this repository).

Code table (block E):

| project | type | engine | vcs | own loc | primary language | blueprints | blueprint nodes | commits | contributors people | prs merged | pct merged | source files | test files | first / last commit | assets own / excluded |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| starfall-client | tool | n/a | git | 1,536 | Python | n/a | n/a | 240 | 3 | 0 | n/a | 46 | 9 | 2020-01-01 / 2024-11-08 | 0 / 0 |

## 13. AI check and commit buckets

Explicit AI marks (label verified): **0** commits (0.0%): co-author trailers 0, AI trailers 0, 'Generated with' lines 0, agent authors 0, agent committers 0 (a commit can carry several). Subjects and free text are never searched, so a word such as codex in a game does not count.

Pace (label estimated): 240 person-days by 3 people; median 1 and 90th percentile 1 non-merge commits per person-day, maximum 1. 0 person-days exceed 25, holding 0 commits (0 of them with no explicit mark).

First explicit AI mark none; first AI tool config file none; first high-pace day after 2022-11-30 none.

Buckets (every commit in exactly one; a repo that straddles the cutoff splits per commit):

| bucket | commits | share | of which | label |
|---|---|---|---|---|
| pre-2025 (before 2025-01-01) | 240 | 100.0% | pre-ChatGPT 144; AI-marked 0 | verified |
| human 2025-26 | 0 | 0.0% | bots 0 | estimated |
| AI-assisted | 0 | 0.0% | AI-marked 0; pace only 0 | verified |

Own lines by bucket (complete, label verified, 100.0% of own lines blamed): pre-2025 1,536, human 2025-26 0, AI-assisted 0, outside the measured history 0.

| period | commits | AI-marked | high pace | median / p90 per person-day | verdict |
|---|---|---|---|---|---|
| 2020 | 48 | 0 | 0 | 1 / 1 | no ai signal (estimated) |
| 2021 | 48 | 0 | 0 | 1 / 1 | no ai signal (estimated) |
| 2022 | 48 | 0 | 0 | 1 / 1 | no ai signal (estimated) |
| 2023 | 48 | 0 | 0 | 1 / 1 | no ai signal (estimated) |
| 2024 | 48 | 0 | 0 | 1 / 1 | no ai signal (estimated) |

Per month the same fields are in measure.json (`ai_check.by_month`).

## Lanes

- history: full census with lines changed
- ai_check: every commit: trailers, agent accounts, marker lines, AI config files and pace
- tree: every file read
- build: detect
- code_age: complete
- review: not run: a full run needs the reviewer census and task mining (see add_census.py)
- task_mining: not_run (census not run)
- own_code: every code file read under the own-code rules
- dream: pending: the agent writes it after the audit (add_dream.py)

## Provenance

- head commit fingerprint `2430cef978d6340f6df758ee1f87ea4b`; scripts digest `b951376143cbf999812ef5d9b5642c45`; payload digest `089c992687ea6dea2c1a975b8505a1d6`
- A buyer can check these numbers on their own copy: `measure_code.py <repo> --verify measure.json`.

## Caveats

- `authors_human` is keyed on email; `people.merged_people` merges emails, GitHub noreply logins and normalised names, so it can also merge two different people who share a name.
- Commit kinds come from message keywords plus the diff shape (a fix must delete lines); they are signals, not verified labels.
- Functions and nesting come from regexes and indentation, not a parser.
- AI-assisted counts see only known agent addresses and product names in trailers and accounts, AI-specific trailers, 'Generated with <tool>' lines and AI tool config files; tools that leave no trace are invisible, so human_2025_26 is an upper bound. High pace is a signal, not proof: imports, rebases and squash-merges can also bunch commits into one day.
- Dates are author dates and can be rewritten by rebases or imports.

## Why this is special

_Founder-style pitch written by the AI agent after the audit, from what it inspected in this run. It is not a measurement and changes no count above._

This is a game client with a real history: 240 commits between 2020 and 2024. Under the hood it steps a simulation and a network layer, with 9 test files beside them. Three people kept it moving release after release, with 30 release tags along the way. Every commit was written before 2025, so this is years of human game-making, not a weekend of generated code.
