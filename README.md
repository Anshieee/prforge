# prforge

Daily pull-request automation. Opens one real, tested fix per repository across
a pool of projects that provably merge outside contributions, and reports the
numbers instead of asking anyone to review individual PRs.

Analytics page: `http://ansh-a1-homelab.tail3f4cbb.ts.net:4444` (Tailscale only).

## What it does, and where each piece lives

| Requirement | Where | How |
| --- | --- | --- |
| Dynamic pool of 100+ repos that merge outside PRs | `prforge/pool.py` | Discovers repos from merged-PR search results, keeps only those whose merges include outside authors, re-scores daily, drops repos that stop merging or that close our PRs unmerged |
| 50 PRs a day, one per repo, never twice in a day | `prforge/daily.py` | Hard target, `used_today` guard, 21-day per-repo cooldown, no padding: a candidate that fails the gate is dropped and counted |
| Analytics page | `prforge/analytics.py` | Static HTML + `stats.json`, served on the tailnet, rebuilt every 15 minutes |
| Weekly digest | `prforge/digest.py` | Markdown with numbers, drop reasons and blockers; written to `data/digest/` and shown at `/digest.md` |
| Auto-handle change requests, get back to green | `prforge/monitor.py` | Polls every 30 min: reviewer `CHANGES_REQUESTED` or red checks trigger a follow-up commit (max 2 rounds), never a force push |
| Delete branches after merge | `prforge/monitor.py` | Deletes the fork branch on merge; upstream branches are the upstream repo's own setting |
| Model calls on OpenCode Go | `prforge/model.py` | OpenAI-compatible client for `opencode.ai/zen/go/v1`; model id and base URL are config |
| Code and tests readable | this repo | Every stage is a module with tests under `tests/` |

## The gate (why 50 a day does not waste a maintainer's time)

A candidate becomes a PR only if every step passes:

1. **Policy** - `prforge/policy.py` reads CONTRIBUTING/README/AI policy files. A repo that bans AI-assisted contributions is dropped. A repo whose rules require claiming or asking permission first is dropped too, because prforge never comments to claim. Unclear AI rules fail closed.
2. **Issue** - open, unassigned, no linked PR, no competing claim comment, not a design/RFC discussion.
3. **Baseline tests** - the repo's own suite is run on the clean tree in a throwaway virtualenv. If it is already red, or no runner can be found, the candidate is dropped.
4. **Patch** - the model must return a unified diff that applies cleanly, touches at most 8 files and 400 lines, and does not touch CI workflows, lockfiles or licences.
5. **Patched tests** - the same suite must pass on the patched tree. Only then does a PR open, with the test evidence in the body.

Every failure is recorded with its stage and reason, so the drop rate and the
reasons are visible on the page rather than hidden.

## Languages and toolchains

A repo only enters the pool if its test runner actually exists on the host -
`verify.supported_languages()` is the single source of truth, so installing a
toolchain widens the pool on the next refresh with no code change.

- Python and JavaScript/TypeScript: always.
- Go: when `go` is on the box (`go test ./...`, module cache inside the attempt directory).
- Rust: when `cargo` is on the box (`cargo test`, `CARGO_TARGET_DIR` and `CARGO_HOME` inside the attempt directory).
- Anything else (Java, C#, PHP, Ruby, C++): out of scope, dropped as `language:<x>`.

## Disk discipline

The box this runs on is shared. Every candidate gets its own directory,
`~/prforge/work/candidates/<run>-<owner>__<repo>`, holding the clone, the
throwaway virtualenv or node_modules, and the compiler caches
(`GOCACHE`, `GOMODCACHE`, `CARGO_TARGET_DIR`, `CARGO_HOME`). That directory is
removed in a `finally` block the moment the candidate is decided - opened or
dropped - and any peak over 200 MB is logged. Leftovers from a crashed run are
cleared at the start of the next run. Nothing is written outside `~/prforge`.

## Staged rollout

The gate has never opened a real PR, so the first unblocked run is capped at
`FIRST_BATCH_SIZE` (5) regardless of the 50/day target. The batch is recorded
(`kv.staged_batch`) and surfaced on the page. `python3 -m prforge.cli promote`
lifts the cap once that batch has been reviewed and the five PRs checked for
their test evidence, the policy screen holding, and a diff a maintainer would
accept. `prforge.cli rollout` shows where it stands. This is deliberate: fifty
bad PRs into fifty inboxes in one morning cannot be undone.

## Hard constraints

- No PR to a repo whose AI-contribution policy forbids it.
- No claim comments anywhere, ever; repos that require permission first are skipped.
- Nothing in his own private repos; his own repos are excluded from the pool.
- No force pushes (`gitutil.push` refuses the flag).
- Branches are `prforge/<issue>-<slug>` on a fork, deleted on merge.

## Running it

```
python3 -m prforge.cli init           # create the database
python3 -m prforge.cli doctor         # config, GitHub identity, model reachability
python3 -m prforge.cli pool-refresh   # rebuild the pool
python3 -m prforge.cli daily --dry-run  # exercise the loop without opening PRs
python3 -m prforge.cli daily          # the real thing
python3 -m prforge.cli monitor        # update PR state, auto-fix
python3 -m prforge.cli analytics      # rebuild the page
python3 -m prforge.cli digest         # weekly digest
python3 -m prforge.cli serve          # the page on the tailnet
```

Timers in `ops/`: pool refresh 02:00 IST, daily run 03:00 IST, monitor every
30 minutes, analytics every 15 minutes, digest with the analytics pass on
Monday mornings. `ops/install.sh` installs them.

## Tests

```
python3 -m unittest discover -s tests -t .
```

40 tests covering the policy screen, the issue filters, the diff guard, the
baseline/patched test runner, the pool maths and the analytics page.
