# prforge architecture

```
                      +-------------------------------+
  GitHub search  -->  |  pool.py  (discovery + health)|  --> repos (sqlite)
  (merged PRs)        +-------------------------------+
                                    |
                                    v
                      +-------------------------------+
  daily timer  ---->  |  daily.py  (the loop)         |
                      |   1 policy.py   gate          |
                      |   2 issues.py   gate          |
                      |   3 verify.py   baseline gate |
                      |   4 fixgen.py   diff gate     |
                      |   5 verify.py   patched gate  |
                      |   6 publish.py  fork+PR       |
                      +-------------------------------+
                                    |
                                    v
                      +-------------------------------+
  monitor timer ----> |  monitor.py  merges/closes/CI |
                      |   reviews -> auto-fix commit  |
                      +-------------------------------+
                                    |
                                    v
                      +-------------------------------+
                      |  analytics.py / digest.py     | --> tailnet page :4444
                      +-------------------------------+
```

## Data model (sqlite, `data/prforge.db`)

- `repos` - the pool. `status` is `active` or `dropped`, with `drop_reason`. Health columns: `outside_merged`, `total_merged`, `outside_rate`, `open_good_issues`, `has_ci`, `score`, plus per-repo PR counters.
- `issues` - candidates seen, with verdicts, so the same issue is not re-attempted blindly.
- `runs` - one row per daily/pool/monitor run with target, opened, dropped and status.
- `attempts` - the ledger. One row per (repo, issue, stage, outcome, reason). This is what makes the drop rate and its reasons honest.
- `prs` - one row per PR: state, CI, review, fix rounds, stuck days.
- `events` - a human-readable trail.

## Pool rules

Discovery asks GitHub for merged PRs in the last 10 days and keeps the repos
where the author association was `CONTRIBUTOR`, `FIRST_TIME_CONTRIBUTOR` or
`NONE` - i.e. people who are not members of the project. A repo needs at least
two such merges to be considered, then:

- rejected: archived, fork, own repos, language outside Python/JS/TS, fewer than 30 stars, AI policy not `ok`, claim-required rules, no outside merges;
- dropped later: nothing found in a refresh for 45 days (`stale_no_recent_merges`), a policy change caught at PR time, or three of our PRs closed without review;
- score: 40 x outside merge rate + 8 x outside merges (capped) + 2 x free issues + 5 for CI, with a penalty for very large repos (slow CI, pickier review).

## Why the daily loop drops so much

The gate is deliberately expensive. On a cold pool most candidates fail at
`no_test_runner_detected` (a repo with no runnable suite cannot be verified) or
`baseline_tests_failed` (dependencies that will not install). Those are the two
signals that tell us which repos to stop trying, and they are recorded per
repo so the pool can learn from them.

## Failure handling

- One repo failing never stops the run (`daily.py` catches per attempt).
- `ModelUnavailable` (plan lapsed, auth, quota) stops the run and marks it
  `blocked` with the reason, which surfaces on the page and in the digest.
- Each candidate works in `work/candidates/<run>-<owner>__<repo>` (clone, venv,
  node_modules, Go/Rust caches) and the directory is removed in a `finally`
  block whether the candidate opened or dropped. Peak size is logged above 200 MB.
- `data/clones` is only used by the monitor for follow-up commits on an open PR.
- Nothing on the host outside `~/prforge` is written.
