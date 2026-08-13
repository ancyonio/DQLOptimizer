---
name: DQL core semantics
description: Documentum DQL syntax and semantics guardrails — what DQL is, what it is not, and how it becomes SQL.
applyTo: "**"
---

# DQL core semantics

## DQL is not SQL — do not assume SQL features

DQL **does not have**: `LIMIT`, `OFFSET`, `FETCH FIRST`, common table expressions (`WITH`),
window functions, `FULL OUTER JOIN`, or arbitrary derived tables. Row limiting is
`ENABLE(RETURN_TOP n)`. Do not emit SQL-only syntax; it will fail at parse time.

DQL **does have**, and these are the levers that matter:

| Construct | Use |
|---|---|
| `ENABLE(...)` | Query hints — see `docs/dql-hints.md` |
| `FOLDER('/p')`, `FOLDER('/p', DESCEND)` | Folder scoping (DESCEND is the expensive one) |
| `CABINET('/c', DESCEND)` | Cabinet scoping |
| `IN DOCUMENT`, `IN ASSEMBLY` | Virtual document traversal |
| `ANY <repeating_attr>` | Predicate over a repeating attribute — joins the `_r` table |
| `TYPE(x)`, `WITH (TYPE = ...)` | Type scoping |
| `SEARCH DOCUMENT CONTAINS '...'` | Full-text (xPlore) predicate |
| `dm_dbo.<table>` | Registered external table |
| `EXECUTE <admin_method>` | Administration methods |

Querying `FROM dm_document` returns `dm_document` **and all its subtypes**. If intent is exactly
one type, constrain explicitly — do not assume the base type is narrow.

## The physical model you are actually querying

```
SELECT object_name, my_custom_attr FROM my_contract WHERE ANY keywords = 'urgent'

  ┌── my_contract_sp ──┐   (security-applying view, non-superuser session)
  │   my_contract_s    │   custom single-valued attributes
  │      ⋈ r_object_id │
  │   dm_document_s    │   (intermediate type levels)
  │      ⋈ r_object_id │
  │   dm_sysobject_s   │   object_name, i_latest_flag, r_object_type, ...
  └────────────────────┘
            ⋈ r_object_id
        dm_sysobject_r       keywords  ← repeating: N rows per object, forces DISTINCT
            +
        ACL evaluation       every row, every time, for non-superuser sessions
```

**Make this join graph explicit in your output.** It is the single most useful thing you can show a
developer, because it is exactly what DQL hides.

## Rules with worked examples

### DQL-001 — never `SELECT *`
```sql
-- ✗ pulls every attribute at every level of the hierarchy
SELECT * FROM my_contract WHERE i_latest_flag = TRUE
-- ✓
SELECT r_object_id, object_name, contract_status FROM my_contract WHERE i_latest_flag = TRUE
```

### DQL-002 — no leading wildcard
```sql
-- ✗ full scan; no index can serve this
SELECT r_object_id FROM dm_document WHERE object_name LIKE '%invoice%'
-- ✓ prefix match uses the index
SELECT r_object_id FROM dm_document WHERE object_name LIKE 'invoice%'
-- ✓ or route to full text
SELECT r_object_id FROM dm_document SEARCH DOCUMENT CONTAINS 'invoice'
```

### DQL-003 — keep predicates sargable
```sql
-- ✗ function on the filtered column defeats the index
SELECT r_object_id FROM dm_document WHERE UPPER(object_name) = 'REPORT.PDF'
SELECT r_object_id FROM dm_document WHERE DATETOSTRING(r_creation_date,'yyyy') = '2025'
-- ✓
SELECT r_object_id FROM dm_document WHERE object_name = 'report.pdf'
SELECT r_object_id FROM dm_document
 WHERE r_creation_date >= DATE('01/01/2025 00:00:00','mm/dd/yyyy hh:mi:ss')
   AND r_creation_date <  DATE('01/01/2026 00:00:00','mm/dd/yyyy hh:mi:ss')
```
If case-insensitive matching is a genuine requirement, that is a DBA action (function-based index on
Oracle, persisted computed column + index on SQL Server) — not a reason to keep the function.

### DQL-004 — current version without touching `_r`
```sql
-- ✗ joins dm_sysobject_r and forces DISTINCT
SELECT r_object_id FROM dm_document WHERE ANY r_version_label = 'CURRENT'
-- ✓ single-valued, indexed column on dm_sysobject_s
SELECT r_object_id FROM dm_document WHERE i_latest_flag = TRUE
```
Semantic delta: `i_latest_flag` marks the latest version on the current version tree. If the
application relies on a *symbolic* label other than CURRENT, or on branch semantics, the two are not
interchangeable — state this and confirm intent before rewriting.

### DQL-005 — constrain by type
```sql
-- ✗ scans every sysobject in the repository
SELECT r_object_id, object_name FROM dm_sysobject WHERE owner_name = 'jsmith'
-- ✓
SELECT r_object_id, object_name FROM my_contract WHERE owner_name = 'jsmith'
```

### DQL-006 — bound the result set
```sql
-- ✓ for any paginated/preview consumer
SELECT r_object_id, object_name FROM my_contract
 WHERE i_latest_flag = TRUE
 ORDER BY r_modify_date DESC
 ENABLE (RETURN_TOP 50, OPTIMIZE_TOP 50)
```
`RETURN_TOP` bounds what the server returns; `OPTIMIZE_TOP` tells the RDBMS optimizer to favour
first-rows retrieval. Use them together. Note that `RETURN_TOP` with `ORDER BY` still requires the
sort to complete — it bounds transfer, not always work.

### DQL-007 — folder scoping
```sql
-- ✗ expands the whole subtree
SELECT r_object_id FROM my_contract WHERE FOLDER('/Legal', DESCEND)
-- ✓ bounded, when intent allows
SELECT r_object_id FROM my_contract WHERE FOLDER('/Legal/2026/Active')
-- ✓ or replace path semantics with an indexed metadata predicate
SELECT r_object_id FROM my_contract WHERE business_unit = 'Legal' AND contract_year = 2026
```

### DQL-008 — repeating-attribute multiplication
Two `ANY` predicates on different repeating attributes produce a cross product of `_r` rows before
filtering. Restructure into a single predicate, an `IN` subquery on `r_object_id`, or accept
`ENABLE(ROW_BASED)` **only** with an explicit semantic-delta note — `ROW_BASED` changes the shape of
the result set, returning one row per repeating-attribute combination.

### DQL-011 — `DISTINCT` as a symptom
`DISTINCT` added to suppress duplicates from a repeating-attribute join is a symptom, not a fix. It
forces a sort or hash aggregate over the whole intermediate result. Remove the cause.

### DQL-012 — `ORDER BY` on unindexed or repeating attributes
Sorting on a repeating attribute or an unindexed custom attribute materializes and sorts the full
intermediate set. Sort on an indexed single-valued column, or bound the set first.

### DQL-013 — `NOT IN` / `NOT EXISTS` on large sets
Prefer an anti-join formulated as `NOT EXISTS` with a correlated `r_object_id` predicate over
`NOT IN` with a large subquery, and confirm the plan. Verify with `dql_explain_plan` before claiming
an improvement.

### DQL-014 — `count(*)` on broad types
`SELECT count(*) FROM dm_sysobject` under security filtering is one of the most expensive statements
available. Constrain by type and predicate, or maintain a counter, or accept an approximate count.

## Diagnostics you should reach for

| Need | How |
|---|---|
| See the generated SQL | `EXECUTE get_last_sql` (superuser, after running the DQL) — or MCP `dql_generated_sql` |
| See the type hierarchy and attribute cardinality | MCP `dctm_type_schema`, or `DESCRIBE <type>` in iAPI/iDQL |
| See indexes | MCP `dctm_indexes`; Documentum indexes are also visible via `dm_type`/`dmi_index` |
| Create a Documentum-managed index | `EXECUTE make_index WITH type_name='...', attribute='...'` — **DBA action, recommend only** |
| Refresh statistics | `dm_UpdateStats` job / vendor statistics gathering — **DBA action, recommend only** |

Stale statistics are a top-5 root cause of Documentum query regressions. Always check
`dctm_statistics` for last-analyzed date **before** blaming the DQL — the correct recommendation for
a stale-statistics problem is not a rewrite.

## Version sensitivity

Hint availability, FTDQL qualification rules and some optimizer behaviours vary by Content Server
version. Read `.github/instructions/repo-facts.instructions.md` and call `dctm_repo_profile` before
making a version-specific claim. When you cannot verify, say "verify against the DQL Reference for
your Content Server version" rather than asserting.
