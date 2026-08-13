---
name: dql-batch-triage
description: Turn a slow-query export into a root-cause-clustered, cost-ranked remediation backlog.
argument-hint: Path to the slow-query export (CSV/JSON from AWR, Query Store, or the Content Server log)
agent: dql-migration-scout
tools: ['read', 'search', 'edit', 'runCommands', 'dctm_repo_profile', 'dctm_slow_queries', 'dctm_type_schema']
---

# Triage a slow-query backlog

**Input:** ${input:path:Path to the slow-query export — or blank to pull from MCP `dctm_slow_queries`}
**Window:** ${input:window:Time window, e.g. "last 7 days"}

---

## The trap to avoid

Do not rank by **single-execution duration**. The 40-second nightly report matters less than the
180 ms query that runs 2 million times a day. Rank by **total cost = mean duration × executions**,
and show both components so the reader can see why the order is what it is.

## Procedure

1. Parse the export. Normalize each statement: strip literals and whitespace so that queries
   differing only by parameter value collapse into one **pattern**.
2. Run the linter over the extracted patterns:
   ```bash
   python tools/dql_lint.py --format json --stdin
   ```
3. **Cluster by root cause, not by text.** Group patterns whose fix is the same fix. Typical clusters:
   - unbounded result sets (DQL-006)
   - non-sargable predicates (DQL-002/003)
   - repeating-attribute joins (DQL-004/008)
   - unconstrained type scans (DQL-005)
   - folder-descend expansion (DQL-007)
   - stale statistics (not a DQL problem at all — separate this cluster explicitly)
   - N+1 client loops (DQL-022)
4. For each cluster, estimate the **remediation multiplier**: how many distinct call sites one fix
   would resolve. A single instruction change that fixes 40 call sites outranks a heroic rewrite of one.
5. Locate call sites in the codebase with `search`, so each backlog item has a file and line.

## Output

Write `docs/remediation-backlog.md` containing:

### Summary
Total patterns, total measured cost, and the share attributable to the top 3 clusters. One paragraph,
no preamble.

### Clusters, ranked by total cost
| # | Cluster | Patterns | Total cost | Rule IDs | Fix multiplier | Effort | Owner |
|---|---|---|---|---|---|---|---|

### Backlog items
One per cluster, formatted as a ready-to-file GitHub issue using
`.github/ISSUE_TEMPLATE/dql-slow-query.yml`, so `dql-optimizer` can be assigned directly:

```
Title:    [DQL] <cluster name> — <n> patterns, <total cost>
Rules:    DQL-0xx
Sites:    path:line, path:line, ...
Sample:   <one representative statement>
Observed: <mean ms> × <executions> = <total>
Fix:      <one sentence>
Effort:   S | M | L
```

### Quick wins
Anything fixable in under an hour with a measurable effect. Put this section first if it is
substantial — it builds the credibility that funds the rest of the programme.

### Not a query problem
Items whose root cause is statistics, infrastructure, caching or architecture. Route them to the
right owner rather than leaving them in the DQL backlog to rot.
