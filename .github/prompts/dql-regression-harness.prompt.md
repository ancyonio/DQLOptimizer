---
name: dql-regression-harness
description: Generate a repeatable harness that proves a rewrite is semantically equivalent and then measures it.
argument-hint: Provide the original DQL and the rewritten DQL
agent: dql-benchmark-runner
tools: ['read', 'edit', 'runCommands', 'dctm_repo_profile', 'dql_validate', 'dql_measure']
---

# Build a regression harness

**Original**
```
${input:dql_before:The original DQL}
```

**Rewrite**
```
${input:dql_after:The optimized DQL}
```

---

## Non-negotiable order

**Equivalence first, timing second.** A faster query that returns a different result set is a defect,
not an optimization. Do not report timings until equivalence has passed — and if it fails, report the
failure and stop.

## The harness must

1. **Refuse production.** Call `dctm_repo_profile` and abort if `production` is true. This check is in
   the harness itself, not just in your reasoning.
2. **Assert equivalence.**
   - row count equal
   - checksum of `r_object_id` values, sorted, equal
   - if the queries project attributes, checksum of the full ordered projection
   - report the first N differing ids when they are not equal — a diff is far more useful than a
     boolean
3. **Run under a realistic identity.** Default to a **non-superuser** account, because superuser
   sessions bypass the security views and produce timings that do not represent real users. Make the
   identity an explicit, logged parameter.
4. **Separate cold and warm.** First run after cache clearing is reported separately; report the
   median of warm runs, not the mean, and report the spread. Default 5 warm runs.
5. **Vary the parameters.** If the query is parameterized, run across a representative parameter set —
   a single parameter value hides parameter-sniffing and data-skew effects entirely.
6. **Record provenance.** Repository, Content Server version, RDBMS, identity, timestamp, row counts,
   both statements. A measurement without provenance is not evidence.

## Output

1. A runnable harness file under `tests/` (Python + MCP, or a `.dql` script pair plus a runner —
   match whatever this repository already uses; check before inventing a convention).
2. A results template that fits the Section 6.3 evidence block, so numbers flow straight into the PR.
3. A one-paragraph **interpretation guide**: what result would mean "ship it", what would mean
   "investigate", and what would mean "reject the rewrite". Decide the thresholds before seeing the
   numbers.

## Reporting rule

Report medians and spread, not best-case. Report the cold run. If variance across runs exceeds ~20%,
say the result is inconclusive and recommend more runs or a quieter environment — do not report a
noisy mean as a finding.
