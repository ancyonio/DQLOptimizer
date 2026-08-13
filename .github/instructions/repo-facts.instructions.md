---
name: Deployment facts
description: Environment-specific Documentum facts for this repository. Maintained by the platform team — EDIT BEFORE USE.
applyTo: "**"
---

# Deployment facts — EDIT THIS FILE

> **This file ships with placeholder values.** Until the platform team completes it, treat every
> statement here as unverified and prefer calling the MCP tool `dctm_repo_profile`. Do not make
> version-specific claims from placeholders.

## Platform

| Fact | Value |
|---|---|
| Content Server version | `<e.g. 23.4>` |
| RDBMS and version | `<Oracle 19c \| SQL Server 2022>` |
| Full-text engine | `<xPlore 20.x \| none>` |
| D2 version | `<e.g. 20.4 \| n/a>` |
| Client stack | `<DFC 23.4 / Java 17 \| REST \| .NET>` |
| Docbase name(s) | `<DEV_DOCBASE, TEST_DOCBASE, PROD_DOCBASE>` |
| Non-production repository for measurement | `<TEST_DOCBASE>` |
| Production repositories (measurement forbidden) | `<PROD_DOCBASE>` |

## Custom type hierarchy

Record every custom type with its depth below `dm_sysobject` and its approximate row count. Depth is
the number of `_s` joins every query on that type pays.

| Type | Supertype | Depth below `dm_sysobject` | Approx. rows | Notes |
|---|---|---|---|---|
| `<my_base_doc>` | `dm_document` | 2 | `<1.2M>` | |
| `<my_contract>` | `<my_base_doc>` | 3 | `<420K>` | Hot type — most reported slow queries |
| `<my_invoice>` | `<my_base_doc>` | 3 | `<8.1M>` | Largest type in the estate |

## Repeating attributes in frequent use

Predicates on these join the `_r` table. Listing them here lets reviewers spot DQL-008 immediately.

| Type | Repeating attribute | Typical cardinality per object |
|---|---|---|
| `<my_contract>` | `<counterparties>` | `<1–15>` |
| `<my_contract>` | `<keywords>` | `<0–40>` |

## Known hot tables and existing indexes

| Table | Rows | Notable indexes | Notes |
|---|---|---|---|
| `dm_sysobject_s` | `<45M>` | `<...>` | |
| `dm_sysobject_r` | `<310M>` | `<...>` | |
| `<my_invoice_s>` | `<8.1M>` | `<...>` | |

## Local conventions and constraints

- Statistics job (`dm_UpdateStats`) schedule: `<e.g. weekly, Sunday 02:00 — verify it is enabled>`
- Maximum acceptable query latency for interactive UI: `<e.g. 2 s p95>`
- Approved for `ENABLE(UNCOMMITTED_READ)`: `<list of contexts, or "none">`
- Index change process: `<e.g. DBA ticket, 5-day lead time, CAB approval>`
- Regulated environment: `<GxP \| SOX \| none>` — if regulated, every DQL change follows the
  validated change-control process; the agent proposes, humans approve.

## Known-good baselines

Link to the calibration corpus entries and the P0 baseline measurements:

- Calibration corpus: `samples/`
- Baseline method and results: `docs/baseline-and-metrics.md`
