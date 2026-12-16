"""HTTP client for the Electrica România customer API (api.myelectrica.ro).

Unlike some Romanian utility portals, Electrica exposes a plain JSON REST API
behind a bearer token, so there is no HTML scraping here: ``/login`` returns an
``app_token`` that authorises every subsequent call. The token is refreshed
transparently when the API answers 401.

The caller owns the :class:`aiohttp.ClientSession`; when none is given, the client
creates one and closes it in :meth:`ElectricaApiClient.close`.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date, timedelta
from typing import Any, Final

import aiohttp

from .const import (
    BASE_URL,
    CLIENT_DATA_PATH,
    CONTRACT_PATH,
    CONVENTION_PATH,
    HIERARCHY_PATH,
    HISTORY_LOOKBACK_DAYS,
    INVOICES_PATH,
    LOGIN_PATH,
    METER_LIST_PATH,
    PAYMENTS_PATH,
    READINGS_PATH,
    REQUEST_TIMEOUT,
    SET_INDEX_PATH,
    USER_AGENT,
)
from .exceptions import ElectricaAuthError, ElectricaConnectionError, ElectricaError
from .models import ConsumptionPoint, PointData
from .parser import (
    apply_hierarchy,
    consumption_readings,
    parse_contract,
    parse_convention,
    parse_meter,
    parse_readings,
)


def _unreachable(err: aiohttp.ClientError) -> ElectricaConnectionError:
    """A fixed message: aiohttp's own text can quote the URL, which carries
    client codes and consumption point numbers."""
    return ElectricaConnectionError(f"Electrica could not be reached ({type(err).__name__})")


# Electrica's messages can name the meter, the consumption point or the e-mail.
_IDENTIFIER = re.compile(r"[^\s@]+@[^\s@]+|\d{5,}")


@asynccontextmanager
async def _together() -> AsyncIterator[asyncio.TaskGroup]:
    """Run independent requests at the same time; the first failure cancels the rest.

    The failure is raised as itself rather than wrapped in an ExceptionGroup.
    """
    try:
        async with asyncio.TaskGroup() as group:
            yield group
    except ExceptionGroup as failed:
        auth = [err for err in failed.exceptions if isinstance(err, ElectricaAuthError)]
        raise (auth or failed.exceptions)[0]  # noqa: B904 - the group adds nothing


class ElectricaApiClient:
    """Talks to the Electrica customer API and returns raw decoded payloads."""

    def __init__(
        self,
        username: str,
        password: str,
        session: aiohttp.ClientSession | None = None,
        *,
        request_timeout: float = REQUEST_TIMEOUT,
        base_url: str = BASE_URL,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._username = username
        self._password = password
        self._headers = {
            "User-Agent": USER_AGENT,
            "Accept": "application/json, text/plain, */*",
            "Content-Type": "application/json",
        }
        self._timeout = aiohttp.ClientTimeout(total=request_timeout)
        self._session = session
        self._owns_session = session is None
        self._token: str | None = None
        self._login_lock = asyncio.Lock()
        self._logins = 0

    def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None:
            self._session = aiohttp.ClientSession()
        return self._session

    async def close(self) -> None:
        """Close the session if this client created it."""
        if self._owns_session and self._session is not None and not self._session.closed:
            await self._session.close()

    # ── Auth ────────────────────────────────────────────────────────────────
    @property
    def token(self) -> str | None:
        return self._token

    async def async_login(self) -> str:
        """Authenticate and cache the bearer token.

        The API is Romanian-localised: the password field is ``parola``, and a
        successful body carries ``error: false`` alongside ``app_token``.
        """
        payload = {"email": self._username, "parola": self._password}
        try:
            async with self._get_session().post(
                self._base_url + LOGIN_PATH, json=payload, headers=self._headers, timeout=self._timeout
            ) as resp:
                if resp.status in (401, 403):
                    raise ElectricaAuthError("Invalid e-mail or password")
                if resp.status == 429 or resp.status >= 500:
                    raise ElectricaConnectionError(f"Electrica login failed: HTTP {resp.status}")
                data = await self._decode(resp)
        except aiohttp.ClientError as err:
            raise _unreachable(err) from err
        except TimeoutError as err:
            raise ElectricaConnectionError("Electrica did not answer the login in time") from err

        # The API returns HTTP 200 with ``error: true`` for bad credentials.
        if isinstance(data, dict) and data.get("error") is True:
            raise ElectricaAuthError(
                self._extract_message(data) or "Invalid e-mail or password"
            )

        token = self._extract_token(data)
        if not token:
            raise ElectricaAuthError(
                self._extract_message(data) or "Login failed (no token returned)"
            )

        self._token = token
        self._logins += 1
        return token

    async def _renew_token(self, login: int) -> None:
        """Log in again, once for all the requests that ran on login number ``login``."""
        async with self._login_lock:
            if self._logins == login:
                await self.async_login()

    @staticmethod
    def _extract_token(data: Any) -> str | None:
        """Pull the bearer token out of a login response, tolerating key drift."""
        if not isinstance(data, dict):
            return None
        for key in ("app_token", "token", "access_token", "accessToken"):
            value = data.get(key)
            if isinstance(value, str) and value:
                return value
        # Some responses nest the payload one level down.
        for key in ("data", "result", "user"):
            nested = data.get(key)
            if isinstance(nested, dict):
                token = ElectricaApiClient._extract_token(nested)
                if token:
                    return token
        return None

    @staticmethod
    def _extract_message(data: Any) -> str | None:
        """Electrica's own reason, wherever the answer nests it, without identifiers."""
        if not isinstance(data, dict):
            return None
        for key, value in data.items():
            if key.lower() in ("message", "error_message", "errormessage", "msg", "detail"):
                if isinstance(value, str) and value.strip():
                    return _IDENTIFIER.sub("…", value.strip())[:200]
        for value in data.values():
            if found := ElectricaApiClient._extract_message(value):
                return found
        return None

    @staticmethod
    async def _decode(resp: aiohttp.ClientResponse) -> Any:
        """Decode a JSON body, tolerating a wrong/missing content-type."""
        try:
            return await resp.json(content_type=None)
        except (aiohttp.ContentTypeError, ValueError):
            # The body is not quoted: it can hold account data.
            raise ElectricaConnectionError(
                f"Electrica returned a non-JSON response (HTTP {resp.status})"
            ) from None

    # ── Core request helper ─────────────────────────────────────────────────
    async def _request(
        self, method: str, path: str, payload: dict[str, Any] | None = None
    ) -> Any:
        """Issue an authenticated request, logging in / retrying once on 401."""
        if self._token is None:
            await self._renew_token(self._logins)

        for attempt in (1, 2):
            login = self._logins
            headers = {**self._headers, "Authorization": f"Bearer {self._token}"}
            try:
                async with self._get_session().request(
                    method, self._base_url + path, json=payload, headers=headers, timeout=self._timeout
                ) as resp:
                    if resp.status in (401, 403) and attempt == 1:
                        # Token expired — re-authenticate once and replay.
                        await self._renew_token(login)
                        continue
                    if resp.status in (401, 403):
                        raise ElectricaAuthError("Session rejected by Electrica")
                    if resp.status == 404:
                        return None
                    if resp.status >= 400:
                        if payload is not None and resp.status < 500:
                            # A submission: the reason is meant for the user.
                            reason = self._extract_message(await self._decode(resp))
                            raise ElectricaError(reason or f"Electrica API error: HTTP {resp.status}")
                        # The URL is not named: it carries the account and point numbers.
                        raise ElectricaError(f"Electrica API error: HTTP {resp.status}")
                    return await self._decode(resp)
            except aiohttp.ClientError as err:
                raise _unreachable(err) from err
            except TimeoutError as err:
                raise ElectricaConnectionError("Electrica did not answer in time") from err

        raise ElectricaAuthError("Could not authenticate with Electrica")

    async def _get(self, path: str) -> Any:
        return await self._request("GET", path)

    async def _post(self, path: str, payload: dict[str, Any]) -> Any:
        return await self._request("POST", path, payload)

    # ── Endpoints ───────────────────────────────────────────────────────────
    async def async_get_hierarchy(self) -> Any:
        """Client codes and their NLCs — the entry point for everything else."""
        return await self._get(HIERARCHY_PATH)

    async def async_get_client_data(self, client_code: str) -> Any:
        return await self._get(CLIENT_DATA_PATH.format(client_code=client_code))

    async def async_get_contract(self, nlc: str) -> Any:
        return await self._get(CONTRACT_PATH.format(nlc=nlc))

    async def async_get_meter_list(self, nlc: str) -> Any:
        return await self._get(METER_LIST_PATH.format(nlc=nlc))

    async def async_get_readings(self, client_code: str, nlc: str) -> Any:
        return await self._get(
            READINGS_PATH.format(client_code=client_code, nlc=nlc)
        )

    async def async_get_convention(self, nlc: str) -> Any:
        return await self._get(CONVENTION_PATH.format(nlc=nlc))

    async def async_get_point(self, point: ConsumptionPoint, hierarchy: Any) -> PointData:
        """Everything for one consumption point except invoices and payments.

        Those belong to the client code, which several points can share. The
        independent requests run at the same time.
        """
        async with _together() as group:
            contract = group.create_task(self.async_get_contract(point.nlc))
            meters = group.create_task(self.async_get_meter_list(point.nlc))
            readings = group.create_task(self.async_get_readings(point.client_code, point.nlc))
            convention = group.create_task(self.async_get_convention(point.nlc))

        data = PointData(nlc=point.nlc, client_code=point.client_code, address=point.address)
        apply_hierarchy(data, hierarchy)
        data.contract = parse_contract(contract.result())
        meter = parse_meter(meters.result())
        data.meter_serial = meter.get("meter_serial")
        # The meter list is authoritative for the self-reading window; the
        # hierarchy, applied above, is only a fallback.
        data.pac_start = meter.get("pac_start") or data.pac_start
        data.pac_end = meter.get("pac_end") or data.pac_end
        data.pac_available = bool(meter.get("pac_available"))
        data.readings = consumption_readings(parse_readings(readings.result()))
        data.convention = parse_convention(convention.result())
        return data

    @staticmethod
    def _date_range(lookback_days: int = HISTORY_LOOKBACK_DAYS) -> tuple[str, str]:
        """(start, end) as YYYY-MM-DD, ending today."""
        today = date.today()
        start = today - timedelta(days=lookback_days)
        return start.isoformat(), today.isoformat()

    async def async_get_invoices(
        self, client_code: str, *, unpaid_only: bool = False
    ) -> Any:
        """Invoice history for a client code (defaults to the last two years)."""
        start_date, end_date = self._date_range()
        return await self._get(
            INVOICES_PATH.format(
                client_code=client_code,
                start_date=start_date,
                end_date=end_date,
                unpaid=str(unpaid_only).lower(),
            )
        )

    async def async_get_payments(self, client_code: str) -> Any:
        """Payment history for a client code (defaults to the last two years)."""
        start_date, end_date = self._date_range()
        return await self._get(
            PAYMENTS_PATH.format(
                client_code=client_code,
                start_date=start_date,
                end_date=end_date,
            )
        )

    async def async_set_index(
        self,
        nlc: str,
        meter_serial: str,
        register_code: str,
        index: float | int | str,
    ) -> Any:
        """Submit a self-read meter index ("autocitire").

        This is the only write. Callers are expected to have validated the value
        first: inside the PAC window and not below the last known index. Raises
        :class:`ElectricaError` when refused, and its subclass
        :class:`ElectricaConnectionError` when there was no usable answer: the
        reading may still have arrived.
        """
        payload = {
            "NLC": nlc,
            "to_Contor": [
                {
                    "SerieContor": meter_serial,
                    "to_Cadran": [
                        {"RegisterCode": register_code, "Index": str(index)}
                    ],
                }
            ],
        }
        data = await self._post(SET_INDEX_PATH, payload)
        # Only a confirmed submission may be recorded as sent.
        if data is None:
            raise ElectricaError("Electrica did not accept the reading (HTTP 404)")
        if isinstance(data, dict):
            if data.get("error") is True:
                raise ElectricaError(
                    self._extract_message(data) or "Electrica rejected the reading"
                )
            # ``status`` is not a success flag: healthy responses carry "0" or "1".
            http_code = data.get("httpCode")
            if http_code not in (None, "") and not str(http_code).startswith("2"):
                raise ElectricaError(
                    self._extract_message(data)
                    or f"Electrica rejected the reading (code {http_code})"
                )
        return data

    # ── Convenience ─────────────────────────────────────────────────────────
    async def async_probe_all(self, pause: float = 0.2) -> dict[str, Any]:
        """Fetch one of everything, for development/diagnostics.

        Returns the raw payloads keyed by endpoint so response shapes can be
        inspected before they are modelled.
        """
        result: dict[str, Any] = {"hierarchy": await self.async_get_hierarchy()}
        points = self.extract_points(result["hierarchy"])
        result["points"] = [
            {"nlc": p.nlc, "client_code": p.client_code} for p in points
        ]

        for point in points:
            await asyncio.sleep(pause)
            result[f"contract:{point.nlc}"] = await self.async_get_contract(point.nlc)
            result[f"meters:{point.nlc}"] = await self.async_get_meter_list(point.nlc)
            result[f"readings:{point.nlc}"] = await self.async_get_readings(
                point.client_code, point.nlc
            )
            result[f"convention:{point.nlc}"] = await self.async_get_convention(
                point.nlc
            )

        for client_code in {p.client_code for p in points}:
            await asyncio.sleep(pause)
            result[f"client:{client_code}"] = await self.async_get_client_data(
                client_code
            )
            result[f"invoices:{client_code}"] = await self.async_get_invoices(
                client_code
            )
            result[f"payments:{client_code}"] = await self.async_get_payments(
                client_code
            )

        return result

    # Key aliases, compared lower-cased. Electrica's payloads are SAP-derived
    # (``IdLocConsum``, ``ClientCode``), but spellings vary between endpoints,
    # so match case-insensitively against a set of known names.
    _NLC_KEYS: Final = ("idlocconsum", "nlc", "nlc_code", "nlccode", "pod")
    _CLIENT_KEYS: Final = ("clientcode", "client_code", "cod_client", "codclient")

    @staticmethod
    def _first(node: dict[str, Any], names: tuple[str, ...]) -> str | None:
        """Return the first non-empty value whose key matches (case-insensitive)."""
        for key, value in node.items():
            if key.lower() in names and value not in (None, ""):
                return str(value)
        return None

    @staticmethod
    def format_address(node: dict[str, Any]) -> str | None:
        """Build a readable address from Electrica's split address fields.

        Electrica returns Street/HouseNumber/Building/Entrance/Floor/RoomNumber
        as separate keys; joined they make a sensible device name.
        """

        def get(key: str) -> str:
            return str(node.get(key) or "").strip()

        street = " ".join(x for x in (get("Street"), get("HouseNumber")) if x)
        parts = [
            street,
            f"bl. {get('Building')}" if get("Building") else "",
            f"sc. {get('Entrance')}" if get("Entrance") else "",
            f"et. {get('Floor')}" if get("Floor") else "",
            f"ap. {get('RoomNumber')}" if get("RoomNumber") else "",
            get("City"),
        ]
        joined = ", ".join(p for p in parts if p)
        return joined or None

    @classmethod
    def extract_points(cls, hierarchy: Any) -> list[ConsumptionPoint]:
        """Walk the account hierarchy and collect every (client_code, NLC) pair.

        The nesting is discovered at runtime rather than assumed, so added levels
        in the SAP payload do not break discovery.
        """
        points: list[ConsumptionPoint] = []
        seen: set[tuple[str, str]] = set()

        def _walk(node: Any, client_code: str | None) -> None:
            if isinstance(node, list):
                for item in node:
                    _walk(item, client_code)
                return
            if not isinstance(node, dict):
                return

            # A client code seen at this level applies to everything beneath it.
            code = cls._first(node, cls._CLIENT_KEYS) or client_code
            nlc = cls._first(node, cls._NLC_KEYS)

            if nlc and code and (code, nlc) not in seen:
                seen.add((code, nlc))
                points.append(
                    ConsumptionPoint(
                        nlc=nlc,
                        client_code=code,
                        address=cls.format_address(node),
                        extra={
                            k: v
                            for k, v in node.items()
                            if not isinstance(v, (dict, list))
                        },
                    )
                )

            for value in node.values():
                if isinstance(value, (dict, list)):
                    _walk(value, code)

        _walk(hierarchy, None)
        return points
