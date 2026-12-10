import datetime

import pytest

from server import exploration
from server.db import connect_raw


@pytest.fixture
def raw_dir(tmp_path):
    rows = ["id,date,store_nbr,item_nbr,unit_sales,onpromotion"]
    data = [
        ("2016-04-14", 1, 10, "1.5", ""),
        ("2016-04-15", 1, 10, "2", "False"),
        ("2016-04-17", 1, 10, "-3", "False"),
        ("2016-04-15", 2, 11, "0.5", "True"),
    ]
    for i, (day, store, item, units, promo) in enumerate(data):
        rows.append(f"{i},{day},{store},{item},{units},{promo}")
    (tmp_path / "train.csv").write_text("\n".join(rows) + "\n")
    (tmp_path / "notes.txt").write_text("hello\n")
    return tmp_path


@pytest.fixture
def con(raw_dir):
    connection = connect_raw(raw_dir)
    yield connection
    connection.close()


def test_file_summaries_count_only_tables(con, raw_dir):
    got = {n: c for n, _, c in exploration.file_summaries(con, raw_dir)}
    assert got == {"notes.txt": None, "train.csv": 4}


def test_missing_store_item_days(con):
    # store 1 / item 10: 3 rows over 4 days; store 2 / item 11: 1 row over 1 day.
    assert exploration.missing_store_item_days(con) == (4, 5)


def test_negative_and_fractional(con):
    assert exploration.negative_sales(con) == (1, -3.0)
    assert exploration.fractional_sales(con) == (2, 2)


def test_empty_promo_by_month(con):
    assert exploration.empty_promo_by_month(con) == [("2016-04", 25.0, 1)]


def test_dates_and_openings(con):
    assert exploration.dates_missing_for_all_stores(con) == [datetime.date(2016, 4, 16)]
    assert exploration.store_openings(con) == [
        (1, datetime.date(2016, 4, 14)),
        (2, datetime.date(2016, 4, 15)),
    ]


def test_daily_sales(con):
    by_store = exploration.daily_sales_by_store(con)
    assert by_store[2] == [(datetime.date(2016, 4, 15), 0.5)]
    between = exploration.daily_sales_between(con, "2016-04-15", "2016-04-16")
    assert between == [(datetime.date(2016, 4, 15), 2.5)]
