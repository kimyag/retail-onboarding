import copy
import hashlib
import os

import duckdb
import pytest
import yaml

from server.db import read_call
from server.plan import PlanError, load_plan
from server.tools.actions import apply_plan, apply_plan_in

PLAN = {
    "version": 1,
    "dataset": "toy",
    "raw_dir": "RAW",
    "sources": {"sales": "s.csv", "items": "i.csv"},
    "tables": {
        "sales_daily": {
            "source": "sales",
            "columns": {
                "date": {"from": "day", "type": "date", "format": "%d/%m/%Y"},
                "store_id": {"from": "shop"},
                "sku_id": {"from": "item"},
                "units_sold": {"from": "grams", "multiply": 0.001},
                "on_promo": {"from": "promo", "type": "boolean"},
            },
        },
        "product": {
            "source": "items",
            "columns": {"sku_id": {"from": "item"}, "category": {"from": "fam"}},
        },
    },
    "fixes": [
        {
            "id": "returns",
            "type": "split_returns",
            "check": "find_negative_sales",
            "reason": "returns",
        }
    ],
    "options": {"fill_missing_days_with_zero": False},
}


def digest(folder):
    return {
        str(p.relative_to(folder)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(folder.rglob("*"))
        if p.is_file()
    }


@pytest.fixture
def setup(tmp_path):
    raw = tmp_path / "raw"
    raw.mkdir()
    (raw / "s.csv").write_text(
        "day,shop,item,grams,promo\n01/02/2024,1,a,1500,true\n02/02/2024,2,b,500,false\n"
    )
    (raw / "i.csv").write_text("item,fam\na,Fruit\nb,Bread\n")
    (raw / "oil.csv").write_text("date,price\n2024-02-01,70\n")
    plan = {**copy.deepcopy(PLAN), "raw_dir": str(raw)}
    path = tmp_path / "plan.yaml"
    path.write_text(yaml.safe_dump(plan))
    runs = tmp_path / "runs"
    runs.mkdir()
    return raw, path, runs, plan


def rows(file, sql="*"):
    return duckdb.sql(f"SELECT {sql} FROM '{file}'").fetchall()


def test_mapping_only_plan(setup):
    raw, path, runs, _ = setup
    before = digest(raw)
    out = runs / "toy" / "r1"
    result = apply_plan_in(str(path), str(out), runs)
    assert "error" not in result, result
    assert result["rows"] == {
        "sales_daily": 2,
        "product": 2,
        "store": 2,
        "calendar": 2,
    }
    assert rows(out / "sales_daily.parquet") == [
        (
            __import__("datetime").date(2024, 2, 1),
            "1",
            "a",
            1.5,
            None,
            True,
            False,
            False,
        ),
        (
            __import__("datetime").date(2024, 2, 2),
            "2",
            "b",
            0.5,
            None,
            False,
            False,
            False,
        ),
    ]
    cols = [
        r[0]
        for r in duckdb.sql(f"DESCRIBE SELECT * FROM '{out}/store.parquet'").fetchall()
    ]
    assert cols == [
        "store_id", "city", "region", "store_type", "cluster",
        "first_sale_date", "last_sale_date", "is_added",
    ]  # fmt: skip
    assert rows(out / "product.parquet") == [
        ("a", "Fruit", None, "kg", None, False),
        ("b", "Bread", None, "kg", None, False),
    ]
    assert (out / "cleaning_plan.yaml").read_bytes() == path.read_bytes()
    assert result["extras"] == ["oil.csv"]
    assert (out / "extras" / "oil.csv").read_bytes() == (raw / "oil.csv").read_bytes()
    assert digest(raw) == before


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda p: p.pop("version"), "version must be 1"),
        (lambda p: p["tables"].pop("sales_daily"), "sales_daily is required"),
        (lambda p: p["tables"].update(extra={}), "unknown table"),
        (lambda p: p["tables"]["product"].update(source="nope"), "not in sources"),
        (
            lambda p: p["tables"]["product"]["columns"].update(bad={"from": "x"}),
            "not a column",
        ),
        (lambda p: p["tables"]["product"]["columns"].pop("sku_id"), "key columns"),
        (
            lambda p: p["tables"]["product"]["columns"]["category"].update(type="xx"),
            "type",
        ),
        (
            lambda p: p["tables"]["product"].update(source=["items"]),
            "tables.product.source",
        ),
        (
            lambda p: p["tables"]["product"]["columns"]["category"].update(
                type=["text"]
            ),
            "category.type",
        ),
        (
            lambda p: p["options"].update(fill_missing_days_with_zero="yes"),
            "true or false",
        ),
        (
            lambda p: p["tables"]["product"]["columns"]["category"].update(format="%Y"),
            "format",
        ),
    ],
)
def test_bad_plan_gives_clear_error(setup, change, message):
    _, path, runs, plan = setup
    change(plan)
    path.write_text(yaml.safe_dump(plan))
    with pytest.raises(PlanError, match=message):
        load_plan(path)
    result = apply_plan_in(str(path), str(runs / "x"), runs)
    assert message in result["error"]
    assert not (runs / "x").exists()


def test_integer_multiply_keeps_fraction_until_rounding(setup):
    raw, path, runs, plan = setup
    (raw / "s.csv").write_text("day,shop,item,grams,promo\n01/02/2024,1,a,1.5,true\n")
    col = plan["tables"]["sales_daily"]["columns"]["units_sold"]
    col.update(type="integer", multiply=1000)
    path.write_text(yaml.safe_dump(plan))
    out = runs / "toy" / "r2"
    result = apply_plan_in(str(path), str(out), runs)
    assert "error" not in result, result
    assert rows(out / "sales_daily.parquet", "units_sold") == [(1500,)]


def test_bad_inputs(setup):
    raw, path, runs, plan = setup
    assert "not found" in apply_plan_in(str(path) + "x", str(runs / "o"), runs)["error"]
    bad = path.parent / "bad.yaml"
    bad.write_text("a: [")
    assert "not valid YAML" in apply_plan_in(str(bad), str(runs / "o"), runs)["error"]
    plan["tables"]["product"]["columns"]["category"]["from"] = "missing"
    path.write_text(yaml.safe_dump(plan))
    assert (
        "'missing' is not in i.csv"
        in apply_plan_in(str(path), str(runs / "o"), runs)["error"]
    )
    plan["tables"]["product"]["columns"]["category"]["from"] = "fam"
    plan["tables"]["sales_daily"]["columns"]["date"].pop("format")
    path.write_text(yaml.safe_dump(plan))
    assert "error" in apply_plan_in(str(path), str(runs / "o"), runs)


def test_output_must_be_under_runs(setup):
    raw, path, runs, _ = setup
    for target in (runs.parent / "elsewhere", runs, raw / "out", runs / ".." / "o"):
        assert "under" in apply_plan_in(str(path), str(target), runs)["error"]
    assert digest(raw).keys() == {"s.csv", "i.csv", "oil.csv"}
    assert "under" in apply_plan(str(path), str(runs / "o"))["error"]


def test_symlinked_destination_is_refused(setup):
    raw, path, runs, _ = setup
    before = digest(raw)
    out = runs / "toy" / "r1"
    out.mkdir(parents=True)
    (out / "cleaning_plan.yaml").symlink_to(raw / "s.csv")
    result = apply_plan_in(str(path), str(out), runs)
    assert "symlink" in result["error"]
    assert digest(raw) == before


def test_symlinked_extras_folder_is_refused(setup):
    raw, path, runs, _ = setup
    before = digest(raw)
    out = runs / "toy" / "r1"
    out.mkdir(parents=True)
    (out / "extras").symlink_to(raw)
    result = apply_plan_in(str(path), str(out), runs)
    assert "symlink" in result["error"]
    assert digest(raw) == before


def test_rerun_clears_old_extras(setup):
    raw, path, runs, _ = setup
    out = runs / "toy" / "r1"
    (out / "extras").mkdir(parents=True)
    (out / "extras" / "old.csv").write_text("x\n")
    (out / "extras" / "oil.csv").symlink_to(raw / "oil.csv")
    before = digest(raw)
    result = apply_plan_in(str(path), str(out), runs)
    assert "error" not in result, result
    assert sorted(p.name for p in (out / "extras").iterdir()) == ["oil.csv"]
    assert not (out / "extras" / "oil.csv").is_symlink()
    assert digest(raw) == before


def test_failed_run_leaves_no_partial_output(setup):
    raw, path, runs, _ = setup
    plan = yaml.safe_load(path.read_text())
    plan["tables"]["sales_daily"]["columns"]["units_sold"]["from"] = "nothing"
    path.write_text(yaml.safe_dump(plan))
    out = runs / "toy" / "r1"
    assert "error" in apply_plan_in(str(path), str(out), runs)
    assert not out.exists()
    assert list((runs / "toy").iterdir()) == []


def test_failed_rerun_keeps_the_old_output(setup):
    raw, path, runs, _ = setup
    out = runs / "toy" / "r1"
    assert "error" not in apply_plan_in(str(path), str(out), runs)
    before = digest(out)
    plan = yaml.safe_load(path.read_text())
    plan["fixes"] = [
        {"id": "f", "type": "drop_rows", "where": "nope = 1", "reason": "r",
         "check": "c"}
    ]  # fmt: skip
    path.write_text(yaml.safe_dump(plan))
    assert "error" in apply_plan_in(str(path), str(out), runs)
    assert digest(out) == before
    assert [p.name for p in (runs / "toy").iterdir()] == ["r1"]


def test_failed_promotion_restores_the_old_output(setup, monkeypatch):
    raw, path, runs, _ = setup
    out = runs / "toy" / "r1"
    assert "error" not in apply_plan_in(str(path), str(out), runs)
    before = digest(out)
    real = os.replace

    def fail_on_store(src, dst):
        # Fail when the new store.parquet is moved in, after earlier files moved.
        if str(dst).endswith("store.parquet") and "-old-" not in str(src):
            raise PermissionError("disk trouble")
        real(src, dst)

    monkeypatch.setattr("server.tools.actions.os.replace", fail_on_store)
    assert "disk trouble" in apply_plan_in(str(path), str(out), runs)["error"]
    assert digest(out) == before
    assert [p.name for p in (runs / "toy").iterdir()] == ["r1"]


def test_file_errors_give_an_error(setup, monkeypatch):
    _, path, runs, _ = setup

    def broken(*args, **kwargs):
        raise PermissionError("no write access")

    monkeypatch.setattr("server.tools.actions.shutil.copy2", broken)
    result = apply_plan_in(str(path), str(runs / "toy" / "r1"), runs)
    assert "no write access" in result["error"]
    assert not (runs / "toy" / "r1").exists()


def test_relative_output_dir_starts_at_the_repo_root(setup, monkeypatch, tmp_path):
    _, path, runs, _ = setup
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("server.tools.actions.REPO_ROOT", runs.parent)
    result = apply_plan_in(str(path), "runs/rel", runs)
    assert "error" not in result, result
    assert (runs / "rel" / "sales_daily.parquet").is_file()


def test_output_folder_with_glob_characters(setup):
    _, path, runs, _ = setup
    decoy = runs / "client1" / "r1"
    decoy.mkdir(parents=True)
    out = runs / "client[1]" / "r1"
    first = apply_plan_in(str(path), str(out), runs)
    assert "error" not in first, first
    # Put a decoy with a different row count where the glob would also match.
    source = read_call(out / "sales_daily.parquet")
    duckdb.sql(
        f"COPY (SELECT * FROM {source} "
        f"UNION ALL SELECT * FROM {source}) "
        f"TO '{decoy / 'sales_daily.parquet'}' (FORMAT parquet)"
    )
    result = apply_plan_in(str(path), str(out), runs)
    assert "error" not in result, result
    assert result["rows"]["sales_daily"] == 2
    assert len(duckdb.sql(f"SELECT * FROM {source}").fetchall()) == 2
    assert len(rows(decoy / "sales_daily.parquet")) == 4
