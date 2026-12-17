"""Write the key of the real problems in the unplanted Favorita sample.

The key lists the problems that are already in the data (docs/retail-data-onboarding.md,
"Real problems already in the data"), in the shape of the planted answer key, so the
scoring step can match findings to it the same way. Each problem a check tool is meant
to find is rebuilt by running that tool on the sample, and the entry names the check.
If a check does not find a problem the key lists, the script stops with an error naming
it. Problems that no check is meant to find are in CONTEXT_ONLY below, marked
`context_only: true`, and name no check.

The sample is opened read-only. The key is for scoring only: the skill never reads it.

    uv run python scripts/make_real_key.py
    uv run python scripts/make_real_key.py --input data/raw/favorita_sample \\
        --out eval/keys/favorita_real.yaml
"""

import argparse
import datetime
import os
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from server.tools import checks, facts  # noqa: E402

FILE = "train.csv"
TABLE = "train"
DATE, STORE, QUANTITY, PROMO = "date", "store_nbr", "unit_sales", "onpromotion"
ROW_LIMIT = 1_000_000

# Days with no sale in any store (stores close). 1 January 2014 is before the
# sample's first sale, so it is not listed.
MISSING_DAYS = ["2014-12-25", "2015-01-01", "2015-12-25", "2016-01-01"]
# One store, one missing day.
STORE_DAY_GAPS = [("1", "2015-07-07")]
# Stores that open partway through the period: store and its first sale date.
STORE_OPENINGS = [("22", "2015-10-09")]

# Problems no check is meant to find. A short fixed list: the key never moves an
# entry here because a check missed it.
CONTEXT_ONLY = [
    {
        "type": "omitted_zero_sales",
        "file": FILE,
        "store": None,
        "item": None,
        "date_from": None,
        "date_to": None,
        "note": (
            "Rows with zero sales are left out; a missing store-item-day could be "
            "zero sales or lost data, and the data does not show stock"
        ),
    },
    {
        "type": "earthquake",
        "file": FILE,
        "store": None,
        "item": None,
        "date_from": "2016-04-16",
        "date_to": "2016-05-27",
        "note": "Earthquake on 16 April 2016 changed demand for several weeks",
    }
]


class MissingProblem(ValueError):
    """A problem the key lists was not found by its check."""


def call(tool, *args, **kwargs):
    result = tool(*args, **kwargs)
    if "error" in result:
        raise RuntimeError(f"{tool.__name__}: {result['error']}")
    return result


def rows_of(sql):
    """All rows of a check's SQL, through the read-only run_sql tool."""
    return call(facts.run_sql, sql, limit=ROW_LIMIT)["rows"]


def day_range(sql):
    """First and last date of the rows a check's SQL returns."""
    first, last = rows_of(
        f"SELECT min(CAST({DATE} AS DATE)), max(CAST({DATE} AS DATE)) FROM ({sql})"
    )[0]
    return first, last


def covered(coverage, date):
    """Whether a date is in the missing dates or ranges of one date_coverage result."""
    if date in coverage["missing_dates"]:
        return True
    return any(r["start"] <= date <= r["end"] for r in coverage["missing_ranges"])


def entry(kind, check=None, store=None, first=None, last=None, count=None, **extra):
    row = {
        "type": kind,
        "file": FILE,
        "store": store,
        "item": None,
        "date_from": first,
        "date_to": last,
        "affected_rows": count,
    }
    if check is not None:
        row["check"] = check
    return {**row, **extra}


def build_entries():
    """The key entries, found by the check tools on the table in RAW_DATA_DIR."""
    entries = []

    whole = call(facts.date_coverage, TABLE, DATE)
    for date in MISSING_DAYS:
        if not covered(whole, date):
            raise MissingProblem(f"missing day {date}: date_coverage did not find it")
        entries.append(entry("missing_day", "date_coverage", None, date, date))

    gaps = call(checks.find_store_gaps, TABLE, DATE, STORE, 1)
    found = rows_of(gaps["sql"])
    for store, date in STORE_DAY_GAPS:
        hit = any(
            str(s) == store and start <= date <= end for s, start, end, _ in found
        )
        if not hit:
            raise MissingProblem(
                f"store {store} missing on {date}: find_store_gaps did not find it"
            )
        entries.append(entry("date_gap", "find_store_gaps", store, date, date))

    by_store = call(facts.date_coverage, TABLE, DATE, STORE)["groups"]
    first_dates = {str(g["group"]): g["first_date"] for g in by_store}
    for store, opening in STORE_OPENINGS:
        if first_dates.get(store) != opening:
            raise MissingProblem(
                f"store {store} before {opening}: date_coverage found its first "
                f"date on {first_dates.get(store)}"
            )
        before = datetime.date.fromisoformat(opening) - datetime.timedelta(days=1)
        entries.append(
            entry(
                "date_gap",
                "date_coverage",
                store,
                whole["first_date"],
                before.isoformat(),
            )
        )

    profile = call(facts.profile_table, TABLE)
    promo = next(c for c in profile["columns"] if c["column"] == PROMO)
    if not promo["null_count"]:
        raise MissingProblem("empty promo values: profile_table found no nulls")
    first, last = day_range(f"SELECT * FROM {TABLE} WHERE {PROMO} IS NULL")
    entries.append(
        entry(
            "empty_promo",
            "profile_table",
            None,
            first,
            last,
            promo["null_count"],
        )
    )

    negative = call(checks.find_negative_sales, TABLE, QUANTITY)
    if not negative["finding_count"]:
        raise MissingProblem("negative sales: find_negative_sales found none")
    first, last = day_range(negative["sql"])
    entries.append(
        entry(
            "negative_sales",
            "find_negative_sales",
            None,
            first,
            last,
            negative["finding_count"],
        )
    )

    units = call(checks.check_units, TABLE, QUANTITY)
    if not units["finding_count"]:
        raise MissingProblem("fractional quantities: check_units found none")
    first, last = day_range(units["sql"])
    entries.append(
        entry(
            "fractional_quantity",
            "check_units",
            None,
            first,
            last,
            units["finding_count"],
        )
    )

    entries.extend(context_entry(fixed) for fixed in CONTEXT_ONLY)
    return entries


def context_entry(fixed):
    row = entry(
        fixed["type"], None, fixed["store"], fixed["date_from"], fixed["date_to"]
    )
    row["context_only"] = True
    row["note"] = fixed["note"]
    return row


def build_key(input_dir):
    """The key for the sample in input_dir, with ids R1, R2, ... in a fixed order."""
    previous = os.environ.get("RAW_DATA_DIR")
    os.environ["RAW_DATA_DIR"] = str(input_dir)
    try:
        entries = build_entries()
    finally:
        if previous is None:
            del os.environ["RAW_DATA_DIR"]
        else:
            os.environ["RAW_DATA_DIR"] = previous
    return {"problems": [{"id": f"R{i}", **e} for i, e in enumerate(entries, start=1)]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--input", type=Path, default=Path("data/raw/favorita_sample"))
    parser.add_argument(
        "--out", type=Path, default=Path("eval/keys/favorita_real.yaml")
    )
    args = parser.parse_args(argv)

    if not (args.input / FILE).is_file():
        sys.exit(f"error: {FILE} not found in {args.input}")
    if args.out.resolve().is_relative_to(args.input.resolve()):
        sys.exit("error: --out must not be inside the input folder")
    try:
        key = build_key(args.input)
    except (MissingProblem, RuntimeError) as error:
        sys.exit(f"error: {error}")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(yaml.safe_dump(key, sort_keys=True, allow_unicode=True))
    for p in key["problems"]:
        print(f"{p['id']} {p['type']}: check={p.get('check', '-')}")


if __name__ == "__main__":
    main()
