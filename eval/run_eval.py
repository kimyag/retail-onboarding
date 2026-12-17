"""Score an onboarding run against the answer key and the other two keys.

    uv run python eval/run_eval.py --run runs/favorita_planted/20260101T000000 \\
        --mapping-key eval/keys/favorita.yaml
    uv run python eval/run_eval.py --run <run> --heldout-run <run on the held-out set>

Three groups are reported:
  planted faults    found (fixed or flagged) and missed, one by one, with fault recall
  real problems     the same, for the problems already in the data (context-only
                    entries are listed but never count as missed)
  for review        findings that match neither key; the script does not judge them

A finding matches a key entry when it is in the same file and, for each of store,
item and date range that the entry has, the finding names an overlapping one. A fault
is `fixed` when a matching finding has the action `fixed` and the fix it names is in
the run's cleaning_log.csv, `flagged` when a finding matches and the cleaning does not
fix it, and `missed` otherwise. Fault recall counts fixed and flagged as found.

The planted answer key is outside the repository. This script is the only code that
reads it. eval.json is written into the run folder.
"""

import argparse
import csv
import json
import sys
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[1]
KEYS_DIR = REPO.parent / "retail-onboarding-keys"
DEFAULT_KEY = KEYS_DIR / "answer_key.json"
DEFAULT_HELDOUT_KEY = KEYS_DIR / "heldout_key.json"
DEFAULT_REAL_KEY = REPO / "eval" / "keys" / "favorita_real.yaml"


def listed(value):
    """A store, item or list of them as a set of text values."""
    if value is None:
        return set()
    if isinstance(value, (list, tuple, set)):
        return {str(v) for v in value}
    return {str(value)}


def file_name(value):
    """A file name without folder, extension and case, so train.csv matches train."""
    return Path(str(value or "")).stem.lower()


def date_range(entry):
    first, last = entry.get("date_from"), entry.get("date_to")
    first, last = first or last, last or first
    return (str(first), str(last)) if first else None


def read_table_files(run):
    """Standard table name -> raw file name, from the run's cleaning plan (if any)."""
    path = run / "cleaning_plan.yaml"
    if not path.is_file():
        return {}
    plan = yaml.safe_load(path.read_text()) or {}
    sources = plan.get("sources") or {}
    out = {}
    for table, spec in (plan.get("tables") or {}).items():
        source = (spec or {}).get("source")
        if source:
            out[file_name(table)] = file_name(sources.get(source, source))
    return out


def localized(entry):
    """Whether a key entry names a store, item or date, not just a file."""
    return bool(
        listed(entry.get("store"))
        or listed(entry.get("new_store"))
        or listed(entry.get("item"))
        or date_range(entry)
    )


def matches(finding, entry, table_files=None):
    """Whether a finding points at the same file and rows as a key entry.

    A finding may name a standard table; table_files turns it into its raw file.
    """
    name = file_name(finding.get("file"))
    name = (table_files or {}).get(name, name)
    if name != file_name(entry.get("file")):
        return False
    wanted = listed(entry.get("store")) | listed(entry.get("new_store"))
    if wanted and not wanted & listed(finding.get("store")):
        return False
    if listed(entry.get("item")) and not listed(entry["item"]) & listed(
        finding.get("item")
    ):
        return False
    span = date_range(entry)
    if span:
        other = date_range(finding)
        if other is None or other[0] > span[1] or other[1] < span[0]:
            return False
    return True


def read_findings(run):
    path = run / "findings.json"
    if not path.is_file():
        sys.exit(f"error: {path} not found")
    data = json.loads(path.read_text())
    if isinstance(data, dict):
        data = data.get("findings", [])
    return data


def read_fix_ids(run):
    path = run / "cleaning_log.csv"
    if not path.is_file():
        sys.exit(f"error: {path} not found")
    with open(path, newline="") as f:
        return {row["fix_id"] for row in csv.DictReader(f)}


def is_fixed(finding, fix_ids):
    return finding.get("action") == "fixed" and finding.get("fix_id") in fix_ids


def score_faults(faults, findings, fix_ids, matched=None, table_files=None):
    """Status of each planted fault: fixed, flagged or missed, and the recall."""
    results = []
    for fault in faults:
        hits = [f for f in findings if matches(f, fault, table_files)]
        if matched is not None:
            matched.update(id(f) for f in hits)
        if any(is_fixed(f, fix_ids) for f in hits):
            status = "fixed"
        elif hits:
            status = "flagged"
        else:
            status = "missed"
        results.append(
            {
                "id": fault.get("id"),
                "type": fault.get("type"),
                "status": status,
                "findings": [f.get("id") for f in hits],
            }
        )
    return summary(results)


def summary(results):
    counts = {s: sum(r["status"] == s for r in results) for s in STATUSES}
    total = len(results)
    found = counts["fixed"] + counts["flagged"]
    return {
        **counts,
        "total": total,
        "recall": found / total if total else None,
        "faults": results,
    }


STATUSES = ("fixed", "flagged", "missed")


def score_real(problems, findings, matched, table_files=None):
    """Real problems found and missed; context-only entries are listed, not scored."""
    scored, context = [], []
    for problem in problems:
        if problem.get("context_only") and not localized(problem):
            hits = []  # a whole-file context note must not absorb every finding
        else:
            hits = [f for f in findings if matches(f, problem, table_files)]
        matched.update(id(f) for f in hits)
        row = {
            "id": problem.get("id"),
            "type": problem.get("type"),
            "findings": [f.get("id") for f in hits],
        }
        if problem.get("context_only"):
            context.append({**row, "note": problem.get("note")})
        else:
            scored.append({**row, "status": "found" if hits else "missed"})
    found = sum(r["status"] == "found" for r in scored)
    return {
        "found": found,
        "missed": len(scored) - found,
        "total": len(scored),
        "recall": found / len(scored) if scored else None,
        "problems": scored,
        "context": context,
    }


def accepted(value):
    return {value} if isinstance(value, str) else set(value or [])


def score_mapping(key, plan):
    """Compare the plan's column mappings with the key's, column by column."""
    sources = plan.get("sources") or {}
    tables = plan.get("tables") or {}
    results = []
    for table, columns in (key.get("mappings") or {}).items():
        planned = (tables.get(table) or {}).get("columns") or {}
        source = (tables.get(table) or {}).get("source")
        planned_file = sources.get(source, source)
        for column, want in columns.items():
            mapping = planned.get(column)
            if mapping is None:
                status = "unmapped"
            elif str(planned_file) in accepted(want.get("file")) and str(
                (mapping or {}).get("from")
            ) in accepted(want.get("column")):
                status = "correct"
            else:
                status = "wrong"
            results.append(
                {
                    "table": table,
                    "column": column,
                    "status": status,
                    "expected": f"{want.get('file')}:{want.get('column')}",
                    "got": None
                    if mapping is None
                    else f"{planned_file}:{(mapping or {}).get('from')}",
                }
            )
    correct = sum(r["status"] == "correct" for r in results)
    return {
        "correct": correct,
        "wrong": sum(r["status"] == "wrong" for r in results),
        "unmapped": sum(r["status"] == "unmapped" for r in results),
        "total": len(results),
        "accuracy": correct / len(results) if results else None,
        "mappings": results,
    }


def load_key(path, label):
    if not path.is_file():
        sys.exit(f"error: {label} not found: {path}")
    text = path.read_text()
    return json.loads(text) if path.suffix == ".json" else yaml.safe_load(text)


def refuse_inside_repo(path, flag):
    if path.resolve().is_relative_to(REPO):
        sys.exit(f"error: {flag} must be outside the repository ({REPO})")


def evaluate(args):
    """The full result as a dict. Nothing is written."""
    findings = read_findings(args.run)
    fix_ids = read_fix_ids(args.run)
    matched = set()
    table_files = read_table_files(args.run)
    planted = score_faults(
        load_key(args.key, "--key")["faults"], findings, fix_ids, matched, table_files
    )
    result = {"run": str(args.run), "planted": planted}

    if args.heldout_run is not None:
        heldout_key = load_key(args.heldout_key, "--heldout-key")
        result["heldout"] = score_faults(
            heldout_key["faults"],
            read_findings(args.heldout_run),
            read_fix_ids(args.heldout_run),
            table_files=read_table_files(args.heldout_run),
        )

    if args.real_key.is_file():
        real_key = load_key(args.real_key, "--real-key")
        result["real"] = score_real(
            real_key["problems"], findings, matched, table_files
        )
    elif args.real_key != DEFAULT_REAL_KEY:
        sys.exit(f"error: --real-key not found: {args.real_key}")

    result["review"] = [
        {
            "id": f.get("id"),
            "check": f.get("check"),
            "file": f.get("file"),
            "action": f.get("action"),
        }
        for f in findings
        if id(f) not in matched
    ]

    if args.mapping_key is not None:
        plan_path = args.run / "cleaning_plan.yaml"
        if not plan_path.is_file():
            sys.exit(f"error: {plan_path} not found")
        key = load_key(args.mapping_key, "--mapping-key")
        result["mapping"] = score_mapping(key, yaml.safe_load(plan_path.read_text()))
    return result


def percent(value):
    return "n/a" if value is None else f"{value:.2f}"


def report(result):
    """The short results table, as text."""
    lines = []
    sets = [("current", result["planted"])]
    if "heldout" in result:
        sets.append(("held-out", result["heldout"]))
    lines.append("Planted faults    fixed  flagged  missed  recall")
    for name, s in sets:
        lines.append(
            f"  {name:<14}{s['fixed']:>5}{s['flagged']:>9}{s['missed']:>8}"
            f"  {percent(s['recall'])}"
        )
    for name, s in sets:
        for f in s["faults"]:
            lines.append(f"  [{name}] {f['id']} {f['type']}: {f['status']}")
    real = result.get("real")
    if real:
        lines.append(
            f"Real problems     found {real['found']}, missed {real['missed']}, "
            f"recall {percent(real['recall'])}"
        )
        for p in real["problems"]:
            lines.append(f"  {p['id']} {p['type']}: {p['status']}")
        for p in real["context"]:
            seen = ", ".join(map(str, p["findings"]))
            lines.append(
                f"  {p['id']} {p['type']}: context only"
                f"{f' (finding {seen})' if seen else ''}"
            )
    lines.append(f"For review        {len(result['review'])} findings")
    for f in result["review"]:
        lines.append(f"  {f['id']} {f['check']} {f['file']} ({f['action']})")
    m = result.get("mapping")
    if m:
        lines.append(
            f"Mapping accuracy  {percent(m['accuracy'])} "
            f"({m['correct']} of {m['total']}; {m['wrong']} wrong, "
            f"{m['unmapped']} unmapped)"
        )
        for r in m["mappings"]:
            if r["status"] != "correct":
                lines.append(
                    f"  {r['table']}.{r['column']}: {r['status']} "
                    f"(expected {r['expected']}, got {r['got']})"
                )
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--run", type=Path, required=True, help="the run folder")
    parser.add_argument("--key", type=Path, default=DEFAULT_KEY)
    parser.add_argument("--real-key", type=Path, default=DEFAULT_REAL_KEY)
    parser.add_argument("--mapping-key", type=Path, help="a file in eval/keys/")
    parser.add_argument("--heldout-run", type=Path, help="a run on the held-out set")
    parser.add_argument("--heldout-key", type=Path, default=DEFAULT_HELDOUT_KEY)
    args = parser.parse_args(argv)

    refuse_inside_repo(args.key, "--key")
    refuse_inside_repo(args.heldout_key, "--heldout-key")
    if not args.run.is_dir():
        sys.exit(f"error: run folder not found: {args.run}")
    result = evaluate(args)
    (args.run / "eval.json").write_text(json.dumps(result, indent=2) + "\n")
    print(report(result))
    return result


if __name__ == "__main__":
    main()
