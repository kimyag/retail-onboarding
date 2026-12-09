"""Plant six known faults in a copy of the Favorita sample and write an answer key.

The input folder is only read. Every other file is copied unchanged. The same seed
always gives the same output and the same key.

    uv run python scripts/plant_faults.py
    uv run python scripts/plant_faults.py --seed 7

Faults (each one uses its own store, or its own file, so none overlap):
  duplicate_day      one store's day repeated twice          train.csv
  store_code_change  a store code changes partway            train.csv
  quantity_x100      one day's quantities times 100          train.csv
  missing_items      a block of item codes left out          items.csv
  date_format        part of a file's dates as DD/MM/YYYY    transactions.csv
  date_gap           two weeks missing for one store         train.csv
"""

import argparse
import csv
import datetime
import json
import random
import shutil
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path

GAP_DAYS = 14
ITEM_BLOCK = 10
REQUIRED = ("train.csv", "items.csv", "transactions.csv")


def read_csv(path):
    with open(path, newline="") as f:
        rows = list(csv.reader(f))
    return rows[0], rows[1:]


def write_csv(path, header, rows):
    with open(path, "w", newline="") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(header)
        writer.writerows(rows)


def day(text):
    return datetime.date.fromisoformat(text)


def pick_date(rng, dates, lo=0.25, hi=0.75):
    """A date from the middle part of a sorted list of dates."""
    n = len(dates)
    return dates[rng.randrange(int(n * lo), max(int(n * hi), int(n * lo) + 1))]


def entry(fault_id, kind, file, store, first, last, count, **extra):
    return {
        "id": fault_id,
        "type": kind,
        "file": file,
        "store": store,
        "item": extra.pop("item", None),
        "date_from": first,
        "date_to": last,
        "affected_rows": count,
        **extra,
    }


def plant(input_dir, out_dir, seed):
    """Write the planted copy to out_dir and return the answer key."""
    rng = random.Random(seed)
    t_head, train = read_csv(input_dir / "train.csv")
    i_head, items = read_csv(input_dir / "items.csv")
    x_head, trans = read_csv(input_dir / "transactions.csv")
    s_col, it_col, d_col = (t_head.index(c) for c in ("store_nbr", "item_nbr", "date"))
    q_col = t_head.index("unit_sales")
    x_s, x_d = x_head.index("store_nbr"), x_head.index("date")

    stores = sorted({r[s_col] for r in train}, key=lambda s: (len(s), s))
    if len(stores) < 5:
        sys.exit("error: the sample needs at least 5 stores in train.csv")
    pool = stores[:]
    rng.shuffle(pool)
    dup_s, code_s, x100_s, gap_s, fmt_s = pool[:5]

    def dates_of(store):
        return sorted({r[d_col] for r in train if r[s_col] == store})

    faults = []

    # 1. One store's day repeated twice.
    dates = dates_of(dup_s)
    when = dates[rng.randrange(len(dates))]
    out = []
    count = 0
    for r in train:
        out.append(r)
        if r[s_col] == dup_s and r[d_col] == when:
            out.append(list(r))
            count += 1
    train = out
    faults.append(entry("F1", "duplicate_day", "train.csv", dup_s, when, when, count))

    # 2. A store code that changes partway through the period.
    dates = dates_of(code_s)
    start = pick_date(rng, dates)
    new_code = str(max(int(s) for s in stores) + 1)
    count = 0
    for r in train:
        if r[s_col] == code_s and r[d_col] >= start:
            r[s_col] = new_code
            count += 1
    faults.append(
        entry(
            "F2",
            "store_code_change",
            "train.csv",
            code_s,
            start,
            dates[-1],
            count,
            new_store=new_code,
        )
    )

    # 3. One day's quantities multiplied by 100 for one store.
    dates = dates_of(x100_s)
    when = dates[rng.randrange(len(dates))]
    count = 0
    for r in train:
        if r[s_col] == x100_s and r[d_col] == when:
            try:
                r[q_col] = str(Decimal(r[q_col]) * 100)
            except InvalidOperation:
                continue
            count += 1
    faults.append(entry("F3", "quantity_x100", "train.csv", x100_s, when, when, count))

    # 4. A block of item codes removed from items.csv.
    sold = {r[it_col] for r in train}
    codes = sorted((r[0] for r in items if r[0] in sold), key=int)
    size = max(1, min(ITEM_BLOCK, len(codes) // 5))
    first = rng.randrange(len(codes) - size + 1)
    block = codes[first : first + size]
    items = [r for r in items if r[0] not in set(block)]
    faults.append(
        entry(
            "F4",
            "missing_items",
            "items.csv",
            None,
            None,
            None,
            len(block),
            item=block,
        )
    )

    # 5. Part of one file's dates written as DD/MM/YYYY.
    dates = sorted({r[x_d] for r in trans if r[x_s] == fmt_s})
    start = pick_date(rng, dates)
    count = 0
    for r in trans:
        if r[x_s] == fmt_s and r[x_d] >= start:
            r[x_d] = day(r[x_d]).strftime("%d/%m/%Y")
            count += 1
    faults.append(
        entry("F5", "date_format", "transactions.csv", fmt_s, start, dates[-1], count)
    )

    # 6. A two-week gap for one store.
    dates = dates_of(gap_s)
    last_start = day(dates[-1]) - datetime.timedelta(days=GAP_DAYS - 1)
    starts = [d for d in dates if day(d) <= last_start] or dates[:1]
    first = pick_date(rng, starts)
    end = (day(first) + datetime.timedelta(days=GAP_DAYS - 1)).isoformat()
    kept = [r for r in train if not (r[s_col] == gap_s and first <= r[d_col] <= end)]
    faults.append(
        entry("F6", "date_gap", "train.csv", gap_s, first, end, len(train) - len(kept))
    )
    train = kept

    out_dir.mkdir(parents=True, exist_ok=True)
    for path in input_dir.iterdir():
        if path.is_file() and path.name not in REQUIRED:
            shutil.copy(path, out_dir / path.name)
    write_csv(out_dir / "train.csv", t_head, train)
    write_csv(out_dir / "items.csv", i_head, items)
    write_csv(out_dir / "transactions.csv", x_head, trans)
    return {"seed": seed, "faults": faults}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--input", type=Path, default=Path("data/raw/favorita_sample"))
    parser.add_argument(
        "--out", type=Path, default=Path("data/planted/favorita_planted")
    )
    parser.add_argument(
        "--key", type=Path, default=Path("data/planted/answer_key.json")
    )
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args(argv)

    missing = [n for n in REQUIRED if not (args.input / n).is_file()]
    if missing:
        sys.exit(f"error: not found in {args.input}: {', '.join(missing)}")
    if args.out.resolve().is_relative_to(args.input.resolve()):
        sys.exit("error: --out must not be the input folder or inside it")
    if args.key.resolve().is_relative_to(args.input.resolve()):
        sys.exit("error: --key must not be inside the input folder")
    key = plant(args.input, args.out, args.seed)
    args.key.parent.mkdir(parents=True, exist_ok=True)
    args.key.write_text(json.dumps(key, indent=2, sort_keys=True) + "\n")
    for f in key["faults"]:
        print(f"{f['id']} {f['type']}: {f['file']} rows={f['affected_rows']}")


if __name__ == "__main__":
    main()
