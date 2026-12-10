import csv

import duckdb
import pytest
import yaml

from server.tools.actions import apply_plan_in
from server.tools.validate import _compare, validate_clean

PLAN = {
    "version": 1,
    "dataset": "toy",
    "raw_dir": "RAW",
    "sources": {"sales": "s.csv", "items": "i.csv", "shops": "h.csv", "days": "d.csv"},
    "tables": {
        "sales_daily": {
            "source": "sales",
            "columns": {
                "date": {"from": "day", "type": "date"},
                "store_id": {"from": "shop"},
                "sku_id": {"from": "item"},
                "units_sold": {"from": "units"},
            },
        },
        "product": {"source": "items", "columns": {"sku_id": {"from": "item"}}},
        "store": {"source": "shops", "columns": {"store_id": {"from": "shop"}}},
        "calendar": {
            "source": "days",
            "columns": {"date": {"from": "day", "type": "date"}},
        },
    },
    "fixes": [
        {
            "id": "dupes",
            "type": "drop_duplicates",
            "check": "check_duplicates",
            "reason": "exact repeat",
        },
        {
            "id": "returns",
            "type": "split_returns",
            "check": "find_negative_sales",
            "reason": "returns",
        },
        {
            "id": "grams",
            "type": "scale_value",
            "column": "units_sold",
            "factor": 0.001,
            "where": "store_id = '2'",
            "check": "find_spikes",
            "reason": "grams",
        },
    ],
    "options": {"fill_missing_days_with_zero": False},
}


@pytest.fixture
def clean(tmp_path):
    return make_clean(tmp_path)


SALES = (
    "day,shop,item,units\n"
    "2024-02-01,1,a,5\n2024-02-01,1,a,5\n2024-02-02,1,a,-2\n"
    "2024-02-01,2,b,3000\n"
)


def make_clean(tmp_path, plan=PLAN, sales=SALES, run="r1"):
    """Apply plan to the toy raw data under tmp_path; return the output folder,
    runs/<run>."""
    raw = tmp_path / "raw"
    raw.mkdir()
    (raw / "s.csv").write_text(sales)
    (raw / "i.csv").write_text("item\na\nb\n")
    (raw / "h.csv").write_text("shop\n1\n2\n")
    (raw / "d.csv").write_text("day\n2024-02-01\n2024-02-02\n")
    plan = {**plan, "raw_dir": str(raw)}
    path = tmp_path / "plan.yaml"
    path.write_text(yaml.safe_dump(plan))
    runs = tmp_path / "runs"
    runs.mkdir()
    out = runs / run
    assert "error" not in apply_plan_in(str(path), str(out), runs)
    return out


def edit(out, table, sql):
    """Rewrite a parquet file with a SELECT over it (the name `t`)."""
    file = out / f"{table}.parquet"
    duckdb.sql(
        f"COPY (WITH t AS (SELECT * FROM '{file}') {sql}) TO '{file}.new' "
        "(FORMAT parquet)"
    )
    (out / f"{table}.parquet.new").replace(file)


def failed(result):
    return {c["name"] for c in result["checks"] if not c["passed"]}


def test_correct_output_passes(clean):
    result = validate_clean(str(clean))
    assert result["passed"], result
    assert [c["name"] for c in result["checks"]] == [
        "unique_keys",
        "sku_in_product",
        "store_in_store",
        "date_in_calendar",
        "row_counts",
        "unit_totals",
        "log_matches_plan",
    ]
    assert all(c["sql"] for c in result["checks"])


def test_duplicate_key_fails_unique_keys(clean):
    edit(clean, "product", "SELECT * FROM t UNION ALL SELECT * FROM t")
    result = validate_clean(str(clean))
    assert not result["passed"]
    assert failed(result) == {"unique_keys"}
    check = result["checks"][0]
    assert check["count"] == 2
    assert check["samples"][0]["table_name"] == "product"


def test_missing_sku_fails_parent_check(clean):
    edit(clean, "product", "SELECT * FROM t WHERE sku_id <> 'b'")
    result = validate_clean(str(clean))
    assert failed(result) == {"sku_in_product"}
    check = result["checks"][1]
    assert check["count"] == 1
    assert check["samples"][0]["sku_id"] == "b"


def test_missing_store_and_date_fail(clean):
    edit(clean, "store", "SELECT * FROM t WHERE store_id <> '2'")
    edit(clean, "calendar", "SELECT * FROM t WHERE date <> DATE '2024-02-02'")
    assert failed(validate_clean(str(clean))) == {"store_in_store", "date_in_calendar"}


def test_row_lost_without_log_fails_row_counts(clean):
    edit(clean, "sales_daily", "SELECT * FROM t WHERE sku_id <> 'b'")
    result = validate_clean(str(clean))
    assert "row_counts" in failed(result)
    sample = result["checks"][4]["samples"][0]
    assert sample["expected"] == 3
    assert sample["actual"] == 2


def test_units_changed_without_log_fails_unit_totals(clean):
    edit(clean, "sales_daily", "SELECT * REPLACE (units_sold + 1 AS units_sold) FROM t")
    result = validate_clean(str(clean))
    assert failed(result) == {"unit_totals"}


def test_missing_log_entries_fail_log_check(clean):
    log = clean / "cleaning_log.csv"
    lines = log.read_text().splitlines()
    kept = [x for x in lines if not x.startswith(("grams,", "returns,"))]
    assert len(kept) == len(lines) - 2
    log.write_text("\n".join(kept) + "\n")
    result = validate_clean(str(clean))
    # The grams line also holds the units the fix changed, so unit_totals fails too.
    assert failed(result) == {"log_matches_plan", "unit_totals"}
    check = result["checks"][-1]
    assert check["count"] >= 2
    assert {x["expected_fix_id"] for x in check["samples"]} >= {"grams", "returns"}


@pytest.mark.parametrize(
    "extra",
    [
        {"type": "set_flag", "flag": "stockout_suspect"},
        {"type": "drop_rows"},
    ],
    ids=["set_flag", "drop_rows"],
)
def test_a_fix_that_affects_no_rows_passes(tmp_path, extra):
    # No sale is in store 9, so the fix affects 0 rows and the log records 0.
    nothing = {
        "id": "nothing",
        "where": "store_id = '9'",
        "check": "check_duplicates",
        "reason": "no row matches",
        **extra,
    }
    out = make_clean(tmp_path, {**PLAN, "fixes": PLAN["fixes"] + [nothing]})
    assert f"nothing,{extra['type']},0," in (out / "cleaning_log.csv").read_text()

    result = validate_clean(str(out))

    assert result["passed"], failed(result)


@pytest.mark.parametrize(
    "row, check",
    [
        (",1,a,1", "date_in_calendar"),
        ("2024-02-02,,a,1", "store_in_store"),
        ("2024-02-02,1,,1", "sku_in_product"),
    ],
    ids=["blank-date", "blank-store", "blank-sku"],
)
def test_a_sale_with_a_blank_key_fails_its_parent_check(tmp_path, row, check):
    out = make_clean(tmp_path, sales=SALES + row + "\n")

    result = validate_clean(str(out))

    # The sale cannot join to its parent table; nothing else is wrong with it.
    assert failed(result) == {check}
    [found] = next(c for c in result["checks"] if c["name"] == check)["samples"]
    assert list(found.values()) == [None, 1]


def test_log_check_reads_the_log_in_a_folder_with_glob_characters(tmp_path):
    # DuckDB reads `client[1]` as a pattern that matches `client1`. The decoy log
    # there would make the log check fail if the path were not escaped.
    out = make_clean(tmp_path, run="client[1]/r1")
    decoy = tmp_path / "runs" / "client1" / "r1"
    decoy.mkdir(parents=True)
    (decoy / "cleaning_log.csv").write_text(
        "fix_id,type,rows_affected,reason,source_check\nother,drop_rows,9,x,y\n"
    )

    result = validate_clean(str(out))

    assert result["passed"], failed(result)


def test_log_check_sql_is_executable(clean):
    check = validate_clean(str(clean))["checks"][-1]
    rerun = duckdb.connect().execute(check["sql"]).fetchall()
    assert rerun == []


def test_row_counts_are_compared_exactly():
    big = 1_000_000_000
    assert not _compare("row_counts", big, big - 1, "", exact=True)["passed"]
    assert _compare("row_counts", big, big, "", exact=True)["passed"]


def test_samples_are_capped_at_20(clean):
    edit(
        clean,
        "sales_daily",
        "SELECT * REPLACE (CAST(i AS VARCHAR) AS sku_id) FROM t, range(30) r(i)",
    )
    check = validate_clean(str(clean))["checks"][1]
    assert check["count"] == 30
    assert len(check["samples"]) == 20


def test_missing_files_give_error(tmp_path):
    assert "apply_plan" in validate_clean(str(tmp_path))["error"]


def test_unit_totals_use_the_logged_units(clean):
    # The grams fix scaled 3000 to 3: the log holds the 2997 units it removed.
    lines = (clean / "cleaning_log.csv").read_text().splitlines()
    assert lines[0].split(",")[3:5] == ["units_removed", "units_changed"]
    grams = next(x for x in lines if x.startswith("grams,"))
    assert grams.split(",")[4] == "-2997.0"
    check = validate_clean(str(clean))["checks"][5]
    assert check["name"] == "unit_totals"
    assert check["passed"]
    # Untouched units in the log make the expected total differ from the output.
    (clean / "cleaning_log.csv").write_text(
        (clean / "cleaning_log.csv").read_text().replace("-2997.0", "0.0")
    )
    result = validate_clean(str(clean))
    assert "unit_totals" in failed(result)
    sample = result["checks"][5]["samples"][0]
    assert sample["expected"] == sample["actual"] + 2997


def test_row_counts_and_unit_totals_report_real_sql(clean):
    checks = {c["name"]: c for c in validate_clean(str(clean))["checks"]}
    for name in ("row_counts", "unit_totals"):
        sql = checks[name]["sql"]
        assert "expected" in sql and "actual" in sql
        expected, actual = duckdb.sql(sql).fetchall()[0]
        assert expected == pytest.approx(actual)


def test_extra_copy_of_a_log_line_fails_log_check(clean):
    log = clean / "cleaning_log.csv"
    lines = log.read_text().splitlines()
    dupes = next(x for x in lines if x.startswith("dupes,"))
    log.write_text("\n".join([*lines, dupes]) + "\n")
    result = validate_clean(str(clean))
    assert "log_matches_plan" in failed(result)
    check = result["checks"][-1]
    assert check["count"] == 1
    assert check["samples"][0]["problem"] == "not in plan"
    assert check["samples"][0]["fix_id"] == "dupes"


def _edit_log_field(clean, fix_id, column, change):
    """Rewrite one field of one log line with change(old text), then validate."""
    path = clean / "cleaning_log.csv"
    with open(path, newline="", encoding="utf-8") as file:
        rows = list(csv.reader(file))
    at = rows[0].index(column)
    for row in rows[1:]:
        if row[0] == fix_id:
            row[at] = change(row[at])
    with open(path, "w", newline="", encoding="utf-8") as file:
        csv.writer(file).writerows(rows)
    return validate_clean(str(clean))


@pytest.mark.parametrize("column, value", [("type", "set_flag"), ("table", "product")])
def test_wrong_step_type_or_table_fails_log_check(clean, column, value):
    result = _edit_log_field(clean, "grams", column, lambda _: value)
    assert "log_matches_plan" in failed(result)


def test_wrong_fix_order_fails_log_check(clean):
    path = clean / "cleaning_log.csv"
    lines = path.read_text().splitlines()
    lines[1], lines[2] = lines[2], lines[1]
    path.write_text("\n".join(lines) + "\n")
    assert "log_matches_plan" in failed(validate_clean(str(clean)))


def test_log_check_does_not_compare_row_values(clean):
    result = _edit_log_field(
        clean, "returns", "rows_affected", lambda v: str(int(v) + 1)
    )
    assert "log_matches_plan" not in failed(result)


def test_repeated_applies_log_the_same_values(tmp_path):
    logs = []
    for index in range(3):
        folder = tmp_path / str(index)
        folder.mkdir()
        out = make_clean(folder)
        assert validate_clean(str(out))["passed"]
        logs.append((out / "cleaning_log.csv").read_text())
    assert logs[0] == logs[1] == logs[2]


# Run the large determinism tests with: uv run pytest -m stress
@pytest.mark.stress
def test_the_same_plan_applied_three_times_logs_the_same_values_and_passes(tmp_path):
    # Enough rows for DuckDB to add them up in parallel, where a float total can
    # change in its last digits from one run to the next.
    raw = tmp_path / "raw"
    raw.mkdir()
    rows = (
        "SELECT DATE '2024-01-01' + CAST(i // 5000 AS INTEGER) AS day, "
        "CAST(i // 1000 % 5 + 1 AS VARCHAR) AS shop, 'i' || (i % 1000) AS item, "
        "round((i * 7919 % 10007) / 97.0 - 20, 3) AS units FROM range(600000) t(i)"
    )
    duckdb.sql(
        f"COPY ({rows} UNION ALL ({rows} LIMIT 2000)) TO '{raw / 's.csv'}' (HEADER)"
    )
    (raw / "i.csv").write_text("item\n" + "".join(f"i{n}\n" for n in range(1000)))
    (raw / "h.csv").write_text("shop\n1\n2\n3\n4\n5\n")
    (raw / "d.csv").write_text("day\n2024-01-01\n")
    fixes = [
        *PLAN["fixes"][:2],
        {"id": "grams", "type": "scale_value", "column": "units_sold",
         "factor": 0.001, "where": "store_id = '2' AND date < DATE '2024-02-01'",
         "check": "find_spikes", "reason": "grams"},
        {"id": "tests", "type": "drop_rows", "where": "sku_id = 'i7'",
         "check": "check_join_coverage", "reason": "a test item"},
        {"id": "code", "type": "recode_key", "column": "store_id",
         "mapping": {"5": "9"}, "check": "check_join_coverage",
         "reason": "store 5 is store 9"},
    ]  # fmt: skip
    path = tmp_path / "plan.yaml"
    path.write_text(yaml.safe_dump({**PLAN, "raw_dir": str(raw), "fixes": fixes}))
    runs = tmp_path / "runs"
    runs.mkdir()

    logs = []
    for n in range(3):
        out = runs / f"r{n}"
        assert "error" not in apply_plan_in(str(path), str(out), runs)
        logs.append((out / "cleaning_log.csv").read_text())
        result = validate_clean(str(out))
        assert result["passed"], failed(result)

    assert logs[0] == logs[1] == logs[2]
    units = {line.split(",")[0]: line.split(",")[3:5] for line in logs[0].splitlines()}
    assert units["returns"] == units["code"] == ["0.0", "0.0"]


def test_nan_units_in_the_raw_data_fail_unit_totals_not_the_log(tmp_path):
    # Codex on #51: a NaN made every fix log NaN, so validate_clean refused the log
    # as malformed. Fixes away from it log their own units, and only the totals fail.
    out = make_clean(tmp_path, sales=SALES + "2024-02-02,1,c,nan\n")

    result = validate_clean(str(out))

    assert "error" not in result
    assert failed(result) == {"unit_totals"}


def _rewrite_log(clean, change):
    log = clean / "cleaning_log.csv"
    log.write_text(change(log.read_text()))
    return validate_clean(str(clean))


@pytest.mark.parametrize(
    "column",
    ["fix_id", "type", "table", "rows_affected", "units_removed", "units_changed"],
)
def test_log_without_a_needed_column_gives_error(clean, column):
    def drop(text):
        rows = [line.split(",") for line in text.splitlines()]
        at = rows[0].index(column)
        return "\n".join(",".join(r[:at] + r[at + 1 :]) for r in rows) + "\n"

    result = _rewrite_log(clean, drop)
    assert column in result["error"]
    assert "checks" not in result


@pytest.mark.parametrize("bad", ["", "many", "1.5"])
def test_blank_or_non_numeric_count_gives_error(clean, bad):
    result = _rewrite_log(clean, lambda t: t.replace(",1,", f",{bad},", 1))
    assert "rows_affected" in result["error"]
    assert "checks" not in result


@pytest.mark.parametrize("bad", ["nan", "inf", "-inf", "1e999"])
def test_non_finite_units_in_the_log_give_error(clean, bad):
    log = (clean / "cleaning_log.csv").read_text().splitlines()
    header = log[0].split(",")
    row = log[1].split(",")
    row[header.index("units_changed")] = bad
    log[1] = ",".join(row)
    (clean / "cleaning_log.csv").write_text("\n".join(log) + "\n")
    result = validate_clean(str(clean))
    assert "units_changed" in result["error"]
    assert "checks" not in result


def test_unreadable_log_gives_error(clean):
    (clean / "cleaning_log.csv").write_bytes(b"\xff\xfe\x00bad")
    assert "error" in validate_clean(str(clean))


def test_a_relative_output_folder_starts_at_the_repository_root(tmp_path, monkeypatch):
    out = make_clean(tmp_path)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    monkeypatch.setattr("server.tools.actions.REPO_ROOT", tmp_path)

    result = validate_clean(str(out.relative_to(tmp_path)))

    assert result["passed"], result


def test_a_non_finite_raw_total_fails_the_check_instead_of_crashing(tmp_path):
    sales = SALES + "2024-02-02,2,b,nan\n"
    out = make_clean(tmp_path, {**PLAN, "fixes": []}, sales=sales)

    result = validate_clean(str(out))

    assert "error" not in result, result
    assert "unit_totals" in failed(result)


@pytest.mark.parametrize(
    "column, factor, original, stored, change",
    [
        ("units_sold", 0.01, 155, 2, -153),
        # A ×100 fault: 700 * 0.01 is 7.000000000000001 in floating point, but the
        # stored integer is 7 and the logged change exactly -693.
        ("units_sold", 0.01, 700, 7, -693),
        ("units_sold", 0.5, 3, 2, -1),
        ("units_returned", 0.5, 3, 2, 1),
    ],
)
def test_integer_scaling_logs_the_stored_change_and_reconciles(
    tmp_path, column, factor, original, stored, change
):
    import copy

    plan = copy.deepcopy(PLAN)
    columns = plan["tables"]["sales_daily"]["columns"]
    columns.pop("units_sold")
    columns[column] = {"from": "units", "type": "integer"}
    plan["fixes"] = [{
        "id": "scale", "type": "scale_value", "column": column,
        "factor": factor, "where": "store_id = '1'", "reason": "scale",
        "check": "find_spikes",
    }]
    sales = (
        "day,shop,item,units\n"
        f"2024-02-01,1,a,{original}\n"
        "2024-02-01,2,b,10\n"
    )
    out = make_clean(tmp_path, plan, sales)
    values = duckdb.sql(
        f"SELECT {column} FROM '{out}/sales_daily.parquet' ORDER BY store_id"
    ).fetchall()
    with open(out / "cleaning_log.csv", newline="") as file:
        log = list(csv.DictReader(file))
    assert values == [(stored,), (10,)]
    assert float(log[0]["units_changed"]) == change
    result = validate_clean(str(out))
    assert result["passed"], result
    assert next(c for c in result["checks"] if c["name"] == "unit_totals")["passed"]
