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
