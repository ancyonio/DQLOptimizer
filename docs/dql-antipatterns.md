# DQL anti-pattern catalogue

The human-readable companion to `tools/rules.yaml`, which is the machine-readable single source of
truth. Rule IDs are the shared vocabulary across the linter, Copilot chat, PR comments and commit
messages — always cite them.

**Severity**

| Severity | CI behaviour | Meaning |
|---|---|---|
| `blocker` | Fails the check, merge blocked | Correctness or security risk, or a defect that will certainly cause a production incident |
| `major` | Annotates, requires a guild reviewer | Significant, well-evidenced performance cost |
| `minor` | Annotates | Real but context-dependent |
| `info` | Annotates | Worth knowing; frequently acceptable |

**Suppression** — with a mandatory reason:

```sql
-- dql-lint:disable=DQL-006 reason="batch export, bounded by the date window"
```

Suppressions without a reason are themselves a `major` finding (**DQL-000**). All suppressions are
listed in the CI summary so they are re-examined rather than accumulating.

---

## Statement-level rules

### DQL-001 — Do not use `SELECT *` <a id="dql-001"></a>
**major · detected**

`SELECT *` projects every attribute at every level of the type hierarchy. Each additional projected
attribute may pull in another `_s` table, widening both the join set and the transferred row.

```sql
-- ✗
SELECT * FROM my_contract WHERE contract_status = 'ACTIVE'
-- ✓
SELECT r_object_id, object_name, contract_status FROM my_contract WHERE contract_status = 'ACTIVE'
```

---

### DQL-002 — No leading wildcard in `LIKE` <a id="dql-002"></a>
**major · detected**

A leading wildcard is non-sargable: no B-tree index can serve it, so the RDBMS scans. This is one of
the most common causes of full scans on `dm_sysobject_s`.

```sql
-- ✗
WHERE object_name LIKE '%invoice%'
-- ✓ prefix match
WHERE object_name LIKE 'invoice%'
-- ✓ or route to full text
SEARCH DOCUMENT CONTAINS 'invoice'
```

Routing to full text changes the semantics — linguistic rather than literal matching, and an
asynchronous index. See `/dql-to-ftdql`.

---

### DQL-003 — Keep predicates sargable <a id="dql-003"></a>
**major · detected**

A function wrapped around a filtered column defeats any index on it and forces per-row evaluation.

```sql
-- ✗
WHERE UPPER(object_name) = 'REPORT.PDF'
WHERE DATETOSTRING(r_creation_date,'yyyy') = '2025'
-- ✓
WHERE object_name = 'report.pdf'
WHERE r_creation_date >= DATE('01/01/2025 00:00:00','mm/dd/yyyy hh:mi:ss')
  AND r_creation_date <  DATE('01/01/2026 00:00:00','mm/dd/yyyy hh:mi:ss')
```

If case-insensitive matching is a genuine requirement, that is a DBA action — a function-based index
on Oracle, a persisted computed column plus index on SQL Server. On SQL Server, check the collation
first: a case-insensitive collation makes `UPPER()` unnecessary altogether.

---

### DQL-004 — `i_latest_flag` instead of `ANY r_version_label = 'CURRENT'` <a id="dql-004"></a>
**major · detected**

`r_version_label` is repeating, so the predicate joins `dm_sysobject_r` and usually forces a
`DISTINCT`. `i_latest_flag` is single-valued and indexed on `dm_sysobject_s`.

```sql
-- ✗
WHERE ANY r_version_label = 'CURRENT'
-- ✓
WHERE i_latest_flag = TRUE
```

**Semantic delta.** `i_latest_flag` marks the latest version on the current version tree. If the
application depends on a different symbolic label, or on branch semantics, the two are not
interchangeable. Confirm intent before rewriting — this is the most common place a well-meaning
optimization silently changes behaviour.

---

### DQL-005 — Constrain to the narrowest type <a id="dql-005"></a>
**major · detected**

Querying `dm_sysobject` spans every object in the repository. Under the security views this is one of
the most expensive statements available.

Remember that `FROM my_contract` already includes all subtypes of `my_contract` — narrow further with
`WITH (TYPE = ...)` if exactly one type is meant.

---

### DQL-006 — Bound result sets for interactive consumers <a id="dql-006"></a>
**minor · detected**

An unbounded query transfers and materializes every matching row.

```sql
SELECT r_object_id, object_name FROM my_contract
 WHERE i_latest_flag = TRUE
 ORDER BY r_modify_date DESC
 ENABLE (RETURN_TOP 50, OPTIMIZE_TOP 50)
```

`RETURN_TOP` bounds what the server returns; `OPTIMIZE_TOP` tells the optimizer to favour first-rows
retrieval. Use them together. Note that with `ORDER BY`, the sort must still complete — `RETURN_TOP`
bounds transfer, not always work.

Legitimately suppressed for batch jobs and exports bounded some other way.

Scope: this rule fires only on a statement that **has** a `WHERE` clause. A statement with no
predicate at all is the more serious defect and is reported once, as **DQL-029** — the two rules
partition the problem rather than both firing on the same statement.

---

### DQL-007 — `FOLDER(..., DESCEND)` expands the subtree <a id="dql-007"></a>
**minor · detected**

`DESCEND` expands to the set of folder ids in the subtree and joins them against
`dm_sysobject_r.i_folder_id`. Cost grows with subtree breadth and depth.

Prefer a bounded folder set, or replace path semantics with an indexed metadata predicate where the
intent allows it.

---

### DQL-008 — Multiple `ANY` predicates multiply rows <a id="dql-008"></a>
**major · detected**

Each `ANY` joins an `_r` table. Two produce a cross product of repeating rows before filtering, then
a `DISTINCT` to collapse it.

```sql
-- ✗
WHERE ANY keywords = 'urgent' AND ANY counterparties = 'ACME Corp'
-- ✓ isolate the second predicate
WHERE ANY keywords = 'urgent'
  AND r_object_id IN (SELECT r_object_id FROM my_contract WHERE ANY counterparties = 'ACME Corp')
```

`ENABLE(ROW_BASED)` is an alternative but **changes the shape of the result set** — one row per
repeating-attribute combination. Only with an explicit semantic-delta note.

---

### DQL-009 — Hints require justification and an expiry date <a id="dql-009"></a>
**minor · detected**

Hints freeze a plan against a schema and data distribution that will change. An unjustified hint
becomes an unexplained performance cliff two years later, long after everyone who understood it left.

```sql
-- hint: forces the my_contract_s driver; without it the optimizer picks dm_sysobject_s
--       and the plan degrades 20x. Review by 2027-02-01.
... ENABLE (FORCE_ORDER)
```

See `docs/dql-hints.md` for the full policy.

---

### DQL-011 — `DISTINCT` is a symptom, not a fix <a id="dql-011"></a>
**minor · detected**

`DISTINCT` added to suppress duplicates from an `_r` join forces a sort or hash aggregate over the
whole intermediate result set. Remove the cause instead.

---

### DQL-012 — `ORDER BY` on unindexed or repeating attributes <a id="dql-012"></a>
**info · review judgement**

Sorting on a repeating attribute or an unindexed custom attribute materializes and sorts the full
intermediate set. Sort on an indexed single-valued column, or bound the set first.

---

### DQL-013 — Prefer `NOT EXISTS` over `NOT IN` <a id="dql-013"></a>
**minor · detected**

`NOT IN` with a subquery frequently produces a per-row filter, and its NULL-handling semantics
surprise authors. Reformulate as `NOT EXISTS` with a correlated `r_object_id` predicate, then confirm
the plan actually improved — this one is not automatic.

---

### DQL-014 — `count(*)` on a broad type <a id="dql-014"></a>
**major · detected**

An unconstrained count over `dm_sysobject` or `dm_document` evaluates ACLs for every row in the
repository. Constrain by type and predicate, maintain a counter, or accept an approximate count.

---

### DQL-015 — `OR` across attributes prevents index use <a id="dql-015"></a>
**info · review judgement**

An `OR` spanning columns on different tables often forces a scan or a concatenation of scans.
Consider whether the branches can be split and combined, or whether the predicate belongs in
full text.

---

### DQL-016 — Implicit type widening <a id="dql-016"></a>
**info · review judgement**

`FROM dm_document` includes every subtype. When the caller only ever handles one subtype, this is
paid work discarded at the client. Query the specific type.

---

### DQL-017 — Compare dates with `DATE()` literals <a id="dql-017"></a>
**major · detected**

Comparing a date attribute to a string literal forces an implicit conversion, defeats the index and
can behave differently across locales.

```sql
-- ✗
WHERE invoice_date > '2026-01-01'
-- ✓
WHERE invoice_date >= DATE('01/01/2026 00:00:00','mm/dd/yyyy hh:mi:ss')
```

Use half-open ranges (`>= start AND < end`) rather than `BETWEEN` on timestamps, to avoid boundary
errors at midnight.

---

### DQL-018 — Always-true predicates <a id="dql-018"></a>
**info · review judgement**

`WHERE 1=1` scaffolding from a query builder is harmless in itself but is a reliable marker of
dynamically assembled DQL. Check the assembly for DQL-023.

---

### DQL-019 — Cartesian product <a id="dql-019"></a>
**blocker · detected**

Two types in `FROM` with no join predicate. Add the join predicate or restructure as a subquery.

---

### DQL-028 — `ENABLE(UNCOMMITTED_READ)` <a id="dql-028"></a>
**major · detected · SQL Server only**

Dirty-read behaviour. Relieves blocking symptoms while permitting uncommitted and skipped rows. The
most misused hint in Documentum estates.

Never for financial, regulatory or workflow-decision queries. If lock contention is the real problem,
fix the contention. Permitted only in contexts listed in `repo-facts.instructions.md`.

---

### DQL-029 — `SELECT` with no `WHERE` clause <a id="dql-029"></a>
**blocker · detected**

An unfiltered, unbounded select returns the entire type including all subtypes. Add a predicate or
bound the result set.

This rule covers the no-`WHERE` case exclusively. Once the statement has a predicate but still no
ceiling, the finding is **DQL-006** instead.

---

### DQL-030 — Deleted and unfiled objects <a id="dql-030"></a>
**info · review judgement**

Depending on intent, results may need to exclude soft-deleted (`i_is_deleted`) or unfiled objects.
This is a correctness question, not only a performance one — and it is easy to introduce accidentally
while optimizing.

---

### DQL-031 — Prefer type scoping over `r_object_type` string comparison <a id="dql-031"></a>
**info · detected**

Comparing `r_object_type` as a string does not express subtype intent and breaks quietly when the
hierarchy changes. Query the type directly, or use `TYPE()` / `WITH (TYPE = ...)`.

---

### DQL-032 — Subquery in the `SELECT` list <a id="dql-032"></a>
**minor · review judgement**

A correlated subquery in the projection executes per returned row. Reformulate as a join or resolve
it in a second bounded query.

---

## Client-side rules (DFC / DFS / Java)

### DQL-010 — Close collections in `finally` <a id="dql-010"></a>
**blocker · detected**

A leaked collection holds a server-side cursor. Leaks exhaust the session's query slots, and the
resulting failure appears far from the code that caused it — which is what makes this so expensive to
diagnose.

```java
IDfCollection col = null;
try {
    col = query.execute(session, IDfQuery.DF_READ_QUERY);
    while (col.next()) { ... }
} finally {
    if (col != null && col.getState() != IDfCollection.DF_CLOSED_STATE) col.close();
}
```

---

### DQL-020 — Use `DF_READ_QUERY` for `SELECT` <a id="dql-020"></a>
**major · detected**

`DF_EXEC_QUERY` on a `SELECT` is a correctness and performance smell.

---

### DQL-021 — Set an explicit batch size <a id="dql-021"></a>
**info · detected**

The default batch size is often far too small for a large collection, turning one query into
thousands of round trips. `setBatchSize(100..1000)` is the usual band — measure, because it interacts
with row width and memory.

---

### DQL-022 — No queries inside loops (N+1) <a id="dql-022"></a>
**blocker · detected**

The most common Documentum performance defect in Java code. Batch into a chunked `IN` list (Oracle
limits `IN` lists to 1000 elements), or express the whole thing as one DQL statement with a subquery
so the set never leaves the server.

---

### DQL-023 — No DQL from unvalidated input <a id="dql-023"></a>
**blocker · detected**

A DQL-injection risk, and it defeats plan reuse. Validate and escape input (double single quotes),
use a query builder, or use parameterized DFS queries.

---

### DQL-024 — No `getObject()` inside a result loop <a id="dql-024"></a>
**major · detected**

An N+1 through the object layer. Project the attributes you need in the DQL instead.

---

### DQL-025 — Session hygiene <a id="dql-025"></a>
**major · review judgement**

Release sessions in `finally`. Never cache an `IDfSession` across web requests. Do not hold a session
open across a long-running loop.

Be explicit about identity: a query benchmarked as a superuser bypasses the security views and is
**not** a valid benchmark for end users.

---

### DQL-026 — Pagination <a id="dql-026"></a>
**major · review judgement**

Do not fetch everything and discard. Bound the query and use a stable sort key. For deep pagination,
prefer keyset pagination on an indexed monotonic column over offset-style skipping.

---

### DQL-027 — Cache reference data <a id="dql-027"></a>
**info · review judgement**

Dictionaries, type lists and folder trees queried on every request are a caching problem, not a
tuning problem. An application cache with an explicit invalidation strategy usually beats any index.

---

## Meta

### DQL-000 — Suppression without a reason <a id="dql-000"></a>
**major · detected**

Unexplained suppressions accumulate silently and hide real defects. Every `dql-lint:disable` needs
`reason="..."` on the same line.

---

## Changing this catalogue

Rule changes are pull requests reviewed by the Documentum Query Guild (`docs/governance.md`).
Edit `tools/rules.yaml` and this file together; `tests/test_dql_lint.py` enforces that they stay in
sync and that the calibration corpus still produces the expected findings.

A severity increase to `blocker` requires a two-week `major`-only grace period first, so that
unrelated work is not blocked by a newly-strict rule.
