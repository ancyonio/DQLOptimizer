---
name: dql-explain-to-dba
description: Produce a DBA-facing brief that carries DQL intent, the generated SQL, the plan and a specific ask.
argument-hint: Paste the DQL statement to escalate
agent: dql-index-advisor
tools: ['read', 'dctm_repo_profile', 'dql_generated_sql', 'dql_explain_plan', 'dctm_type_schema', 'dctm_indexes', 'dctm_statistics']
---

# Brief the DBA

```
${input:dql:The DQL statement}
```
**Business context:** ${input:context:What this query is for, and what "acceptable" looks like}

---

## Why this command exists

DBAs see SQL with no intent. Developers see DQL with no plan. Almost every long-running Documentum
performance argument is that gap. This brief carries both across it.

Write for a DBA who is expert in the RDBMS and knows **nothing** about Documentum. Explain the
Documentum-specific parts; assume nothing about DQL, `_s`/`_r` tables, or security views. Do not
explain the RDBMS to them.

## Output — one page, this structure

### 1. The ask
Two sentences, at the top. What you need from them and by when. Not the background — the ask.

### 2. What the application is trying to do
Business intent in plain language. Frequency, concurrency, who is waiting, and the latency target.

### 3. Why the SQL looks like that
The generated SQL, with the Documentum-specific parts annotated:
- "The `_s` tables are the single-valued attribute tables — one per level of the type hierarchy.
  This query touches three levels, so three joins on `r_object_id` are structural, not accidental."
- "`dm_sysobject_r` holds repeating attributes — one row per value. That is why the `DISTINCT` is there."
- "`_sp`/`_rp` are security-applying views; the ACL evaluation is added by the Content Server and
  cannot be removed from the SQL."

This section is the whole point of the brief. Without it a DBA will propose fixes that Documentum
cannot accept.

### 4. The plan
The plan, with the problem nodes marked and the row-count evidence beside them. Estimated vs actual.

### 5. What we have already done at the application layer
The rewrites applied and what they bought — with measurements. This tells the DBA the application
team has done its part and this is a genuine escalation, not an outsourced problem.

### 6. Specific requests
Numbered, each independently actionable, each with evidence and an estimated cost:

1. `<statistics refresh / index / configuration>` — evidence, expected effect, estimated cost
2. ...

### 7. What we cannot change
Documentum-imposed constraints: the type hierarchy joins, the security views, the generated SQL
shape. Being explicit here prevents a round of suggestions the platform cannot accept and saves both
sides a week.

### 8. How we will verify
The measurement that will confirm the fix worked, and who runs it.
