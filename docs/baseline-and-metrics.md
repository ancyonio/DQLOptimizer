# Baseline and measurement method

A performance programme with no baseline cannot demonstrate value, and one with a bad baseline
demonstrates the wrong value. This document defines how the DQL Copilot Optimizer measures.

---

## Principle: total cost, not duration

Rank by **total cost = mean duration × executions**.

The 40-second nightly report matters less than the 180 ms query that runs two million times a day.
Every ranking this capability produces shows both components, so the ordering is inspectable rather
than asserted.

---

## Phase 0 — establishing the baseline

### Sources

| Source | Gives you | Notes |
|---|---|---|
| Oracle AWR (`DBA_HIST_SQLSTAT`) | Executions, elapsed, CPU, buffer gets per SQL id | Licensing: AWR requires Diagnostics Pack. Statspack is the fallback |
| SQL Server Query Store | Executions, duration, logical reads, plan history, regressed plans | The best source for "what got slower and when" |
| Content Server / DFC tracing | DQL-level timings with the originating statement | The only source that ties SQL back to DQL directly |
| Application APM | End-user latency, which is what actually matters | Correlate rather than substitute |

### The mapping problem

AWR and Query Store record **SQL**, not DQL. Mapping back is the hard part of Phase 0. Three
approaches, in order of reliability:

1. **DFC/Content Server tracing** during a representative window — gives the DQL directly.
2. **Structural fingerprinting** — normalize the generated SQL for candidate DQL statements
   (via `dql_generated_sql`) and match against the recorded SQL.
3. **Manual attribution** by the guild for the top N. Slow, but for the top 20 it is tractable and it
   builds the shared vocabulary the programme needs anyway.

Record which method attributed each entry. An unattributed slow query is a finding in itself — it
usually means DQL is being generated somewhere nobody has inventoried.

### Baseline record

For each of the top 100 statements:

| Field | Notes |
|---|---|
| Statement (normalized) | Literals stripped |
| DQL (where attributed) | Plus the attribution method |
| Executions in window | |
| Mean / p95 / max duration | p95 is the number to quote |
| Total cost | mean × executions |
| Call site | File and line, D2 artefact, or job name |
| Identity | Superuser or regular user — this changes everything |
| Rows returned | Typical and worst case |
| Business surface | Which screen, report or job |

---

## Measurement discipline

These rules are enforced in `dql-benchmark-runner.agent.md` and the generated harnesses.

| Rule | Why |
|---|---|
| **Equivalence before timing** | A faster query returning a different result set is a defect. Never report timings for a rewrite that has not passed equivalence |
| **Non-production only** | The `production: true` interlock is enforced in the MCP server, not by prompt |
| **Realistic identity** | Default to a non-superuser account. Superuser sessions bypass the security views |
| **Cold and warm reported separately** | They answer different questions; averaging them answers neither |
| **Median of warm runs, plus spread** | Means are dominated by outliers on shared infrastructure |
| **≥5 warm runs** | One run is an anecdote |
| **Representative parameter set** | A single parameter value hides skew and parameter sniffing entirely |
| **Inconclusive if spread >20%** | A noisy number presented as a finding is worse than no number |
| **Never report best-case** | It is the number least likely to reproduce |
| **Provenance on every result** | Repository, CS version, RDBMS, identity, timestamp, row counts, both statements |

### Non-production caveat

Non-production repositories usually hold less data, differently skewed. A rewrite that helps there
will usually help in production, but **the magnitude will not transfer**. Every result states this
limitation. Where the magnitude matters to a decision, confirm against production metrics after
release rather than extrapolating.

---

## Evidence tagging

Every performance claim carries exactly one tag:

| Tag | Means |
|---|---|
| `[MEASURED]` | Obtained from `dql_measure` or a production metric the user supplied. Includes provenance |
| `[PLAN-DERIVED]` | Inferred from an execution plan — access path, cardinality, join method. Directionally sound, magnitude uncertain |
| `[HEURISTIC]` | From the rule catalogue and structural analysis alone. No measurement, no plan |

**An honest `[HEURISTIC]` is worth more than an invented percentage.** The credibility of the entire
capability depends on developers being able to trust the tag, so a single fabricated number is
disproportionately expensive.

---

## Structural before/after metrics

`dql_measure` answers "is it faster", and it needs a repository. `tools/dql_metrics.py` answers a
different and strictly weaker question — **"is the statement structurally simpler, and what did that
cost in semantics"** — and needs nothing at all. It is the only form of before/after evidence
available with no MCP grounding, which makes it the right artefact for Phase 1.

```bash
python tools/dql_metrics.py --before samples/before/x.dql --after samples/after/x.dql
python tools/dql_metrics.py --explain        # the formula and the justification for every weight
```

```
Metric                                        Before       After
----------------------------------------------------------------
Nested subqueries (max depth)                      3           1
OR predicates                                      5           2
Correlated subqueries                              1           0
ANY (repeating-attribute) predicates               2           1
Non-sargable predicates                            2           0
Unbounded statements                               1           0
----------------------------------------------------------------
Estimated complexity                          8.3/10      2.5/10
  (raw score / ceiling)                        10/12        3/12
Potential filtering early                        LOW        HIGH
Semantic risk                                      -        HIGH
```

### Every number is a count, and the tag is fixed

Each metric counts a construct present in the statement text. Nothing is measured, inferred from a
plan, or estimated from data volume, so **no output of this tool may ever be reported as `[MEASURED]`
or `[PLAN-DERIVED]`.** It is `[HEURISTIC]` by construction — the JSON output hard-codes
`"evidence_tag": "HEURISTIC"` so a downstream consumer cannot mislabel it either.

### Why the formula is published

A composite score whose formula is not published reads as calibrated when it is not. So:

- The weights and their justifications live in `COMPLEXITY_WEIGHTS` and print with `--explain`. Each
  weight is argued from what the construct costs in the *generated SQL* — subquery depth is weighted 3
  because each level is a separately materialized set re-entered through the security views, not
  because 3 felt right.
- `COMPLEXITY_CEILING` is the raw score mapping to 10.0, calibrated so the worst statement in
  `samples/before/` sits near the top of the scale. `tests/test_dql_metrics.py` asserts the corpus
  maximum stays in the 7.0–10.0 band, so the constant cannot silently drift out of calibration as the
  corpus grows. A ceiling picked for roundness parks every real statement in the bottom third, which
  is worse than no score.
- The JSON output ships the weights and the ceiling, so a consumer can recompute the score and check it.

**It is a comparison aid for one statement against its own rewrite.** It is not a cross-statement cost
model: a 6.0 in one part of the estate and a 6.0 in another are not comparable, and neither predicts
duration. Ranking work is still `total cost = mean duration × executions`.

### Semantic risk is derived, not judged

The risk grade is the highest risk among the rules the rewrite **resolved**, read from a table that
projects the semantic deltas already documented in `docs/dql-antipatterns.md`. Resolving DQL-004 grades
`HIGH` because the catalogue records that `i_latest_flag` is not a symbolic label; resolving DQL-001
grades `LOW` because a projection change cannot alter which rows return.

Two things this deliberately does not do:

- **A rewrite that resolves nothing grades `NONE`, which is not the same as "safe".** It means no
  *derived* risk — the rewrite may still be wrong in a way no rule models.
- The grade never substitutes for `dql_result_checksum`. It tells you how hard to look, not what you
  found.

The tool also reports **rules the rewrite introduced**, which is the signal that matters most: an
"optimization" that adds a finding is a regression, and this is the cheapest place to catch it.

### Reading a metric that moves the wrong way

Not every increase is bad, and the tool does not pretend otherwise. Correlating an `EXISTS` on
`r_object_id` — the correct fix for DQL-035 — *raises* the correlated-subquery count by one while
making the statement better. Read the counts as a description of what changed, then decide; the
complexity score is the summary, not the verdict.

---

## Programme metrics

Reported monthly to the sponsor; reviewed quarterly by the guild.

| Metric | Target | Source |
|---|---|---|
| Mean execution time, remediated population | −40% to −70% | `dql_measure` / AWR / Query Store |
| p95, top-50 production queries | −50% | AWR / Query Store |
| Blocker anti-patterns merged per month | 0 | CI lint reports |
| New DQL passing lint first time | >85% | CI lint reports |
| Mean time to diagnose a query incident | −60% | Incident tickets |
| `/dql-optimize` invocations per developer per week | ≥3 | Copilot usage telemetry |
| Suggestion acceptance rate | >70% | Guild feedback log |
| Semantic-equivalence failures reaching production | 0 | Incident and release records |

The last one is the only target with no tolerance. Everything else is a performance goal; that one
is a correctness guarantee, and it is what earns the capability permission to touch production code.

---

## The calibration corpus

`samples/` holds ≥50 real statements, each with: the original, the expert-approved optimization, the
measured improvement, and the rule IDs that should fire.

It serves three purposes:

1. **Linter regression** — `tests/test_dql_lint.py` asserts the expected rules still fire. A
   `rules.yaml` edit that silently breaks detection fails CI.
2. **Prompt and instruction evaluation** — before releasing a change to instructions, prompts or
   agents, run it against the corpus and compare against the expert answers.
3. **Stakeholder evidence** — a concrete, defensible accuracy figure instead of an impression.

**Building it is a Phase 0 deliverable, not an afterthought.** It is the difference between a
capability that improves over time and one that merely exists.

### Adding an entry

1. `samples/before/<name>.dql` — the original, with a comment header recording observed timing,
   frequency and expected rule IDs.
2. `samples/after/<name>.dql` — the expert-approved optimization, with the semantic delta stated.
3. A test case in `tests/test_dql_lint.py` if the entry exercises a rule not already covered.
4. The measurement record, with provenance.

The `after` corpus must lint clean. Where a finding is legitimately accepted, use a
`dql-lint:disable` with a reason — that documents the judgement rather than hiding it, and the
suppression itself becomes part of the teaching material.
