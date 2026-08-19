import logging, os, time, influxdb_client
from datetime import datetime, timedelta
from influxdb_client.client.write_api import SYNCHRONOUS
from Custom_print import print_status_message
import Evn_Wrapper;
from config import get as config_get
import urllib3
from pathlib import Path

base_dir = str(Path(__file__).parent) + os.sep

# disable HTTPS InsecureRequestWarning
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

# log errors to the error.log file 
log_format = f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} - %(message)s"
log_file_path = os.path.join(base_dir, 'error.log')
logging.basicConfig(filename=log_file_path, level=logging.ERROR, format=log_format)

# Get current date and time
current_datetime = datetime.now()
# Format the current date in "YYYY-MM-DD" string
current_date_str = current_datetime.strftime("%Y-%m-%d")
# Calculate yesterday's date
yesterday_date = current_datetime - timedelta(days=1)
# Format yesterday's date in "YYYY-MM-DD" string
yesterday_date_str = yesterday_date.strftime("%Y-%m-%d")
# Format the current year and month in "YYYY" and "MM" strings
current_year_str = current_datetime.strftime("%Y")
current_month_str = current_datetime.strftime("%m")


# InfluxDB settings (from .env / environment)
influx_url = config_get("INFLUX_URL")
influx_token = config_get("INFLUX_TOKEN")
influx_org = config_get("INFLUX_ORG")
influx_client = influxdb_client.InfluxDBClient(url=influx_url, token=influx_token, org=influx_org)
query_api = influx_client.query_api()
write_api = influx_client.write_api(write_options=SYNCHRONOUS)

"""
create new EVN smartmeter object
source: https://www.lteforum.at/mobilfunk/evn-smartmeter-api-wrapper-influx-importer-grafana-dashboard.21319/
"""
evn = Evn_Wrapper.EVNAccount()
user = config_get("EVN_USER")
password = config_get("EVN_PASSWORD")
meter_id_feed_in = config_get("EVN_METER_FEED_IN")
meter_id_purchase = config_get("EVN_METER_PURCHASE")

def auth(user, password, meteringPointId):
    #authenticate to the smartmeter API
    evn.authenticate(user,password, meteringPointId)

    # Output details about the metering point
    print_status_message("Meteringpoint ID: "+evn.get_metering_point_id(),"info")
    print_status_message("Account ID: "+ evn.get_accountID(),"info")

    #retrieve relevant technical parameters for the specified metering point
    if evn.get_Smartmeter() is None:
        print_status_message("No Smartmeter installed", "error")
        error = "[ authentication ] no Smartmeter installed"
        logging.error(error)
        raise Exception(error)
    print_status_message("Smartmeter installed", "success")
    
    if evn.get_Communicative() is None:
        print_status_message("Smartmeter is installed but not communicative","error")
        error = "[ authentication ] Smartmeter is installed but not communicative"
        logging.error(error)
        raise Exception(error)
    print_status_message("Smartmeter is communicative","success")

    if  evn.get_Optin() is None:
        print_status_message("Opt-In is not enabled","error")
        error = "[ authentication ] Opt-In is not enabled"
        logging.error(error)
        raise Exception(error)
    print_status_message("Opt-in enabled, we can work with 15min values","success")


def get_15min_data_per_day(day):
    data = {}
    consumption_per_day = evn.get_consumption_per_day(day)
    for date_str, consumption in consumption_per_day:
        if date_str is not None:
            timestamp = date_str
            consumption = float(consumption)
            data[timestamp] = consumption
    return data

def get_daily_data_per_month(year, month):
    data = {}
    consumption_per_month = evn.get_consumption_for_month(year, month)
    for date_str, consumption in consumption_per_month:
        if date_str is not None:
            timestamp = date_str
            consumption = float(consumption)
            data[timestamp] = consumption
    return data

def get_monthly_data_per_year(year):
    data = {}
    consumption_per_year = evn.get_consumption_for_year(year)
    for date_str, consumption in consumption_per_year:
        if date_str is not None:
            timestamp = date_str
            consumption = float(consumption)
            data[timestamp] = consumption
    return data

def write_influxdb(bucket, measurement, date, value, retries=3, delay=5):
    payload = influxdb_client.Point(measurement)\
        .field("value", value)\
        .time(date, write_precision="ms")
    attempts = 0
    while attempts < retries:
        try:
            write_api.write(bucket=bucket, org=influx_org, record=payload)
            break
        except Exception as e:
            attempts += 1
            error = f"[ write_influxdb ] error in writing data to InfluxDB: {e}"
            if attempts < retries:
                time.sleep(delay)
            else:
                logging.error(error)
                raise Exception(error)


"""
write feed-in data
"""
print("----------------------------------------")
print("|            feed-in data              |")
print("----------------------------------------")
bucket = "electricity-feed-in"
auth(user, password, meter_id_feed_in)

data_15min = get_15min_data_per_day(yesterday_date_str)
print_status_message(f"Sum of last day: {sum(data_15min.values())} kWh","info")
for date_str, consumption in data_15min.items():
    write_influxdb(bucket, "15min", date_str, consumption)

data_daily = get_daily_data_per_month(current_year_str, current_month_str)
print_status_message(f"Sum of current month: {sum(data_daily.values())} kWh","info")
for date_str, consumption in data_daily.items():
    write_influxdb(bucket, "daily", date_str, consumption)

data_monthly = get_monthly_data_per_year(current_year_str)
print_status_message(f"Sum of current year: {sum(data_monthly.values())} kWh","info")
for date_str, consumption in data_monthly.items():
    write_influxdb(bucket, "monthly", date_str, consumption)
        
"""
write purchase data
"""
print("----------------------------------------")
print("|            purchase data             |")
print("----------------------------------------")
bucket = "electricity-purchase"
auth(user, password, meter_id_purchase)

data_15min = get_15min_data_per_day(yesterday_date_str)
print_status_message(f"Sum of last day: {sum(data_15min.values())} kWh","info")
for date_str, consumption in data_15min.items():
    write_influxdb(bucket, "15min", date_str, consumption)

data_daily = get_daily_data_per_month(current_year_str, current_month_str)
print_status_message(f"Sum of current month: {sum(data_daily.values())} kWh","info")
for date_str, consumption in data_daily.items():
    write_influxdb(bucket, "daily", date_str, consumption)

data_monthly = get_monthly_data_per_year(current_year_str)
print_status_message(f"Sum of current year: {sum(data_monthly.values())} kWh","info")
for date_str, consumption in data_monthly.items():
    write_influxdb(bucket, "monthly", date_str, consumption)
