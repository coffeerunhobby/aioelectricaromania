"""Endpoints of the myElectrica customer API."""

from __future__ import annotations

from typing import Final

# The myelectrica.ro portal is backed by a plain JSON API secured with a bearer
# token obtained from /login (no 2FA), so unlike a scraped portal the payloads
# are stable and cheap to parse.
BASE_URL: Final = "https://api.myelectrica.ro/api"

LOGIN_URL: Final = f"{BASE_URL}/login"
# Account tree: the client codes owned by the login and the NLC (loc de consum)
# under each one. This is the entry point every other call keys off.
HIERARCHY_URL: Final = f"{BASE_URL}/account-data-hierarchy"
CLIENT_DATA_URL: Final = f"{BASE_URL}/client-data/{{client_code}}"
CONTRACT_URL: Final = f"{BASE_URL}/contract-nlc-details/{{nlc}}"
# Invoices/payments take the date range as path segments (YYYY-MM-DD), and
# invoices additionally take an "unpaid only" flag as "true"/"false".
INVOICES_URL: Final = (
    f"{BASE_URL}/client-code-invoices"
    "/{client_code}/{start_date}/{end_date}/{unpaid}"
)
PAYMENTS_URL: Final = (
    f"{BASE_URL}/client-code-payments/{{client_code}}/{{start_date}}/{{end_date}}"
)
# How far back to ask for invoice/payment history.
HISTORY_LOOKBACK_DAYS: Final = 730
METER_LIST_URL: Final = f"{BASE_URL}/meter-list/{{nlc}}"
READINGS_URL: Final = f"{BASE_URL}/readings/{{client_code}}/{{nlc}}"
# NB: "consumtion" is Electrica's own spelling in the endpoint path.
CONVENTION_URL: Final = f"{BASE_URL}/consumtion-convention/{{nlc}}"
SET_INDEX_URL: Final = f"{BASE_URL}/set-index"

REQUEST_TIMEOUT: Final = 30

USER_AGENT: Final = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/146.0.0.0 Safari/537.36"
)
