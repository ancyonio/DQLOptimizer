---
name: dql-explain-plan
description: Show the SQL Documentum actually generates for a DQL statement, and translate the execution plan back into DQL-level cause and effect.
argument-hint: Paste the DQL statement to explain
agent: dql-optimizer
tools: ['read', 'dctm_repo_profile', 'dql_validate', 'dql_generated_sql', 'dql_explain_plan', 'dctm_type_schema', 'dctm_statistics', 'dctm_indexes']
---

# Explain what this DQL really does

```
${input:dql:Paste the DQL statement}
```

---

**Requires MCP grounding.** If `dctm_repo_profile` fails, stop and say the grounding server is
unavailable, then offer the static structural analysis instead. Do not fabricate a plan.

## Procedure

1. `dctm_repo_profile` — RDBMS, Content Server version, superuser status (this determines whether
   the security views `_sp`/`_rp` are in play).
2. `dql_validate` — reject anything that is not a `SELECT`.
3. `dctm_type_schema` for each type in `FROM` — build the hierarchy and attribute map.
4. `dql_generated_sql` — the actual SQL (`EXECUTE get_last_sql`).
5. `dql_explain_plan` — the normalized plan tree.
6. `dctm_statistics` and `dctm_indexes` for every table appearing in the plan.

## Output

### 1. What you wrote
The DQL, plus one sentence on its apparent intent.

### 2. What Documentum generated
The SQL, formatted and readable. Then annotate the parts the developer did not write:

- type-hierarchy `_s` joins → "you pay this because `my_contract` is 3 levels below `dm_sysobject`"
- `_r` joins → "you pay this because `keywords` is a repeating attribute"
- `_sp`/`_rp` views → "you pay this because the session is not a superuser"
- `DISTINCT` → "the server added this to suppress duplicates from the `_r` join"

### 3. The hidden join graph
ASCII diagram: tables, join keys, and the row count of each table from `dctm_statistics`.

### 4. The plan, translated
For every significant plan node, three columns: **what the database did**, **why**, **which DQL
construct caused it**. Vendor plan vocabulary is not useful to a DQL author — translate it.

Flag explicitly:
- estimated vs actual row divergence >10× → statistics problem, not a query problem
- any full scan on a table with >100 000 rows
- any sort or hash spill to temp
- last-analyzed dates older than 30 days

### 5. The three sentences that matter
Where the time goes, why, and what would change it most. If the answer is "refresh statistics", say
that and stop — do not manufacture a rewrite for a statistics problem.

Do not propose a rewrite in this command; that is `/dql-optimize`.
