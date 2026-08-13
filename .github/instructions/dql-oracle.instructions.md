---
name: DQL on Oracle
description: Oracle-specific translation behaviour, hints, plan reading and statistics for Documentum DQL.
applyTo: "**/*.{dql,sql,java,xml,json,properties}"
---

# DQL on Oracle-backed Documentum

Apply only when `dctm_repo_profile` reports Oracle. If the RDBMS is unknown, say so and give
vendor-neutral advice.

## How DQL hints reach Oracle

| DQL | Typical Oracle effect |
|---|---|
| `ENABLE(OPTIMIZE_TOP n)` | First-rows optimization for `n` rows (`FIRST_ROWS(n)` class behaviour) |
| `ENABLE(RETURN_TOP n)` | Server-side row limiting; combine with `OPTIMIZE_TOP` |
| `ENABLE(FORCE_ORDER)` | Join order fixed as written (`ORDERED` class behaviour) |
| `ENABLE(SQL_DEF_RESULT_SET n)` | Server materializes a bounded result set rather than streaming |
| `ENABLE(UNCOMMITTED_READ)` | No effect on Oracle (Oracle's MVCC already avoids read locks) |
| Passthrough hint | Vendor hint text injected into the generated SQL — **verify the exact passthrough syntax against the DQL Reference for your Content Server version before using it** |

## Reading the plan

Take the SQL from `EXECUTE get_last_sql` (MCP `dql_generated_sql`), then:

```sql
EXPLAIN PLAN FOR <generated sql>;
SELECT * FROM TABLE(DBMS_XPLAN.DISPLAY(NULL, NULL, 'ALLSTATS LAST +PREDICATE +COST'));
-- or, for a statement already executed with plan statistics:
SELECT * FROM TABLE(DBMS_XPLAN.DISPLAY_CURSOR(NULL, NULL, 'ALLSTATS LAST'));
```

What to look for, and what it means at the DQL level:

| Plan symptom | Usual DQL-level cause | Fix |
|---|---|---|
| `TABLE ACCESS FULL` on `DM_SYSOBJECT_S` | No selective predicate, or type not constrained | DQL-005, DQL-003 |
| `TABLE ACCESS FULL` on a `_R` table | Repeating-attribute predicate with no supporting index | DQL-004/008; recommend index on `(r_object_id, <attr>)` |
| Estimated rows ≫ or ≪ actual (`E-Rows` vs `A-Rows`) | Stale or missing statistics | Statistics refresh — **not** a rewrite |
| `SORT ORDER BY` with high `TempSpc` | `ORDER BY` on unindexed/repeating attribute over an unbounded set | DQL-012, DQL-006 |
| `HASH UNIQUE` / `SORT UNIQUE` | `DISTINCT` suppressing `_r` join duplicates | DQL-011 — remove the cause |
| Nested loops with very high starts | Bad cardinality estimate driving the wrong join method | Statistics first; `FORCE_ORDER` only as a last resort |
| `FILTER` with correlated subquery per row | `NOT IN` / `ANY` restructuring opportunity | DQL-013 |

## Statistics and indexes

- Check `LAST_ANALYZED` on the `_S` and `_R` tables involved before anything else
  (`ALL_TABLES`, `ALL_TAB_STATISTICS`). Documentum's `dm_UpdateStats` job is frequently disabled or
  under-scheduled in long-lived estates — that alone explains many "sudden" regressions.
- Recommend index creation as DDL for the DBA, with the predicate and plan evidence attached:
  ```sql
  -- Recommendation only — DBA to review, size and schedule.
  -- Evidence: DQL-003 finding + TABLE ACCESS FULL on MY_CONTRACT_S, 4.2M rows, 12 rows returned.
  CREATE INDEX my_contract_s_status_idx ON my_contract_s (contract_status) ONLINE;
  ```
- Documentum-managed indexes are created via `EXECUTE make_index WITH type_name='...', attribute='...'`
  so that they survive schema operations. Prefer recommending this form for attribute indexes on
  Documentum types, and raw `CREATE INDEX` only where `make_index` cannot express the requirement
  (e.g. composite or function-based indexes).
- Function-based indexes are the correct answer to a genuine `UPPER()` requirement — but only after
  confirming the predicate cannot simply be made sargable.

## Optimizer configuration

Documentum expects a cost-based optimizer with current statistics. Report the current
`OPTIMIZER_MODE` from `dctm_repo_profile` as context, but treat instance-level optimizer settings as
a DBA decision requiring the OpenText performance tuning guide for your Content Server version —
do not recommend changing `OPTIMIZER_MODE`, `CURSOR_SHARING` or similar parameters on your own
authority.

## Cautions

- Bind-variable peeking plus skewed data can produce a plan that is fast for one parameter and
  catastrophic for another. If a query is intermittently slow with stable data volume, suspect this
  before rewriting.
- Do not recommend `/*+ RULE */` or other legacy hints.
- Every hint you apply gets an inline comment with rationale and an expiry review date.
