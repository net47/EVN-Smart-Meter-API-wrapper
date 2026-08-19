import sys, os, time, logging
from datetime import datetime, timedelta
from pathlib import Path
import influxdb_client
from influxdb_client.client.write_api import SYNCHRONOUS
from influxdb_client import Point
from Custom_print import print_status_message
import Evn_Wrapper
from config import get as config_get

base_dir = str(Path(__file__).parent) + os.sep

log_format = f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} - %(message)s"
log_file_path = os.path.join(base_dir, 'error_backfill.log')
logging.basicConfig(filename=log_file_path, level=logging.ERROR, format=log_format)

# InfluxDB settings (from .env / environment)
influx_url = config_get("INFLUX_URL")
influx_token = config_get("INFLUX_TOKEN")
influx_org = config_get("INFLUX_ORG")
influx_client = influxdb_client.InfluxDBClient(url=influx_url, token=influx_token, org=influx_org)
query_api = influx_client.query_api()
write_api = influx_client.write_api(write_options=SYNCHRONOUS)

# EVN settings (from .env / environment)
user = config_get("EVN_USER")
password = config_get("EVN_PASSWORD")
METER_ID_PURCHASE = config_get("EVN_METER_PURCHASE")
METER_ID_FEED_IN = config_get("EVN_METER_FEED_IN")
BUCKET = "electricity-purchase"
MEASUREMENT = "15min"

# a full day of 15-min values has 96 points
MIN_POINTS_PER_DAY = 90


def auth(meter_id):
    evn = Evn_Wrapper.EVNAccount()
    evn.authenticate(user, password, meter_id)
    print_status_message("Authenticated, metering point: " + evn.get_metering_point_id(), "info")
    if evn.get_Smartmeter() is None:
        raise Exception("no Smartmeter installed")
    if evn.get_Communicative() is None:
        raise Exception("Smartmeter not communicative")
    if evn.get_Optin() is None:
        raise Exception("Opt-In not enabled")
    print_status_message("Opt-in enabled, 15min values available", "success")
    return evn


def count_points_for_day(day_str):
    """Number of 15min points already stored in InfluxDB for the given day."""
    q = (
        f'from(bucket: "{BUCKET}")\n'
        f'  |> range(start: {day_str}T00:00:00Z, stop: {day_str}T23:59:59Z)\n'
        '  |> filter(fn: (r) => r["_measurement"] == "15min")\n'
        '  |> filter(fn: (r) => r["_field"] == "value")\n'
        '  |> aggregateWindow(every: 1d, fn: count)\n'
        '  |> filter(fn: (r) => r._value > 0)\n'
    )
    result = query_api.query(query=q)
    for table in result:
        for rec in table.records:
            return int(rec.get_value())
    return 0


def write_points(points, retries=3, delay=5):
    attempts = 0
    while attempts < retries:
        try:
            write_api.write(bucket=BUCKET, org=influx_org, record=points)
            return
        except Exception as e:
            attempts += 1
            error = f"[ backfill write ] error writing to InfluxDB: {e}"
            if attempts < retries:
                time.sleep(delay)
            else:
                logging.error(error)
                raise


def backfill(start_date, end_date):
    evn = auth(METER_ID)
    day = start_date
    while day <= end_date:
        day_str = day.strftime("%Y-%m-%d")
        existing = count_points_for_day(day_str)
        if existing >= MIN_POINTS_PER_DAY:
            print(f"[skip] {day_str}: already has {existing} points")
            day += timedelta(days=1)
            continue

        try:
            data = evn.get_consumption_per_day(day_str)
        except Exception as e:
            print(f"[error] {day_str}: {e}")
            logging.error(f"[ backfill ] {day_str}: {e}")
            day += timedelta(days=1)
            continue

        points = []
        day_sum = 0.0
        for timestamp, value in data:
            if timestamp is None or value is None:
                continue
            points.append(
                Point(MEASUREMENT)
                .field("value", float(value))
                .time(timestamp, write_precision="ms")
            )
            day_sum += float(value)

        if not points:
            print(f"[skip] {day_str}: no values returned")
            day += timedelta(days=1)
            continue

        write_points(points)
        print(f"[ok]   {day_str}: wrote {len(points):2d} points, sum {day_sum:.3f} kWh")

        day += timedelta(days=1)


def existing_daily_days(month_str):
    """Set of day strings (YYYY-MM-DD) that already have a 'daily' point in the month."""
    start_dt = datetime.strptime(month_str, "%Y-%m")
    end_dt = (start_dt.replace(day=28) + timedelta(days=4)).replace(day=1)
    q = (
        f'from(bucket: "{BUCKET}")\n'
        f'  |> range(start: {start_dt.strftime("%Y-%m-%d")}T00:00:00Z, stop: {end_dt.strftime("%Y-%m-%d")}T00:00:00Z)\n'
        '  |> filter(fn: (r) => r["_measurement"] == "daily")\n'
        '  |> filter(fn: (r) => r["_field"] == "value")\n'
        '  |> keep(columns: ["_time"])\n'
    )
    days = set()
    for table in query_api.query(query=q):
        for rec in table.records:
            days.add(rec.get_time().strftime("%Y-%m-%d"))
    return days


def backfill_daily(start_date, end_date):
    """Backfill the 'daily' measurement from the EVN monthly API (local-time days).

    Only fills days that have no daily point yet, so existing points are kept
    untouched (no duplicate timestamps).
    """
    evn = auth(METER_ID)
    month = start_date.replace(day=1)
    while month <= end_date:
        month_str = month.strftime("%Y-%m")
        try:
            data = evn.get_consumption_for_month(month.year, month.month)
        except Exception as e:
            print(f"[error] {month_str}: {e}")
            logging.error(f"[ backfill daily ] {month_str}: {e}")
            month = (month.replace(day=28) + timedelta(days=4)).replace(day=1)
            continue

        existing = existing_daily_days(month_str)
        points = []
        month_sum = 0.0
        for day, value in data:
            if day is None or value is None:
                continue
            if day in existing:
                continue
            points.append(
                Point("daily")
                .field("value", float(value))
                .time(day + "T00:00:00Z", write_precision="ms")
            )
            month_sum += float(value)

        if not points:
            print(f"[skip] {month_str}: complete")
            month = (month.replace(day=28) + timedelta(days=4)).replace(day=1)
            continue

        write_points(points)
        print(f"[ok]   {month_str}: wrote {len(points):2d} missing daily points, sum {month_sum:.3f} kWh")

        month = (month.replace(day=28) + timedelta(days=4)).replace(day=1)


if __name__ == "__main__":
    # usage: backfill_influx.py [START END] [BUCKET] [METER_ID] [MODE]
    # MODE: "15min" (default) | "daily" | "all"
    # default range covers the gap: last stored 2025-09-09, next stored 2026-08-17
    start = datetime.strptime(sys.argv[1], "%Y-%m-%d") if len(sys.argv) > 1 else datetime(2025, 9, 10)
    end = datetime.strptime(sys.argv[2], "%Y-%m-%d") if len(sys.argv) > 2 else datetime(2026, 8, 16)
    BUCKET = sys.argv[3] if len(sys.argv) > 3 else BUCKET
    METER_ID = sys.argv[4] if len(sys.argv) > 4 else METER_ID_PURCHASE
    MODE = sys.argv[5] if len(sys.argv) > 5 else "15min"
    print(f"Backfilling '{MODE}' data from {start.date()} to {end.date()} into bucket '{BUCKET}' (meter {METER_ID})")
    if MODE in ("15min", "all"):
        backfill(start, end)
    if MODE in ("daily", "all"):
        backfill_daily(start, end)
