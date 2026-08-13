---
name: DFC / DFS client query patterns
description: Java client-side rules for executing DQL through DFC/DFS — collections, batching, sessions, caching.
applyTo: "**/*.java"
---

# DFC / DFS client query patterns

Half of "slow DQL" in a Java codebase is not the DQL. It is how the client executes and consumes it.

## DQL-010 — always close collections in `finally`

```java
// ✗ collection leaks on exception; session query slots exhaust; later queries block or fail
IDfCollection col = query.execute(session, IDfQuery.DF_READ_QUERY);
while (col.next()) { ... }
col.close();

// ✓
IDfCollection col = null;
try {
    col = query.execute(session, IDfQuery.DF_READ_QUERY);
    while (col.next()) {
        ids.add(col.getString("r_object_id"));
    }
} finally {
    if (col != null && col.getState() != IDfCollection.DF_CLOSED_STATE) {
        col.close();
    }
}
```

## DQL-020 — use the right execute mode

| Mode | Use for |
|---|---|
| `DF_READ_QUERY` | `SELECT` — the default for everything this repository optimizes |
| `DF_EXEC_QUERY` | DDL/DML DQL |
| `DF_QUERY` | Legacy; avoid |
| `DF_CACHE_QUERY` | Read-only queries whose results tolerate cache staleness |

Using `DF_EXEC_QUERY` for a `SELECT` is a correctness and performance smell — flag it.

## DQL-021 — set batch size for large result sets

`IDfQuery.setBatchSize(n)` controls rows fetched per round trip. The default is often far too small
for a large collection, turning one query into thousands of network round trips.

```java
IDfQuery q = new DfQuery(dql);
q.setBatchSize(500);        // tune to row width; 100–1000 is the usual band
```

Measure before and after — batch size interacts with row width and memory.

## DQL-022 — never loop a query (N+1)

```java
// ✗ one query per id — the single most common Documentum performance defect in Java
for (String id : ids) {
    IDfCollection c = new DfQuery(
        "SELECT object_name FROM my_contract WHERE r_object_id = '" + id + "'")
        .execute(session, IDfQuery.DF_READ_QUERY);
    ...
}

// ✓ one query, chunked to keep the IN list within RDBMS limits (Oracle: 1000)
for (List<String> chunk : Lists.partition(ids, 900)) {
    String inList = chunk.stream().map(i -> "'" + i + "'").collect(joining(","));
    String dql = "SELECT r_object_id, object_name FROM my_contract "
               + "WHERE r_object_id IN (" + inList + ")";
    ...
}
```

Better still where the ids came from a query: express the whole thing as one DQL statement with a
subquery, so the set never leaves the server.

## DQL-023 — do not build DQL by uncontrolled string concatenation

Concatenated DQL is a DQL-injection risk and defeats any plan reuse. Validate and escape inputs
(single quotes doubled), use a query-builder, or use DFS parameterized queries. Flag any
concatenation of an unvalidated request parameter into a DQL string as a **blocker**.

## DQL-024 — do not fetch objects you only need to count or list

```java
// ✗ materializes every object through the object layer
IDfCollection c = new DfQuery("SELECT r_object_id FROM my_contract WHERE ...")
        .execute(session, IDfQuery.DF_READ_QUERY);
int n = 0;
while (c.next()) { session.getObject(c.getId("r_object_id")); n++; }

// ✓
IDfCollection c = new DfQuery("SELECT count(*) AS n FROM my_contract WHERE ...")
        .execute(session, IDfQuery.DF_READ_QUERY);
```

`getObject()` inside a result loop is an N+1 in disguise. Project the attributes you need in the DQL.

## DQL-025 — session hygiene

- Get sessions from the session manager and release them in `finally`; never cache an `IDfSession`
  across requests in a web application.
- Do not hold a session open across a long-running loop — it holds server resources and can pin
  transaction state.
- Be explicit about the identity you are running as. A query benchmarked under a superuser session
  bypasses the security views and is **not** a valid benchmark for end users.

## DQL-026 — pagination

Do not paginate by fetching everything and discarding. Bound the query
(`ENABLE(RETURN_TOP n, OPTIMIZE_TOP n)`) and use a stable sort key. For deep pagination, prefer
keyset pagination on an indexed, monotonic column over offset-style skipping.

## DQL-027 — result caching

Reference data (dictionaries, type lists, folder trees) queried on every request is a caching
problem, not a tuning problem. Recommend an application-level cache with an explicit invalidation
strategy before recommending an index.

## When reviewing Java

Extract DQL from string literals and concatenations and run `tools/dql_lint.py` over the file — it
handles literal extraction. Report client-side findings (this file's rules) separately from
statement-level findings, because the remediation owner is usually different.
