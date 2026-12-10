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
# folder named by `RAW_DATA_DIR`. The queries live in `server.exploration`.

# %%
import os
from datetime import date
from pathlib import Path

import matplotlib.pyplot as plt

from server import exploration
from server.db import connect_raw

raw_dir = Path(os.environ["RAW_DATA_DIR"])
con = connect_raw(raw_dir)


def show(rows):
    """Print at most 10 rows."""
    for row in rows[:10]:
        print(row)


# %% [markdown]
# ## Files and sizes

# %%
for name, size, count in exploration.file_summaries(con, raw_dir):
    rows = "not a table" if count is None else f"{count} rows"
    print(f"{name}: {size} bytes, {rows}")

# %% [markdown]
# ## Sales over time per store

# %%
by_store = exploration.daily_sales_by_store(con)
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
present, expected = exploration.missing_store_item_days(con)
print(f"{expected - present} store-item days missing between first and last sale")
print(f"({present} rows present, {expected} expected)")

# %% [markdown]
# Takeaway: each missing day could be a zero sale or lost data, and the data does not
# say which.

# %% [markdown]
# ## Problem 2: negative unit sales (returns)

# %%
print(exploration.negative_sales(con), "(negative rows, lowest value)")

# %% [markdown]
# ## Problem 3: fractional unit sales (items sold by weight)

# %%
print(exploration.fractional_sales(con), "(fractional rows, items)")

# %% [markdown]
# ## Problem 4: the promo flag is empty for early dates

# %%
promo = exploration.empty_promo_by_month(con)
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
missing = exploration.dates_missing_for_all_stores(con)
print(len(missing), "dates with no sales in any store")
show(missing)

# %% [markdown]
# Takeaway: some dates, such as 25 December, have no rows at all because stores close.

# %% [markdown]
# ## Problem 6: stores that open partway through the period

# %%
openings = exploration.store_openings(con)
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
quake = exploration.daily_sales_between(con, "2016-03-01", "2016-06-30")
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
