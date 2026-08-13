# DQL `ENABLE` hints — reference and policy

> **Version sensitivity.** Hint availability and exact behaviour vary by Content Server version and
> RDBMS. Verify every hint in this document against the *OpenText Documentum Server DQL Reference*
> for the version recorded in `.github/instructions/repo-facts.instructions.md` before relying on it.
> Where a hint is unrecognized, the Content Server's handling (pass through, ignore, or error) is
> also version-dependent.

## Policy first

Hints are **step 7 of 8** in the optimization method. They come after predicate correction,
projection reduction, type narrowing, folder strategy, full-text routing and result bounding.

The reason is simple: a hint freezes a decision against a schema, a data distribution and an
optimizer version, all of which will change. The query that a hint rescues today becomes the query
nobody understands in two years, when the original author has left and the hint is the only thing
standing between the estate and a 20× regression — in either direction.

Therefore, in this repository:

1. **Every hint carries a comment** with the rationale and an expiry review date. Enforced as
   **DQL-009**.
2. **`RETURN_TOP` / `OPTIMIZE_TOP` are exempt** from the "last resort" framing. They express the
   caller's genuine intent ("I only need 50 rows"), rather than second-guessing the optimizer, and
   they are the highest-yield, lowest-risk change available.
3. **`UNCOMMITTED_READ` requires explicit approval** and is listed per-context in
   `repo-facts.instructions.md`. Enforced as **DQL-028**.
4. **A hint that compensates for stale statistics is wrong.** Refresh the statistics.
5. **Expired hints are reviewed, not renewed by default.** The review asks whether the hint is still
   needed, not whether it is still working.

---

## Hint reference

### Result bounding

| Hint | Effect |
|---|---|
| `ENABLE(RETURN_TOP n)` | Content Server returns at most `n` rows |
| `ENABLE(OPTIMIZE_TOP n)` | Instructs the RDBMS optimizer to favour retrieving the first `n` rows quickly (Oracle: first-rows class behaviour; SQL Server: `FAST n` class behaviour) |

Use them together. `RETURN_TOP` alone bounds transfer but leaves the optimizer optimizing for the
full set; `OPTIMIZE_TOP` alone changes the plan but returns everything.

```sql
SELECT r_object_id, object_name FROM my_contract
 WHERE i_latest_flag = TRUE
 ORDER BY r_modify_date DESC
 ENABLE (RETURN_TOP 50, OPTIMIZE_TOP 50)
```

**Caveat.** With `ORDER BY`, the sort must complete before the top rows are known unless an index
provides the ordering. `RETURN_TOP` bounds what crosses the wire, not always the work done.

---

### Join order

| Hint | Effect |
|---|---|
| `ENABLE(FORCE_ORDER)` | Fixes the join order as written (Oracle: `ORDERED` class; SQL Server: `FORCE ORDER` class) |

Use only when the plan shows a demonstrably wrong join order **and** statistics have been confirmed
current. Forcing an order against stale statistics hides the real problem and makes the eventual
diagnosis harder.

---

### Result-set materialization

| Hint | Effect |
|---|---|
| `ENABLE(SQL_DEF_RESULT_SET n)` | The server materializes a bounded result set rather than streaming |

Useful where a long-lived cursor holds server resources, or where a client consumes a large
collection slowly. It trades memory for cursor lifetime — measure both sides.

---

### Repeating attributes

| Hint | Effect |
|---|---|
| `ENABLE(ROW_BASED)` | Returns one row per repeating-attribute combination rather than one row per object |

**This changes the shape of the result set.** It is not a performance hint that happens to alter
semantics; it is a semantic change that sometimes helps performance. Never apply it without an
explicit semantic-delta statement and confirmation that the client can consume the new shape.

---

### Isolation

| Hint | Effect |
|---|---|
| `ENABLE(UNCOMMITTED_READ)` | SQL Server: dirty read (`NOLOCK` class). Oracle: no effect — MVCC already avoids read locks |

Permits uncommitted and skipped rows. Never for financial, regulatory or workflow-decision queries.
If lock contention is the real problem, the fix is the contention.

---

### Full text

| Hint | Effect |
|---|---|
| `ENABLE(FTDQL)` | Assert the statement is FTDQL-qualified and should route to the full-text engine |
| `ENABLE(TRY_FTDQL_FIRST)` | Attempt full-text routing; fall back to the RDBMS if it does not qualify |

Prefer `TRY_FTDQL_FIRST` unless qualification is confirmed, so that fallback is intentional rather
than accidental. **Always verify actual routing** with `dql_generated_sql` or the Content Server /
xPlore logs — a statement that narrowly fails qualification falls back silently, and the developer
believes they are using full text while a table scan runs.

---

### Diagnostics

| Hint | Effect |
|---|---|
| `ENABLE(SQL_QUERY_TRACE)` | Emits the generated SQL to the server log |

Diagnostic only. Never commit it.

---

### Vendor passthrough

Some Content Server versions support passing a vendor optimizer hint through into the generated SQL.
**Verify the exact syntax against the DQL Reference for your version before using it** — the form
differs across versions, and an unrecognized hint may be silently dropped, which produces a query
that looks tuned and is not.

Passthrough hints are the strongest form of plan freezing available and therefore the least
appropriate. Exhaust every other option first, and treat any passthrough hint as requiring guild
approval.

---

## Diagnostics that are not hints

| Need | How |
|---|---|
| The generated SQL for the last statement | `EXECUTE get_last_sql` (superuser) — or MCP `dql_generated_sql` |
| Type structure and attribute cardinality | `DESCRIBE <type>` — or MCP `dctm_type_schema` |
| Create a Documentum-managed index | `EXECUTE make_index WITH type_name='...', attribute='...'` — **DBA action** |
| Drop one | `EXECUTE drop_index WITH index_name='...'` — **DBA action** |
| Refresh statistics | The `dm_UpdateStats` job, or vendor statistics gathering — **DBA action** |

`EXECUTE get_last_sql` is the highest-value diagnostic in Documentum and the one most developers do
not know exists. It is the whole reason the MCP grounding layer is worth building.

---

## Review checklist for any hint in a pull request

- [ ] Were steps 1–6 of the optimization method exhausted first?
- [ ] Are statistics current on every table in the plan?
- [ ] Is there a comment with the rationale and an expiry review date?
- [ ] Is the measured improvement recorded, with provenance?
- [ ] If `ROW_BASED` or `UNCOMMITTED_READ`: is the semantic delta stated and approved?
- [ ] If a passthrough hint: has the guild approved it, and is the syntax verified against the DQL
      Reference for this Content Server version?
