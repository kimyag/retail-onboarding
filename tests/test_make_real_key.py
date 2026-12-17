"""Tests for scripts/make_real_key.py on a small hand-made sample."""

import datetime
import importlib.util
from pathlib import Path

import pytest
import yaml

SPEC = importlib.util.spec_from_file_location(
    "make_real_key",
    Path(__file__).resolve().parents[1] / "scripts" / "make_real_key.py",
)
make_real_key = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(make_real_key)

START = datetime.date(2014, 1, 2)
END = datetime.date(2016, 1, 3)
ALL_CLOSED = {"2014-12-25", "2015-01-01", "2015-12-25", "2016-01-01"}


def write_sample(folder, *, negative=True, fractional=True, promo=True, gap=True):
    folder.mkdir()
    lines = ["id,date,store_nbr,item_nbr,unit_sales,onpromotion"]
    n = 0
    day = START
    while day <= END:
        date = day.isoformat()
        if date not in ALL_CLOSED:
            for store in ("1", "2", "22"):
                if store == "22" and date < "2015-10-09":
                    continue
                if gap and store == "1" and date == "2015-07-07":
                    continue
                quantity = "3"
                if store == "2" and date == "2014-02-03" and negative:
                    quantity = "-2"
                if store == "2" and date == "2014-02-04" and fractional:
                    quantity = "1.5"
                flag = "" if date <= "2014-03-31" and promo else "False"
                lines.append(f"{n},{date},{store},100,{quantity},{flag}")
                n += 1
        day += datetime.timedelta(days=1)
    (folder / "train.csv").write_text("\n".join(lines) + "\n")


@pytest.fixture
def sample(tmp_path):
    write_sample(tmp_path / "sample")
    return tmp_path / "sample"


def run(sample, out):
    make_real_key.main(["--input", str(sample), "--out", str(out)])
    return yaml.safe_load(out.read_text())["problems"]


def test_writes_the_expected_key(sample, tmp_path):
    problems = run(sample, tmp_path / "key.yaml")
    assert [p["id"] for p in problems] == [f"R{i}" for i in range(1, 12)]
    by_type = {}
    for p in problems:
        by_type.setdefault(p["type"], []).append(p)
        assert p["file"] == "train.csv"
        assert p["item"] is None
    days = by_type["missing_day"]
    assert {p["date_from"] for p in days} == ALL_CLOSED
    assert all(p["check"] == "date_coverage" and p["store"] is None for p in days)
    gaps = {p["store"]: p for p in by_type["date_gap"]}
    assert gaps["1"]["check"] == "find_store_gaps"
    assert gaps["1"]["date_from"] == gaps["1"]["date_to"] == "2015-07-07"
    assert gaps["22"]["check"] == "date_coverage"
    assert (gaps["22"]["date_from"], gaps["22"]["date_to"]) == (
        "2014-01-02",
        "2015-10-08",
    )
    promo = by_type["empty_promo"][0]
    assert promo["check"] == "profile_table"
    assert (promo["date_from"], promo["date_to"]) == ("2014-01-02", "2014-03-31")
    negative = by_type["negative_sales"][0]
    assert negative["check"] == "find_negative_sales"
    assert negative["affected_rows"] == 1
    assert negative["date_from"] == "2014-02-03"
    fractional = by_type["fractional_quantity"][0]
    assert fractional["check"] == "check_units"
    assert fractional["date_to"] == "2014-02-04"


def test_context_only_entry_names_no_check(sample, tmp_path):
    problems = run(sample, tmp_path / "key.yaml")
    context = [p for p in problems if p.get("context_only")]
    assert [p["type"] for p in context] == ["omitted_zero_sales", "earthquake"]
    assert "check" not in context[0]
    for p in problems:
        if not p.get("context_only"):
            assert p["check"]


def test_same_file_twice(sample, tmp_path):
    run(sample, tmp_path / "a.yaml")
    run(sample, tmp_path / "b.yaml")
    assert (tmp_path / "a.yaml").read_text() == (tmp_path / "b.yaml").read_text()


@pytest.mark.parametrize(
    "options, name",
    [
        ({"negative": False}, "negative sales"),
        ({"fractional": False}, "fractional quantities"),
        ({"promo": False}, "empty promo values"),
        ({"gap": False}, "store 1 missing on 2015-07-07"),
    ],
)
def test_missing_problem_stops_with_its_name(tmp_path, options, name):
    write_sample(tmp_path / "bad", **options)
    out = tmp_path / "key.yaml"
    with pytest.raises(SystemExit) as stop:
        make_real_key.main(["--input", str(tmp_path / "bad"), "--out", str(out)])
    assert name in str(stop.value)
    assert not out.exists()


def test_missing_day_present_stops(tmp_path, monkeypatch):
    write_sample(tmp_path / "s")
    monkeypatch.setattr(make_real_key, "MISSING_DAYS", ["2014-06-01"])
    with pytest.raises(SystemExit) as stop:
        make_real_key.main(
            ["--input", str(tmp_path / "s"), "--out", str(tmp_path / "k.yaml")]
        )
    assert "missing day 2014-06-01" in str(stop.value)


def test_out_inside_input_is_refused(sample):
    with pytest.raises(SystemExit):
        make_real_key.main(["--input", str(sample), "--out", str(sample / "k.yaml")])
