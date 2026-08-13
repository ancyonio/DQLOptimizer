---
name: dql-review
description: Review a file, folder or diff for DQL anti-patterns. Finds and ranks; does not rewrite.
argument-hint: Path to review (file or folder), or leave blank for the current diff
agent: dql-reviewer
tools: ['read', 'search', 'runCommands']
---

# Review DQL

**Target:** ${input:path:File or folder to review — blank for the current branch diff vs origin/main}

---

This is a **read-only review**. Find and rank problems. Do not rewrite code, do not edit files, and
do not run anything against a repository. If the developer wants fixes, they will run `/dql-optimize`.

## Procedure

1. Run the linter and take its output as ground truth:
   ```bash
   # with a path
   python tools/dql_lint.py --format json <path>
   # or, for the current branch
   python tools/dql_lint.py --format json --changed-only --base origin/main
   ```

2. For each finding, add the judgement the linter cannot make:
   - **Is it real here?** A `SELECT *` in a one-row lookup by `r_object_id` is noise; the same rule
     firing on an unbounded type scan is serious. Say which.
   - **What is the blast radius?** A query on a D2 property page runs on every render; a query in a
     nightly job runs once. Weight accordingly.
   - **Which owner fixes it?** Statement-level (developer), client-level (developer),
     schema/statistics (DBA), configuration (D2 configurator).

3. Scan for what the linter cannot see:
   - N+1 query loops (DQL-022) — a query inside a `for`/`while` over ids
   - DQL assembled from unvalidated input (DQL-023) — **blocker**
   - Collections not closed in `finally` (DQL-010)
   - Queries on the write path (auto-naming, auto-linking, save handlers)
   - Repeated identical reference-data queries that should be cached (DQL-027)

## Output

A single findings table, ranked by **expected impact**, not by file order:

| # | Severity | Rule | Location | What | Why it matters here | Owner |
|---|---|---|---|---|---|---|

Then:

- **Blockers** — a short list; these fail CI.
- **Top 3 to fix first** — one line each on the expected benefit. Be specific about *why these three*.
- **Suppressions found** — any `dql-lint:disable` comments, with their stated reasons, so they get
  re-examined rather than accumulating.
- **Not assessed** — anything you could not evaluate statically, so the gap is visible.

Do not pad. If the code is clean, say so in two lines and stop.
