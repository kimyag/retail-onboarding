import datetime

import duckdb
import yaml

from server.tools.actions import apply_plan_in
from server.tools.validate import validate_clean

D = datetime.date

# A small Favorita-shaped sample: train, items, stores and holidays_events.
TRAIN = (
    "id,date,store_nbr,item_nbr,unit_sales,onpromotion\n"
    "0,2024-02-01,1,100,5,False\n"
    "1,2024-02-01,2,100,2.5,True\n"
    "2,2024-02-02,1,100,3,False\n"
    "3,2024-02-04,1,200,4,False\n"
    "4,2024-02-05,3,300,1,False\n"
)
ITEMS = "item_nbr,family,class,perishable\n100,PRODUCE,1,1\n200,GROCERY,2,0\n"
STORES = (
    "store_nbr,city,state,type,cluster\n1,Quito,Pichincha,D,13\n2,Cuenca,Azuay,B,6\n"
)
HOLIDAYS = (
    "date,type,description\n"
    "2024-02-02,Holiday,Fiesta\n2024-02-02,Event,Parade\n2024-02-02,Event,Parade\n"
    "2024-03-01,Holiday,Outside the range\n"
)
SOURCES = {
    "sales": "train.csv",
    "items": "items.csv",
    "stores": "stores.csv",
    "holidays": "holidays_events.csv",
}
SALES = {
    "source": "sales",
    "columns": {
        "date": {"from": "date", "type": "date", "format": "%Y-%m-%d"},
        "store_id": {"from": "store_nbr"},
        "sku_id": {"from": "item_nbr"},
        "units_sold": {"from": "unit_sales", "type": "double"},
        "on_promo": {"from": "onpromotion", "type": "boolean"},
    },
}
PRODUCT = {
    "source": "items",
    "columns": {
        "sku_id": {"from": "item_nbr"},
        "category": {"from": "family"},
        "subcategory": {"from": "class"},
        "perishable": {"from": "perishable", "type": "boolean"},
    },
}
STORE = {
    "source": "stores",
    "columns": {
        "store_id": {"from": "store_nbr"},
        "city": {"from": "city"},
        "region": {"from": "state"},
        "store_type": {"from": "type"},
        "cluster": {"from": "cluster"},
    },
}
CALENDAR = {
    "source": "holidays",
    "columns": {
        "date": {"from": "date", "type": "date"},
        "holiday_name": {"from": "description"},
        "event_name": {"from": "type"},
    },
}


def run(tmp_path, tables, train=TRAIN, fixes=()):
    raw = tmp_path / "raw"
    raw.mkdir()
    for name, text in [
        ("train.csv", train),
        ("items.csv", ITEMS),
        ("stores.csv", STORES),
        ("holidays_events.csv", HOLIDAYS),
    ]:
        (raw / name).write_text(text)
    plan = {
        "version": 1,
        "dataset": "favorita",
        "raw_dir": str(raw),
        "sources": SOURCES,
        "tables": tables,
        "fixes": list(fixes),
    }
    path = tmp_path / "plan.yaml"
    path.write_text(yaml.safe_dump(plan))
    runs = tmp_path / "runs"
    runs.mkdir()
    out = runs / "o"
    result = apply_plan_in(str(path), str(out), runs)
    assert "error" not in result, result
    return out


def rows(out, table, sql="*", order="1"):
    file = out / f"{table}.parquet"
    return duckdb.sql(f"SELECT {sql} FROM '{file}' ORDER BY {order}").fetchall()


def full(tmp_path):
    tables = {
        "sales_daily": SALES,
        "product": PRODUCT,
        "store": STORE,
        "calendar": CALENDAR,
    }
    return run(tmp_path, tables)


def test_example_plan_passes_validate_clean(tmp_path):
    out = full(tmp_path)
    result = validate_clean(str(out))
    assert result["passed"], result


def test_calendar_covers_every_sales_date_once(tmp_path):
    out = full(tmp_path)
    dates = [r[0] for r in rows(out, "calendar", "date")]
    assert dates == [D(2024, 2, d) for d in range(1, 6)]
    assert len(dates) == len(set(dates))


def test_calendar_columns(tmp_path):
    out = full(tmp_path)
    got = rows(out, "calendar")
    # Fri 2024-02-02 has a holiday and an event; the March row is outside the range.
    assert got[0] == (D(2024, 2, 1), 4, False, None, None, False)
    assert got[1] == (D(2024, 2, 2), 5, True, "Fiesta; Parade", "Event; Holiday", False)
    # 2024-02-03 has no sales at all; 2024-02-04 is a Sunday with sales.
    assert got[2][5] is True
    assert got[3][1:] == (7, False, None, None, False)


def test_store_dates_and_missing_store_added(tmp_path):
    out = full(tmp_path)
    got = rows(out, "store", "store_id, city, first_sale_date, last_sale_date")
    assert got == [
        ("1", "Quito", D(2024, 2, 1), D(2024, 2, 4)),
        ("2", "Cuenca", D(2024, 2, 1), D(2024, 2, 1)),
        ("3", None, D(2024, 2, 5), D(2024, 2, 5)),
    ]


def test_sales_unit_and_missing_item_added(tmp_path):
    out = full(tmp_path)
    got = rows(out, "product", "sku_id, category, sales_unit")
    assert got == [
        ("100", "PRODUCE", "kg"),
        ("200", "GROCERY", "each"),
        ("300", None, "each"),
    ]


def test_mapped_sales_unit_is_kept(tmp_path):
    product = {
        "source": "items",
        "columns": {
            "sku_id": {"from": "item_nbr"},
            "sales_unit": {"from": "family"},
        },
    }
    out = run(tmp_path, {"sales_daily": SALES, "product": product})
    got = rows(out, "product", "sku_id, sales_unit")
    assert got == [("100", "PRODUCE"), ("200", "GROCERY"), ("300", None)]


def test_unmapped_tables_are_built(tmp_path):
    out = run(tmp_path, {"sales_daily": SALES})
    assert rows(out, "product", "sku_id, sales_unit") == [
        ("100", "kg"),
        ("200", "each"),
        ("300", "each"),
    ]
    assert rows(out, "store", "store_id, city, first_sale_date") == [
        ("1", None, D(2024, 2, 1)),
        ("2", None, D(2024, 2, 1)),
        ("3", None, D(2024, 2, 5)),
    ]
    calendar = rows(out, "calendar")
    assert len(calendar) == 5
    assert all(r[2:5] == (None, None, None) for r in calendar)
    assert validate_clean(str(out))["passed"]


def test_every_derived_step_is_logged(tmp_path):
    out = full(tmp_path)
    log = duckdb.sql(
        f"SELECT fix_id, type, rows_affected FROM '{out}/cleaning_log.csv'"
    ).fetchall()
    assert log == [
        ("derive-product-missing-keys", "add_missing_keys", 1),
        ("derive-product-sales_unit", "derive_column", 3),
        ("derive-store-missing-keys", "add_missing_keys", 1),
        ("derive-store-sale_dates", "derive_column", 3),
        ("derive-calendar-build", "build_table", 5),
        ("derive-calendar-holidays", "derive_column", 1),
        ("derive-calendar-all_stores_closed", "derive_column", 1),
    ]


def test_a_removed_log_entry_fails_log_check(tmp_path):
    out = full(tmp_path)
    log = out / "cleaning_log.csv"
    lines = log.read_text().splitlines()
    log.write_text("\n".join(lines[:-1]) + "\n")
    result = validate_clean(str(out))
    assert not result["passed"]
    assert [c["name"] for c in result["checks"] if not c["passed"]] == [
        "log_matches_plan"
    ]
