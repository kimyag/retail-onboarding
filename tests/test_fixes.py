import csv
import datetime
import random
import re

import duckdb
import pytest
import yaml

from server.tools.actions import apply_plan_in

HEADER = "day,shop,item,qty,promo\n"
SALES = {
    "version": 1,
    "dataset": "toy",
    "raw_dir": "RAW",
    "sources": {"sales": "s.csv"},
    "tables": {
        "sales_daily": {
            "source": "sales",
            "columns": {
                "date": {"from": "day", "type": "date"},
                "store_id": {"from": "shop"},
                "sku_id": {"from": "item"},
                "units_sold": {"from": "qty"},
                "on_promo": {"from": "promo", "type": "boolean"},
            },
        }
    },
}


def run(tmp_path, body, fixes, options=None):
    raw = tmp_path / "raw"
    raw.mkdir(exist_ok=True)
    (raw / "s.csv").write_text(HEADER + body)
    plan = {**SALES, "raw_dir": str(raw), "fixes": fixes}
    if options:
        plan["options"] = options
    path = tmp_path / "plan.yaml"
    path.write_text(yaml.safe_dump(plan))
    runs = tmp_path / "runs"
    runs.mkdir(exist_ok=True)
    out = runs / "o"
    result = apply_plan_in(str(path), str(out), runs)
    assert "error" not in result, result
    sales = duckdb.sql(
        f"SELECT * FROM '{out}/sales_daily.parquet' ORDER BY date, store_id, sku_id"
    ).fetchall()
    with open(out / "cleaning_log.csv", newline="") as file:
        log = list(csv.DictReader(file))
    return result, sales, log


def fix(fix_type, **extra):
    return {"id": f"f-{fix_type}", "type": fix_type, "check": "chk",
            "reason": "because", **extra}  # fmt: skip


def test_drop_duplicates(tmp_path):
    body = "2024-01-01,1,a,5,false\n2024-01-01,1,a,5,false\n2024-01-02,1,a,2,false\n"
    result, sales, log = run(tmp_path, body, [fix("drop_duplicates")])
    assert len(sales) == 2
    assert log[0]["rows_affected"] == "1"
    assert result["rows_removed"] == 1


def test_shuffled_duplicates_keep_first_row_in_file_order(tmp_path):
    body = (
        "2024-01-02,1,b,20,false\n"
        "2024-01-01,1,a,10,false\n"
        "2024-01-02,1,b,21,false\n"
        "2024-01-01,1,a,11,false\n"
    )
    _, sales, log = run(tmp_path, body, [fix("drop_duplicates")])
    assert [(row[2], row[3]) for row in sales] == [("a", 10), ("b", 20)]
    assert log[0]["rows_affected"] == "2"


# Run the large determinism tests with: uv run pytest -m stress
@pytest.mark.stress
def test_drop_duplicates_keeps_the_first_row_in_file_order(tmp_path):
    # A large shuffled file: many rows share a key, and the units say which one
    # came first. The kept row is the first in the file, on every run.
    rng = random.Random(7)
    body_rows = [
        f"2024-01-{1 + k % 28:02d},{k % 9},a{k % 40},{n},false"
        for n, k in enumerate(rng.randrange(2000) for _ in range(60000))
    ]
    first = {}
    for row in body_rows:
        date, store, sku, units, _ = row.split(",")
        first.setdefault((date, store, sku), float(units))
    for attempt in range(3):
        folder = tmp_path / str(attempt)
        folder.mkdir()
        _, sales, log = run(
            folder, "\n".join(body_rows) + "\n",
            [fix("drop_duplicates")],
        )  # fmt: skip
        kept = {(str(r[0]), r[1], r[2]): r[3] for r in sales}
        assert kept == {(d, s, k): u for (d, s, k), u in first.items()}
        assert int(log[0]["rows_affected"]) == len(body_rows) - len(first)


def test_log_records_the_units_removed_or_changed(tmp_path):
    body = (
        "2024-01-01,1,a,5,false\n2024-01-01,1,a,5,false\n"
        "2024-01-02,2,b,-3,false\n2024-01-03,2,b,4,false\n"
    )
    _, _, log = run(
        tmp_path, body,
        [
            fix("drop_duplicates"),
            fix("split_returns"),
            fix("scale_value", column="units_sold", factor=10,
                where="store_id = '2'"),
            fix("drop_rows", where="store_id = '2' AND units_sold = 0"),
        ],
    )  # fmt: skip
    kept = {e["fix_id"]: (e["units_removed"], e["units_changed"]) for e in log[:4]}
    assert kept == {
        "f-drop_duplicates": ("5.0", "0.0"),
        "f-split_returns": ("0.0", "0.0"),
        "f-scale_value": ("0.0", "36.0"),
        "f-drop_rows": ("-3.0", "0.0"),  # the row held 3 returned units,
    }
    assert all(e["units_removed"] == e["units_changed"] == "0.0" for e in log[4:])


def test_small_unit_changes_add_up_in_the_log(tmp_path):
    fixes = [
        fix("scale_value", column="units_sold", factor=0.9999996) | {"id": f"s{i}"}
        for i in range(3)
    ]
    _, _, log = run(tmp_path, "2024-01-01,1,a,1,false\n", fixes)
    total = sum(float(e["units_changed"]) for e in log[:3])
    assert total == pytest.approx(0.9999988 - 1, abs=1e-9)


# Fixes that only move units between columns, mark rows, change keys or dates, or
# add zero rows. Their extra keys, for the toy body below.
UNIT_PRESERVING = {
    "recode_key": {"column": "store_id", "mapping": {"1": "9"}},
    "split_returns": {},
    "set_flag": {"flag": "stockout_suspect"},
    "fill_missing_days": {},
    "fix_date_format": {},
}
# Fractional and negative units, and a NaN that makes the table's total NaN.
NAN_BODY = (
    "2024-01-01,1,a,0.1,false\n2024-01-03,1,a,0.2,false\n"
    "2024-01-02,2,b,-0.3,false\n2024-01-04,2,c,nan,false\n"
)


@pytest.mark.parametrize("fix_type", UNIT_PRESERVING)
def test_a_fix_that_cannot_change_units_logs_zero(tmp_path, fix_type):
    # Not a difference of two table totals, which would be float noise here, or NaN.
    _, _, log = run(tmp_path, NAN_BODY, [fix(fix_type, **UNIT_PRESERVING[fix_type])])

    assert int(log[0]["rows_affected"]) > 0
    assert (log[0]["units_removed"], log[0]["units_changed"]) == ("0.0", "0.0")


def apply_error(tmp_path, body, fixes):
    """Apply a sales-only plan that must fail; return its error."""
    raw = tmp_path / "raw"
    raw.mkdir()
    (raw / "s.csv").write_text(HEADER + body)
    path = tmp_path / "plan.yaml"
    path.write_text(yaml.safe_dump({**SALES, "raw_dir": str(raw), "fixes": fixes}))
    runs = tmp_path / "runs"
    runs.mkdir()
    result = apply_plan_in(str(path), str(runs / "o"), runs)
    assert not (runs / "o").exists()
    return result["error"]


@pytest.mark.parametrize(
    "fix_type, extra",
    [
        ("drop_rows", {"where": "sku_id = 'c'"}),
        ("drop_duplicates", {}),
        ("scale_value", {"column": "units_sold", "factor": 2, "where": "sku_id = 'c'"}),
    ],
)  # fmt: skip
def test_a_fix_that_removes_or_scales_nan_units_stops_the_run(
    tmp_path, fix_type, extra
):
    # The units it would remove or change are not a number, so they cannot be logged
    # and the output would never reconcile: nothing is written.
    body = NAN_BODY + "2024-01-04,2,c,inf,false\n"

    error = apply_error(tmp_path, body, [fix(fix_type, **extra)])

    assert f"fixes f-{fix_type}" in error
    assert "NaN or infinite" in error


def test_a_fix_beside_nan_units_logs_its_own_units_exactly(tmp_path):
    _, _, log = run(tmp_path, NAN_BODY, [fix("drop_rows", where="sku_id = 'a'")])

    # 0.1 + 0.2 summed exactly, not the float 0.30000000000000004.
    assert (log[0]["units_removed"], log[0]["units_changed"]) == ("0.3", "0.0")


def test_set_flag_cannot_set_is_filled_zero(tmp_path):
    raw = tmp_path / "raw"
    raw.mkdir()
    (raw / "s.csv").write_text(HEADER + "2024-01-01,1,a,5,false\n")
    plan = {**SALES, "raw_dir": str(raw),
            "fixes": [fix("set_flag", flag="is_filled_zero")]}  # fmt: skip
    path = tmp_path / "plan.yaml"
    path.write_text(yaml.safe_dump(plan))
    runs = tmp_path / "runs"
    runs.mkdir()
    result = apply_plan_in(str(path), str(runs / "o"), runs)
    assert "is_filled_zero" in result["error"] or "flag" in result["error"]


def test_recode_key(tmp_path):
    body = "2024-01-01,01,a,5,false\n2024-01-01,2,a,1,false\n"
    _, sales, log = run(
        tmp_path, body,
        [fix("recode_key", column="store_id", mapping={"01": "1"})],
    )  # fmt: skip
    assert [r[1] for r in sales] == ["1", "2"]
    assert log[0]["rows_affected"] == "1"


def test_split_returns(tmp_path):
    body = "2024-01-01,1,a,-3,false\n2024-01-02,1,a,4,false\n"
    _, sales, log = run(tmp_path, body, [fix("split_returns")])
    assert [(r[3], r[4]) for r in sales] == [(0.0, 3.0), (4.0, None)]
    assert len(sales) == 2
    assert log[0]["rows_affected"] == "1"


def test_set_flag(tmp_path):
    body = "2024-01-01,1,a,0,false\n2024-01-02,1,a,4,false\n"
    _, sales, log = run(
        tmp_path, body,
        [fix("set_flag", flag="stockout_suspect", where="units_sold = 0")],
    )  # fmt: skip
    assert [r[7] for r in sales] == [True, False]
    assert log[0]["rows_affected"] == "1"


def test_fill_missing_days(tmp_path):
    body = "2024-01-01,1,a,5,false\n2024-01-04,1,a,2,false\n2024-01-02,2,b,1,false\n"
    result, sales, log = run(
        tmp_path, body, [fix("fill_missing_days", where="store_id = '1'")]
    )
    filled = [r for r in sales if r[6]]
    assert [r[0] for r in filled] == [
        datetime.date(2024, 1, 2),
        datetime.date(2024, 1, 3),
    ]
    assert all(r[3] == 0.0 and r[1] == "1" for r in filled)
    assert len(sales) == 5
    assert log[0]["rows_affected"] == "2"
    assert result["rows_removed"] == 0


def test_fill_option(tmp_path):
    body = "2024-01-01,1,a,5,false\n2024-01-03,1,a,2,false\n"
    _, sales, log = run(
        tmp_path, body, [], {"fill_missing_days_with_zero": True}
    )  # fmt: skip
    assert len(sales) == 3
    assert log[0]["type"] == "fill_missing_days"
    assert log[0]["rows_affected"] == "1"


def test_fix_date_format(tmp_path):
    body = "2024-03-04,1,a,5,false\n2024-05-06,1,a,2,false\n"
    _, sales, log = run(
        tmp_path, body,
        [fix("fix_date_format", where="date = DATE '2024-03-04'")],
    )  # fmt: skip
    assert [r[0] for r in sales] == [
        datetime.date(2024, 4, 3),
        datetime.date(2024, 5, 6),
    ]
    assert log[0]["rows_affected"] == "1"


def test_fix_date_format_refuses_day_above_12(tmp_path):
    raw = tmp_path / "raw"
    raw.mkdir()
    (raw / "s.csv").write_text(HEADER + "2024-03-20,1,a,5,false\n")
    plan = {**SALES, "raw_dir": str(raw), "fixes": [fix("fix_date_format")]}
    (tmp_path / "p.yaml").write_text(yaml.safe_dump(plan))
    (tmp_path / "runs").mkdir()
    result = apply_plan_in(
        str(tmp_path / "p.yaml"), str(tmp_path / "runs/o"), tmp_path / "runs"
    )
    assert "day above 12" in result["error"]


def test_scale_value(tmp_path):
    body = "2024-01-01,1,a,5000,false\n2024-01-02,1,a,2,false\n"
    _, sales, log = run(
        tmp_path, body,
        [fix("scale_value", column="units_sold", factor=0.001,
             where="units_sold > 100")],
    )  # fmt: skip
    assert [r[3] for r in sales] == [5.0, 2.0]
    assert log[0]["rows_affected"] == "1"


def test_drop_rows_and_log_columns(tmp_path):
    body = (
        "2024-01-01,1,a,5,false\n2024-01-02,1,test,9,false\n2024-01-03,1,test,9,false\n"
    )
    result, sales, log = run(
        tmp_path, body,
        [fix("drop_rows", where="sku_id = 'test'")],
    )  # fmt: skip
    assert len(sales) == 1
    assert log[0] == {
        "fix_id": "f-drop_rows", "type": "drop_rows", "rows_affected": "2",
        "table": "sales_daily",
        "units_removed": "18.0", "units_changed": "0.0",
        "reason": "because", "source_check": "chk",
    }  # fmt: skip
    assert result["rows"]["sales_daily"] == 1


def test_every_removal_is_logged(tmp_path):
    body = (
        "2024-01-01,1,a,5,false\n2024-01-01,1,a,5,false\n"
        "2024-01-02,1,a,-1,false\n2024-01-03,1,x,7,false\n"
    )
    fixes = [
        fix("drop_duplicates"),
        fix("split_returns"),
        fix("drop_rows", where="sku_id = 'x'"),
        fix("set_flag", flag="on_promo"),
    ]
    result, sales, log = run(tmp_path, body, fixes)
    removed = sum(int(e["rows_affected"]) for e in log if e["type"].startswith("drop_"))
    assert removed == 4 - len(sales) == result["rows_removed"] == 2
    assert [e["fix_id"] for e in log[: len(fixes)]] == [f["id"] for f in fixes]
    assert all(e["fix_id"].startswith("derive-") for e in log[len(fixes) :])


def test_no_fixes_logs_only_the_derived_steps(tmp_path):
    _, _, log = run(tmp_path, "2024-01-01,1,a,5,false\n", [])
    assert log
    assert all(e["fix_id"].startswith("derive-") for e in log)
    assert (tmp_path / "runs/o/cleaning_log.csv").read_text().startswith("fix_id,type")


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"type": "explode"}, "fixes\\[0\\].type"),
        ({"reason": ""}, "reason"),
        ({"check": None}, "check"),
        ({"bogus": 1}, "unknown keys"),
        ({"type": "drop_rows", "flag": None}, "needs a filter"),
        ({"type": "scale_value", "column": "units_sold"}, "factor"),
        ({"type": "set_flag", "flag": "nope"}, "flag"),
        ({"type": "recode_key", "column": "date", "mapping": {"a": "b"}}, "column"),
        ({"where": "units_sold > 0 UNION SELECT 1"}, "valid condition|subquery"),
        ({"where": "sku_id IN (SELECT 'a')"}, "subquery"),
        ({"where": "nonexistent > 1"}, "nonexistent"),
    ],
)
def test_bad_fix_is_refused(tmp_path, change, message):
    raw = tmp_path / "raw"
    raw.mkdir()
    (raw / "s.csv").write_text(HEADER + "2024-01-01,1,a,5,false\n")
    bad = {**fix("set_flag", flag="on_promo"), **change}
    bad = {k: v for k, v in bad.items() if not (k == "flag" and v is None)}
    plan = {**SALES, "raw_dir": str(raw), "fixes": [bad]}
    (tmp_path / "p.yaml").write_text(yaml.safe_dump(plan))
    (tmp_path / "runs").mkdir()
    result = apply_plan_in(
        str(tmp_path / "p.yaml"), str(tmp_path / "runs/o"), tmp_path / "runs"
    )
    assert "error" in result
    assert re.search(message, result["error"])


def test_duplicate_fix_ids_are_refused(tmp_path):
    raw = tmp_path / "raw"
    raw.mkdir()
    (raw / "s.csv").write_text(HEADER + "2024-01-01,1,a,5,false\n")
    plan = {**SALES, "raw_dir": str(raw), "fixes": [fix("split_returns")] * 2}
    (tmp_path / "p.yaml").write_text(yaml.safe_dump(plan))
    (tmp_path / "runs").mkdir()
    result = apply_plan_in(
        str(tmp_path / "p.yaml"), str(tmp_path / "runs/o"), tmp_path / "runs"
    )
    assert "used twice" in result["error"]
