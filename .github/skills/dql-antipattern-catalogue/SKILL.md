---
name: dql-antipattern-catalogue
description: The Documentum DQL anti-pattern rule catalogue (DQL-000 to DQL-040) and how to triage findings against it. Use when reviewing DQL, DFC/DFS Java, or D2 configuration for query performance problems; when a dql_lint finding needs explaining, prioritizing or suppressing; when deciding how serious a query defect is; or whenever a DQL-nnn rule ID appears in a question, a PR comment or CI output.
argument-hint: A file, folder or DQL statement to triage
---

# DQL anti-pattern catalogue

Rule IDs are the shared vocabulary across the linter, chat, PR comments and commit messages.
**Always cite the ID.** "This is a DQL-002" is actionable; "the LIKE looks slow" is not.

## Detect first, reason second

The linter is ground truth for *which* rules fired. Do not re-derive its findings by reading —
run it, then explain, prioritize and remediate what it reports:

```bash
python tools/dql_lint.py --format json <file-or-folder>     # for you
python tools/dql_lint.py --format text <file-or-folder>     # for a human
echo "SELECT ..." | python tools/dql_lint.py --stdin        # a single statement
```

Rules marked **review** below are judgement calls the linter deliberately does not attempt. They
are yours to assess, and they are the reason a human review still adds value over the CI gate.

## The catalogue

Full rationale, examples and remediation for every rule:
[`docs/dql-antipatterns.md`](../../../docs/dql-antipatterns.md) — anchor `#dql-nnn`.
The machine-readable source is [`tools/rules.yaml`](../../../tools/rules.yaml).

| ID | Rule | Severity | Detected by | Scope |
|---|---|---|---|---|
| `DQL-000` | Suppression without a reason | major | linter | — |
| `DQL-001` | Do not use `SELECT *` | major | linter | dql |
| `DQL-002` | No leading wildcard in `LIKE` | major | linter | dql |
| `DQL-003` | Keep predicates sargable | major | linter | dql |
| `DQL-004` | `i_latest_flag` instead of `ANY r_version_label = 'CURRENT'` | major | linter | dql |
| `DQL-005` | Constrain to the narrowest type | major | linter | dql |
| `DQL-006` | Bound result sets for interactive consumers | minor | linter | dql |
| `DQL-007` | `FOLDER(..., DESCEND)` expands the subtree | minor | linter | dql |
| `DQL-008` | Multiple `ANY` predicates multiply rows | major | linter | dql |
| `DQL-009` | Hints require justification and an expiry date | minor | linter | dql |
| `DQL-010` | Close collections in `finally` | blocker | linter | java |
| `DQL-011` | `DISTINCT` is a symptom, not a fix | minor | linter | dql |
| `DQL-012` | `ORDER BY` on unindexed or repeating attributes | info | linter (partly) | dql |
| `DQL-013` | Prefer `NOT EXISTS` over `NOT IN` | minor | linter | dql |
| `DQL-014` | `count(*)` on a broad type | major | linter | dql |
| `DQL-015` | `OR` across attributes prevents index use | info | linter | dql |
| `DQL-016` | Implicit type widening | info | review | — |
| `DQL-017` | Compare dates with `DATE()` literals | major | linter | dql |
| `DQL-018` | Always-true predicates | info | review | — |
| `DQL-019` | Cartesian product | blocker | linter | dql |
| `DQL-020` | Use `DF_READ_QUERY` for `SELECT` | major | linter | java |
| `DQL-021` | Set an explicit batch size | info | linter | java |
| `DQL-022` | No queries inside loops (N+1) | blocker | linter | java |
| `DQL-023` | No DQL from unvalidated input | blocker | linter | java |
| `DQL-024` | No `getObject()` inside a result loop | major | linter | java |
| `DQL-025` | Session hygiene | major | review | — |
| `DQL-026` | Pagination | major | review | — |
| `DQL-027` | Cache reference data | info | review | — |
| `DQL-028` | `ENABLE(UNCOMMITTED_READ)` | major | linter (SQL Server) | dql |
| `DQL-029` | `SELECT` with no `WHERE` clause | blocker | linter | dql |
| `DQL-030` | Deleted and unfiled objects | info | review | — |
| `DQL-031` | Prefer type scoping over `r_object_type` string comparison | info | linter | dql |
| `DQL-032` | Subquery in the `SELECT` list | minor | linter | dql |
| `DQL-033` | Duplicated, subsumed and contradictory predicates | major | linter | dql |
| `DQL-034` | Nested `IN (SELECT ...)` | major | linter | dql |
| `DQL-035` | Correlate `EXISTS` on `r_object_id` | minor | linter | dql |
| `DQL-036` | ACL and group-membership predicates | major | linter | dql |
| `DQL-037` | `ENABLE(ROW_BASED)` changes the result-set shape | major | linter | dql |
| `DQL-038` | Prefer `UNION ALL` over `UNION` | minor | linter | dql |
| `DQL-039` | `i_chronicle_id` with no version discriminator | major | linter | dql |
| `DQL-040` | Virtual-document traversal expands recursively | minor | linter | dql |

## Severity means a CI behaviour, not a feeling

| Severity | CI | Meaning |
|---|---|---|
| `blocker` | fails the build | Correctness or security risk, or a certain production incident |
| `major` | annotates | Significant, well-evidenced performance cost |
| `minor` | annotates | Real but context-dependent |
| `info` | annotates | Worth knowing; frequently acceptable |

Do not restate a rule's severity as your own judgement of impact. Severity is the catalogue's
standing classification; **impact is what you assess for this specific call site** — how often it
runs, over how many rows, for how many users. A `minor` on a query in a hot loop outranks a
`major` on an admin screen used twice a month, and saying so is the substance of a good review.

## Ranking findings

1. `blocker` first — these fail CI and are usually correctness or security, not just speed.
2. Then by **total cost**: mean duration × execution frequency. A 200 ms query run 100,000 times a
   day beats a 30-second report run nightly. Use `dctm_slow_queries` where it is available; where it
   is not, say that the ranking is by static judgement.
3. Then by blast radius: a shared service method outranks one screen.

## Suppressing a rule

A suppression needs a reason. One without a reason is itself a `major` finding (DQL-000):

```sql
-- dql-lint:disable=DQL-006 reason="batch export, bounded by the date window"
```

It applies to its own line and the next three. Before suppressing, check that the reason is a
property of the *call site* ("this consumer is inherently bounded"), not a preference ("we do it
this way"). Suppressions are listed in the CI summary so they get re-examined.

## Related

- [`documentum-schema-model`](../documentum-schema-model/SKILL.md) — why these rules exist, in terms
  of the generated SQL
- [`dql-optimization-method`](../dql-optimization-method/SKILL.md) — the end-to-end method once you
  have moved from triage to fixing
