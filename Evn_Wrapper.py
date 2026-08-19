import requests
import logging
import calendar
from Custom_print import print_status_message as print


class EVNAccount:
    def __init__(self, accountID=None, Smartmeter=None, Electricity=None, Gas=None, Communicative=None, Optin=None, Active=None, metering_point_id=None,session=None):
        self._accountID = accountID
        self._Smartmeter = Smartmeter
        self._Electricity = Electricity
        self._Gas = Gas
        self._Communicative = Communicative
        self._Optin = Optin
        self._Active = Active
        self._metering_point_id = metering_point_id
        self._session=session

    # Sessions
    def get_Session(self):
        return self._session

    # accountID
    def get_accountID(self):
        return self._accountID
    def set_accountID(self, accountID):
        self._accountID = accountID

    # Smartmeter
    def get_Smartmeter(self):
        return self._Smartmeter
    def set_Smartmeter(self, Smartmeter):
        self._Smartmeter = Smartmeter

    # Electricity
    def get_Electricity(self):
        return self._Electricity
    def set_Electricity(self, Electricity):
        self._Electricity = Electricity

    # Gas
    def get_Gas(self):
        return self._Gas
    def set_Gas(self, Gas):
        self._Gas = Gas

    # Communicative
    def get_Communicative(self):
        return self._Communicative
    def set_Communicative(self, Communicative):
        self._Communicative = Communicative

    # Optin
    def get_Optin(self):
        return self._Optin
    def set_Optin(self, Optin):
        self._Optin = Optin

    # Active
    def get_Active(self):
        return self._Active
    def set_Active(self, Active):
        self._Active = Active

    # metering_point_id
    def get_metering_point_id(self):
        return self._metering_point_id
    def set_metering_point_id(self, metering_point_id):
        self._metering_point_id = metering_point_id

    # Retrieve User Data
    def retrieve_user_data(self, meteringPointId, session):
        # get all metering points for the business partner
        # context=5 returns the consumption-eligible metering points
        meterDetails = session.get(
            'https://smartmeter.netz-noe.at/orchestration/User/GetMeteringPointsByBusinesspartnerId',
            params={'context': 5})
        meterDetails.raise_for_status()
        metering_points = meterDetails.json()

        # select the metering point matching the given ID, or use the first one if none was specified
        if meteringPointId is not None:
            selected = next((mp for mp in metering_points if mp['meteringPointId'] == meteringPointId), None)
        else:
            selected = metering_points[0] if metering_points else None
        if selected is None:
            raise Exception(f"Metering point '{meteringPointId}' not found for this account")

        self._accountID = selected['accountId']
        self._Smartmeter = selected['smartMeterType']   # e.g. "IME"; None means no smart meter installed
        self._Communicative = selected['communicative']
        self._Optin = selected['showConsumption']       # opt-in for 15min values
        self._metering_point_id = selected['meteringPointId'] if meteringPointId is None else meteringPointId
        self._session = session
        
        

    #authenticate
    def authenticate(self, username, password, meteringPointId=None, session_file='evn_session.pkl'):
        # always authenticate fresh - the stored session expires quickly and pickling is not reliable
        session = requests.Session()
        auth_url = 'https://smartmeter.netz-noe.at/orchestration/Authentication/Login'
        auth_data = {'user': username, 'pwd': password}
        response = session.post(auth_url, json=auth_data)
        if response.status_code != 200:
            print("Username or Password not correct", 'error')
            raise Exception('Failed to authenticate user')
        else:
            print("Successfull Authenticated", 'success')

        #retrieve user data after successful authentication
        self.retrieve_user_data(meteringPointId, session)
        return self

    
    
    def get_consumption_per_day(self, day):
        """
        Get the consumption per day for the given metering point ID and day.

        Args:
            day (str): The day to get the consumption data for, in the format 'YYYY-MM-DD'.

        Returns:
            A list of tuples containing the peak demand times and corresponding metered values.
        """
        try:
            response = self._session.get(
                "https://smartmeter.netz-noe.at/orchestration/ConsumptionRecord/Day",
                params={"meterId": self._metering_point_id, "day": day},
            )
            response.raise_for_status()  # Raise an exception if the response contains an HTTP error status code
            data = response.json()
            consumption_per_day = list(zip(data[0]["peakDemandTimes"], data[0]["meteredValues"]))
            return consumption_per_day
        except (requests.exceptions.RequestException, ValueError) as error:
            print(f"An error occurred: {error}", 'error')
            logging.error(f"[ get_consumption_per_day ] An error occurred: {error}")
            raise
    
    def get_consumption_for_month(self, year, month):
        """
        Get the consumption for the given metering point ID and month.

        Args:
            year (int): The year to get the consumption data for.
            month (int): The month to get the consumption data for.

        Returns:
            A list of tuples containing the peak demand times and corresponding metered values.
        """
        try:
            response = self._session.get(
                "https://smartmeter.netz-noe.at/orchestration/ConsumptionRecord/Month",
                params={"meterId": self._metering_point_id, "year": year, "month": month},
            )
            response.raise_for_status()  # Raise an exception if the response contains an HTTP error status code
            data = response.json()
            d = data[0]
            peak_demand_times = d.get("peakDemandTimes") or []
            metered_values = d.get("meteredValues") or []
            if any(t is not None for t in peak_demand_times):
                consumption_for_month = list(zip(peak_demand_times, metered_values))
            else:
                # timestamps not provided -> derive the day of month from the array index
                year_int = int(year)
                month_int = int(month)
                num_days = calendar.monthrange(year_int, month_int)[1]
                consumption_for_month = [
                    (f"{year_int:04d}-{month_int:02d}-{day:02d}", value)
                    for day, value in enumerate(metered_values, start=1)
                    if day <= num_days and value is not None
                ]
            return consumption_for_month
        except (requests.exceptions.RequestException, ValueError) as error:
            print(f"An error occurred: {error}", 'error')
            logging.error(f"[ get_consumption_for_month ] An error occurred: {error}")
            raise
    
    def get_consumption_for_year(self, year):
        """
        Get the consumption for the given metering point ID and year.

        Args:
            year (int): The year to get the consumption data for.

        Returns:
            A list of tuples containing the peak demand times and corresponding metered values.
        """
        try:
            response = self._session.get(
                "https://smartmeter.netz-noe.at/orchestration/ConsumptionRecord/Year",
                params={"meterId": self._metering_point_id, "year": year},
            )
            response.raise_for_status()  # Raise an exception if the response contains an HTTP error status code
            data = response.json()
            d = data[0]
            peak_demand_times = d.get("peakDemandTimes") or []
            values = d.get("values") or []
            if any(t is not None for t in peak_demand_times):
                consumption_for_year = list(zip(peak_demand_times, values))
            else:
                # timestamps not provided -> derive the month from the array index
                year_int = int(year)
                consumption_for_year = [
                    (f"{year_int:04d}-{month:02d}-01", value)
                    for month, value in enumerate(values, start=1)
                    if month <= 12 and value is not None
                ]
            return consumption_for_year
        except (requests.exceptions.RequestException, ValueError) as error:
            print(f"An error occurred: {error}", 'error')
            logging.error(f"[ get_consumption_for_year ] An error occurred: {error}")
            raise