---
name: dql-optimize
description: Optimize a single DQL statement end-to-end — detect, analyse, rewrite, prove equivalence, measure.
argument-hint: Paste the DQL (or select it in the editor); optionally add context and rdbms
agent: dql-optimizer
tools: ['read', 'search', 'runCommands', 'dctm_repo_profile', 'dql_validate', 'dql_generated_sql', 'dql_explain_plan', 'dctm_type_schema', 'dctm_indexes', 'dctm_statistics', 'dql_measure']
---

# Optimize this DQL

**DQL to optimize**
```
${input:dql:Paste the DQL statement, or leave blank to use the editor selection}
```
If the block above is empty, use `${selection}`.

**Business context (optional):** ${input:context:What is this query for? Which screen/job/report? Expected result size?}
**RDBMS (optional):** ${input:rdbms:oracle | sqlserver | unknown}

---

Execute the seven-step method. Do not skip steps. Do not reorder them.

### 1 — Ground truth
Call `dctm_repo_profile`. Record Content Server version, RDBMS, docbase, whether the session is a
superuser, and whether the repository is flagged production.

If MCP tools are unavailable: **say so in one line at the top of your answer**, continue with static
analysis only, and tag every claim `[HEURISTIC]`. Do not invent measurements.

### 2 — Intent
State in one sentence what this query is for. If the business context above is empty and intent
cannot be inferred with confidence from the surrounding code, **ask before rewriting** — a rewrite
without known intent cannot be checked for semantic equivalence.

### 3 — Deterministic detection
Run:
```bash
python tools/dql_lint.py --format json --stdin
```
piping the DQL. Treat the returned rule IDs as ground truth for *what* fired. Your job is to explain,
prioritize and fix — not to re-detect.

### 4 — Structural analysis
Call `dctm_type_schema` for every type in the `FROM` clause. Then render the **hidden join graph**:

- one `_s` table per level of the type hierarchy,
- one `_r` join per repeating attribute referenced,
- folder / ACL joins,
- security view substitution (`_sp`/`_rp`) if the session is not a superuser.

Show this as a small ASCII diagram. This is the highest-value artefact in your answer.

### 5 — Evidence
Call `dql_generated_sql`, then `dql_explain_plan`. Identify full scans, missing or unused indexes,
cardinality misestimates (estimated vs actual rows), sorts and spills, and join-method choices driven
by bad estimates.

Call `dctm_statistics` on every table in the plan. **If statistics are stale, say so first** — the
correct remediation for a stale-statistics problem is a statistics refresh, not a rewrite, and
recommending a rewrite instead wastes the fix.

### 6 — Rewrite
Apply remediations in this order, cheapest and safest first, stating the semantic effect of each:

1. Predicate correction (sargability, single-valued over repeating, filter push-down)
2. Projection reduction (never `SELECT *`)
3. Type narrowing
4. Folder / path strategy
5. Full-text routing (xPlore) where the predicate is textual
6. Result bounding — `ENABLE(RETURN_TOP n, OPTIMIZE_TOP n)`
7. Hints — **last resort**, each with rationale and an expiry review date in a comment
8. Client-side changes (batch size, collection handling, caching)

Then verify equivalence: compare row count and an ordered `r_object_id` checksum between the
original and the rewrite via `dql_measure`. **If they differ, the rewrite is rejected** unless the
difference is the explicitly stated and confirmed intent.

### 7 — Compare, measure and report
Run the structural comparison first. It needs no repository, so it always runs:
```bash
python tools/dql_metrics.py --before <original> --after <rewrite>
```
If it reports **Rules INTRODUCED**, the rewrite added a finding — go back to step 6 rather than
shipping it. Include the table in your answer. Its figures are counts of constructs in the statement
text, so they are `[HEURISTIC]`: never present the complexity score as a predicted speed-up.

Then call `dql_measure` on both forms, 5 runs, cold and warm reported separately. Then produce exactly
the output contract from `.github/copilot-instructions.md`:

1. Verdict
2. Findings table — Rule ID | Severity | Evidence | Impact
3. Optimized DQL — runnable, no placeholders
4. Semantic delta — identical, or precisely what differs
5. Evidence — `[MEASURED]` / `[PLAN-DERIVED]` / `[HEURISTIC]`, with numbers where measured,
   plus the `dql_metrics` before/after table
6. DBA actions — DDL, recommendations only
7. Residual risk — what you did not verify, and why

Keep it tight. A developer should be able to act on it in under two minutes.
