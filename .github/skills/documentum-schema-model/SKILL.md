---
name: documentum-schema-model
description: How Documentum DQL becomes vendor SQL — the hidden _s/_r tables, _sv/_sp security views, type-hierarchy joins and per-row ACL evaluation — and the procedure for computing the join set a statement actually implies. Use when reasoning about why a DQL statement is slow, when a query touches repeating attributes or a subtype, when explaining a query's real cost to a developer or DBA, or when deciding where an index belongs.
argument-hint: A DQL statement or a Documentum type name
---

# The hidden physical model

The model itself — tables and views per type, the four cost drivers, `r_object_id` and its
relatives, where full text fits, and the design implications for new types — is documented in
[`docs/documentum-schema-model.md`](../../../docs/documentum-schema-model.md). **Read it when you
need the model.** This skill is the procedure for applying it to a specific statement.

The one fact everything rests on: **the DQL you write is not the SQL that runs.** Three lines of
DQL routinely become a five-table join with a `DISTINCT` and a per-row ACL evaluation, none of
which appear in what the developer wrote. Your job is to make that visible.

## Compute the join set

For the statement in front of you, work out what the server will actually execute. This is the
single highest-value artefact you can give a developer, because it is precisely what DQL conceals.

1. **Resolve the type hierarchy** for every type in the `FROM` clause. Walk from the named type up
   to `dm_sysobject`. Use `dctm_type_schema` if MCP is available; otherwise
   `SELECT name, super_name FROM dm_type WHERE name = '<type>'`, walked upward. **One `_s` join per
   level, paid on every row of every execution.**
2. **Locate each attribute.** An attribute lives in the table of the type that *declares* it, not
   the type you queried — `object_name` is always on `dm_sysobject_s`. Getting this wrong is the
   most common reason a recommended index lands on the wrong table.
3. **Add an `_r` join per repeating attribute referenced**, whether in the projection or the
   predicate. Each one multiplies rows and usually forces a server-added `DISTINCT`. Two `ANY`
   predicates on different repeating attributes produce a cross product before filtering (DQL-008).
4. **Substitute the security view.** A non-superuser session queries `_sp`/`_rp` and pays ACL
   evaluation per row; a superuser queries `_sv`/`_rv`. The plans can differ completely.
5. **Add folder joins.** `i_folder_id` is repeating, so any folder predicate touches
   `dm_sysobject_r`; `FOLDER(..., DESCEND)` first expands to the set of folder ids in the subtree
   (DQL-007).
6. **Count the projection.** Every projected attribute can pull in another `_s` table (DQL-001).

Then render it. A developer who sees five joins and an ACL evaluation behind their three-line query
understands the fix without being argued into it:

```
   my_contract_sp                    ← security-applying view
        ├── my_contract_s            contract_status
        ├── my_base_doc_s
        ├── dm_document_s
        └── dm_sysobject_s           object_name, i_latest_flag
                 ⋈ dm_sysobject_r    keywords  ← N rows per object
                 └── DISTINCT        added by the server
                 +  ACL evaluation   per row, every time
```

## State what you could not verify

Say which parts of the join set are derived from the live schema and which from the static model.
If `dctm_type_schema` was unavailable, the hierarchy is *assumed* — a custom type could add levels
you cannot see, so the join count is a lower bound. Tag the cost claim `[HEURISTIC]` and say why.

## The benchmarking trap

**Never present a superuser measurement as representative.** Superuser sessions bypass the
`_sp`/`_rp` security views entirely, so they skip the per-row ACL evaluation that dominates real
user cost. If `dctm_repo_profile` returns `is_superuser` as `null`, session privilege is
*unverified* — you cannot claim the timing reflects an end user, and you must say so.

## Where this points

| The join set shows | The rule | The fix |
|---|---|---|
| Deep type-hierarchy chain | DQL-005 | Query the narrowest type that satisfies intent |
| `_r` join + server `DISTINCT` | DQL-004, DQL-008, DQL-011 | Remove the cause, not the `DISTINCT` |
| Wide projection pulling extra `_s` tables | DQL-001 | Project only what the caller consumes |
| Folder subtree expansion | DQL-007 | Bounded folder set, or an indexed metadata predicate |
| ACL evaluation over an unbounded set | DQL-006 | Bound the result set — ACL cost is per row |

The cheapest optimization is a type model that never needed one; `docs/documentum-schema-model.md`
closes with the design implications, which are worth raising when the immediate ask is only "make
this faster".

## Related

- [`dql-antipattern-catalogue`](../dql-antipattern-catalogue/SKILL.md) — the rule IDs cited above
- [`dql-plan-reading`](../dql-plan-reading/SKILL.md) — confirming the join set against a real plan
