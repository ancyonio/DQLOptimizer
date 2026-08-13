---
name: dql-plan-reading
description: Translate an Oracle or SQL Server execution plan for Documentum-generated SQL back into DQL-level cause and effect, and distinguish a query problem from a statistics problem. Use when a plan, EXPLAIN PLAN output, showplan XML or AWR/Query Store extract is available or requested, when asked why a query got slower, or when preparing an index or statistics recommendation for a DBA.
argument-hint: A plan, generated SQL, or the DQL to explain
---

# Reading a Documentum plan

A plan is evidence about *generated* SQL. Your job is to carry each symptom back to the DQL that
caused it, because the DQL is the only thing the developer can change.

## Establish the vendor first

Call `dctm_repo_profile` and read `rdbms`.

- **`"oracle"`** → apply
  [`dql-oracle.instructions.md`](../../instructions/dql-oracle.instructions.md) for the hint
  translation table, the `DBMS_XPLAN` recipe and the Oracle symptom table.
- **`"sqlserver"`** → apply
  [`dql-sqlserver.instructions.md`](../../instructions/dql-sqlserver.instructions.md) for the
  showplan recipe, the SQL Server symptom table and the Query Store guidance.
- **`null`, or MCP unavailable** → the RDBMS is **unverified, not absent**. Give vendor-neutral
  advice only, say explicitly that you could not determine the backend, and do not quote
  vendor-specific hint behaviour or DDL syntax. `.github/instructions/repo-facts.instructions.md`
  may record it for this deployment — but if it still holds placeholders, it is not ground truth.

Getting this wrong is not a small error: `ENABLE(UNCOMMITTED_READ)` is a no-op on Oracle and a dirty
read on SQL Server (DQL-028). The same DQL means different things.

## Obtain the SQL, then the plan

The plan must be for the statement you are discussing. Do not read a plan for "a similar query".

```
dql_generated_sql(dql)   → the vendor SQL, via EXECUTE get_last_sql
dql_explain_plan(dql=…)  → executes the statement once, then plans its generated SQL
dql_explain_plan(sql=…)  → plans SQL you already have, executing nothing
```

`dql_explain_plan(dql=…)` needs the `dfc` backend and a non-production repository; without it the
tool refuses rather than planning something else. If it refuses, quote the reason it gives and tag
downstream claims `[HEURISTIC]` — do not describe a plan you have not seen.

## Read the plan in this order

1. **Estimated vs actual rows, on every node.** A divergence beyond roughly 10× is the single most
   informative thing in the plan. It usually means **stale or missing statistics**, and then the
   correct recommendation is a statistics refresh, *not* a rewrite. Check `dctm_statistics` for the
   `_s` and `_r` tables involved before you propose anything else. Documentum's `dm_UpdateStats` job
   is disabled or under-scheduled in many long-lived estates, and that alone explains a large share
   of "sudden" regressions.
2. **Scans on large tables.** A full scan of `dm_sysobject_s` normally means no selective predicate
   or an unconstrained type (DQL-005), or a predicate the optimizer cannot use (DQL-002, DQL-003).
   A scan of an `_r` table means a repeating-attribute predicate with no supporting index.
3. **Sorts and hash aggregates.** A unique/distinct operation after an `_r` join is the server
   collapsing repeating-attribute duplicates (DQL-011) — remove the cause. A sort that spills to
   disk means an `ORDER BY` over an unbounded set (DQL-012 with DQL-006).
4. **Join methods driven by bad estimates.** Nested loops with very high execution counts are
   almost always a cardinality misestimate. Fix the estimate before touching the join order.
5. **Type conversions.** An implicit conversion silently defeats an index seek — usually a date
   compared to a string (DQL-017).

## Reach a verdict, not a description

Every plan reading ends in one of three verdicts. Say which:

- **Statistics problem** — estimates are wrong; recommend a refresh and re-measure before rewriting.
- **Query problem** — estimates are sound and the plan is the best available for the SQL as written;
  the fix is in the DQL.
- **Physical-schema problem** — the plan is right and the query is right; what is missing is an
  index or a covering column. Emit DDL as a **recommendation for a DBA**, with the predicate and
  the plan evidence attached, and never execute it. Prefer
  `EXECUTE make_index WITH type_name=…, attribute=…` for simple attribute indexes so they are
  Documentum-managed and survive schema operations; raw DDL only where `make_index` cannot express
  the requirement.

Two intermittent-slowness causes are worth suspecting *before* rewriting anything, because a
rewrite will not fix either: bind-variable peeking with skewed data on Oracle, and parameter
sniffing on SQL Server. Both present as "fast yesterday, slow today" with stable data volume.

Instance-level settings — `OPTIMIZER_MODE`, `CURSOR_SHARING`, MAXDOP, isolation level — are a DBA
decision against the OpenText tuning guide for your Content Server version. Surface the evidence;
do not recommend changing them on your own authority.

## Related

- [`documentum-schema-model`](../documentum-schema-model/SKILL.md) — predicting the join set the
  plan should show
- [`dql-optimization-method`](../dql-optimization-method/SKILL.md) — plan reading is step 5 of it
- [`docs/dql-hints.md`](../../../docs/dql-hints.md) — hint reference and expiry policy
