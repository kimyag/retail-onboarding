"""Read-only queries behind the data exploration notebook."""

from pathlib import Path

DAY = "CAST(date AS DATE)"
UNITS = "CAST(unit_sales AS DOUBLE)"
EMPTY_PROMO = "(onpromotion IS NULL OR trim(CAST(onpromotion AS VARCHAR)) = '')"


def _query(con, sql):
    return con.execute(sql).fetchall()


def file_summaries(con, raw_dir):
    """Return (name, size in bytes, row count or None) for each file in raw_dir.

    Only files that connect_raw registered as views get a row count.
    """
    views = {
        name
        for (name,) in _query(
            con, "SELECT view_name FROM duckdb_views() WHERE NOT internal"
        )
    }
    summaries = []
    for path in sorted(p for p in Path(raw_dir).iterdir() if p.is_file()):
        count = None
        if path.stem in views and path.suffix.lower() in {".csv", ".parquet"}:
            count = _query(con, f'SELECT count(*) FROM "{path.stem}"')[0][0]
        summaries.append((path.name, path.stat().st_size, count))
    return summaries


def daily_sales_by_store(con):
    """Return {store_nbr: [(day, units), ...]} in date order."""
    by_store = {}
    for store, day, units in _query(
        con,
        f"SELECT store_nbr, {DAY}, sum({UNITS}) FROM train GROUP BY ALL ORDER BY 2",
    ):
        by_store.setdefault(store, []).append((day, units))
    return by_store


def missing_store_item_days(con):
    """Return (present, expected) store-item days between first and last sale."""
    return _query(
        con,
        "SELECT sum(n), sum(span) FROM ("
        f" SELECT count(*) AS n, date_diff('day', min({DAY}), max({DAY})) + 1 AS span"
        " FROM train GROUP BY store_nbr, item_nbr)",
    )[0]


def negative_sales(con):
    """Return (row count, lowest value) of negative unit sales."""
    return _query(
        con, f"SELECT count(*), min({UNITS}) FROM train WHERE {UNITS} < 0"
    )[0]


def fractional_sales(con):
    """Return (row count, item count) of fractional unit sales."""
    return _query(
        con,
        f"SELECT count(*), count(DISTINCT item_nbr) FROM train"
        f" WHERE {UNITS} <> round({UNITS})",
    )[0]


def empty_promo_by_month(con):
    """Return (month, percent of rows with an empty promo flag, count) per month."""
    return _query(
        con,
        f"SELECT strftime({DAY}, '%Y-%m'),"
        f" 100.0 * avg(CASE WHEN {EMPTY_PROMO} THEN 1 ELSE 0 END),"
        f" sum(CASE WHEN {EMPTY_PROMO} THEN 1 ELSE 0 END)"
        " FROM train GROUP BY 1 ORDER BY 1",
    )


def dates_missing_for_all_stores(con):
    """Return the dates between the first and last sale with no rows at all."""
    rows = _query(
        con,
        f"SELECT CAST(d AS DATE) FROM (SELECT unnest(generate_series(min({DAY}),"
        f" max({DAY}), INTERVAL 1 DAY)) AS d FROM train)"
        f" WHERE CAST(d AS DATE) NOT IN (SELECT {DAY} FROM train) ORDER BY 1",
    )
    return [row[0] for row in rows]


def store_openings(con):
    """Return (store_nbr, first sale day) ordered by day, then store."""
    return _query(
        con, f"SELECT store_nbr, min({DAY}) FROM train GROUP BY 1 ORDER BY 2, 1"
    )


def daily_sales_between(con, first_day, last_day):
    """Return (day, units) for each day with sales from first_day to last_day."""
    return _query(
        con,
        f"SELECT {DAY}, sum({UNITS}) FROM train"
        f" WHERE {DAY} BETWEEN DATE '{first_day}' AND DATE '{last_day}'"
        " GROUP BY 1 ORDER BY 1",
    )
