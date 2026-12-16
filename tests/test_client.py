"""Client tests against canned API answers; every value is synthetic."""

from __future__ import annotations

from collections import defaultdict
from typing import Any

import aiohttp
import pytest

from aioelectricaromania import (
    ElectricaApiClient,
    ElectricaAuthError,
    ElectricaConnectionError,
    ElectricaError,
)
from aioelectricaromania.const import BASE_URL, HIERARCHY_URL, LOGIN_URL, SET_INDEX_URL

NLC, CLIENT = "1111111111", "2222222222"
LOGIN_OK = {"error": False, "app_token": "synthetic-token"}
TREE = {
    "details": [
        {
            "ClientCode": CLIENT,
            "to_ContContract": [
                {
                    "to_LocConsum": [
                        {"IdLocConsum": NLC, "Street": "EXEMPLU", "HouseNumber": "1", "Building": "A",
                         "Entrance": "B", "Floor": "2", "RoomNumber": "3", "City": "ORAS"},
                        {"IdLocConsum": NLC},
                        "junk",
                    ]
                }
            ],
        }
    ]
}


class Answer:
    def __init__(self, data: Any = None, status: int = 200, error: Exception | None = None) -> None:
        self.data, self.status, self.error = data, status, error

    async def __aenter__(self) -> Answer:
        if self.error and not isinstance(self.error, ValueError):
            raise self.error
        return self

    async def __aexit__(self, *exc: Any) -> None:
        return None

    async def json(self, content_type: str | None = None) -> Any:
        if self.error:
            raise self.error
        return self.data


class Api:
    """Answers each URL from a queue; the last answer repeats."""

    def __init__(self) -> None:
        self.answers: dict[str, list[Answer]] = defaultdict(lambda: [Answer({})])
        self.sent: list[tuple[str, str, Any, dict[str, str]]] = []
        self.on(LOGIN_URL, Answer(LOGIN_OK))

    def on(self, url: str, *answers: Answer) -> None:
        self.answers[url] = list(answers)

    def request(self, method: str, url: str, json: Any = None, headers: Any = None) -> Answer:
        self.sent.append((method, url, json, headers or {}))
        queue = self.answers[url]
        return queue.pop(0) if len(queue) > 1 else queue[0]

    def post(self, url: str, json: Any = None) -> Answer:
        return self.request("POST", url, json)


@pytest.fixture
def api() -> Api:
    return Api()


@pytest.fixture
async def client(api, monkeypatch):
    async with aiohttp.ClientSession() as session:
        electrica = ElectricaApiClient("user@example.com", "synthetic-password", session)
        monkeypatch.setattr(electrica._session, "request", api.request)
        monkeypatch.setattr(electrica._session, "post", api.post)
        yield electrica
        await electrica.close()
        await electrica.close()  # closing twice is harmless


# ── Login ───────────────────────────────────────────────────────────────────
async def test_a_client_without_a_session_makes_its_own():
    electrica = ElectricaApiClient("u", "p")
    await electrica.close()
    assert electrica._session.closed


async def test_logs_in_once_and_sends_the_token(api, client):
    api.on(HIERARCHY_URL, Answer(TREE))
    assert await client.async_get_hierarchy() == TREE
    await client.async_get_hierarchy()
    assert client.token == "synthetic-token"
    assert [s[1] for s in api.sent].count(LOGIN_URL) == 1
    assert api.sent[0][2] == {"email": "user@example.com", "parola": "synthetic-password"}
    assert api.sent[1][3] == {"Authorization": "Bearer synthetic-token"}


async def test_the_token_is_found_one_level_down(api, client):
    api.on(LOGIN_URL, Answer({"data": {"access_token": "nested"}}))
    assert await client.async_login() == "nested"


@pytest.mark.parametrize(
    ("answer", "error", "message"),
    [
        (Answer(status=401), ElectricaAuthError, "Invalid e-mail"),
        (Answer({"error": True, "message": "Cont blocat"}), ElectricaAuthError, "Cont blocat"),
        (Answer({"error": True}), ElectricaAuthError, "Invalid e-mail"),
        (Answer({}), ElectricaAuthError, "no token"),
        (Answer([]), ElectricaAuthError, "no token"),
        (Answer(status=503), ElectricaConnectionError, "HTTP 503"),
        (Answer(error=ValueError("<html>name and address</html>")), ElectricaConnectionError, "non-JSON"),
        (Answer(error=TimeoutError()), ElectricaConnectionError, "in time"),
        (Answer(error=aiohttp.ClientPayloadError()), ElectricaConnectionError, "not be reached"),
    ],
)
async def test_login_failures(api, client, answer, error, message):
    api.on(LOGIN_URL, answer)
    with pytest.raises(error, match=message):
        await client.async_login()


# ── Requests ────────────────────────────────────────────────────────────────
async def test_an_expired_token_is_renewed_once(api, client):
    api.on(HIERARCHY_URL, Answer(status=401), Answer(TREE))
    assert await client.async_get_hierarchy() == TREE
    api.on(HIERARCHY_URL, Answer(status=401))
    with pytest.raises(ElectricaAuthError, match="rejected"):
        await client.async_get_hierarchy()


@pytest.mark.parametrize(
    "answer",
    [
        Answer(status=500),
        Answer(error=aiohttp.InvalidURL(f"{BASE_URL}/readings/{CLIENT}/{NLC}")),
        Answer(error=TimeoutError()),
        Answer(error=ValueError(f"<html>{NLC}</html>")),
    ],
)
async def test_errors_never_quote_account_numbers(api, client, answer):
    api.on(f"{BASE_URL}/readings/{CLIENT}/{NLC}", answer)
    with pytest.raises(ElectricaError) as err:
        await client.async_get_readings(CLIENT, NLC)
    assert NLC not in str(err.value) and CLIENT not in str(err.value)


async def test_a_missing_resource_is_none(api, client):
    api.on(f"{BASE_URL}/meter-list/{NLC}", Answer(status=404))
    assert await client.async_get_meter_list(NLC) is None


async def test_the_probe_asks_every_endpoint(api, client):
    api.on(HIERARCHY_URL, Answer(TREE))
    result = await client.async_probe_all(pause=0)
    assert result["points"] == [{"nlc": NLC, "client_code": CLIENT}]
    assert {key.split(":")[0] for key in result} == {
        "hierarchy", "points", "contract", "meters", "readings",
        "convention", "client", "invoices", "payments",
    }


def test_points_are_found_once_each_with_a_readable_address():
    points = ElectricaApiClient.extract_points([TREE])
    assert [(p.nlc, p.client_code) for p in points] == [(NLC, CLIENT)]
    assert points[0].address == "EXEMPLU 1, bl. A, sc. B, et. 2, ap. 3, ORAS"
    assert ElectricaApiClient.extract_points("x") == []


# ── Self-reading ────────────────────────────────────────────────────────────
@pytest.mark.parametrize(
    ("answer", "accepted"),
    [
        (Answer(status=404), False),
        (Answer({"error": True, "message": "Index invalid"}), False),
        (Answer({"status": "1", "httpCode": "500", "body": {}}), False),
        (Answer({"status": "1", "httpCode": "200", "body": {"response": {}}}), True),
        (Answer({"status": "0", "httpCode": "200"}), True),
    ],
)
async def test_a_submission_counts_only_when_electrica_confirms_it(api, client, answer, accepted):
    api.on(SET_INDEX_URL, answer)
    if accepted:
        assert await client.async_set_index(NLC, "SYNTH-METER", "1.8.0", 800) == answer.data
        assert api.sent[-1][2] == {
            "NLC": NLC,
            "to_Contor": [
                {"SerieContor": "SYNTH-METER", "to_Cadran": [{"RegisterCode": "1.8.0", "Index": "800"}]}
            ],
        }
    else:
        with pytest.raises(ElectricaError):
            await client.async_set_index(NLC, "SYNTH-METER", "1.8.0", 800)
