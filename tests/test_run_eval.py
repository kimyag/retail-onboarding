"""Tests for eval/run_eval.py on hand-made run folders and keys."""

import csv
import importlib.util
import json
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("run_eval", ROOT / "eval" / "run_eval.py")
run_eval = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(run_eval)

FAULTS = [
    {"id": "F1", "type": "duplicate_day", "file": "train.csv", "store": "3",
     "item": None, "date_from": "2016-01-05", "date_to": "2016-01-05"},
    {"id": "F4", "type": "missing_items", "file": "items.csv", "store": None,
     "item": ["101", "102"], "date_from": None, "date_to": None},
    {"id": "F5", "type": "date_format", "file": "transactions.csv", "store": "4",
     "item": None, "date_from": "2016-02-01", "date_to": "2016-02-28"},
    {"id": "F6", "type": "date_gap", "file": "train.csv", "store": "5",
     "item": None, "date_from": "2016-01-10", "date_to": "2016-01-23"},
]  # fmt: skip
HELDOUT = [
    {"id": "F1", "type": "quantity_x1000", "file": "train.csv", "store": "9",
     "item": None, "date_from": "2016-01-20", "date_to": "2016-01-20"},
    {"id": "F2", "type": "copied_store", "file": "train.csv", "store": "8",
     "item": None, "date_from": "2016-01-01", "date_to": "2016-02-29"},
]  # fmt: skip
REAL = {
    "problems": [
        {"id": "R1", "type": "negative_sales", "file": "train.csv", "store": None,
         "item": None, "date_from": "2015-03-01", "date_to": "2015-03-31"},
        {"id": "R2", "type": "missing_day", "file": "train.csv", "store": None,
         "item": None, "date_from": "2015-12-25", "date_to": "2015-12-25"},
        {"id": "R3", "type": "earthquake", "file": "train.csv", "store": None,
         "item": None, "date_from": "2016-04-16", "date_to": "2016-05-27",
         "context_only": True},
    ]
}  # fmt: skip


def finding(fid, file, action="flagged", fix_id=None, **where):
    base = {"store": None, "item": None, "date_from": None, "date_to": None}
    out = {"id": fid, "check": "run_sql", "file": file, "action": action}
    out.update(base | where)
    if fix_id:
        out["fix_id"] = fix_id
    return out


FIND_ALL = [
    finding("FND-1", "train.csv", "fixed", "dedupe", store="3",
            date_from="2016-01-05", date_to="2016-01-05"),
    finding("FND-2", "items.csv", item=["102"]),
    finding("FND-3", "transactions.csv", store="4",
            date_from="2016-02-10", date_to="2016-02-28"),
    finding("FND-4", "train.csv", "client question", store="5",
            date_from="2016-01-12", date_to="2016-01-20"),
]  # fmt: skip


def make_run(base, name, findings, fix_ids=("dedupe",), plan=None):
    run = base / name
    run.mkdir()
    (run / "findings.json").write_text(json.dumps(findings))
    with open(run / "cleaning_log.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["fix_id", "type", "rows_affected"])
        for fix in fix_ids:
            w.writerow([fix, "drop_duplicates", 2])
    if plan is not None:
        (run / "cleaning_plan.yaml").write_text(yaml.safe_dump(plan))
    return run


@pytest.fixture
def keys(tmp_path):
    folder = tmp_path / "keys"
    folder.mkdir()
    (folder / "answer_key.json").write_text(json.dumps({"faults": FAULTS}))
    (folder / "heldout_key.json").write_text(json.dumps({"faults": HELDOUT}))
    (folder / "real.yaml").write_text(yaml.safe_dump(REAL))
    return folder


def score(run, keys, *extra):
    return run_eval.main(
        ["--run", str(run), "--key", str(keys / "answer_key.json"),
         "--real-key", str(keys / "real.yaml"), *extra]
    )  # fmt: skip


def statuses(result):
    return {f["id"]: f["status"] for f in result["planted"]["faults"]}


def test_all_found_gives_recall_one_and_writes_eval_json(tmp_path, keys, capsys):
    run = make_run(tmp_path, "run", FIND_ALL)
    result = score(run, keys)
    assert result["planted"]["recall"] == 1.0
    assert statuses(result) == {
        "F1": "fixed", "F4": "flagged", "F5": "flagged", "F6": "flagged"
    }  # fmt: skip
    p = result["planted"]
    assert (p["fixed"], p["flagged"], p["missed"]) == (1, 3, 0)
    assert json.loads((run / "eval.json").read_text())["planted"]["recall"] == 1.0
    assert "Planted faults" in capsys.readouterr().out


def test_missing_fault_is_reported_by_name(tmp_path, keys, capsys):
    run = make_run(tmp_path, "run", FIND_ALL[:2] + FIND_ALL[3:])
    result = score(run, keys)
    assert statuses(result)["F5"] == "missed"
    assert result["planted"]["recall"] == 0.75
    assert "F5 date_format: missed" in capsys.readouterr().out


def test_fix_missing_from_the_log_is_not_fixed(tmp_path, keys):
    run = make_run(tmp_path, "run", FIND_ALL, fix_ids=())
    result = score(run, keys)
    assert statuses(result)["F1"] == "flagged"
    assert result["planted"]["recall"] == 1.0


def test_finding_must_overlap_store_item_and_dates(tmp_path, keys):
    other = [
        finding("FND-1", "train.csv", store="4", date_from="2016-01-05",
                date_to="2016-01-05"),
        finding("FND-2", "items.csv", item=["999"]),
        finding("FND-3", "transactions.csv", store="4", date_from="2016-03-01",
                date_to="2016-03-05"),
        finding("FND-4", "items.csv", store="5", date_from="2016-01-12",
                date_to="2016-01-20"),
    ]  # fmt: skip
    result = score(make_run(tmp_path, "run", other), keys)
    assert set(statuses(result).values()) == {"missed"}
    assert len(result["review"]) == 4


def test_real_problem_match_context_and_review(tmp_path, keys):
    extra = [
        finding("FND-5", "train.csv", store="1", date_from="2015-03-02",
                date_to="2015-03-20"),
        finding("FND-6", "train.csv", date_from="2016-04-20", date_to="2016-04-25"),
        finding("FND-7", "prices.csv", store="9"),
    ]  # fmt: skip
    result = score(make_run(tmp_path, "run", FIND_ALL + extra), keys)
    real = result["real"]
    status = {p["id"]: p["status"] for p in real["problems"]}
    assert status == {"R1": "found", "R2": "missed"}
    assert real["recall"] == 0.5
    assert [c["id"] for c in real["context"]] == ["R3"]
    assert real["context"][0]["findings"] == ["FND-6"]
    assert [f["id"] for f in result["review"]] == ["FND-7"]


def test_context_only_entry_without_finding_does_not_lower_the_score(tmp_path, keys):
    result = score(make_run(tmp_path, "run", FIND_ALL), keys)
    real = result["real"]
    assert real["context"][0]["findings"] == []
    assert real["total"] == 2
    assert "R3" not in [p["id"] for p in real["problems"]]
    only_context = {"problems": [REAL["problems"][2]]}
    (keys / "real.yaml").write_text(yaml.safe_dump(only_context))
    real = score(make_run(tmp_path, "run2", FIND_ALL), keys)["real"]
    assert (real["missed"], real["total"], real["recall"]) == (0, 0, None)


def test_standard_table_finding_resolves_to_its_source_file(tmp_path, keys):
    plan = {"sources": {"sales": "train.csv"},
            "tables": {"sales_daily": {"source": "sales", "columns": {}}}}  # fmt: skip
    found = finding("FND-9", "sales_daily", store="5", date_from="2016-01-12",
                    date_to="2016-01-20")  # fmt: skip
    run = make_run(tmp_path, "run", [found], plan=plan)
    assert statuses(score(run, keys))["F6"] == "flagged"
    run = make_run(tmp_path, "run2", [found])
    assert statuses(score(run, keys))["F6"] == "missed"


def test_unlocalized_context_entry_does_not_absorb_findings(tmp_path, keys):
    whole_file = {"id": "R4", "type": "omitted_zero_sales", "file": "train.csv",
                  "store": None, "item": None, "date_from": None, "date_to": None,
                  "context_only": True}  # fmt: skip
    (keys / "real.yaml").write_text(yaml.safe_dump({"problems": [whole_file]}))
    other = finding("FND-8", "train.csv", store="77", date_from="2015-05-05",
                    date_to="2015-05-05")  # fmt: skip
    result = score(make_run(tmp_path, "run", [other]), keys)
    assert result["real"]["context"][0]["findings"] == []
    assert [f["id"] for f in result["review"]] == ["FND-8"]


def test_both_sets_side_by_side(tmp_path, keys, capsys):
    run = make_run(tmp_path, "run", FIND_ALL)
    held = make_run(
        tmp_path, "held", [finding("FND-1", "train.csv", store="9",
                                   date_from="2016-01-20", date_to="2016-01-20")]
    )  # fmt: skip
    result = score(
        run, keys, "--heldout-run", str(held),
        "--heldout-key", str(keys / "heldout_key.json"),
    )  # fmt: skip
    assert result["planted"]["recall"] == 1.0
    assert result["heldout"]["recall"] == 0.5
    assert (result["heldout"]["flagged"], result["heldout"]["missed"]) == (1, 1)
    out = capsys.readouterr().out
    assert "current" in out and "held-out" in out
    assert json.loads((run / "eval.json").read_text())["heldout"]["total"] == 2


PLAN = {
    "sources": {"sales": "train.csv", "items": "items.csv"},
    "tables": {
        "sales_daily": {
            "source": "sales",
            "columns": {
                "date": {"from": "date"},
                "store_id": {"from": "store_nbr"},
                "units_sold": {"from": "onpromotion"},
            },
        },
        "product": {"source": "items", "columns": {"sku_id": {"from": "item_nbr"}}},
    },
}
MAPPING = {
    "mappings": {
        "sales_daily": {
            "date": {"file": "train.csv", "column": "date"},
            "store_id": {"file": "train.csv", "column": "store_nbr"},
            "units_sold": {"file": "train.csv", "column": "unit_sales"},
            "on_promo": {"file": "train.csv", "column": "onpromotion"},
        },
        "product": {"sku_id": {"file": "items.csv", "column": ["item_nbr", "item"]}},
    }
}


def test_wrong_mapping_is_counted(tmp_path, keys, capsys):
    (keys / "map.yaml").write_text(yaml.safe_dump(MAPPING))
    run = make_run(tmp_path, "run", FIND_ALL, plan=PLAN)
    result = score(run, keys, "--mapping-key", str(keys / "map.yaml"))
    m = result["mapping"]
    assert (m["correct"], m["wrong"], m["unmapped"], m["total"]) == (3, 1, 1, 5)
    assert m["accuracy"] == 0.6
    assert "sales_daily.units_sold: wrong" in capsys.readouterr().out


def test_shipped_mapping_keys_have_every_standard_table():
    for name in ("favorita", "m5"):
        key = yaml.safe_load((ROOT / "eval" / "keys" / f"{name}.yaml").read_text())
        assert set(key["mappings"]) == {"sales_daily", "product", "store", "calendar"}
        for columns in key["mappings"].values():
            for want in columns.values():
                assert want["file"] and want["column"]


def test_key_inside_the_repository_is_refused(tmp_path, keys):
    run = make_run(tmp_path, "run", FIND_ALL)
    inside = ROOT / "data" / "planted" / "answer_key.json"
    with pytest.raises(SystemExit):
        run_eval.main(["--run", str(run), "--key", str(inside)])
    with pytest.raises(SystemExit):
        score(run, keys, "--heldout-key", str(ROOT / "eval" / "keys" / "x.json"))
    assert not (run / "eval.json").exists()


def test_default_key_matches_plant_faults_and_is_outside_the_repository():
    spec = importlib.util.spec_from_file_location(
        "plant_faults", ROOT / "scripts" / "plant_faults.py"
    )
    plant_faults = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(plant_faults)
    assert run_eval.DEFAULT_KEY == plant_faults.DEFAULT_KEY
    assert (
        run_eval.DEFAULT_KEY == ROOT.parent / "retail-onboarding-keys/answer_key.json"
    )
    assert not run_eval.DEFAULT_KEY.is_relative_to(ROOT)
