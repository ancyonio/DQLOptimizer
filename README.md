# DQL Copilot Optimizer

A GitHub Copilot–native capability for optimizing OpenText Documentum DQL: instructions, prompt
files, custom agents, an MCP grounding server, and a deterministic linter with a CI gate.

**Full specification:** [`SPEC.md`](SPEC.md)

---

## Why

DQL is not SQL. Every DQL statement is translated by the Content Server into vendor SQL against a
hidden, normalized, security-filtered schema. Three lines of DQL routinely become a five-table join
with a `DISTINCT` and a per-row ACL evaluation — none of which appear in what the developer wrote.

The people who write DQL cannot see the generated SQL. The DBAs who can see the plan cannot see the
intent. This repository closes that gap inside the editor and the pull request.

---

## Five-minute demo

```bash
git clone <this repo> && cd dql-copilot-optimizer
pip install pyyaml

# 1. See the deterministic layer find real anti-patterns
python tools/dql_lint.py --format text samples/before/

# 2. See the optimized corpus come back clean
python tools/dql_lint.py --format text samples/after/

# 3. Lint a single statement from stdin
echo "SELECT * FROM dm_sysobject WHERE object_name LIKE '%invoice%'" \
  | python tools/dql_lint.py --stdin

# 4. Run the regression tests
pip install pytest && python -m pytest tests/ -q
```

Then open the repository in VS Code with Copilot and try:

```
/dql-review samples/before/ContractService.java
/dql-optimize
```

---

## What you get

| Layer | Files | Delivers |
|---|---|---|
| **Knowledge** | `.github/copilot-instructions.md`, `.github/instructions/*` | Every Copilot completion and chat turn grounded in Documentum schema behaviour. No user action needed |
| **Depth on demand** | `.github/skills/*/SKILL.md` | `dql-optimization-method`, `dql-antipattern-catalogue`, `documentum-schema-model`, `dql-plan-reading` — loaded by the model when relevant, so asking "why is this query slow?" gets the full method without knowing a `/command` exists |
| **Workflow** | `.github/prompts/*.prompt.md` | `/dql-optimize`, `/dql-review`, `/dql-explain-plan`, `/dql-index-advisor`, `/dql-to-ftdql`, `/dql-regression-harness`, `/dql-batch-triage`, `/dql-explain-to-dba` |
| **Autonomy** | `.github/agents/*.agent.md` | `dql-optimizer`, `dql-reviewer`, `dql-index-advisor`, `dql-benchmark-runner`, `dql-migration-scout` — in VS Code, Copilot CLI, and assignable to GitHub issues |
| **Grounding** | `mcp/dctm-dql-mcp/`, `.vscode/mcp.json` | Real generated SQL, real plans, real schema, real timings. Turns advice into evidence |
| **Enforcement** | `tools/dql_lint.py`, `.github/workflows/dql-lint.yml`, `AGENTS.md` | Blocker-severity defects fail the build |

---

## The design decision that matters

**Deterministic where possible, generative where necessary.**

Pattern detection and CI gating are a Python rule engine — reproducible, auditable, no model
variance. Rewriting, trade-off reasoning and plan interpretation are the model.

And one hard rule on top: **the agent may not claim a performance improvement it has not measured.**
Every claim is tagged `[MEASURED]`, `[PLAN-DERIVED]` or `[HEURISTIC]`, and every rewrite states its
semantic delta. That is what makes the output safe to act on.

---

## The two-tier design

Every agent (`dql-optimizer`, `dql-reviewer`, `dql-index-advisor`, `dql-benchmark-runner`,
`dql-migration-scout`) runs on top of two evidence sources. MCP changes *what evidence the agents
can produce*, not whether they run.

| | Deterministic linter ([`tools/dql_lint.py`](tools/dql_lint.py)) | MCP server (`dctm-dql-mcp`) |
|---|---|---|
| Needs a repository connection | No | Yes |
| Provides | Rule IDs / anti-pattern detection | generated SQL, plans, schema, indexes, stats, timings, checksums |
| Evidence tag it unlocks | `[HEURISTIC]` | `[PLAN-DERIVED]`, `[MEASURED]` |

**Without MCP (offline, the default).** Everything that does not touch a live docbase works: the
linter runs, the hidden `_s`/`_r` join graph is rendered from static knowledge, rewrites are
proposed with their semantic delta, and DBA-recommendation DDL is emitted. The agent states that
grounding is unavailable and tags every performance claim `[HEURISTIC]`.

**With MCP (grounded, non-production only).** `dctm_repo_profile`, `dql_explain_plan`, `dql_measure`
and friends become live, so the seven-step method runs fully — real SQL, real plans, real timings,
and `dql_result_checksum` for semantic-equivalence proof. Claims upgrade to `[PLAN-DERIVED]` and
`[MEASURED]`. Whatever backend is not wired is reported unavailable by `dctm_repo_profile`, so the
agent degrades gracefully rather than guessing.

---

## Install

### Option A — in-repo

Copy `.github/`, `AGENTS.md`, `docs/` and `tools/` into your Documentum application repository.
Then **edit `.github/instructions/repo-facts.instructions.md`** — it ships with placeholders, and
until it is completed the agent has no version-specific ground truth.

### Option B — org-level (recommended for more than a few repositories)

- Agents → `/agents/` in your organization's `.github` repository
- Organization-wide custom instructions → GitHub organization settings
- Repository-specific facts → `repo-facts.instructions.md` in each repository

### Grounding (optional, high value)

See [`mcp/dctm-dql-mcp/README.md`](mcp/dctm-dql-mcp/README.md). The safety layer and tool contracts
ship complete; five backend functions need wiring to your environment. Start with
`_dctm_describe` (type schema) — the type hierarchy is the thing developers cannot see, and it alone
delivers most of the value.

**Without grounding the capability still works** — it degrades to static analysis and tags its claims
`[HEURISTIC]`. That is deliberate, so the first phase does not depend on getting repository access
approved.

---

## Adoption path

| Phase | What | Duration |
|---|---|---|
| P0 | Inventory DQL, extract slow queries, build the calibration corpus | 2 weeks |
| P1 | Deploy knowledge layer + linter to a pilot repo, `major`-only | 2 weeks |
| P2 | Build and deploy the MCP server against DEV/TEST; enable agents | 3–4 weeks |
| P3 | Promote top rules to `blocker`; roll out org-wide | 3 weeks |
| P4 | Cloud agent works the ranked backlog | 6–8 weeks |

Details in [`SPEC.md` §13](SPEC.md#13-rollout-plan).

---

## Before you rely on it

Documentum behaviour varies by Content Server version and RDBMS. Every version-sensitive claim in
`docs/` is marked as such. **Verify against the OpenText Documentum Server DQL Reference and
Performance Tuning guides for the version in your estate**, and record what you find in
`repo-facts.instructions.md` so the agent inherits it.

The rule catalogue is a starting point calibrated on common patterns — not a substitute for knowing
your own estate. `docs/governance.md` describes how the guild keeps it honest.

---

## Repository map

```
SPEC.md                          Full solution specification
AGENTS.md                        Cross-tool agent contract
.github/copilot-instructions.md  Always-on core instructions
.github/instructions/            Scoped knowledge (core, Oracle, SQL Server, DFC, D2/xPlore, repo facts)
.github/skills/                  Model-invoked skills (method, catalogue, schema model, plan reading)
.github/prompts/                 /dql-* workflow commands
.github/agents/                  Specialist agents
.github/workflows/               CI gate + cloud-agent environment setup
docs/                            Rule catalogue, hints, schema model, metrics, governance
tools/                           dql_lint.py + rules.yaml
mcp/dctm-dql-mcp/                MCP grounding server
samples/ tests/                  Calibration corpus and regression tests
```
