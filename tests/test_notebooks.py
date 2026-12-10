import runpy
from pathlib import Path

import matplotlib
import pytest

matplotlib.use("Agg")

NOTEBOOK = Path(__file__).resolve().parents[1] / "notebooks" / "01_data_exploration.py"


@pytest.fixture
def raw_dir(tmp_path):
    rows = ["id,date,store_nbr,item_nbr,unit_sales,onpromotion"]
    days = ["2016-04-14", "2016-04-15", "2016-04-17", "2016-04-18"]
    for store, first in ((1, 0), (2, 1)):
        for index, day in enumerate(days[first:]):
            promo = "" if index == 0 else "False"
            rows.append(f"{len(rows)},{day},{store},10,{index + 1}.5,{promo}")
    rows.append(f"{len(rows)},2016-04-17,1,11,-2,False")
    (tmp_path / "train.csv").write_text("\n".join(rows) + "\n")
    (tmp_path / "items.csv").write_text("item_nbr,family\n10,A\n11,B\n")
    return tmp_path


def test_notebook_runs_on_small_data(raw_dir, monkeypatch, capsys):
    monkeypatch.setenv("RAW_DATA_DIR", str(raw_dir))
    runpy.run_path(str(NOTEBOOK), run_name="__main__")
    out = capsys.readouterr().out
    assert "train.csv" in out
    assert "dates with no sales in any store" in out


def test_notebook_skips_row_count_for_non_table_files(raw_dir, monkeypatch, capsys):
    (raw_dir / "notes.txt").write_text("not data\n")
    monkeypatch.setenv("RAW_DATA_DIR", str(raw_dir))
    runpy.run_path(str(NOTEBOOK), run_name="__main__")
    out = capsys.readouterr().out
    assert "notes.txt: 9 bytes, not a table" in out
    assert "train.csv" in out
