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

**Detection tier** — every rule below is labelled, and the label is load-bearing:

| Label | Meaning |
|---|---|
| `detected` | `tools/dql_lint.py` fires it deterministically. It appears in CI, in SARIF and in PR annotations whether or not an agent is involved. |
| `review judgement` | Documented for the agent and the reviewer to apply, but **no detector exists** — it cannot be, because deciding it needs the schema, the data distribution or the caller's intent. Absence of a finding is not evidence of absence. |

Five rules stay `review judgement` on purpose: DQL-016, DQL-025, DQL-026, DQL-027 and DQL-030.
Each needs a fact the statement text does not carry — which subtype the caller actually handles,
how the session is managed, whether reference data could be cached, whether soft-deleted objects
belong in the result. A detector for these would be guessing, and a guessing gate gets ignored.

**Detection mechanism** — `detected` rules are either regex-matched over whitespace-normalized
text or, where the anti-pattern is structural rather than textual, decided by a named analyzer in
`tools/dql_lint.py` (see the `ANALYZERS` registry and the schema comment at the top of
`tools/rules.yaml`). Analyzer-backed rules — DQL-015, DQL-032, DQL-033, DQL-034, DQL-035 — attach a
note to the finding naming the specific structure found, because one rule id covers several shapes.
Analyzers decline to report anything they cannot decide with confidence: a missed annotation costs
less than a false positive, which costs trust in the whole gate.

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
**info · detected (partly)**

Sorting on a repeating attribute sorts the `_r`-multiplied intermediate set rather than the objects,
so the sort is larger than the result and the per-object ordering is not well defined.

An object with three keywords has three candidate sort positions, so the ordering is not merely
expensive — it is not well defined.

```sql
-- ✗ sorts the multiplied set, on an attribute with no per-object ordering
SELECT r_object_id FROM my_contract WHERE i_latest_flag = TRUE ORDER BY keywords
-- ✓ indexed, single-valued, deterministic, and bounded
SELECT r_object_id FROM my_contract WHERE i_latest_flag = TRUE
 ORDER BY r_modify_date DESC ENABLE (RETURN_TOP 50, OPTIMIZE_TOP 50)
```

**Detected:** sorts on a repeating *system* attribute. Deliberately **not** detected: the mere
presence of an `ANY` predicate alongside an `ORDER BY`. That pairing is common, frequently
unavoidable, and its cost is already governed by DQL-008 and DQL-011 — flagging it would turn this
rule into noise on correct queries.

**Still review judgement:** an unindexed *custom* single-valued attribute. The linter cannot know
which custom attributes are indexed, so check `dctm_indexes` rather than reading silence as proof the
sort is cheap. A sort that spills to disk is DQL-012 together with DQL-006.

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
**info · detected**

Branches on different attributes cannot be served by one index access path. The optimizer must
either scan or build one access path per branch and de-duplicate the union — and when the attributes
sit on different levels of the type hierarchy, each branch drags in its own `_s` join.

```sql
-- ✗ two attributes, so two access paths (the finding names them)
WHERE object_name = 'x' OR subject = 'x'
-- ✓ one attribute — an IN list, one access path. This does NOT fire.
WHERE contract_status IN ('DRAFT', 'ACTIVE')
-- ✓ or, where the intent is "any field mentions x", route to full text
SEARCH DOCUMENT CONTAINS 'x'
```

Detected by the `or_chain` analyzer, which reports only OR groups whose branches touch **more than
one attribute**, at any nesting depth. A same-attribute `OR` is a fine IN-list candidate and is not
reported; an `OR` inside a string literal is not an `OR` at all and is not reported either.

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
**minor · detected**

A subquery in the projection is evaluated once per returned row, so its cost is multiplied by the
result size instead of paid once. Under the security views every evaluation re-enters the `_sp` view
and re-evaluates ACLs.

```sql
-- ✗ one count per returned contract
SELECT r_object_id,
       (SELECT count(*) FROM my_invoice WHERE contract_id = c.r_object_id) AS invoice_count
  FROM my_contract c WHERE c.i_latest_flag = TRUE
-- ✓ resolve it in a second bounded query and stitch in the client, or express it as a join
```

Detected by the `subquery_in_projection` analyzer, which isolates the text between the top-level
`SELECT` and its matching `FROM` — so a subquery in the `WHERE` clause, which is normal, is not
reported.

---

### DQL-033 — Duplicated, subsumed and contradictory predicates <a id="dql-033"></a>
**major · detected**

Two problems in one rule, because one analyzer finds both.

**Redundancy costs a plan, not just a comparison.** A duplicated predicate is evaluated twice, and
worse, the optimizer multiplies the two selectivities as though the predicates were independent. That
pushes the row estimate far below the truth and produces a nested loop where a hash join belonged —
so the visible symptom is a bad join method, several steps removed from the cause.

**Contradiction is a correctness defect.** A contradictory pair returns an empty result set whatever
the data holds. It almost always means a query builder appended a filter twice.

```sql
-- ✗ stated twice
WHERE contract_status = 'ACTIVE' AND contract_status = 'ACTIVE'
-- ✗ always empty — this is a bug, not a slow query
WHERE contract_status = 'ACTIVE' AND contract_status = 'DRAFT'
-- ✗ two lower bounds; only the tighter one does anything
WHERE amount > 100 AND amount > 5
-- ✗ an empty range
WHERE invoice_date >= DATE('01/02/2026 00:00:00','mm/dd/yyyy hh:mi:ss')
  AND invoice_date <  DATE('01/01/2026 00:00:00','mm/dd/yyyy hh:mi:ss')
-- ✗ one pattern subsumes the other
WHERE object_name LIKE 'inv%' AND object_name LIKE 'invoice%'
-- ✓ a half-open range is two bounds in OPPOSITE directions on a non-empty interval
WHERE invoice_date >= DATE('01/01/2026 00:00:00','mm/dd/yyyy hh:mi:ss')
  AND invoice_date <  DATE('01/02/2026 00:00:00','mm/dd/yyyy hh:mi:ss')
```

The `redundant_predicates` analyzer examines **pure `AND` chains only**. A top-level `OR` makes the
clause a disjunction, where none of these inferences hold, so it declines rather than guesses. It
also declines when a bound is a bind parameter, a function call or a `DATE()` form it cannot order —
it will not claim an empty range it cannot prove. The finding names the specific pair.

**Fixing it:** delete the duplicate; keep the tighter of two same-direction bounds; for a
contradiction, decide which predicate expresses the intent and then **read the code that assembled
the clause** — a hand-written `WHERE` rarely contradicts itself, so the defect is usually upstream in
the builder (and see DQL-018 and DQL-023).

---

### DQL-034 — Nested `IN (SELECT ...)` <a id="dql-034"></a>
**major · detected**

Each level is a separate result set the server materializes, and every level below the first is
re-entered through the security views — so ACL evaluation is paid once per level. Documentum does not
flatten these the way a hand-written SQL optimizer often can, and the plan degrades sharply as soon
as the innermost set stops being tiny.

```sql
-- ✗ depth 2
WHERE r_object_id IN (
        SELECT r_object_id FROM my_link
         WHERE parent_id IN (SELECT r_object_id FROM my_root WHERE region = 'EMEA'))
-- ✓ depth 1 — this does NOT fire; a single level of IN is the recommended fix for DQL-008
WHERE r_object_id IN (SELECT r_object_id FROM my_contract WHERE ANY counterparties = 'ACME Corp')
```

Detected by the `in_subquery_depth` analyzer: it fires only when one `IN (SELECT ...)` is *inside*
another's parentheses. This matters — a single level of `IN (SELECT ...)` is the prescribed
remediation for DQL-008, so flagging depth 1 would put two rules in direct conflict.

**Fixing it:** flatten to one level; or resolve the innermost set into an explicit id list where it
is small and stable (Oracle caps `IN` lists at 1000 elements); or, where the nesting is a genuine
hierarchy walk, run it as staged bounded queries so each stage is separately measurable.

---

### DQL-035 — Correlate `EXISTS` on `r_object_id` <a id="dql-035"></a>
**minor · detected**

Two shapes, both worth knowing, and the first is not a performance problem at all.

An **uncorrelated** `EXISTS` does not depend on the outer row, so it is a constant test written as a
per-row one. If it evaluates false the whole statement returns nothing regardless of the data — a
correctness trap that reads like a working query.

An `EXISTS` **correlated on something other than `r_object_id`** joins on a column that is usually
unindexed. `r_object_id` is the primary key of every `_s` table (see
[`documentum-schema-model.md`](documentum-schema-model.md)), so correlating on it is the one join the
physical model always supports.

```sql
-- ✗ uncorrelated: nothing ties the subquery to the outer row
WHERE EXISTS (SELECT r_object_id FROM my_archive WHERE archived_flag = TRUE)
-- ✗ correlated, but on an unindexed business key
WHERE EXISTS (SELECT i.r_object_id FROM my_invoice i WHERE i.contract_code = c.contract_code)
-- ✓ correlated on the primary key
WHERE EXISTS (SELECT i.r_object_id FROM my_invoice i WHERE i.contract_id = c.r_object_id)
```

This is also the target form for DQL-013: when you rewrite a `NOT IN` as `NOT EXISTS`, DQL-035 is
what checks you correlated it properly rather than just swapping the keyword.

---

### DQL-036 — ACL and group-membership predicates <a id="dql-036"></a>
**major · detected**

The security views are *already* filtering your query. An explicit ACL predicate is therefore a
second, hand-rolled evaluation of security layered on top of the one the Content Server is doing for
you — and the tables involved explode before they filter:

| Form | Why it costs | Typical intent |
|---|---|---|
| `FROM dm_acl` / `dm_acl` in a subquery | Queries the ACL objects themselves, unfiltered by the views | Administrative audit |
| `r_accessor_name` | `dm_acl_r` holds one row per accessor per ACL | ACL-entry inspection |
| `i_all_users_names` | The **transitive closure** of group membership — one row per user per group, expanded through nesting | "Is this user in that group" |
| `acl_name` / `acl_domain` | Cheapest of the four, but see the inheritance problem below | "Objects with this ACL" |

**The inheritance problem is the reason this rule exists.** An object's ACL is not necessarily set on
the object. It is inherited — from the folder it was filed in, from its type's default, or from the
owner's default — and **that inheritance is invisible in the DQL**. So `WHERE acl_name = 'contract_acl'`
silently means something different for objects created down different paths, and it stops being true
the moment somebody re-files an object or changes a folder default. See
[**Where an ACL comes from**](documentum-schema-model.md#where-an-acl-comes-from), which is the piece
of the physical model developers most often have never seen.

```sql
-- ✗ restating security the _sp view is already applying
SELECT r_object_id FROM my_contract WHERE acl_name = 'contract_acl' AND i_latest_flag = TRUE
-- ✓ "objects this user can see" is already implicit — do not restate it
SELECT r_object_id FROM my_contract WHERE i_latest_flag = TRUE
```

**Fixing it:** where the intent is "objects this user can see", delete the predicate — that is what
the `_sp`/`_rp` views do. Where the intent is genuinely administrative, bound the query hard and run
it out of hours. Where the predicate is correct and necessary, suppress it with a reason:

```sql
-- dql-lint:disable=DQL-036 reason="ACL audit report; runs nightly, bounded by RETURN_TOP 5000"
```

The `acl_name` form is the one most often legitimately suppressed. That is expected — the value of
the rule is that the decision gets made and recorded once, instead of the cost staying invisible.

---

### DQL-037 — `ENABLE(ROW_BASED)` changes the result-set shape <a id="dql-037"></a>
**major · detected**

`ROW_BASED` switches the server from object-based to row-based evaluation: one row per
repeating-attribute combination instead of one row per object. **That is not a tuning setting, it is a
different result set.** A caller that counts rows, paginates, or assumes one row per object now gets
silently wrong answers.

It matters because of *why* it usually appears: somebody added it to make a DQL-008 or DQL-011 finding
go away. That trades a performance finding for a correctness defect, which is the worst possible
direction for this capability to push anyone.

```sql
-- ✗ shape changed, nobody told the consumers
WHERE ANY keywords = 'urgent' AND ANY counterparties = 'ACME Corp'
 ENABLE (ROW_BASED, RETURN_TOP 500)

-- ✓ preferred: the DQL-008 remediation keeps one row per object
WHERE ANY keywords = 'urgent'
  AND r_object_id IN (SELECT r_object_id FROM my_contract WHERE ANY counterparties = 'ACME Corp')

-- ✓ also acceptable: ROW_BASED where the row-per-value shape IS the requirement
-- semantic-delta: returns one row per keywords value, not one per object. The CSV export needs
--   exactly that. Confirmed with the job owner 2026-08-14; any new consumer must be told.
 ENABLE (ROW_BASED, RETURN_TOP 500, OPTIMIZE_TOP 500)
```

The `-- semantic-delta:` marker is a **directive comment**: it survives comment stripping so the rule
can tell an acknowledged shape change from a silent one (see `DIRECTIVE_COMMENTS` in
`tools/dql_lint.py` — `-- hint:` for DQL-009 works the same way). Only the marker survives, never the
prose, so an explanation can never accidentally satisfy or trigger another rule. A plain comment does
**not** silence this rule.

This rule does not say "never use `ROW_BASED`". It says "do not change the shape silently".

---

### DQL-038 — Prefer `UNION ALL` over `UNION` <a id="dql-038"></a>
**minor · detected**

`UNION` de-duplicates, which means a sort or hash aggregate over both branches combined, *after* both
have been fully evaluated. Each branch is also independently type-expanded and independently
security-filtered, so ACL cost is paid per branch rather than once.

```sql
-- ✗ the branches select different types, so no duplicate can exist and the sort removes nothing
SELECT r_object_id, object_name FROM my_contract WHERE contract_status = 'ACTIVE'
 UNION
SELECT r_object_id, object_name FROM my_invoice WHERE invoice_status = 'OPEN'
-- ✓ and each branch can now be bounded independently, which UNION prevented
... ENABLE (RETURN_TOP 100, OPTIMIZE_TOP 100)
 UNION ALL
... ENABLE (RETURN_TOP 100, OPTIMIZE_TOP 100)
```

Branches selecting different types cannot produce a duplicate row, which is the common case. Where
duplicates genuinely are possible, check first whether one branch with an `IN` list says the same
thing — and mind DQL-015 if that turns into an `OR` across attributes.

---

### DQL-039 — `i_chronicle_id` with no version discriminator <a id="dql-039"></a>
**major · detected**

`i_chronicle_id` is stable across every version of an object. That is precisely why filtering on it
alone is wrong: the predicate matches the **whole version tree**, so a document with 40 versions
contributes 40 rows.

This one is almost never reported as a performance problem. It arrives as "the UI shows the same
document 40 times" — and the usual response is to add `DISTINCT`, which hides the symptom and buys a
DQL-011 finding instead of fixing anything.

```sql
-- ✗ matches every version in the tree
WHERE i_chronicle_id = '0900001234abcdef'
-- ✓ the current version
WHERE i_chronicle_id = '0900001234abcdef' AND i_latest_flag = TRUE
-- ✓ a specific symbolic version
WHERE i_chronicle_id = '0900001234abcdef' AND ANY r_version_label = '1.3'
```

If every version genuinely is wanted, say so in the statement's comment and add a deterministic
`ORDER BY` — the chronicle predicate alone does not guarantee version order. See
[`documentum-schema-model.md`](documentum-schema-model.md) for the identity-attribute table.

---

### DQL-040 — Virtual-document traversal expands recursively <a id="dql-040"></a>
**minor · detected**

`IN DOCUMENT` and `IN ASSEMBLY` walk the containment structure through `dmr_containment`, and with
`DESCEND` the walk is recursive. Cost grows with the **breadth and depth of the virtual document**,
not with the size of the result — so it is one of the few constructs where a query returning ten rows
can take a minute. Each level is security-filtered too, and binding rules mean the components resolved
can depend on version labels rather than being fixed.

```sql
-- ✗ recursive over the whole binder
WHERE IN DOCUMENT ID('0900001234abcdef') DESCEND USE ASSEMBLIES
-- ✓ one level, bounded — the viewer expands nodes on demand
WHERE IN DOCUMENT ID('0900001234abcdef')
 ENABLE (RETURN_TOP 200, OPTIMIZE_TOP 200)
```

**This rule asks you to bound the traversal, not to avoid it** — traversing a virtual document is
often the entire feature. Drop `DESCEND` where one level suffices, bound the result, and cache resolved
component ids where the same structure is walked repeatedly. If it is required and already bounded,
suppress with a reason.

> **Not covered:** literal `INCLUDE` / `EXCLUDE` version-scoping keywords. They are not in this
> repository's documented DQL construct table
> ([`dql-core.instructions.md`](../.github/instructions/dql-core.instructions.md)) and the exact
> syntax is version-specific, so no rule was written for them rather than guessing — see *Never invent
> DQL syntax* in [`dql-optimization-method`](../.github/skills/dql-optimization-method/SKILL.md). If
> your Content Server version supports them, confirm the syntax against the DQL Reference and open a
> rule PR per `governance.md`.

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
