"""The skill files: frontmatter, mentioned files, templates and findings examples."""

import json
import re
from pathlib import Path

import yaml

from server.plan import validate_plan

SKILL = Path(__file__).resolve().parents[1] / ".claude/skills/retail-data-onboarding"
README = Path(__file__).resolve().parents[1] / "README.md"


def frontmatter() -> dict:
    text = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    match = re.match(r"---\n(.*?)\n---\n", text, re.S)
    assert match
    return yaml.safe_load(match.group(1))


def test_frontmatter_parses():
    meta = frontmatter()
    assert meta["name"] == "retail-data-onboarding"
    assert "Use when" in meta["description"]


def test_mentioned_files_exist():
    text = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    paths = set(re.findall(r"`((?:reference|templates)/[\w./-]+)`", text))
    assert {
        "reference/data-model.md",
        "reference/retail-checks.md",
        "templates/cleaning-plan.yaml",
        "templates/gap-report.md",
    } <= paths
    for path in paths:
        assert (SKILL / path).is_file(), path


def test_steps_and_rules():
    text = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    for step in (
        "Inventory",
        "Map",
        "Check",
        "Judge",
        "Plan",
        "Apply",
        "Validate",
        "Report",
    ):
        assert re.search(rf"^\d\. \*\*{step}\.\*\*", text, re.M), step
    for rule in (
        "Never edit data rows",
        "Flag, don't erase",
        "Never guess",
        "names the check",
    ):
        assert rule in text
    for required in ("eval/", "answer key", "RAW_DATA_DIR", "findings.json"):
        assert required in text


def test_cleaning_plan_template_parses():
    text = (SKILL / "templates/cleaning-plan.yaml").read_text(encoding="utf-8")
    plan = yaml.safe_load(text)
    # the placeholders are text, so the shape validates once the file names are real
    plan["raw_dir"] = "data/raw/x"
    assert validate_plan(plan)["version"] == 1


def test_gap_report_template_has_its_parts():
    text = (SKILL / "templates/gap-report.md").read_text(encoding="utf-8")
    for heading in ("## Summary", "## Findings", "## Client questions"):
        assert heading in text
    assert "| Id | Severity | Check | File | Rows | Action |" in text


def test_findings_examples_cover_each_kind():
    text = (SKILL / "reference/retail-checks.md").read_text(encoding="utf-8")
    block = re.search(r"```json\n(.*?)```", text, re.S).group(1)
    entries = json.loads(block)
    assert {e["action"] for e in entries} == {"fixed", "flagged", "client question"}
    fixed = next(e for e in entries if e["action"] == "fixed")
    assert fixed["fix_id"]
    added = next(e for e in entries if e["check"] == "check_join_coverage")
    assert added["store"] or added["item"]
    other_file = next(e for e in entries if e["action"] == "flagged")
    gap = next(e for e in entries if e["check"] == "find_store_gaps")
    for entry in (fixed, added, other_file, gap):
        assert {"severity", "check", "file", "evidence"} <= set(entry)
        assert {"count", "sample_rows", "sql"} <= set(entry["evidence"])
        assert "rows" in entry or "filter" in entry
    for entry in (fixed, other_file, gap):
        assert entry["date_from"] and entry["date_to"]
    assert gap["store"]


def test_scale_factor_is_the_reciprocal():
    text = (SKILL / "reference/retail-checks.md").read_text(encoding="utf-8")
    assert "1 divided by the confirmed multiplier" in text
    assert "0.001 for x1000" in text
    assert "flag it and ask the client" in text


def test_skill_names_no_dataset_files():
    for path in SKILL.rglob("*"):
        if path.is_file():
            text = path.read_text(encoding="utf-8").lower()
            for word in ("favorita", "oil", "transactions", "train.csv"):
                assert not re.search(rf"\b{word}\b", text), (path.name, word)


def test_readme_has_run_section():
    text = README.read_text(encoding="utf-8")
    section = text.split("## Run an onboarding job")[1]
    assert "export RAW_DATA_DIR" in section
    mcp = (README.parent / ".mcp.json").read_text(encoding="utf-8")
    assert "${RAW_DATA_DIR:-" in mcp
