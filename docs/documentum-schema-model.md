# The hidden physical model

Everything in this capability rests on one fact: **the DQL you write is not the SQL that runs.**
This document is the mental model the agent applies and the one every Documentum developer should
carry.

---

## Tables and views, per type

For every type `X`, the Content Server maintains:

| Object | Contents |
|---|---|
| `X_s` | One row per object. All **single-valued** attributes declared by `X`. |
| `X_r` | **Many rows per object.** All **repeating** attributes declared by `X`, keyed by `r_object_id` plus a position index. |
| `X_sv` | View joining `X_s` up the whole type hierarchy to `dm_sysobject_s`. |
| `X_rv` | The repeating-attribute equivalent. |
| `X_sp` / `X_rp` | The same, **plus row-level security**. |

**Attributes live in the table of the type that declares them.** `object_name` lives in
`dm_sysobject_s` no matter which subtype your DQL names. This is the single most common reason a
proposed index gets created on the wrong table.

---

## What a query actually costs

```
SELECT object_name, contract_status
  FROM my_contract
 WHERE ANY keywords = 'urgent'
```

with `my_contract` → `my_base_doc` → `dm_document` → `dm_sysobject`, executed by a normal user:

```
   my_contract_sp                    ← security-applying view
        │
        ├── my_contract_s            contract_status
        │      ⋈ r_object_id
        ├── my_base_doc_s
        │      ⋈ r_object_id
        ├── dm_document_s
        │      ⋈ r_object_id
        └── dm_sysobject_s           object_name, i_latest_flag, owner_name, ...
                 ⋈ r_object_id
             dm_sysobject_r          keywords  ← N rows per object
                 │
                 └── DISTINCT        added by the server to collapse the multiplication
                 +
             ACL evaluation          per row, every time
```

Five joins, a `DISTINCT` and a security predicate — from three lines of DQL, none of which mention
a join.

### The four cost drivers

| Driver | Cost | What you control |
|---|---|---|
| **Type hierarchy depth** | One `_s` join per level, on every query | Type design (long-term); querying the narrowest type (immediate) |
| **Repeating attributes** | One `_r` join per attribute referenced, plus row multiplication and `DISTINCT` | Whether the predicate genuinely needs a repeating attribute (DQL-004, DQL-008) |
| **Security filtering** | ACL evaluation per row for non-superusers | Little, directly — but it makes result-set bounding far more valuable |
| **Projection width** | Each projected attribute may add a table to the join set | Everything (DQL-001) |

---

## Security views — the benchmarking trap

Non-superuser sessions query `_sp`/`_rp`; superuser sessions query `_sv`/`_rv`. The plans can differ
completely.

**A query benchmarked as a superuser and reported as representative is a misleading measurement.**
This is the most common methodological error in Documentum performance work, and it is why
`dql-benchmark-runner` defaults to a non-superuser identity and logs the identity used on every
result.

---

## `r_object_id`

A 16-character hex identifier. The first two characters are the type tag (`09` for
`dm_sysobject`/`dm_document`, `0b` for `dm_folder`, and so on). It is the primary key of every `_s`
table and the join key throughout — which is why `WHERE r_object_id = '...'` is always fast and why
every index recommendation should be evaluated against it.

Related identity attributes worth knowing:

| Attribute | Meaning |
|---|---|
| `i_chronicle_id` | Stable across all versions of an object |
| `i_latest_flag` | Single-valued, indexed marker for the latest version on the current tree |
| `i_folder_id` | **Repeating** — an object can be linked into several folders |
| `i_is_deleted` | Soft-delete marker |
| `i_vstamp` | Optimistic-locking version stamp |

`i_folder_id` being repeating is why folder predicates touch `dm_sysobject_r`, and why
`FOLDER(..., DESCEND)` over a broad subtree is expensive (DQL-007).

---

## Where full text fits

xPlore maintains an index outside the RDBMS. A statement routes to it only if it meets the Content
Server's FTDQL qualification rules — version-specific and strict. A statement that narrowly fails
**falls back to the RDBMS silently**.

Two consequences the agent must always state:

1. **Asynchronous consistency.** A just-saved document may not be findable yet. This decides the
   routing question in any read-your-own-writes use case, regardless of performance.
2. **Linguistic, not literal, matching.** Stemming and tokenization mean full-text results are not a
   drop-in replacement for `LIKE`.

---

## Seeing it for yourself

| Question | How |
|---|---|
| What SQL did that DQL generate? | `EXECUTE get_last_sql` (superuser) — MCP `dql_generated_sql` |
| What is this type's structure? | `DESCRIBE <type>` — MCP `dctm_type_schema` |
| How deep is the hierarchy? | `SELECT name, super_name FROM dm_type WHERE name = '<type>'`, walked up |
| Which attributes are repeating? | `dm_type` / `dmi_dd_attr_info`, or `DESCRIBE` |
| What indexes exist? | MCP `dctm_indexes`; also `ALL_INDEXES` / `sys.indexes` |
| Are statistics current? | MCP `dctm_statistics` |

**`EXECUTE get_last_sql` is the one to remember.** Most Documentum developers have never run it, and
it answers the question their entire performance problem depends on.

---

## Design implications (for new development)

The cheapest DQL optimization is a type model that does not need one:

- **Keep hierarchies shallow.** Every level is a join on every query, forever.
- **Do not make an attribute repeating unless it genuinely is.** A repeating attribute with one value
  per object costs an `_r` join and buys nothing.
- **Put frequently-filtered attributes high enough in the hierarchy** that queries can reach them
  without descending — or on the type actually queried, so the predicate applies before the joins.
- **Design folder structures for breadth, not depth**, if `DESCEND` queries are expected.
- **Decide early which searches are full-text**, so the type model and the index configuration agree.

These are architecture decisions with a ten-year half-life, which is why they are worth raising even
when the immediate ask is "make this query faster".
