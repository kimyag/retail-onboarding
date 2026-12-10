# ---
# jupyter:
#   jupytext:
#     text_representation:
#       extension: .py
#       format_name: percent
# ---

# %% [markdown]
# # 01 Data exploration
#
# What the raw Favorita sample looks like, and the real problems in it, with counts.
# Nothing is cleaned here. The data is read through `server.db.connect_raw` from the
# folder named by `RAW_DATA_DIR`.

# %%
import os
from collections import defaultdict
from datetime import date
from pathlib import Path

import matplotlib.pyplot as plt

from server.db import connect_raw

raw_dir = Path(os.environ["RAW_DATA_DIR"])
con = connect_raw(raw_dir)

DAY = "CAST(date AS DATE)"
UNITS = "CAST(unit_sales AS DOUBLE)"
EMPTY_PROMO = "(onpromotion IS NULL OR trim(CAST(onpromotion AS VARCHAR)) = '')"


def query(sql):
    """Run a read-only query and return its rows."""
    return con.execute(sql).fetchall()


def show(rows):
    """Print at most 10 rows."""
    for row in rows[:10]:
        print(row)


# %% [markdown]
# ## Files and sizes

# %%
for path in sorted(p for p in raw_dir.iterdir() if p.is_file()):
    count = query(f'SELECT count(*) FROM "{path.stem}"')[0][0]
    print(f"{path.name}: {path.stat().st_size} bytes, {count} rows")

# %% [markdown]
# ## Sales over time per store

# %%
by_store = defaultdict(list)
for store, day, units in query(
    f"SELECT store_nbr, {DAY}, sum({UNITS}) FROM train GROUP BY ALL ORDER BY 2"
):
    by_store[store].append((day, units))
fig, ax = plt.subplots(figsize=(10, 4))
for store, points in by_store.items():
    ax.plot(*zip(*points), label=str(store), linewidth=0.7)
ax.set_title("Daily unit sales per store")
ax.set_xlabel("Date")
ax.set_ylabel("Unit sales")
ax.legend(title="Store", fontsize=7)
plt.show()

# %% [markdown]
# Takeaway: each store has its own level and weekly rhythm, and some start late.

# %% [markdown]
# ## Problem 1: zero-sale rows are left out

# %%
present, expected = query(
    "SELECT sum(n), sum(span) FROM ("
    f" SELECT count(*) AS n, date_diff('day', min({DAY}), max({DAY})) + 1 AS span"
    " FROM train GROUP BY store_nbr, item_nbr)"
)[0]
print(f"{expected - present} store-item days missing between first and last sale")
print(f"({present} rows present, {expected} expected)")

# %% [markdown]
# Takeaway: each missing day could be a zero sale or lost data, and the data does not
# say which.

# %% [markdown]
# ## Problem 2: negative unit sales (returns)

# %%
print(
    query(f"SELECT count(*), min({UNITS}) FROM train WHERE {UNITS} < 0")[0],
    "(negative rows, lowest value)",
)

# %% [markdown]
# ## Problem 3: fractional unit sales (items sold by weight)

# %%
print(
    query(
        f"SELECT count(*), count(DISTINCT item_nbr) FROM train"
        f" WHERE {UNITS} <> round({UNITS})"
    )[0],
    "(fractional rows, items)",
)

# %% [markdown]
# ## Problem 4: the promo flag is empty for early dates

# %%
promo = query(
    f"SELECT strftime({DAY}, '%Y-%m'),"
    f" 100.0 * avg(CASE WHEN {EMPTY_PROMO} THEN 1 ELSE 0 END),"
    f" sum(CASE WHEN {EMPTY_PROMO} THEN 1 ELSE 0 END)"
    " FROM train GROUP BY 1 ORDER BY 1"
)
print(sum(row[2] for row in promo), "rows with an empty promo flag")
fig, ax = plt.subplots(figsize=(10, 3))
ax.plot([row[0] for row in promo], [row[1] for row in promo])
ax.set_title("Share of rows with an empty promo flag, by month")
ax.set_xlabel("Month")
ax.set_ylabel("Empty (%)")
ax.set_xticks(ax.get_xticks()[::6])
plt.show()

# %% [markdown]
# Takeaway: the promo flag is empty for the early months, so promo effects cannot be
# measured there.

# %% [markdown]
# ## Problem 5: dates missing for every store

# %%
missing = query(
    f"SELECT CAST(d AS DATE) FROM (SELECT unnest(generate_series(min({DAY}),"
    f" max({DAY}), INTERVAL 1 DAY)) AS d FROM train)"
    f" WHERE CAST(d AS DATE) NOT IN (SELECT {DAY} FROM train) ORDER BY 1"
)
print(len(missing), "dates with no sales in any store")
show(missing)

# %% [markdown]
# Takeaway: some dates, such as 25 December, have no rows at all because stores close.

# %% [markdown]
# ## Problem 6: stores that open partway through the period

# %%
openings = query(f"SELECT store_nbr, min({DAY}) FROM train GROUP BY 1 ORDER BY 2, 1")
start = openings[0][1]
late = [row for row in openings if row[1] > start]
print(len(late), "stores whose first sale is after", start)
show(openings)
fig, ax = plt.subplots(figsize=(8, 3))
ax.barh([str(row[0]) for row in openings], [(row[1] - start).days for row in openings])
ax.set_title("Days from the start of the data to each store's first sale")
ax.set_xlabel("Days")
ax.set_ylabel("Store")
plt.show()

# %% [markdown]
# Takeaway: a store with a late first sale was not open before, so its earlier days are
# not zero sales.

# %% [markdown]
# ## Problem 7: the earthquake of 16 April 2016

# %%
quake = query(
    f"SELECT {DAY}, sum({UNITS}) FROM train"
    f" WHERE {DAY} BETWEEN DATE '2016-03-01' AND DATE '2016-06-30'"
    " GROUP BY 1 ORDER BY 1"
)
print(len(quake), "days with sales between 2016-03-01 and 2016-06-30")
fig, ax = plt.subplots(figsize=(10, 3))
ax.plot([row[0] for row in quake], [row[1] for row in quake])
ax.axvline(date(2016, 4, 16), color="red", linestyle="--")
ax.set_title("Daily unit sales around the earthquake of 16 April 2016")
ax.set_xlabel("Date")
ax.set_ylabel("Unit sales")
plt.show()

# %% [markdown]
# Takeaway: demand shifts after 16 April 2016 for several weeks, so those days are not
# normal.

# %%
con.close()
