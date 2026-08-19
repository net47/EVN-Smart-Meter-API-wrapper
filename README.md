# energy-meter — EVN Smart Meter import into InfluxDB

Two scripts live in this directory. They talk to the EVN smart-meter portal
(`https://smartmeter.netz-noe.at`) via `Evn_Wrapper.py` and store the meter
readings into an InfluxDB v2 instance for Grafana.

> **Prerequisite: two metering points.** This project assumes a setup with **two
> separate smart-meter metering points**: one for **purchase** (energy drawn from
> the grid, `electricity-purchase`) and one for **feed-in** (energy fed back into
> the grid, `electricity-feed-in`). This is the typical configuration for a
> household with **photovoltaics (PV)**: surplus solar power that is not consumed
> locally is fed into the grid and measured by the feed-in meter, while the power
> still drawn from the grid is measured by the purchase meter. The scripts
> import both metering points into the two corresponding InfluxDB buckets.

| Script | Purpose |
| --- | --- |
| `run.py` | Scheduled daily import of **recent** data (yesterday + current month/year). |
| `backfill_influx.py` | Manual **backfill** of missing historical data (15-min and/or daily). |

Both scripts share the same EVN account and InfluxDB credentials as `run.py`.

## Table of Contents

- [Configuration (`.env`)](#configuration-env)
  - [Dependencies / setup](#dependencies--setup)
- [InfluxDB setup (one-time)](#influxdb-setup-one-time)
- [Data model (common to both scripts)](#data-model-common-to-both-scripts)
  - [InfluxDB connection](#influxdb-connection)
  - [Measurements and units](#measurements-and-units)
  - [Timestamps](#timestamps)
  - [Grafana panel query notes](#grafana-panel-query-notes)
- [`run.py` — scheduled daily import](#runpy--scheduled-daily-import)
  - [What it does, step by step](#what-it-does-step-by-step)
  - [Helpers](#helpers)
  - [Important behaviour / caveats](#important-behaviour--caveats)
- [`backfill_influx.py` — historical backfill](#backfill_influxpy--historical-backfill)
  - [Command line usage](#command-line-usage)
  - [Data flow](#data-flow)
  - [Failure handling](#failure-handling)
- [Relationship between the two scripts](#relationship-between-the-two-scripts)
- [Files in this directory](#files-in-this-directory)

## Configuration (`.env`)

All credentials and connection settings live in a local `.env` file in this
directory (permissions `600`), read by `config.py`:

```bash
INFLUX_URL=http://<influx-host>:8086
INFLUX_TOKEN=<influx token>
INFLUX_ORG=<influx org>
EVN_USER=<evn portal user>
EVN_PASSWORD=<evn portal password>
EVN_METER_PURCHASE=<meter id purchase>
EVN_METER_FEED_IN=<meter id feed-in>
```

- `config.py` parses the file with **no third-party dependency** (no python-dotenv).
- Real environment variables take precedence over `.env` values, so you can
  override anything per-run: `EVN_USER=foo python3 run.py`.
- No secrets are hardcoded in `run.py` or `backfill_influx.py` anymore.
- Copy `.env.example` to `.env` and fill in your values before running.

### Dependencies / setup

```
pip install influxdb-client requests
```

`requests` is required by `Evn_Wrapper.py`.

---

## InfluxDB setup (one-time)

Before the scripts can write anything you need the following on your InfluxDB
v2 instance:

1. **An organization** — set its name in `INFLUX_ORG`.
2. **Two buckets**, one per metering point:
   - `electricity-purchase` — energy drawn from the grid
   - `electricity-feed-in` — energy fed back into the grid
3. **An API token** (`INFLUX_TOKEN`) with **read + write** access to those two
   buckets (create it under *Load Data → API Tokens* and grant write permission
   for both buckets).
4. Optionally set a **retention policy** for the buckets if you do not want to
   keep the data forever.

Set the values in `.env` (see Configuration above). No measurements, tags or
fields have to be pre-created — they are written on the fly by the scripts.

---

## Data model (common to both scripts)

### InfluxDB connection

- URL: `http://<influx-host>:8086`
- Org: `<influx org>`
- Buckets (one per metering point):
  - `electricity-purchase` — energy drawn from the grid (Abnahme / consumption)
  - `electricity-feed-in` — energy fed back into the grid (Einspeisung / production)
- Write mode: `SYNCHRONOUS` (each batch is confirmed before continuing)

### Measurements and units

| Measurement | Interval | Value meaning | Unit |
| --- | --- | --- | --- |
| `15min` | 15 minutes | energy consumed in that 15-min slot | **kWh per 15 min** (e.g. `0.117`) |
| `daily` | 1 day | energy for a local calendar day | kWh |
| `monthly` | 1 month | energy for a calendar month | kWh |

Every point is a single field named `value` (there are no tags). A full day of
15-min data has **96 points**; a day of 15-min values sums to the corresponding
daily value.

### Timestamps

- The EVN API already returns **UTC** timestamps, so they are written as-is.
- `15min` points carry the exact interval start time (e.g. `21:30:00`).
- `daily` points are timestamped at `YYYY-MM-DDT00:00:00Z` **except** historical
  points written by an older `run.py`, which used the meter-reading time-of-day
  (e.g. `2025-09-01 17:30:00`). Both represent the same local calendar day, so
  `aggregateWindow(every: 1d, fn: max)` handles them identically.
- EVN's daily values are based on **local (CET/CEST) calendar days**, whereas a
  naive `sum` of the UTC `15min` points can differ by ±1–8 kWh around day
  boundaries (the 15-min timestamps shift across UTC midnight). For this reason
  the `daily` measurement is always populated from the EVN *monthly* API, never
  computed from the 15-min data.

### Grafana panel query notes

Raw 15-min values (~0.1 kWh) are *energy per interval*, not per hour. A
`timedMovingAverage(every: 60m, period: 60m)` averages those per-interval values,
so it stays around ~0.1 kWh (~100 Wh). To display **energy per hour / average
power (kW)** multiply by 4 (4 intervals per hour):

```flux
from(bucket: "electricity-purchase")
  |> range(start: v.timeRangeStart, stop: v.timeRangeStop)
  |> filter(fn: (r) => r["_measurement"] == "15min")
  |> aggregateWindow(every: v.windowPeriod, fn: mean)
  |> timedMovingAverage(every: 60m, period: 60m)
  |> map(fn: (r) => ({ r with _value: r._value * 4.0 }))
  |> map(fn: (r) => ({ r with _field: "electricity-purchase" }))
```

---

## `run.py` — scheduled daily import

**Purpose:** pull the latest readings from EVN and store them. Designed to be run
once per day by a cron job.

### What it does, step by step

1. **Set up** logging (`error.log`), compute `yesterday`, `current year`,
   `current month`, and connect to InfluxDB.
2. **Create** a shared `Evn_Wrapper.EVNAccount()` object.
3. **Feed-in metering point** (`meter_id_feed_in`, bucket `electricity-feed-in`):
   - `auth()` → authenticate, then verify Smartmeter installed / communicative /
     opt-in enabled. Any check failing aborts with an error and writes to
     `error.log`.
   - **15-min data** for *yesterday* via `get_15min_data_per_day()` → written as
     measurement `15min`.
   - **Daily data** for the *current month* via `get_daily_data_per_month()` →
     written as measurement `daily`.
   - **Monthly data** for the *current year* via `get_monthly_data_per_year()` →
     written as measurement `monthly`.
4. **Purchase metering point** (`meter_id_purchase`, bucket `electricity-purchase`):
   repeats the same three writes for the same date range.

### Helpers

- `auth(user, password, meteringPointId)` — authenticates and validates the
  metering point and raises on failure.
- `get_15min_data_per_day(day)` / `get_daily_data_per_month(year, month)` /
  `get_monthly_data_per_year(year)` — thin wrappers around `Evn_Wrapper` that
  filter out `None` timestamps and convert values to `float`.
- `write_influxdb(bucket, measurement, date, value)` — builds one point and
  writes it synchronously with up to 3 retries (5 s apart); on final failure it
  logs the error and raises.

### Important behaviour / caveats

- **Only writes yesterday's 15-min data** — EVN does not reliably expose today's
  full day yet. The daily/monthly values are for the *current* month/year, so a
  day's `daily` value only lands in InfluxDB once a cron run happens *after* that
  day.
- Because of that, `daily` data for a month is only as complete as the number of
  cron runs during that month. A stopped/paused cron job produces **gaps**
  (e.g. the 2025-09 → 2026-08 gap, where only the first 8 days of 2025-09 and the
  days of 2026-08 were stored). This is what `backfill_influx.py` repairs.
- Values are **kWh per 15 min** — keep the unit in mind when building panels (see
  Data model above).

---

## `backfill_influx.py` — historical backfill

**Purpose:** fetch and store *missing* historical data that the daily cron job
never wrote (e.g. a long downtime). It is safe to re-run: it skips anything that
is already present.

### Command line usage

```bash
python3 backfill_influx.py [START END] [BUCKET] [METER_ID] [MODE]
```

All arguments are optional (positional):

| Arg | Default | Values |
| --- | --- | --- |
| `START` | `2025-09-10` | `YYYY-MM-DD` — first day to process |
| `END` | `2026-08-16` | `YYYY-MM-DD` — last day to process |
| `BUCKET` | `electricity-purchase` | `electricity-purchase` \| `electricity-feed-in` |
| `METER_ID` | purchase meter | purchase or feed-in metering point ID |
| `MODE` | `15min` | `15min` \| `daily` \| `all` |

Examples:

```bash
# 15-min data for the whole gap, purchase meter (defaults)
python3 backfill_influx.py

# daily values for feed-in, Jan 2024 - Aug 2025
python3 backfill_influx.py 2024-01-01 2025-08-31 electricity-feed-in <meter id feed-in> daily

# both measurements for purchase
python3 backfill_influx.py 2025-09-10 2026-08-16 electricity-purchase <meter id purchase> all
```

### Data flow

1. **`auth(meter_id)`** — same login + smartmeter/opt-in validation as `run.py`.
2. **15-min mode (`backfill()`)** — iterates day by day:
   - `count_points_for_day(day)` queries InfluxDB for how many `15min` points
     already exist that day; if `>= 90` (a full day is 96), the day is skipped.
     This makes the script idempotent and fast on re-runs.
   - Otherwise `Evn_Wrapper.get_consumption_per_day()` fetches all 96 intervals
     and writes them as one batch (with retry on failure).
   - Prints `[ok]   <day>: wrote 96 points, sum X.XXX kWh`.
3. **Daily mode (`backfill_daily()`)** — iterates month by month:
   - Fetches official daily values for the month via
     `Evn_Wrapper.get_consumption_for_month()` (local calendar days).
   - `existing_daily_days(month)` returns the set of day strings already present
     in InfluxDB; only *missing* days are written, so existing points (and their
     original timestamps) are never touched — no duplicates.
   - Prints `[ok]   <YYYY-MM>: wrote N missing daily points, sum X.XXX kWh`.

### Failure handling

- A failed API fetch for a day/month is logged to `error_backfill.log` and
  processing continues with the next day/month.
- A failed InfluxDB write retries 3 times, then logs the error and aborts.
- Because every day/month is checked against InfluxDB first, you can interrupt
  the run at any time and simply re-run it — already-written days are skipped.

---

## Relationship between the two scripts

- `run.py` keeps **new** data flowing in (yesterday's 15-min, current month/year
  daily + monthly).
- `backfill_influx.py` repairs **historical** gaps in `15min` and `daily`; it does
  **not** populate `monthly` (year totals can be recomputed from daily/monthly
  data in Grafana, and EVN serves them per year).
- If `run.py` is down for a while, run `backfill_influx.py` afterwards to close
  the resulting gap for both buckets and both measurements.

## Files in this directory

| File | Description |
| --- | --- |
| `run.py` | Daily scheduled import (cron). |
| `backfill_influx.py` | Manual backfill of missing historical data. |
| `.env.example` | Template for credentials / connection settings (copy to `.env`). |
| `config.py` | Reads `.env` and exports values via `config.get()`. |
| `Evn_Wrapper.py` | EVN portal API wrapper (auth, day/month/year consumption). |
| `Custom_print.py` | Coloured status-message printing helpers. |

Logs (`error.log`, `error_backfill.log`) and session files (`evn_session.pkl`)
are generated at runtime and excluded via `.gitignore`.
