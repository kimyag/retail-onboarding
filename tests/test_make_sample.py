"""Tests for scripts/make_sample.py on tiny hand-made files."""

import importlib.util
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location(
    "make_sample", Path(__file__).resolve().parents[1] / "scripts" / "make_sample.py"
)
make_sample = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(make_sample)


def write(folder, name, text):
    (folder / name).write_text(text)


@pytest.fixture
def favorita(tmp_path):
    src = tmp_path / "favorita"
    src.mkdir()
    write(
        src,
        "train.csv",
        "id,date,store_nbr,item_nbr,unit_sales,onpromotion\n"
        "0,2016-01-01,1,100,5,\n"
        "1,2016-01-02,1,100,-3,False\n"
        "2,2016-01-02,2,101,2.5,True\n"
        "3,2016-01-04,2,100,7,False\n"
        "4,2015-12-31,1,100,1,\n"
        "5,2016-01-02,3,100,4,False\n",
    )
    write(src, "items.csv", "item_nbr,family,class,perishable\n100,A,1,0\n101,B,2,1\n")
    write(
        src,
        "stores.csv",
        "store_nbr,city,state,type,cluster\n1,Q,P,A,1\n2,G,G,B,2\n3,Q,P,A,3\n",
    )
    write(
        src,
        "transactions.csv",
        "date,store_nbr,transactions\n2016-01-02,1,10\n2016-01-02,3,9\n2015-12-31,1,8\n",
    )
    write(
        src, "oil.csv", "date,dcoilwtico\n2016-01-01,\n2016-01-04,37.1\n2017-01-01,50\n"
    )
    write(
        src,
        "holidays_events.csv",
        "date,type,locale,locale_name,description,transferred\n"
        "2016-01-01,Holiday,National,Ecuador,New Year,False\n"
        "2017-05-01,Holiday,National,Ecuador,Labor,False\n",
    )
    return src


@pytest.fixture
def m5(tmp_path):
    src = tmp_path / "m5"
    src.mkdir()
    write(
        src,
        "sales_train_evaluation.csv",
        "id,item_id,dept_id,cat_id,store_id,state_id,d_1,d_2\n"
        "a_CA_1,a,D,C,CA_1,CA,0,-1\n"
        "b_CA_1,b,D,C,CA_1,CA,1,2\n"
        "a_CA_2,a,D,C,CA_2,CA,3,4\n"
        "c_CA_3,c,D,C,CA_3,CA,8,9\n"
        "b_TX_1,b,D,C,TX_1,TX,5,6\n",
    )
    write(
        src,
        "calendar.csv",
        "date,wm_yr_wk,d\n2011-01-29,11101,d_1\n2011-01-30,11101,d_2\n",
    )
    write(
        src,
        "sell_prices.csv",
        "store_id,item_id,wm_yr_wk,sell_price\n"
        "CA_1,a,11101,1.5\nCA_1,b,11101,\nCA_2,a,11101,2\nTX_1,b,11101,3\n",
    )
    return src


def lines(folder, name):
    return (folder / name).read_text().splitlines()


def test_favorita_filters_and_keeps_problems(favorita, tmp_path, capsys):
    out = tmp_path / "out"
    make_sample.main(
        [
            "--source",
            str(favorita),
            "--dataset",
            "favorita",
            "--out",
            str(out),
            "--stores",
            "1",
            "2",
            "--start",
            "2016-01-01",
            "--end",
            "2016-12-31",
        ]
    )
    assert lines(out, "train.csv") == [
        "id,date,store_nbr,item_nbr,unit_sales,onpromotion",
        "0,2016-01-01,1,100,5,",  # empty promo stays
        "1,2016-01-02,1,100,-3,False",  # negative sales stays
        "2,2016-01-02,2,101,2.5,True",
        "3,2016-01-04,2,100,7,False",  # 2016-01-03 stays missing
    ]
    assert lines(out, "items.csv") == lines(favorita, "items.csv")
    assert lines(out, "stores.csv") == [
        "store_nbr,city,state,type,cluster",
        "1,Q,P,A,1",
        "2,G,G,B,2",
    ]
    assert lines(out, "transactions.csv") == [
        "date,store_nbr,transactions",
        "2016-01-02,1,10",
    ]
    assert lines(out, "oil.csv") == [
        "date,dcoilwtico",
        "2016-01-01,",
        "2016-01-04,37.1",
    ]
    assert len(lines(out, "holidays_events.csv")) == 2
    text = capsys.readouterr().out
    assert "train.csv: rows=4 stores=2 items=2 dates=2016-01-01 to 2016-01-04" in text


def test_favorita_default_stores_are_stable(favorita, tmp_path):
    outs = []
    for name in ("one", "two"):
        out = tmp_path / name
        make_sample.main(
            ["--source", str(favorita), "--dataset", "favorita", "--out", str(out)]
        )
        outs.append(out)
    for name in make_sample.FAVORITA_FILES:
        assert (outs[0] / name).read_bytes() == (outs[1] / name).read_bytes()
    # Three stores exist, fewer than the default five: all are kept.
    assert len(lines(outs[0], "stores.csv")) == 4


def test_m5_filters_and_keeps_problems(m5, tmp_path, capsys):
    out = tmp_path / "out"
    make_sample.main(
        [
            "--source",
            str(m5),
            "--dataset",
            "m5",
            "--out",
            str(out),
            "--stores",
            "CA_1",
            "CA_2",
            "--items",
            "5",
        ]
    )
    assert lines(out, "sales_train_evaluation.csv") == [
        "id,item_id,dept_id,cat_id,store_id,state_id,d_1,d_2",
        "a_CA_1,a,D,C,CA_1,CA,0,-1",  # negative sales stays
        "b_CA_1,b,D,C,CA_1,CA,1,2",
        "a_CA_2,a,D,C,CA_2,CA,3,4",
    ]
    assert lines(out, "sell_prices.csv") == [
        "store_id,item_id,wm_yr_wk,sell_price",
        "CA_1,a,11101,1.5",
        "CA_1,b,11101,",  # empty price stays
        "CA_2,a,11101,2",
    ]
    assert lines(out, "calendar.csv") == lines(m5, "calendar.csv")
    assert "calendar.csv: rows=2" in capsys.readouterr().out


def test_m5_defaults_are_seeded_and_item_count_applies(m5, tmp_path):
    outs = []
    for name in ("one", "two"):
        out = tmp_path / name
        make_sample.main(
            ["--source", str(m5), "--dataset", "m5", "--out", str(out), "--items", "1"]
        )
        outs.append(out)
    for name in make_sample.M5_FILES:
        assert (outs[0] / name).read_bytes() == (outs[1] / name).read_bytes()
    # Default two stores (CA_1, TX_1), one item.
    rows = lines(outs[0], "sales_train_evaluation.csv")[1:]
    assert len({r.split(",")[1] for r in rows}) == 1
    assert {r.split(",")[4] for r in rows} <= {"CA_1", "TX_1"}


def test_favorita_default_window(favorita, tmp_path):
    with (favorita / "train.csv").open("a") as f:
        f.write("6,2014-01-01,1,100,1,\n7,2016-06-30,1,100,1,\n")
        f.write("8,2013-12-31,1,100,1,\n9,2016-07-01,1,100,1,\n")
    out = tmp_path / "out"
    make_sample.main(
        ["--source", str(favorita), "--dataset", "favorita", "--out", str(out)]
    )
    dates = {r.split(",")[1] for r in lines(out, "train.csv")[1:]}
    assert {"2014-01-01", "2016-06-30"} <= dates
    assert not dates & {"2013-12-31", "2016-07-01"}


def test_m5_default_stores_from_two_states(m5, tmp_path):
    outs = []
    for name in ("one", "two"):
        out = tmp_path / name
        make_sample.main(
            ["--source", str(m5), "--dataset", "m5", "--out", str(out)]
        )
        outs.append(out)
    rows = [lines(o, "sales_train_evaluation.csv")[1:] for o in outs]
    assert rows[0] == rows[1]
    assert {r.split(",")[4] for r in rows[0]} == {"CA_1", "TX_1"}


def test_m5_stores_override_default(m5, tmp_path):
    out = tmp_path / "out"
    make_sample.main(
        ["--source", str(m5), "--dataset", "m5", "--out", str(out), "--stores", "CA_3"]
    )
    rows = lines(out, "sales_train_evaluation.csv")[1:]
    assert {r.split(",")[4] for r in rows} == {"CA_3"}


def test_missing_source_file_fails(tmp_path):
    with pytest.raises(SystemExit):
        make_sample.main(["--source", str(tmp_path), "--dataset", "m5"])
