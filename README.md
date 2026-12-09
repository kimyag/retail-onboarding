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
