#!/usr/bin/env python3
"""
dctm-dql-mcp — MCP grounding server for Documentum DQL optimization.

This is the layer that turns advice into evidence. Without it the agent can only produce
[HEURISTIC] claims; with it, it can produce [MEASURED] and [PLAN-DERIVED] ones.

Safety model (enforced in code — not in a prompt; see policy.py, which is unit-tested):
  * SELECT-only. Statement type is determined after comment stripping and string-literal masking,
    so neither a comment nor a data value can smuggle a keyword past the gate — or trip it.
  * No repository content or attribute values ever leave this process. Tools return metadata,
    row counts, timings and plan shapes only.
  * The production interlock fails closed: an unclassified repository is treated as production,
    which disables dql_measure, dql_generated_sql, dql_result_checksum and DQL-sourced plans.
  * Every execution carries a statement timeout and an injected RETURN_TOP ceiling.
  * Every call is logged with caller, statement and outcome.

Facts this server has not verified are reported as null, never as a plausible default. An agent
that receives null must say it does not know.

Backends are pluggable and independently optional. The server reports which capabilities are
actually live via dctm_repo_profile, so the agent can tell the user what it cannot verify:
  * rest  — Documentum REST Services (default; no native libraries required)
  * dfc   — a DFC bridge process, needed for EXECUTE get_last_sql and dmAPI access
  * rdbms — a read-only JDBC/ODBC connection, needed for execution plans and statistics

Run:  uvx --from ./mcp/dctm-dql-mcp dctm-dql-mcp
"""

from __future__ import annotations

import logging
import os
import statistics
import time
from typing import Any

from mcp.server.fastmcp import FastMCP

from .policy import (
    Config,
    Refused,
    bound,
    require_non_production_error,
    require_readonly_sql,
    require_select,
    statement_type,
)

log = logging.getLogger("dctm-dql-mcp")
logging.basicConfig(
    level=os.environ.get("DCTM_LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)

mcp = FastMCP("dctm-dql")

CONFIG = Config.load()
_cache: dict[str, tuple[float, Any]] = {}


def cached(key: str, ttl: int, producer):
    now = time.time()
    hit = _cache.get(key)
    if hit and now - hit[0] < ttl:
        return hit[1]
    value = producer()
    _cache[key] = (now, value)
    return value


def require_non_production(tool: str) -> None:
    """Refuse an execution-bearing tool unless the repository is positively classified safe."""
    message = require_non_production_error(CONFIG, tool)
    if message:
        raise Refused(message)


def audit(tool: str, **fields) -> None:
    log.info("tool=%s %s", tool, " ".join(f"{k}={v!r}" for k, v in fields.items()))


# --------------------------------------------------------------------------------- backends
#
# The functions below are the integration seam. Each raises NotImplementedError until wired to
# your environment. They are deliberately small so the policy layer stays the only place
# policy is enforced.


def _rest_query(dql: str) -> dict:
    """Execute a bounded SELECT via Documentum REST Services and return shape only, never values."""
    raise NotImplementedError(
        "Wire _rest_query() to your Documentum REST Services endpoint. "
        "Return {'rows': <int>, 'elapsed_ms': <float>, 'columns': [<names>]} — never row values."
    )


def _dfc_get_last_sql() -> str:
    """Return the SQL Documentum generated for the last statement in this session."""
    raise NotImplementedError(
        "Wire _dfc_get_last_sql() to a DFC bridge that runs: EXECUTE get_last_sql. "
        "Requires an elevated account on the NON-PRODUCTION repository. "
        "The bridge must hold the same session used by _rest_query, or get_last_sql returns "
        "another session's statement."
    )


def _rdbms_explain(sql: str) -> dict:
    """Return a normalized plan tree, vendor-independent in shape."""
    raise NotImplementedError(
        "Wire _rdbms_explain() to a read-only RDBMS connection. "
        "Oracle: EXPLAIN PLAN + DBMS_XPLAN. SQL Server: SET SHOWPLAN_XML. "
        "Normalize to {'nodes': [{'op','object','est_rows','act_rows','cost','access_path'}]}."
    )


def _rdbms_statistics(table: str) -> dict:
    raise NotImplementedError(
        "Wire _rdbms_statistics(). Oracle: ALL_TAB_STATISTICS / LAST_ANALYZED. "
        "SQL Server: sys.dm_db_stats_properties / STATS_DATE."
    )


def _dctm_describe(type_name: str) -> dict:
    raise NotImplementedError(
        "Wire _dctm_describe() to DESCRIBE <type> or the REST types endpoint. "
        "Return the inheritance chain and, per attribute, name / datatype / is_repeating."
    )


def _dctm_session_facts() -> dict:
    """Return verified session facts. Until wired, nothing about the session is known.

    Must return {'content_server_version', 'rdbms', 'rdbms_version', 'is_superuser'}. Returning a
    guess here defeats the guardrail that forbids reporting a superuser benchmark as
    representative, so an unwired backend reports null rather than a plausible default.
    """
    raise NotImplementedError(
        "Wire _dctm_session_facts() to the REST server-info endpoint or DFC "
        "(dmAPI 'get,c,serverconfig,r_server_version' and a dm_user lookup for user_privileges). "
        "Return {'content_server_version','rdbms','rdbms_version','is_superuser'}."
    )


def _session_facts_or_unknown() -> tuple[dict, list[str]]:
    """Verified session facts, or nulls plus the list of fields that could not be verified."""
    fields = ["content_server_version", "rdbms", "rdbms_version", "is_superuser"]
    try:
        facts = _dctm_session_facts()
    except NotImplementedError:
        return {f: None for f in fields}, list(fields)
    resolved = {f: facts.get(f) for f in fields}
    return resolved, [f for f, v in resolved.items() if v is None]


# ------------------------------------------------------------------------------------ tools


@mcp.tool()
def dctm_repo_profile() -> dict:
    """
    Environment facts every agent must fetch first: Content Server version, RDBMS, docbase,
    session identity, superuser status, production flag, and which grounding capabilities are
    actually available. Call this before making any version-specific or measured claim.

    Any field returned as null is UNVERIFIED. Do not substitute a plausible value for it: say the
    fact is unknown, and do not apply RDBMS-specific advice when `rdbms` is null.
    """
    audit("dctm_repo_profile", docbase=CONFIG.docbase, production=CONFIG.production)
    facts, unverified = _session_facts_or_unknown()
    executable = not CONFIG.grounding_blocked
    capabilities = {
        "generated_sql": CONFIG.backends.get("dfc", False) and executable,
        "explain_plan_from_sql": CONFIG.backends.get("rdbms", False),
        # A plan for a DQL statement needs the statement translated first, which means executing
        # it through the DFC bridge — so it carries the same non-production requirement.
        "explain_plan_from_dql": (
            CONFIG.backends.get("rdbms", False) and CONFIG.backends.get("dfc", False) and executable
        ),
        "statistics": CONFIG.backends.get("rdbms", False),
        "measure": CONFIG.backends.get("rest", False) and executable,
        "result_checksum": CONFIG.backends.get("rest", False) and executable,
        "type_schema": CONFIG.backends.get("rest", False) or CONFIG.backends.get("dfc", False),
    }
    return {
        "docbase": CONFIG.docbase or None,
        "production": CONFIG.production,
        "production_reason": CONFIG.production_reason,
        "matched_repository": CONFIG.matched_repository,
        "grounding_blocked": CONFIG.grounding_blocked,
        "content_server_version": facts["content_server_version"],
        "rdbms": facts["rdbms"],
        "rdbms_version": facts["rdbms_version"],
        "session_user": CONFIG.user or None,
        "is_superuser": facts["is_superuser"],
        "unverified_fields": unverified,
        "backends": CONFIG.backends,
        "capabilities": capabilities,
        "statement_timeout_seconds": CONFIG.statement_timeout_s,
        "note": (
            "Capabilities reported false are genuinely unavailable, and fields in "
            "unverified_fields are unknown rather than absent. Tag any claim that would have "
            "needed them [HEURISTIC] and say so — do not substitute an estimate for a "
            "measurement, or a default for an unverified fact. In particular: if is_superuser is "
            "null, you cannot claim a timing is representative of an end user."
        ),
    }


@mcp.tool()
def dql_validate(dql: str) -> dict:
    """
    Check that a statement is a single, well-formed, read-only DQL SELECT before anything else
    touches it. Returns {valid, statement_type, error}. Always call this first on user-supplied DQL.
    """
    try:
        body = require_select(dql)
        audit("dql_validate", ok=True)
        return {"valid": True, "statement_type": "SELECT", "normalized": " ".join(body.split())}
    except Refused as e:
        audit("dql_validate", ok=False, reason=str(e))
        return {"valid": False, "statement_type": statement_type(dql), "error": str(e)}


@mcp.tool()
def dql_generated_sql(dql: str) -> dict:
    """
    Return the vendor SQL that the Content Server generates for this DQL, via EXECUTE get_last_sql.
    This is the single most valuable grounding call: it makes the hidden type-hierarchy joins,
    repeating-attribute joins and security views visible. Non-production only.

    The statement is executed with RETURN_TOP 1 before get_last_sql is read, so the SQL returned
    is the SQL for THIS statement. Note that the injected ceiling appears in the generated SQL as
    a rownum/TOP predicate that the original statement would not have.
    """
    body = require_select(dql)
    require_non_production("dql_generated_sql")
    if not CONFIG.backends.get("dfc"):
        raise Refused(
            "Refused: dql_generated_sql needs the dfc backend (EXECUTE get_last_sql), which is "
            "not configured. Report this as unavailable rather than describing the SQL from memory."
        )
    audit("dql_generated_sql", dql=body[:200])
    _rest_query(bound(body, limit=1))
    return {
        "dql": body,
        "generated_sql": _dfc_get_last_sql(),
        "note": (
            "Executed with an injected RETURN_TOP 1 ceiling; the corresponding row-limit predicate "
            "in the generated SQL is an artefact of this tool, not of the original statement."
        ),
    }


@mcp.tool()
def dql_explain_plan(dql: str = "", sql: str = "") -> dict:
    """
    Return a normalized execution plan, either for raw SQL or for a DQL statement (which is
    translated to SQL first). Plan nodes carry operation, object, estimated vs actual rows, cost
    and access path — compare estimated against actual to detect the stale-statistics case before
    proposing any rewrite.

    Pass exactly one of dql or sql. Explaining a DQL statement requires the dfc backend, because
    the statement must be executed once to obtain its generated SQL; that path is non-production
    only. Passing sql explains exactly what you passed and executes no DQL.
    """
    if dql and sql:
        raise Refused("Refused: pass either dql or sql, not both — the plans would be ambiguous.")
    if not dql and not sql:
        raise Refused("Refused: provide either dql or sql.")

    if dql:
        body = require_select(dql)
        require_non_production("dql_explain_plan")
        if not CONFIG.backends.get("dfc"):
            raise Refused(
                "Refused: explaining a DQL statement requires the dfc backend to translate it to "
                "SQL first. Without it this tool would be planning some other statement. Either "
                "configure dfc, or obtain the SQL another way and pass it as sql=."
            )
        audit("dql_explain_plan", source="dql", dql=body[:200])
        # Execute THIS statement, then read back its SQL. Reading get_last_sql without executing
        # first returns whatever ran previously in the session — a plan for the wrong query.
        _rest_query(bound(body, limit=1))
        target = _dfc_get_last_sql()
        source = "generated_from_dql"
    else:
        target = require_readonly_sql(sql)
        audit("dql_explain_plan", source="sql", sql=target[:200])
        source = "caller_supplied_sql"

    if not CONFIG.backends.get("rdbms"):
        raise Refused(
            "Refused: dql_explain_plan needs the rdbms backend, which is not configured. "
            "Report the plan as unavailable and tag any related claim [HEURISTIC]."
        )
    plan = _rdbms_explain(target)
    return {"source": source, "explained_sql": target, "plan": plan}


@mcp.tool()
def dctm_type_schema(type_name: str) -> dict:
    """
    Return the full inheritance chain for a Documentum type and, per attribute, whether it is
    single-valued or repeating, plus the underlying _s/_r tables and _sv/_sp views. Use this to
    compute the hidden join set a DQL statement implies — one _s join per hierarchy level, one _r
    join per repeating attribute referenced.
    """
    audit("dctm_type_schema", type_name=type_name)
    return cached(f"schema:{type_name}", CONFIG.schema_cache_ttl_s, lambda: _dctm_describe(type_name))


@mcp.tool()
def dctm_indexes(type_name: str = "", table_name: str = "") -> dict:
    """
    List indexes on a Documentum type or physical table: columns, uniqueness, whether Documentum-
    managed, and usage statistics where the RDBMS exposes them. Check for existing coverage before
    recommending any new index — a redundant index is worse than no index.
    """
    audit("dctm_indexes", type_name=type_name, table_name=table_name)
    raise NotImplementedError(
        "Wire dctm_indexes() to ALL_INDEXES / sys.indexes plus dmi_index for Documentum-managed indexes."
    )


@mcp.tool()
def dctm_statistics(table_name: str) -> dict:
    """
    Return row count, last-analyzed timestamp and column cardinality summary for a physical table.
    Stale statistics are a top-5 cause of Documentum plan regressions — always check this before
    concluding that a rewrite is needed, because the correct fix is different.
    """
    audit("dctm_statistics", table_name=table_name)
    return cached(f"stats:{table_name}", CONFIG.schema_cache_ttl_s, lambda: _rdbms_statistics(table_name))


@mcp.tool()
def dql_measure(dql: str, runs: int = 5, mode: str = "warm") -> dict:
    """
    Execute a bounded SELECT against a non-production repository and return timing and row-count
    only — never row values. Disabled unless the repository is positively classified non-production.
    This is the only tool that produces [MEASURED] evidence.

    mode="warm" (default) performs one discarded warm-up execution, then `runs` measured ones, so
    the numbers describe steady state. mode="cold" performs no warm-up and reports every run,
    including the first; it shows first-execution cost but does NOT clear any database or OS cache,
    which this tool cannot control — say so when reporting a cold result.
    """
    body = require_select(dql)
    require_non_production("dql_measure")
    if mode not in ("warm", "cold"):
        raise Refused(f"Refused: mode must be 'warm' or 'cold' (got {mode!r}).")
    if not CONFIG.backends.get("rest"):
        raise Refused(
            "Refused: dql_measure needs the rest backend, which is not configured. "
            "Tag the claim [HEURISTIC] and say that no measurement was possible."
        )
    runs = max(1, min(int(runs), 20))
    audit("dql_measure", dql=body[:200], runs=runs, mode=mode)

    bounded = bound(body, limit=CONFIG.max_rows)
    warmup_ms: float | None = None
    if mode == "warm":
        warmup_ms = round(float(_rest_query(bounded)["elapsed_ms"]), 1)

    timings: list[float] = []
    rows = 0
    columns: list[str] = []
    for _ in range(runs):
        result = _rest_query(bounded)
        timings.append(float(result["elapsed_ms"]))
        rows = int(result["rows"])
        columns = result.get("columns", [])

    median = statistics.median(timings)
    spread = (max(timings) - min(timings)) / median if median else 0.0
    facts, unverified = _session_facts_or_unknown()
    return {
        "dql": body,
        "executed_dql": bounded,
        "runs": runs,
        "mode": mode,
        "warmup_ms": warmup_ms,
        "rows_returned": rows,
        "columns": columns,
        "elapsed_ms": {
            "median": round(median, 1),
            "min": round(min(timings), 1),
            "max": round(max(timings), 1),
            "all": [round(t, 1) for t in timings],
        },
        "relative_spread": round(spread, 3),
        "inconclusive": spread > 0.20,
        "identity": CONFIG.user or None,
        "is_superuser": facts["is_superuser"],
        "unverified_fields": unverified,
        "docbase": CONFIG.docbase,
        "note": (
            "Values are never returned. If inconclusive is true, variance exceeded 20% — report the "
            "result as inconclusive and recommend more runs or a quieter environment rather than "
            "presenting a noisy median as a finding. If is_superuser is null, session privilege is "
            "unverified: state that the timing may not reflect ACL evaluation for an end user. "
            "A RETURN_TOP ceiling was injected unless the statement already had one; see executed_dql."
        ),
    }


@mcp.tool()
def dql_result_checksum(dql: str) -> dict:
    """
    Return the row count and a stable checksum of the ordered r_object_id values a query returns.
    Use this to prove semantic equivalence between an original statement and a rewrite. Returns a
    checksum, never the identifiers themselves.
    """
    body = require_select(dql)
    require_non_production("dql_result_checksum")
    audit("dql_result_checksum", dql=body[:200])
    raise NotImplementedError(
        "Wire dql_result_checksum() to fetch r_object_id only, sort, and hash (e.g. sha256 of the "
        "newline-joined sorted ids). Return {'rows': n, 'checksum': hex, 'sample_diff_ids': []}."
    )


@mcp.tool()
def dctm_registered_tables() -> dict:
    """List external tables registered for DQL access (dm_registered), with their columns."""
    audit("dctm_registered_tables")
    raise NotImplementedError("Wire dctm_registered_tables() to a query over dm_registered.")


@mcp.tool()
def dctm_slow_queries(since: str = "7d", top_n: int = 50) -> dict:
    """
    Return the slowest statements from Oracle AWR or SQL Server Query Store, with execution counts,
    mean duration and total cost, mapped back to DQL where identifiable. Read-only; safe against
    production because it reads recorded metrics rather than executing anything. Rank remediation by
    total cost (mean x executions), not by single-execution duration.
    """
    audit("dctm_slow_queries", since=since, top_n=top_n)
    raise NotImplementedError(
        "Wire dctm_slow_queries() to DBA_HIST_SQLSTAT (Oracle) or sys.query_store_runtime_stats "
        "(SQL Server). Return statement text, executions, mean_ms, total_ms."
    )


def main() -> None:
    log.info(
        "dctm-dql-mcp starting — docbase=%s production=%s backends=%s",
        CONFIG.docbase or "<unconfigured>", CONFIG.production, CONFIG.backends,
    )
    if CONFIG.grounding_blocked:
        log.warning(
            "Execution-bearing tools are DISABLED: %s "
            "(dql_measure, dql_generated_sql, dql_result_checksum and DQL-sourced plans)",
            CONFIG.production_reason,
        )
    elif CONFIG.production:
        log.warning(
            "DCTM_ALLOW_PRODUCTION=true overrides the production interlock for '%s'. "
            "This should be time-boxed and documented.", CONFIG.docbase,
        )
    mcp.run()


if __name__ == "__main__":
    main()
