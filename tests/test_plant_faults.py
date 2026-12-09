"""Tests for scripts/plant_faults.py on a tiny hand-made sample."""

import csv
import datetime
import importlib.util
import json
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location(
    "plant_faults", Path(__file__).resolve().parents[1] / "scripts" / "plant_faults.py"
)
plant_faults = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(plant_faults)

START = datetime.date(2016, 1, 1)
DAYS = 60
STORES = ["1", "2", "3", "4", "5", "6"]
ITEMS = [str(100 + i) for i in range(20)]


@pytest.fixture
def sample(tmp_path):
    src = tmp_path / "sample"
    src.mkdir()
    train = ["id,date,store_nbr,item_nbr,unit_sales,onpromotion"]
    trans = ["date,store_nbr,transactions"]
    n = 0
    for d in range(DAYS):
        date = (START + datetime.timedelta(days=d)).isoformat()
        for s in STORES:
            trans.append(f"{date},{s},50")
            for item in ITEMS[:2]:
                train.append(f"{n},{date},{s},{item},3,False")
                n += 1
    # The other items are sold on one day only.
    for item in ITEMS[2:]:
        train.append(f"{n},{START.isoformat()},1,{item},2.5,False")
        n += 1
    (src / "train.csv").write_text("\n".join(train) + "\n")
    (src / "transactions.csv").write_text("\n".join(trans) + "\n")
    items = ["item_nbr,family,class,perishable"] + [f"{i},A,1,0" for i in ITEMS]
    (src / "items.csv").write_text("\n".join(items) + "\n")
    (src / "stores.csv").write_text("store_nbr,city\n1,Q\n")
    return src


def rows(path):
    with open(path, newline="") as f:
        return list(csv.DictReader(f))


def run(sample, tmp_path, name, seed=42):
    out, key = tmp_path / name, tmp_path / f"{name}.json"
    plant_faults.main(
        ["--input", str(sample), "--out", str(out),
         "--key", str(key), "--seed", str(seed)]
    )  # fmt: skip
    return out, json.loads(key.read_text())


def by_type(key):
    return {f["type"]: f for f in key["faults"]}


def test_six_faults_on_separate_stores(sample, tmp_path):
    _, key = run(sample, tmp_path, "a")
    faults = by_type(key)
    assert len(key["faults"]) == 6
    assert set(faults) == {
        "duplicate_day", "store_code_change", "quantity_x100",
        "missing_items", "date_format", "date_gap",
    }  # fmt: skip
    stores = [f["store"] for f in key["faults"] if f["store"]]
    assert len(stores) == len(set(stores)) == 5
    for f in key["faults"]:
        assert {"id", "type", "file", "affected_rows"} <= set(f)


def test_counts_match_the_data(sample, tmp_path):
    out, key = run(sample, tmp_path, "a")
    f = by_type(key)
    old, new = rows(sample / "train.csv"), rows(out / "train.csv")

    d = f["duplicate_day"]
    day_rows = [
        r for r in new if r["store_nbr"] == d["store"] and r["date"] == d["date_from"]
    ]
    base = [
        r for r in old if r["store_nbr"] == d["store"] and r["date"] == d["date_from"]
    ]
    assert len(day_rows) == 2 * len(base) == 2 * d["affected_rows"]

    c = f["store_code_change"]
    moved = [r for r in new if r["store_nbr"] == c["new_store"]]
    assert len(moved) == c["affected_rows"] > 0
    assert min(r["date"] for r in moved) == c["date_from"]
    assert not [
        r for r in new if r["store_nbr"] == c["store"] and r["date"] >= c["date_from"]
    ]

    x = f["quantity_x100"]
    big = [
        r for r in new if r["store_nbr"] == x["store"] and r["date"] == x["date_from"]
    ]
    assert len(big) == x["affected_rows"] > 0
    assert {r["unit_sales"] for r in big} == {"300"}

    g = f["date_gap"]
    assert not [
        r for r in new
        if r["store_nbr"] == g["store"] and g["date_from"] <= r["date"] <= g["date_to"]
    ]  # fmt: skip
    lost = [
        r for r in old
        if r["store_nbr"] == g["store"] and g["date_from"] <= r["date"] <= g["date_to"]
    ]  # fmt: skip
    assert len(lost) == g["affected_rows"] > 0
    span = datetime.date.fromisoformat(g["date_to"]) - datetime.date.fromisoformat(
        g["date_from"]
    )
    assert span.days == 13

    m = f["missing_items"]
    left = {r["item_nbr"] for r in rows(out / "items.csv")}
    assert (
        len(rows(sample / "items.csv")) - len(left)
        == m["affected_rows"]
        == len(m["item"])
    )
    assert not left & set(m["item"])

    t = f["date_format"]
    odd = [
        r for r in rows(out / "transactions.csv")
        if r["store_nbr"] == t["store"] and "/" in r["date"]
    ]  # fmt: skip
    assert len(odd) == t["affected_rows"] > 0
    assert all(len(r["date"]) == 10 and r["date"][2] == "/" for r in odd)


def test_same_seed_same_output(sample, tmp_path):
    a, key_a = run(sample, tmp_path, "a")
    b, key_b = run(sample, tmp_path, "b")
    assert key_a == key_b
    for name in ("train.csv", "items.csv", "transactions.csv", "stores.csv"):
        assert (a / name).read_bytes() == (b / name).read_bytes()
    assert (tmp_path / "a.json").read_bytes() == (tmp_path / "b.json").read_bytes()


def test_input_is_not_changed(sample, tmp_path):
    before = (sample / "train.csv").read_bytes()
    run(sample, tmp_path, "a")
    assert (sample / "train.csv").read_bytes() == before


def test_refuses_input_as_output(sample, tmp_path):
    with pytest.raises(SystemExit):
        plant_faults.main(["--input", str(sample), "--out", str(sample)])


def test_refuses_output_inside_input(sample, tmp_path):
    names = sorted(p.name for p in sample.iterdir())
    with pytest.raises(SystemExit):
        plant_faults.main(
            [
                "--input",
                str(sample),
                "--out",
                str(sample / "planted"),
                "--key",
                str(tmp_path / "key.json"),
            ]
        )
    assert sorted(p.name for p in sample.iterdir()) == names
    assert not (tmp_path / "key.json").exists()


def test_refuses_key_inside_input(sample, tmp_path):
    before = (sample / "train.csv").read_bytes()
    with pytest.raises(SystemExit):
        plant_faults.main(
            [
                "--input",
                str(sample),
                "--out",
                str(tmp_path / "out"),
                "--key",
                str(sample / "train.csv"),
            ]
        )
    assert (sample / "train.csv").read_bytes() == before
    assert not (tmp_path / "out").exists()
