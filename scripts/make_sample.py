"""Turn the downloaded Favorita or M5 files into a small sample.

The Favorita default is five stores and the window 2014-01-01 to 2016-06-30, which
holds the real problems of the data. The M5 default is two stores from two states.

The sample keeps the original files and columns and applies no cleaning: the
left-out zero-sale rows, negative sales, empty promo values and missing dates stay.
The files are read with DuckDB, as text, so values are copied unchanged and the big
Favorita file is never loaded whole into memory.

    uv run python scripts/make_sample.py --source ~/kaggle/favorita --dataset favorita
    uv run python scripts/make_sample.py --source ~/kaggle/m5 --dataset m5 --items 100
"""

import argparse
import datetime
import random
import sys
from pathlib import Path

import duckdb

FAVORITA_STORES = 5
FAVORITA_START = "2014-01-01"
FAVORITA_END = "2016-06-30"
M5_STORES = 2
M5_ITEMS = 300
M5_SEED = 0

# Per output file: its store column, item column and date column (None when absent).
FAVORITA_FILES = {
    "train.csv": ("store_nbr", "item_nbr", "date"),
    "items.csv": (None, "item_nbr", None),
    "stores.csv": ("store_nbr", None, None),
    "transactions.csv": ("store_nbr", None, "date"),
    "oil.csv": (None, None, "date"),
    "holidays_events.csv": (None, None, "date"),
}
M5_FILES = {
    "sales_train_evaluation.csv": ("store_id", "item_id", None),
    "calendar.csv": (None, None, "date"),
    "sell_prices.csv": ("store_id", "item_id", None),
}


def literal(value):
    """A SQL string literal."""
    return "'" + str(value).replace("'", "''") + "'"


def read(path):
    """A DuckDB table expression that reads a CSV with every column as text."""
    return f"read_csv({literal(path)}, header = true, all_varchar = true)"


def in_list(values):
    return ", ".join(literal(value) for value in values)


def copy(con, query, target):
    con.execute(f"COPY ({query}) TO {literal(target)} (FORMAT csv, HEADER)")


def check_date(text):
    try:
        datetime.date.fromisoformat(text)
    except ValueError:
        sys.exit(f"error: {text!r} is not a date in YYYY-MM-DD form")
    return text


def pick_favorita_stores(con, source):
    """Evenly spaced through the sorted store numbers: the same stores every time."""
    rows = con.execute(
        f"SELECT DISTINCT store_nbr FROM {read(source / 'stores.csv')}"
        " ORDER BY CAST(store_nbr AS INTEGER)"
    ).fetchall()
    ids = [row[0] for row in rows]
    count = min(FAVORITA_STORES, len(ids))
    return [ids[i * len(ids) // count] for i in range(count)]


def sample_favorita(con, source, out, stores, start, end):
    stores = [str(s) for s in stores] if stores else pick_favorita_stores(con, source)
    start, end = check_date(start), check_date(end)
    in_stores = f"store_nbr IN ({in_list(stores)})"
    in_dates = f"date BETWEEN {literal(start)} AND {literal(end)}"
    where = {
        "train.csv": f"{in_stores} AND {in_dates}",
        "items.csv": "true",
        "stores.csv": in_stores,
        "transactions.csv": f"{in_stores} AND {in_dates}",
        "oil.csv": in_dates,
        "holidays_events.csv": in_dates,
    }
    for name, condition in where.items():
        copy(con, f"SELECT * FROM {read(source / name)} WHERE {condition}", out / name)
    return FAVORITA_FILES


def pick_m5_stores(con, sales):
    """The first store (by store_id) of each of the first two states (by state_id)."""
    rows = con.execute(
        f"SELECT state_id, min(store_id) FROM {sales} GROUP BY state_id"
        " ORDER BY state_id"
    ).fetchall()
    return [row[1] for row in rows[:M5_STORES]]


def sample_m5(con, source, out, stores, items):
    sales = read(source / "sales_train_evaluation.csv")
    if not stores:
        stores = pick_m5_stores(con, sales)
    stores = [str(s) for s in stores]
    in_stores = f"store_id IN ({in_list(stores)})"
    rows = con.execute(
        f"SELECT DISTINCT item_id FROM {sales} WHERE {in_stores} ORDER BY item_id"
    ).fetchall()
    pool = [row[0] for row in rows]
    chosen = sorted(random.Random(M5_SEED).sample(pool, min(items, len(pool))))
    keep = f"{in_stores} AND item_id IN ({in_list(chosen)})"
    for name in ("sales_train_evaluation.csv", "sell_prices.csv"):
        copy(con, f"SELECT * FROM {read(source / name)} WHERE {keep}", out / name)
    copy(con, f"SELECT * FROM {read(source / 'calendar.csv')}", out / "calendar.csv")
    return M5_FILES


def summarize(con, path, columns):
    """Print rows, stores, items and date range of one output file."""
    store_col, item_col, date_col = columns
    table = read(path)
    parts = ["count(*)"]
    for col in (store_col, item_col):
        parts.append(f"count(DISTINCT {col})" if col else "NULL")
    parts += [f"min({date_col}), max({date_col})"] if date_col else ["NULL, NULL"]
    rows, stores, items, first, last = con.execute(
        f"SELECT {', '.join(parts)} FROM {table}"
    ).fetchone()
    dates = f"{first} to {last}" if first is not None else "-"
    print(
        f"{path.name}: rows={rows} stores={'-' if stores is None else stores}"
        f" items={'-' if items is None else items} dates={dates}"
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--dataset", required=True, choices=["favorita", "m5"])
    parser.add_argument("--out", type=Path, help="default: data/raw/<dataset>_sample")
    parser.add_argument(
        "--stores",
        nargs="+",
        help="store ids (Favorita: numbers, M5: names like CA_1); "
        f"default: {FAVORITA_STORES} for Favorita, "
        f"{M5_STORES} in different states for M5",
    )
    parser.add_argument(
        "--start",
        default=FAVORITA_START,
        help="Favorita only: first date (default: %(default)s)",
    )
    parser.add_argument(
        "--end",
        default=FAVORITA_END,
        help="Favorita only: last date (default: %(default)s)",
    )
    parser.add_argument(
        "--items", type=int, default=M5_ITEMS, help="M5 only: how many items"
    )
    args = parser.parse_args(argv)

    out = args.out or Path("data/raw") / f"{args.dataset}_sample"
    files = FAVORITA_FILES if args.dataset == "favorita" else M5_FILES
    missing = [name for name in files if not (args.source / name).is_file()]
    if missing:
        sys.exit(f"error: not found in {args.source}: {', '.join(missing)}")
    if out.resolve() == args.source.resolve():
        sys.exit("error: --out must not be the source folder")
    out.mkdir(parents=True, exist_ok=True)

    con = duckdb.connect()
    if args.dataset == "favorita":
        sample_favorita(con, args.source, out, args.stores, args.start, args.end)
    else:
        sample_m5(con, args.source, out, args.stores, args.items)
    for name, columns in files.items():
        summarize(con, out / name, columns)


if __name__ == "__main__":
    main()
