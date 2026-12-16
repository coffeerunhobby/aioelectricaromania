"""Client tests against canned API answers; every value is synthetic."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from aioelectricaromania import (
    ElectricaApiClient,
    ElectricaAuthError,
    ElectricaConnectionError,
    ElectricaError,
)
from aioelectricaromania.const import HIERARCHY_PATH, LOGIN_PATH, SET_INDEX_PATH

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


@dataclass
class Answer:
    """One canned answer; ``text`` is an HTML page, ``redirect`` sends the client away."""

    data: Any = None
    status: int = 200
    text: str | None = None
    delay: float = 0
    redirect: str | None = None


class Api:
    """A local server that answers each path from a queue; the last answer repeats."""

    def __init__(self) -> None:
        self.answers: dict[str, list[Answer]] = {LOGIN_PATH: [Answer(LOGIN_OK)]}
        self.sent: list[tuple[str, Any, str | None]] = []
        self.delay = 0.0

    def on(self, path: str, *answers: Answer) -> None:
        self.answers[path] = list(answers)

    def logins(self) -> int:
        return [path for path, _, _ in self.sent].count(LOGIN_PATH)

    async def handle(self, request: web.Request) -> web.StreamResponse:
        body = await request.json() if request.can_read_body else None
        self.sent.append((request.path, body, request.headers.get("Authorization")))
        queue = self.answers.get(request.path) or [Answer({})]
        answer = queue.pop(0) if len(queue) > 1 else queue[0]
        await asyncio.sleep(answer.delay or self.delay)
        if answer.redirect:
            raise web.HTTPFound(answer.redirect)
        if answer.text is not None:
            return web.Response(status=answer.status, text=answer.text, content_type="text/html")
        return web.json_response(answer.data, status=answer.status)


@pytest.fixture
async def api():
    fake = Api()
    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", fake.handle)
    server = TestServer(app)
    await server.start_server()
    fake.base_url = str(server.make_url(""))
    yield fake
    await server.close()


@pytest.fixture
async def client(api):
    async with aiohttp.ClientSession() as session:
        yield ElectricaApiClient(
            "user@example.com", "synthetic-password", session, request_timeout=0.5, base_url=api.base_url
        )


# ── Login ───────────────────────────────────────────────────────────────────
async def test_only_an_own_session_is_closed(api):
    own = ElectricaApiClient("u", "p", base_url=api.base_url)
    await own.close()  # nothing opened yet
    await own.async_login()
    await own.close()
    assert own._session is not None and own._session.closed
    async with aiohttp.ClientSession() as session:
        await ElectricaApiClient("u", "p", session).close()
        assert not session.closed


async def test_logs_in_once_and_sends_the_token(api, client):
    api.on(HIERARCHY_PATH, Answer(TREE))
    assert await client.async_get_hierarchy() == TREE
    await client.async_get_hierarchy()
    assert client.token == "synthetic-token"
    assert api.logins() == 1
    assert api.sent[0][1] == {"email": "user@example.com", "parola": "synthetic-password"}
    assert api.sent[1][2] == "Bearer synthetic-token"


async def test_the_token_is_found_one_level_down(api, client):
    api.on(LOGIN_PATH, Answer({"data": {"access_token": "nested"}}))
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
        (Answer(status=429), ElectricaConnectionError, "HTTP 429"),
        (Answer(text="<html>name and address</html>"), ElectricaConnectionError, "non-JSON"),
        (Answer(delay=2), ElectricaConnectionError, "in time"),
        (Answer(redirect=LOGIN_PATH), ElectricaConnectionError, "could not be reached"),
    ],
)
async def test_login_failures(api, client, answer, error, message):
    api.on(LOGIN_PATH, answer)
    with pytest.raises(error, match=message):
        await client.async_login()


async def test_a_message_never_carries_an_identifier(api, client):
    api.on(LOGIN_PATH, Answer({"error": True, "message": f"user@example.com necunoscut, NLC {NLC}, cod 12"}))
    with pytest.raises(ElectricaAuthError) as err:
        await client.async_login()
    assert str(err.value) == "… necunoscut, NLC …, cod 12"


# ── Requests ────────────────────────────────────────────────────────────────
async def test_an_expired_token_is_renewed_once(api, client):
    api.on(HIERARCHY_PATH, Answer(status=401), Answer(TREE))
    assert await client.async_get_hierarchy() == TREE
    api.on(HIERARCHY_PATH, Answer(status=401))
    with pytest.raises(ElectricaAuthError, match="rejected"):
        await client.async_get_hierarchy()


@pytest.mark.parametrize(
    "answer",
    [
        Answer(status=500),
        Answer(redirect=f"/readings/{CLIENT}/{NLC}"),
        Answer(delay=2),
        Answer(text=f"<html>{NLC}</html>"),
    ],
)
async def test_errors_never_quote_account_numbers(api, client, answer):
    api.on(f"/readings/{CLIENT}/{NLC}", answer)
    with pytest.raises(ElectricaError) as err:
        await client.async_get_readings(CLIENT, NLC)
    assert NLC not in str(err.value) and CLIENT not in str(err.value)


async def test_a_missing_resource_is_none(api, client):
    api.on(f"/meter-list/{NLC}", Answer(status=404))
    assert await client.async_get_meter_list(NLC) is None


def wrap(payload: Any) -> Any:
    return {"status": "0", "httpCode": "200", "body": {"response": payload}}


async def test_a_point_is_fetched_at_once_over_one_login(api, client):
    api.on(f"/contract-nlc-details/{NLC}", Answer(wrap({"ContractStatus": "activ"})))
    meter = {"PACIndicator": "X", "StartDatePAC": "2026-07-25", "to_Contor": [{"SerieContor": "SYNTH"}]}
    api.on(f"/meter-list/{NLC}", Answer(wrap(meter)))
    api.on(f"/readings/{CLIENT}/{NLC}", Answer(wrap([{"ReadingDate": "2026-04-28", "Index": "663"}])))
    api.on(f"/consumtion-convention/{NLC}", Answer(wrap([{"Month": "01", "Quantity": "6"}])))
    (found,) = client.extract_points(TREE)
    api.delay = 0.1
    start = asyncio.get_running_loop().time()
    point = await client.async_get_point(found, TREE)
    assert asyncio.get_running_loop().time() - start < 0.4  # 0.5 one after another
    assert api.logins() == 1
    assert (point.nlc, point.meter_serial, point.pac_available) == (NLC, "SYNTH", True)
    assert point.latest_reading.index == 663.0 and point.convention == {1: 6.0}
    assert point.contract == {"ContractStatus": "activ"} and point.address == found.address


async def test_parallel_requests_share_a_renewal_and_fail_as_themselves(api, client):
    (found,) = client.extract_points(TREE)
    await client.async_login()
    paths = [f"/contract-nlc-details/{NLC}", f"/meter-list/{NLC}", f"/readings/{CLIENT}/{NLC}"]
    for path in paths:
        api.on(path, Answer(status=401), Answer(wrap({})))
    api.delay = 0.05
    await client.async_get_point(found, TREE)
    assert api.logins() == 2

    api.on(paths[0], Answer(status=500))
    with pytest.raises(ElectricaError, match="HTTP 500"):
        await client.async_get_point(found, TREE)


async def test_the_probe_asks_every_endpoint(api, client):
    api.on(HIERARCHY_PATH, Answer(TREE))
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
        (Answer({"body": {"errorMessage": "Exista citire"}}, status=400), False),
        (Answer({"status": "1", "httpCode": "200", "body": {"response": {}}}), True),
        (Answer({"status": "0", "httpCode": "200"}), True),
    ],
)
async def test_a_submission_counts_only_when_electrica_confirms_it(api, client, answer, accepted):
    api.on(SET_INDEX_PATH, answer)
    if accepted:
        assert await client.async_set_index(NLC, "SYNTH-METER", "1.8.0", 800) == answer.data
        assert api.sent[-1][1] == {
            "NLC": NLC,
            "to_Contor": [
                {"SerieContor": "SYNTH-METER", "to_Cadran": [{"RegisterCode": "1.8.0", "Index": "800"}]}
            ],
        }
    else:
        with pytest.raises(ElectricaError) as err:
            await client.async_set_index(NLC, "SYNTH-METER", "1.8.0", 800)
        if answer.status == 400:
            assert str(err.value) == "Exista citire"
