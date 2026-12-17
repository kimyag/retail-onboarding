"""Plant known faults in a copy of the Favorita sample and write an answer key.

The input folder is only read. Every other file is copied unchanged. The same seed
and config always give the same output and the same key. The key is written outside
the repository (../retail-onboarding-keys/ by default): only eval/run_eval.py reads
it, so the skill never sees it.

    uv run python scripts/plant_faults.py
    uv run python scripts/plant_faults.py --seed 7
    uv run python scripts/plant_faults.py --config ../retail-onboarding-keys/h.yaml \\
        --out data/planted/favorita_heldout --key ../retail-onboarding-keys/h.json

Faults (each one uses its own store, or its own file, so none overlap). The first six
are the default config:
  duplicate_day      one store's day repeated twice                   train.csv
  store_code_change  a store code changes partway                     train.csv
  quantity_spike     one day's quantities times a multiplier (100)    train.csv
  missing_items      a block of item codes left out                   items.csv
  date_format        part of a file's dates as DD/MM/YYYY             transactions.csv
  date_gap           two weeks missing for one store                  train.csv
  copied_store       a store's rows all copied from another store     train.csv
  future_dated       one sales row dated a year after the data ends   train.csv

A config file (YAML or JSON) has these optional keys; a missing key means the default:
  types       the fault types to plant (default: the first six)
  multiplier  the factor of the quantity fault (default 100)
  stores      {fault type: store} to choose a store (default: random from the seed)
  dates       {fault type: YYYY-MM-DD}: the day, or the first day of the fault
  items       the item codes to remove for missing_items
  source_store  the store that copied_store copies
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

import yaml

REPO = Path(__file__).resolve().parents[1]
# A folder next to the repository, so it is outside every folder the skill reads.
DEFAULT_KEY = REPO.parent / "retail-onboarding-keys" / "answer_key.json"

GAP_DAYS = 14
FUTURE_DAYS = 365
DEFAULT_TYPES = (
    "duplicate_day",
    "store_code_change",
    "quantity_spike",
    "missing_items",
    "date_format",
    "date_gap",
)
FAULT_TYPES = (*DEFAULT_TYPES, "copied_store", "future_dated")
CONFIG_KEYS = ("types", "multiplier", "stores", "dates", "items", "source_store")
DEFAULT_CONFIG = {
    "types": list(DEFAULT_TYPES),
    "multiplier": 100,
    "stores": {},
    "dates": {},
    "items": None,
    "source_store": None,
}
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


def load_config(path):
    """The config in a YAML or JSON file, with the default for every missing key."""
    config = {**DEFAULT_CONFIG}
    if path is None:
        return config
    loaded = yaml.safe_load(Path(path).read_text()) or {}
    if not isinstance(loaded, dict):
        sys.exit("error: the config must be a mapping of keys")
    unknown = sorted(set(loaded) - set(CONFIG_KEYS))
    if unknown:
        sys.exit(f"error: unknown config keys: {', '.join(unknown)}")
    config.update(loaded)
    bad = sorted(set(config["types"]) - set(FAULT_TYPES))
    if bad:
        sys.exit(f"error: unknown fault types: {', '.join(bad)}")
    if not isinstance(config["multiplier"], int) or config["multiplier"] < 2:
        sys.exit("error: multiplier must be a whole number above 1")
    for name in ("stores", "dates"):
        extra = sorted(set(config[name] or {}) - set(FAULT_TYPES))
        if extra:
            sys.exit(f"error: unknown fault types in {name}: {', '.join(extra)}")
    config["stores"] = {k: str(v) for k, v in (config["stores"] or {}).items()}
    config["dates"] = {k: str(v) for k, v in (config["dates"] or {}).items()}
    return config


def plant(input_dir, out_dir, seed, config=None):
    """Write the planted copy to out_dir and return the answer key."""
    config = config or DEFAULT_CONFIG
    types = set(config["types"])
    multiplier = config["multiplier"]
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
    # One slot in the shuffled pool for each type, so a type keeps its store when
    # another type is switched off. A config can name a store instead.
    slots = (
        "duplicate_day", "store_code_change", "quantity_spike", "date_gap",
        "date_format", "copied_store", "future_dated",
    )  # fmt: skip
    chosen = {}
    for i, kind in enumerate(slots):
        if kind not in types:
            continue
        store = config["stores"].get(kind)
        if store is None:
            if i >= len(pool):
                sys.exit(f"error: not enough stores in train.csv for {kind}")
            store = pool[i]
        elif store not in stores:
            sys.exit(f"error: store {store} for {kind} is not in train.csv")
        chosen[kind] = store
    if len(set(chosen.values())) < len(chosen):
        sys.exit("error: two faults use the same store")
    source = config["source_store"]
    if "copied_store" in types:
        if source is None:
            spare = [s for s in pool if s not in chosen.values()]
            if not spare:
                sys.exit("error: no spare store for copied_store to copy")
            source = spare[0]
        source = str(source)
        if source not in stores or source in chosen.values():
            sys.exit("error: source_store must be a store with no fault of its own")

    def dates_of(store):
        return sorted({r[d_col] for r in train if r[s_col] == store})

    def date_for(kind, dates, start=False):
        """The configured date of a fault, or one drawn from the seed."""
        given = config["dates"].get(kind)
        if given is None:
            return pick_date(rng, dates) if start else dates[rng.randrange(len(dates))]
        if given not in dates:
            sys.exit(f"error: no rows on {given} in store {chosen[kind]} for {kind}")
        return given

    faults = []

    # 1. One store's day repeated twice.
    if "duplicate_day" in types:
        dup_s = chosen["duplicate_day"]
        dates = dates_of(dup_s)
        when = date_for("duplicate_day", dates)
        out = []
        count = 0
        for r in train:
            out.append(r)
            if r[s_col] == dup_s and r[d_col] == when:
                out.append(list(r))
                count += 1
        train = out
        faults.append(
            entry("F1", "duplicate_day", "train.csv", dup_s, when, when, count)
        )

    # 2. A store code that changes partway through the period.
    if "store_code_change" in types:
        code_s = chosen["store_code_change"]
        dates = dates_of(code_s)
        start = date_for("store_code_change", dates, start=True)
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

    # 3. One day's quantities multiplied for one store.
    if "quantity_spike" in types:
        x_store = chosen["quantity_spike"]
        dates = dates_of(x_store)
        when = date_for("quantity_spike", dates)
        count = 0
        for r in train:
            if r[s_col] == x_store and r[d_col] == when:
                try:
                    r[q_col] = str(Decimal(r[q_col]) * multiplier)
                except InvalidOperation:
                    continue
                count += 1
        faults.append(
            entry(
                "F3",
                f"quantity_x{multiplier}",
                "train.csv",
                x_store,
                when,
                when,
                count,
                multiplier=multiplier,
            )
        )

    # 4. A block of item codes removed from items.csv.
    if "missing_items" in types:
        sold = {r[it_col] for r in train}
        codes = sorted((r[0] for r in items if r[0] in sold), key=int)
        if config["items"]:
            block = [str(c) for c in config["items"]]
            if not set(block) <= set(codes):
                sys.exit("error: every item to remove must be sold and in items.csv")
        else:
            size = max(1, min(ITEM_BLOCK, len(codes) // 5))
            first = rng.randrange(len(codes) - size + 1)
            block = codes[first : first + size]
        items = [r for r in items if r[0] not in set(block)]
        faults.append(
            entry("F4", "missing_items", "items.csv", None, None, None,
                  len(block), item=block)
        )  # fmt: skip

    # 5. Part of one file's dates written as DD/MM/YYYY.
    if "date_format" in types:
        fmt_s = chosen["date_format"]
        dates = sorted({r[x_d] for r in trans if r[x_s] == fmt_s})
        given = config["dates"].get("date_format")
        if given is not None and given not in dates:
            sys.exit(f"error: no rows on {given} in store {fmt_s} for date_format")
        start = given or pick_date(rng, dates)
        count = 0
        for r in trans:
            if r[x_s] == fmt_s and r[x_d] >= start:
                r[x_d] = day(r[x_d]).strftime("%d/%m/%Y")
                count += 1
        faults.append(
            entry("F5", "date_format", "transactions.csv", fmt_s, start,
                  dates[-1], count)
        )  # fmt: skip

    # 6. A two-week gap for one store.
    if "date_gap" in types:
        gap_s = chosen["date_gap"]
        dates = dates_of(gap_s)
        given = config["dates"].get("date_gap")
        if given is not None:
            if given not in dates:
                sys.exit(f"error: no rows on {given} in store {gap_s} for date_gap")
            first = given
        else:
            last_start = day(dates[-1]) - datetime.timedelta(days=GAP_DAYS - 1)
            starts = [d for d in dates if day(d) <= last_start] or dates[:1]
            first = pick_date(rng, starts)
        end = (day(first) + datetime.timedelta(days=GAP_DAYS - 1)).isoformat()
        kept = [
            r for r in train
            if not (r[s_col] == gap_s and first <= r[d_col] <= end)
        ]  # fmt: skip
        faults.append(
            entry("F6", "date_gap", "train.csv", gap_s, first, end,
                  len(train) - len(kept))
        )  # fmt: skip
        train = kept

    # 7. A store whose rows are all copied from another store.
    if "copied_store" in types:
        copy_s = chosen["copied_store"]
        dates = dates_of(copy_s)
        own = {r[d_col] for r in train if r[s_col] == copy_s}
        copies = []
        for r in train:
            if r[s_col] == source and r[d_col] in own:
                copy = list(r)
                copy[s_col] = copy_s
                copies.append(copy)
        train = [r for r in train if r[s_col] != copy_s] + copies
        faults.append(
            entry("F7", "copied_store", "train.csv", copy_s, dates[0], dates[-1],
                  len(copies), source_store=source)
        )  # fmt: skip

    # 8. A sales row dated a year after the data ends.
    if "future_dated" in types:
        fut_s = chosen["future_dated"]
        dates = dates_of(fut_s)
        when = date_for("future_dated", dates)
        late = (day(max(r[d_col] for r in train)) +
                datetime.timedelta(days=FUTURE_DAYS)).isoformat()  # fmt: skip
        row = next(r for r in train if r[s_col] == fut_s and r[d_col] == when)
        row[d_col] = late
        faults.append(
            entry("F8", "future_dated", "train.csv", fut_s, late, late, 1,
                  item=[row[it_col]])
        )  # fmt: skip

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
    parser.add_argument("--key", type=Path, default=DEFAULT_KEY)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--config", type=Path, help="a YAML or JSON config file")
    args = parser.parse_args(argv)

    missing = [n for n in REQUIRED if not (args.input / n).is_file()]
    if missing:
        sys.exit(f"error: not found in {args.input}: {', '.join(missing)}")
    if args.out.resolve().is_relative_to(args.input.resolve()):
        sys.exit("error: --out must not be the input folder or inside it")
    if args.key.resolve().is_relative_to(args.input.resolve()):
        sys.exit("error: --key must not be inside the input folder")
    if args.key.resolve().is_relative_to(REPO):
        sys.exit(f"error: --key must be outside the repository ({REPO})")
    if args.config is not None and args.config.resolve().is_relative_to(REPO):
        sys.exit("error: --config must be outside the repository")
    config = load_config(args.config)
    key = plant(args.input, args.out, args.seed, config)
    args.key.parent.mkdir(parents=True, exist_ok=True)
    args.key.write_text(json.dumps(key, indent=2, sort_keys=True) + "\n")
    for f in key["faults"]:
        print(f"{f['id']} {f['type']}: {f['file']} rows={f['affected_rows']}")


if __name__ == "__main__":
    main()
