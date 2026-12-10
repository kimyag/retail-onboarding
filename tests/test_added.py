"""The is_added flag of the store and product tables (docs/cleaning-plan.md)."""

import datetime
import importlib.util
import json
from pathlib import Path

import duckdb
import pytest
import yaml

from server.plan import PlanError, load_plan
from server.tools.actions import apply_plan_in
from server.tools.validate import validate_clean

SALES = (
    "day,shop,item,units\n"
    "2024-02-01,1,a,5\n2024-02-01,1,b,2\n2024-02-01,9,a,3\n2024-02-02,1,c,1\n"
)


def plan_for(raw, tables):
    return {
        "version": 1,
        "dataset": "toy",
        "raw_dir": str(raw),
        "sources": {"sales": "s.csv", "items": "i.csv", "shops": "h.csv"},
        "tables": tables,
        "fixes": [],
    }


SALES_TABLE = {
    "source": "sales",
    "columns": {
        "date": {"from": "day", "type": "date"},
        "store_id": {"from": "shop"},
        "sku_id": {"from": "item"},
        "units_sold": {"from": "units"},
    },
}
PRODUCT_TABLE = {"source": "items", "columns": {"sku_id": {"from": "item"}}}
STORE_TABLE = {"source": "shops", "columns": {"store_id": {"from": "shop"}}}


def apply(tmp_path, tables, sales=SALES):
    raw = tmp_path / "raw"
    raw.mkdir()
    (raw / "s.csv").write_text(sales)
    (raw / "i.csv").write_text("item\na\n")
    (raw / "h.csv").write_text("shop\n1\n")
    path = tmp_path / "plan.yaml"
    path.write_text(yaml.safe_dump(plan_for(raw, tables)))
    runs = tmp_path / "runs"
    runs.mkdir()
    out = runs / "o"
    result = apply_plan_in(str(path), str(out), runs)
    assert "error" not in result, result
    return out


def added(out, table, key):
    return duckdb.sql(
        f"SELECT {key}, is_added FROM '{out}/{table}.parquet' ORDER BY 1"
    ).fetchall()


def test_missing_keys_are_added_and_flagged(tmp_path):
    out = apply(
        tmp_path,
        {"sales_daily": SALES_TABLE, "product": PRODUCT_TABLE, "store": STORE_TABLE},
    )
    assert added(out, "store", "store_id") == [("1", False), ("9", True)]
    assert added(out, "product", "sku_id") == [("a", False), ("b", True), ("c", True)]


def test_an_unmapped_table_is_added_on_every_row(tmp_path):
    out = apply(tmp_path, {"sales_daily": SALES_TABLE})
    assert added(out, "store", "store_id") == [("1", True), ("9", True)]
    assert {r[1] for r in added(out, "product", "sku_id")} == {True}


def test_a_plan_cannot_map_is_added(tmp_path):
    for table, spec in (("store", STORE_TABLE), ("product", PRODUCT_TABLE)):
        columns = {**spec["columns"], "is_added": {"from": "x", "type": "boolean"}}
        tables = {"sales_daily": SALES_TABLE, table: {**spec, "columns": columns}}
        path = tmp_path / f"{table}.yaml"
        path.write_text(yaml.safe_dump(plan_for(tmp_path, tables)))
        with pytest.raises(PlanError, match="is_added is always derived"):
            load_plan(path)


def test_validate_clean_reports_the_added_rows_and_passes(tmp_path):
    out = apply(
        tmp_path,
        {"sales_daily": SALES_TABLE, "product": PRODUCT_TABLE, "store": STORE_TABLE},
    )
    result = validate_clean(str(out))
    assert result["passed"], result
    info = result["added"]
    assert (info["stores"], info["items"]) == (1, 2)
    assert info["samples"] == [
        {"table_name": "store", "key": "9"},
        {"table_name": "product", "key": "b"},
        {"table_name": "product", "key": "c"},
    ]
    assert "is_added" in info["sql"]
    assert "added" not in [c["name"] for c in result["checks"]]


def test_added_samples_are_capped_at_20(tmp_path):
    sales = "day,shop,item,units\n" + "".join(
        f"2024-02-01,1,x{i:02d},1\n" for i in range(25)
    )
    out = apply(tmp_path, {"sales_daily": SALES_TABLE, "product": PRODUCT_TABLE}, sales)
    info = validate_clean(str(out))["added"]
    assert info["items"] == 25
    assert len(info["samples"]) == 20


def test_only_the_planted_missing_items_are_added(tmp_path):
    spec = importlib.util.spec_from_file_location(
        "plant_faults",
        Path(__file__).resolve().parents[1] / "scripts" / "plant_faults.py",
    )
    plant_faults = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(plant_faults)
    start = datetime.date(2016, 1, 1)
    items = [str(100 + i) for i in range(20)]
    src = tmp_path / "sample"
    src.mkdir()
    train, trans = (
        ["id,date,store_nbr,item_nbr,unit_sales,onpromotion"],
        ["date,store_nbr,transactions"],
    )
    n = 0
    for d in range(60):
        date = (start + datetime.timedelta(days=d)).isoformat()
        for s in "123456":
            trans.append(f"{date},{s},50")
            for item in items[:2]:
                train.append(f"{n},{date},{s},{item},3,False")
                n += 1
    for item in items[2:]:
        train.append(f"{n},{start.isoformat()},1,{item},2.5,False")
        n += 1
    (src / "train.csv").write_text("\n".join(train) + "\n")
    (src / "transactions.csv").write_text("\n".join(trans) + "\n")
    (src / "items.csv").write_text(
        "item_nbr,family,class,perishable\n" + "".join(f"{i},A,1,0\n" for i in items)
    )
    planted, key = tmp_path / "planted", tmp_path / "key.json"
    plant_faults.main(
        ["--input", str(src), "--out", str(planted), "--key", str(key), "--seed", "1"]
    )
    missing = next(f for f in json.loads(key.read_text())["faults"] if f["id"] == "F4")
    tables = {
        "sales_daily": {
            "source": "sales",
            "columns": {
                "date": {"from": "date", "type": "date"},
                "store_id": {"from": "store_nbr"},
                "sku_id": {"from": "item_nbr"},
                "units_sold": {"from": "unit_sales", "type": "double"},
            },
        },
        "product": {"source": "items", "columns": {"sku_id": {"from": "item_nbr"}}},
    }
    plan = plan_for(planted, tables)
    plan["sources"] = {"sales": "train.csv", "items": "items.csv"}
    path = tmp_path / "plan.yaml"
    path.write_text(yaml.safe_dump(plan))
    runs = tmp_path / "runs"
    runs.mkdir()
    result = apply_plan_in(str(path), str(runs / "o"), runs)
    assert "error" not in result, result
    flagged = {k for k, flag in added(runs / "o", "product", "sku_id") if flag}
    assert flagged == set(missing["item"])
