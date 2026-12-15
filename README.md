# Retail Data Onboarding

Retail Data Onboarding helps turn raw retail sales data into a standard dataset for forecasting. The project provides an MCP server for querying the data and a place for the onboarding skill that will guide cleaning and validation.

## Setup

Install Python 3.11 or later and uv, then run from the repository root:

```sh
uv sync --locked
```

## Run the server

```sh
uv run python -m server.main
```

The server communicates over stdio. Claude Code reads the server registration from `.mcp.json`.

## Run an onboarding job

1. Export the dataset folder: `export RAW_DATA_DIR=data/raw/favorita_sample`. The server registration in `.mcp.json` reads the variable from your shell and falls back to that folder when it is not set.
2. Open Claude Code in the repository. It reads `.mcp.json` and the skill in `.claude/skills/retail-data-onboarding/`.
3. Ask it to onboard the data, for example: "Onboard the data in RAW_DATA_DIR."

The run writes its results to `runs/<dataset>/<time of run>/`: the four clean tables, `cleaning_plan.yaml`, `cleaning_log.csv`, `gap_report.md`, `client_questions.md` and `findings.json`.
