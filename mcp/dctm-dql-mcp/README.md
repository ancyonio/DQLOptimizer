# dctm-dql-mcp

MCP grounding server for the DQL Copilot Optimizer. It is what lets the agent say `[MEASURED]`
instead of `[HEURISTIC]`.

## What it does and does not return

**Returns:** generated SQL, execution plans, type schema, index metadata, table statistics, row
counts, timings, and result checksums.

**Never returns:** attribute values, document content, or any repository data. This boundary is
enforced in `server.py`, not by instructions, and it is what makes the server approvable by most
security teams.

## Tools

| Tool | Needs | Purpose |
|---|---|---|
| `dctm_repo_profile` | — | CS/RDBMS versions, production flag, and which capabilities are live. **Call first.** |
| `dql_validate` | — | SELECT-only gate, applied before transport |
| `dql_generated_sql` | dfc | `EXECUTE get_last_sql` — the hidden joins made visible |
| `dql_explain_plan` | rdbms | Normalized plan tree, vendor-independent shape |
| `dctm_type_schema` | rest \| dfc | Inheritance chain and repeating-attribute map |
| `dctm_indexes` | rdbms | Existing coverage, before recommending more |
| `dctm_statistics` | rdbms | Row counts and last-analyzed dates |
| `dql_measure` | rest | Timing and row count only — the source of `[MEASURED]` |
| `dql_result_checksum` | rest | Semantic-equivalence proof between two statements |
| `dctm_registered_tables` | rest | External tables available to DQL |
| `dctm_slow_queries` | rdbms | AWR / Query Store extract for triage |

## Safety model

1. **SELECT only.** The statement type is determined after comment stripping, so comment-based
   evasion does not work. Stacked statements are rejected.
2. **Production interlock.** Repositories flagged `production: true` disable `dql_measure`,
   `dql_generated_sql` and `dql_result_checksum`. Not overridable by prompt content.
3. **Bounded execution.** A `RETURN_TOP` ceiling is injected on exploratory runs; a statement
   timeout applies.
4. **Least privilege.** Use a dedicated read-only account. The elevated account needed for
   `get_last_sql` applies to the non-production repository only.
5. **Audited.** Every call is logged with caller, statement and outcome.

## Install

```bash
pip install -e .
# with a database driver for plans and statistics
pip install -e ".[oracle]"      # or ".[sqlserver]"
```

## Configure

```bash
cp dctm-mcp.config.example.json dctm-mcp.config.json   # edit repositories and backends
export DCTM_REST_URL=https://dctm-test.example.com/dctm-rest
export DCTM_DOCBASE=TEST_DOCBASE
export DCTM_USER=dql_optimizer_ro
export DCTM_PASSWORD=...        # from a secret store, never a file
export DCTM_CONFIG=$PWD/dctm-mcp.config.json
```

VS Code wiring is in `.vscode/mcp.json` at the repository root, which prompts for these values via
`inputs` rather than storing them.

## Implementing the backends

`server.py` ships the full safety layer and tool contracts; the five backend functions at the
integration seam raise `NotImplementedError` until wired to your environment:

| Function | Wire to |
|---|---|
| `_rest_query` | Documentum REST Services query endpoint. **Return `{rows, elapsed_ms, columns}` only — never row values.** |
| `_dfc_get_last_sql` | A DFC bridge process running `EXECUTE get_last_sql` |
| `_rdbms_explain` | Oracle `EXPLAIN PLAN` + `DBMS_XPLAN`, or SQL Server `SET SHOWPLAN_XML`, normalized to one JSON shape |
| `_rdbms_statistics` | `ALL_TAB_STATISTICS` / `sys.dm_db_stats_properties` |
| `_dctm_describe` | `DESCRIBE <type>` or the REST types endpoint |

Implement them in the order above. `_dctm_describe` alone (type schema) already delivers most of the
value, because the type hierarchy is the thing developers cannot see.

Each backend is independently optional. Whatever you have not wired is reported as unavailable by
`dctm_repo_profile`, and the agent will say so rather than guess — which is the behaviour you want.

## Deployment

- **Local (VS Code, Copilot CLI):** stdio, launched by `.vscode/mcp.json`.
- **Copilot cloud agent:** declare in the agent's `mcp-servers` frontmatter, with credentials from
  organization or repository secrets and the environment prepared by
  `.github/workflows/copilot-setup-steps.yml`.
