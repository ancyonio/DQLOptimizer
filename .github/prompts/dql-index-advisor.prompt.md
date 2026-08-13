---
name: dql-index-advisor
description: Produce evidence-backed index and statistics recommendations for a DQL statement or a Documentum type. Emits DDL for a DBA; never executes it.
argument-hint: A DQL statement, or a type name (e.g. my_contract)
agent: dql-index-advisor
tools: ['read', 'dctm_repo_profile', 'dctm_type_schema', 'dctm_indexes', 'dctm_statistics', 'dql_generated_sql', 'dql_explain_plan']
---

# Index and statistics advice

**Target:** ${input:target:A DQL statement, or a type name}

---

## The first question, always

**Would a rewrite make this index unnecessary?**

Answer this before recommending anything. An index request that a predicate fix would have avoided
costs the DBA storage, write amplification and maintenance forever. If a rewrite solves it, say so
and recommend `/dql-optimize` instead — then stop.

## The second question

**Are the statistics current?** Call `dctm_statistics` on every candidate table. If last-analyzed is
stale, or row counts are wildly wrong, that is the recommendation. A plan built on stale statistics
does not need an index; it needs current statistics. Do not proceed to index recommendations until
this is ruled out.

## Procedure

1. `dctm_repo_profile` — RDBMS determines DDL syntax and index features available.
2. `dctm_type_schema` — full hierarchy; identify which physical `_s`/`_r` table holds each attribute
   in the predicate. **Attributes inherited from a supertype live in the supertype's table** — this is
   the most common reason a proposed index is created on the wrong table.
3. `dctm_indexes` — what already exists. Check whether an existing index is unused, redundant, or
   nearly sufficient (a covering `INCLUDE` may beat a new index).
4. `dql_generated_sql` + `dql_explain_plan` — the access paths actually chosen.

## Output

### 1. Verdict
One of: *rewrite instead* / *refresh statistics* / *index recommended* / *no action*.

### 2. Evidence
The plan node, the table, its row count, rows returned, and the selectivity of the predicate.
Selectivity is the argument for or against the index — state it as a number.

### 3. Recommended DDL

```sql
-- RECOMMENDATION ONLY — DBA to review, size, schedule and approve.
-- Query:        <the DQL, one line>
-- Rule IDs:     DQL-0xx
-- Evidence:     <plan node>, <table> <n> rows, <m> returned, selectivity <s>
-- Est. benefit: <what the plan should become>
-- Est. cost:    <approx index size>, write overhead on <insert/update path>
<DDL>
```

Prefer `EXECUTE make_index WITH type_name='...', attribute='...'` for simple single-attribute indexes
on Documentum types, so the index is Documentum-managed and survives schema operations. Use raw
`CREATE INDEX` only for composite, covering, filtered or function-based indexes that `make_index`
cannot express — and say why in the comment.

### 4. Cost side of the ledger
Every index is paid for on every insert and update. State: approximate size, the write paths
affected, and whether the type is write-heavy. An advisor that only lists benefits is not an advisor.

### 5. Rejected candidates
Indexes you considered and did not recommend, with the reason. This is often the most valuable part
of the output — it stops the same idea being re-proposed next quarter.

### 6. DBA ask
Two or three sentences a DBA can act on without reading the rest: what to create, on what, why, and
what to measure afterwards.
