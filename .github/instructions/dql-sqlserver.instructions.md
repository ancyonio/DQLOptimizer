---
name: DQL on SQL Server
description: SQL Server-specific translation behaviour, hints, plan reading and statistics for Documentum DQL.
applyTo: "**/*.{dql,sql,java,xml,json,properties}"
---

# DQL on SQL Server–backed Documentum

Apply only when `dctm_repo_profile` reports SQL Server. If the RDBMS is unknown, say so and give
vendor-neutral advice.

## How DQL hints reach SQL Server

| DQL | Typical SQL Server effect |
|---|---|
| `ENABLE(OPTIMIZE_TOP n)` | First-rows optimization (`OPTION (FAST n)` class behaviour) |
| `ENABLE(RETURN_TOP n)` | Server-side row limiting; combine with `OPTIMIZE_TOP` |
| `ENABLE(FORCE_ORDER)` | Join order fixed as written (`OPTION (FORCE ORDER)` class behaviour) |
| `ENABLE(SQL_DEF_RESULT_SET n)` | Server materializes a bounded result set rather than streaming |
| `ENABLE(UNCOMMITTED_READ)` | Dirty read (`NOLOCK` class behaviour) — **only** where stale/uncommitted rows are acceptable; never for financial, regulatory or workflow-decision queries |
| Passthrough hint | Vendor hint text injected into the generated SQL — **verify the exact passthrough syntax against the DQL Reference for your Content Server version before using it** |

`UNCOMMITTED_READ` is the most misused hint in Documentum estates. It relieves blocking symptoms
while permitting dirty and missed reads. If lock contention is the real problem, the fix is the
contention, not the isolation level. Flag any occurrence you find.

## Reading the plan

Take the SQL from `EXECUTE get_last_sql` (MCP `dql_generated_sql`), then:

```sql
SET SHOWPLAN_XML ON;   -- estimated plan, no execution
-- <generated sql>
SET SHOWPLAN_XML OFF;

SET STATISTICS XML ON; SET STATISTICS IO ON; SET STATISTICS TIME ON;
-- <generated sql>    -- actual plan + logical reads
```

What to look for, and what it means at the DQL level:

| Plan symptom | Usual DQL-level cause | Fix |
|---|---|---|
| Clustered/Table Scan on `dm_sysobject_s` | No selective predicate, or type not constrained | DQL-005, DQL-003 |
| Key Lookup with high executions | Non-covering index; too many projected attributes | DQL-001; recommend covering index with `INCLUDE` |
| Estimated vs actual row count off by >10× | Stale statistics or parameter sniffing | Statistics refresh / `OPTIMIZE FOR` — **not** a rewrite |
| Sort with spill warning (yellow triangle) | `ORDER BY` on unindexed attribute over unbounded set | DQL-012, DQL-006 |
| Hash Match (Aggregate) after a `_r` join | `DISTINCT` suppressing repeating-attribute duplicates | DQL-011 |
| Nested Loops with very high executions | Cardinality misestimate | Statistics first; `FORCE_ORDER` last |
| Implicit conversion warning | Type mismatch between predicate literal and column | Fix the literal type — silently defeats index seeks |

Query Store (`sys.query_store_runtime_stats`, `sys.query_store_plan`) is the best source for
"what actually got slower and when", and for regressed-plan detection. Use it for baselines rather
than re-running queries against production.

## Statistics and indexes

- Check `STATS_DATE(object_id, stats_id)` and `sys.dm_db_stats_properties` for the `_s` and `_r`
  tables involved before anything else.
- Recommend index creation as DDL for the DBA, with predicate and plan evidence attached:
  ```sql
  -- Recommendation only — DBA to review, size and schedule.
  -- Evidence: DQL-001 + Key Lookup, 1.1M executions, 8.4M logical reads.
  CREATE NONCLUSTERED INDEX ix_my_contract_s_status
      ON my_contract_s (contract_status)
      INCLUDE (object_name)
      WITH (ONLINE = ON, DATA_COMPRESSION = PAGE);
  ```
- Prefer `EXECUTE make_index WITH type_name='...', attribute='...'` for simple attribute indexes on
  Documentum types so they are Documentum-managed; use raw DDL only for covering, filtered or
  composite indexes that `make_index` cannot express.
- A persisted computed column plus an index is the SQL Server answer to a genuine case-insensitive
  requirement — after confirming the predicate cannot be made sargable, and noting that a
  case-insensitive database collation may make `UPPER()` unnecessary altogether. Check the collation first.

## Cautions

- Parameter sniffing is the most common cause of "fast yesterday, slow today" on SQL Server.
  Investigate before rewriting.
- Do not recommend instance-level changes (MAXDOP, cost threshold for parallelism, isolation level)
  on your own authority — surface the evidence and let the DBA decide, per the OpenText performance
  tuning guide for your Content Server version.
- Every hint you apply gets an inline comment with rationale and an expiry review date.
