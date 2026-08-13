---
name: D2 configuration and xPlore full-text routing
description: Rules for DQL embedded in D2 configuration and for deciding between RDBMS predicates and xPlore full-text search.
applyTo: "**/*.{xml,json,properties,yaml,yml}"
---

# D2 configuration and xPlore / FTDQL routing

## D2-generated queries

D2 turns configuration into DQL at runtime. The expensive ones are concentrated in a few places:

| D2 artefact | Risk |
|---|---|
| Property page conditions and dependent value lists | Run on **every** page render — an unbounded query here multiplies by user activity |
| Taxonomy / matrix configuration | Folder-descend patterns over deep trees (DQL-007) |
| Search forms and saved searches | Unbounded, unsorted, `SELECT *`-style projections (DQL-001, DQL-006) |
| Auto-naming and auto-linking rules | Executed per object on create/update — hot write-path queries |
| Dictionaries and value assistance | Reference-data queries with no caching (DQL-027) |

Rules:

1. **Every D2 configuration query is bounded.** Add `ENABLE(RETURN_TOP n, OPTIMIZE_TOP n)` sized to
   what the UI can actually display. A value-assistance list nobody scrolls past 100 items should not
   return 40 000.
2. **Never `SELECT *` in a D2 query.** Project exactly the attributes the widget binds to.
3. **Value-assistance and dictionary queries are cached** in D2 configuration wherever the data is
   reference data. This is usually a larger win than any rewrite.
4. **Query the narrowest type.** D2 configuration frequently defaults to `dm_document` or
   `dm_sysobject` where a custom type is meant.
5. **Watch write-path queries.** Auto-naming and auto-linking queries execute inside the user's save
   operation; their latency is directly visible as "D2 is slow to save".
6. When reviewing exported D2 configuration, treat every element whose value parses as DQL as
   in-scope for the full rule catalogue — `tools/dql_lint.py` extracts DQL from XML/JSON values.

## xPlore / full-text routing

### When to move a predicate to full text

Move to xPlore when the predicate is:

- a substring or word match on **content** (`SEARCH DOCUMENT CONTAINS '...'`),
- a substring match on text metadata that would otherwise require a leading wildcard (DQL-002),
- a relevance-ranked or scored search,
- a linguistic match (stemming, thesaurus, fuzzy).

Keep it in the RDBMS when the predicate is:

- an exact match or range on an indexed structured attribute,
- a join or existence test against another type,
- anything where the result must be transactionally consistent with a just-committed change —
  **the full-text index is asynchronous**, and this is the single most important semantic delta to
  state when routing a predicate to xPlore.

### FTDQL qualification

A DQL statement is routed to the full-text engine only if it meets the Content Server's FTDQL
qualification rules, which are strict and **version-specific**: broadly, a single type in the `FROM`
clause, a supported predicate set, supported operators, and constrained ordering. A statement that
narrowly fails to qualify falls back to the RDBMS silently — which is exactly the situation where a
query "using full text" is in fact scanning a table.

Relevant hints:

| Hint | Meaning |
|---|---|
| `ENABLE(FTDQL)` | Assert the query is FTDQL-qualified and should be routed to the full-text engine. Fails or falls back if it does not qualify. |
| `ENABLE(TRY_FTDQL_FIRST)` | Attempt full-text routing; fall back to the RDBMS if it does not qualify. |

**Always verify actual routing rather than assuming it.** Confirm via `dql_generated_sql` (an FTDQL
query does not produce the same RDBMS SQL) or the Content Server / xPlore query logs, and confirm
the qualification rules for your Content Server version before asserting that a query qualifies.

### Example

```sql
-- ✗ leading wildcard, full scan, no relevance
SELECT r_object_id, object_name FROM my_contract
 WHERE object_name LIKE '%force majeure%' OR subject LIKE '%force majeure%'

-- ✓ full-text, ranked, bounded
SELECT r_object_id, object_name, score
  FROM my_contract
 SEARCH DOCUMENT CONTAINS 'force majeure'
 WHERE i_latest_flag = TRUE
 ORDER BY score DESC
 ENABLE (RETURN_TOP 100, TRY_FTDQL_FIRST)
```

Semantic delta to state: full-text matching is linguistic (stemming, tokenization) not literal
substring; results are eventually consistent with the index; and `score` ordering is not a stable
total order across index updates.

## Reporting

Report D2 findings with the configuration artefact name and the UI surface it affects, not just the
file path — "Contract property page, dependent list `contract_type`" is actionable in a way that
"line 412 of `d2-config-export.xml`" is not.
