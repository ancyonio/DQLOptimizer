# dctm-dql-mcp

MCP grounding server for the DQL Copilot Optimizer. It is what lets the agent say `[MEASURED]`
instead of `[HEURISTIC]`.

## What it does and does not return

**Returns:** generated SQL, execution plans, type schema, index metadata, table statistics, row
counts, timings, and result checksums.

**Never returns:** attribute values, document content, or any repository data. This boundary is
enforced in `dctm_dql_mcp/policy.py`, not by instructions, and it is what makes the server
approvable by most security teams.

**Returns `null` rather than a guess.** Facts the server has not verified — Content Server version,
RDBMS, superuser status — come back as `null` and are listed in `unverified_fields`. A plausible
default would be worse than nothing here, because the agent's guardrails key off knowing what it
does not know.

## Layout

| Path | Contents |
|---|---|
| `dctm_dql_mcp/policy.py` | Configuration and the whole safety layer. Imports nothing from the MCP SDK, so it is unit-tested directly by `tests/test_mcp_policy.py`. |
| `dctm_dql_mcp/server.py` | The MCP tool surface and the backend integration seam. |

## Tools

| Tool | Needs | Purpose |
|---|---|---|
| `dctm_repo_profile` | — | CS/RDBMS versions, production flag, and which capabilities are live. **Call first.** |
| `dql_validate` | — | SELECT-only gate, applied before transport |
| `dql_generated_sql` | dfc | `EXECUTE get_last_sql` — the hidden joins made visible |
| `dql_explain_plan` | rdbms (+ dfc for the `dql` input) | Normalized plan tree, vendor-independent shape. Pass `sql=` to explain SQL you already have; pass `dql=` to have the statement executed once and translated first |
| `dctm_type_schema` | rest \| dfc | Inheritance chain and repeating-attribute map |
| `dctm_indexes` | rdbms | Existing coverage, before recommending more |
| `dctm_statistics` | rdbms | Row counts and last-analyzed dates |
| `dql_measure` | rest | Timing and row count only — the source of `[MEASURED]` |
| `dql_result_checksum` | rest | Semantic-equivalence proof between two statements |
| `dctm_registered_tables` | rest | External tables available to DQL |
| `dctm_slow_queries` | rdbms | AWR / Query Store extract for triage |

## Safety model

1. **SELECT only.** The statement type is determined after comments are stripped and string
   literals are masked, so comment-based evasion does not work — and a query whose *data* contains
   a word like `UPDATE` is not mistaken for one. Stacked statements are rejected.
2. **Production interlock, failing closed.** `dql_measure`, `dql_generated_sql`,
   `dql_result_checksum` and DQL-sourced plans run only when the config file positively classifies
   the connected docbase as `production: false`. A missing config file, an unset or unlisted
   docbase, or an entry with no `production` key all count as production. Docbase matching is
   case-insensitive, so a case mismatch cannot silently disable the interlock. Not overridable by
   prompt content; `DCTM_ALLOW_PRODUCTION=true` is the only override and should stay unset.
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

`policy.py` ships the full safety layer and `server.py` the tool contracts; the backend functions at
the integration seam raise `NotImplementedError` until wired to your environment:

| Function | Wire to |
|---|---|
| `_rest_query` | Documentum REST Services query endpoint. **Return `{rows, elapsed_ms, columns}` only — never row values.** |
| `_dfc_get_last_sql` | A DFC bridge process running `EXECUTE get_last_sql`. It must share the session used by `_rest_query`, or it returns another session's statement |
| `_rdbms_explain` | Oracle `EXPLAIN PLAN` + `DBMS_XPLAN`, or SQL Server `SET SHOWPLAN_XML`, normalized to one JSON shape |
| `_rdbms_statistics` | `ALL_TAB_STATISTICS` / `sys.dm_db_stats_properties` |
| `_dctm_describe` | `DESCRIBE <type>` or the REST types endpoint |
| `_dctm_session_facts` | REST server-info, or DFC `get,c,serverconfig,r_server_version` plus a `dm_user` privilege lookup. Until wired, `dctm_repo_profile` reports these facts as `null` — which is the intended behaviour, not a gap to paper over |

Implement them in the order above. `_dctm_describe` alone (type schema) already delivers most of the
value, because the type hierarchy is the thing developers cannot see.

Each backend is independently optional. Whatever you have not wired is reported as unavailable by
`dctm_repo_profile`, and the agent will say so rather than guess — which is the behaviour you want.

## Deployment

- **Local (VS Code, Copilot CLI):** stdio, launched by `.vscode/mcp.json`.
- **Copilot cloud agent:** declare in the agent's `mcp-servers` frontmatter, with credentials from
  organization or repository secrets and the environment prepared by
  `.github/workflows/copilot-setup-steps.yml`.
