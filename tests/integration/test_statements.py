"""Statement, activity and counterparty endpoints over the HTTP API."""

from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest

from tests.integration.helpers import account, post, transfer

pytestmark = pytest.mark.db

T0 = datetime(2030, 1, 1, 12, tzinfo=UTC)


async def at(client: httpx.AsyncClient, src: int, dst: int, amount: int, when: datetime) -> int:
    body = {
        "from_account_id": src,
        "to_account_id": dst,
        "amount": amount,
        "currency": "USD",
        "effective_at": when.isoformat(),
    }
    r = await post(client, "/transfers", body)
    assert r.status_code == 201, r.text
    return int(r.json()["entry_id"])


@pytest.fixture
async def accounts(client: httpx.AsyncClient) -> dict[str, int]:
    world = await account(client, "world", type="equity", allow_negative=True)
    alice, bob, carol = [await account(client, n) for n in ("alice", "bob", "carol")]
    await at(client, world, alice, 1_000, T0 - timedelta(days=1))
    # Several postings share a timestamp: pages must still neither skip nor repeat.
    for i in range(7):
        await at(client, alice, bob if i % 2 else carol, 10 + i, T0)
    await at(client, bob, alice, 5, T0 + timedelta(days=1))
    return {"world": world, "alice": alice, "bob": bob, "carol": carol}


async def get(client: httpx.AsyncClient, path: str, **params: Any) -> httpx.Response:
    return await client.get(path, params={k.rstrip("_"): v for k, v in params.items()})


async def test_pages_cover_every_posting_once_newest_first(
    client: httpx.AsyncClient, accounts: dict[str, int]
) -> None:
    alice = accounts["alice"]
    seen: list[dict[str, Any]] = []
    cursor = None
    for _ in range(10):  # a cursor that doesn't advance must fail, not hang
        params: dict[str, Any] = {"limit": 3} | ({"cursor": cursor} if cursor else {})
        r = await get(client, f"/accounts/{alice}/statement", **params)
        assert r.status_code == 200, r.text
        seen += r.json()["items"]
        cursor = r.json()["next_cursor"]
        if cursor is None:
            break

    assert len(seen) == 9
    assert len({i["posting_id"] for i in seen}) == 9
    keys = [(i["effective_at"], i["posting_id"]) for i in seen]
    assert keys == sorted(keys, reverse=True)
    assert seen[0]["direction"] == "credit"  # bob paid alice last
    assert seen[-1] == seen[-1] | {"direction": "credit", "amount": 1_000}


async def test_time_bounds_filter_the_statement(
    client: httpx.AsyncClient, accounts: dict[str, int]
) -> None:
    alice = accounts["alice"]
    r = await get(
        client,
        f"/accounts/{alice}/statement",
        from_=T0.isoformat(),
        to=(T0 + timedelta(hours=1)).isoformat(),
    )
    assert r.status_code == 200
    assert [i["amount"] for i in r.json()["items"]] == [16, 15, 14, 13, 12, 11, 10]


async def test_activity_sums_per_day(client: httpx.AsyncClient, accounts: dict[str, int]) -> None:
    r = await get(client, f"/accounts/{accounts['alice']}/activity")
    assert r.status_code == 200
    days = {d["day"]: d for d in r.json()["days"]}
    assert days["2029-12-31"]["net"] == 1_000
    assert days["2030-01-01"] == {
        "day": "2030-01-01",
        "postings": 7,
        "debits": sum(range(10, 17)),
        "credits": 0,
        "net": -sum(range(10, 17)),
    }
    assert days["2030-01-02"]["net"] == 5


async def test_counterparties_exclude_funding_accounts(
    client: httpx.AsyncClient, accounts: dict[str, int]
) -> None:
    r = await get(client, f"/accounts/{accounts['alice']}/counterparties")
    assert r.status_code == 200
    got = {
        c["external_ref"]: (c["entries"], c["debits"], c["credits"])
        for c in r.json()["counterparties"]
    }
    assert got == {
        "carol": (4, 10 + 12 + 14 + 16, 0),
        "bob": (4, 11 + 13 + 15, 5),
    }


@pytest.mark.parametrize(
    ("params", "code"),
    [
        ({"cursor": "not-a-cursor"}, "invalid_cursor"),
        ({"from": "2030-01-02T00:00Z", "to": "2030-01-01T00:00Z"}, "invalid_range"),
        ({"from": "2030-01-01T00:00"}, "invalid_range"),
    ],
)
async def test_bad_parameters_are_rejected(
    client: httpx.AsyncClient, accounts: dict[str, int], params: dict[str, str], code: str
) -> None:
    r = await client.get(f"/accounts/{accounts['alice']}/statement", params=params)
    assert r.status_code == 422
    assert r.json()["error"]["code"] == code


@pytest.mark.parametrize("path", ["statement", "activity", "counterparties"])
async def test_unknown_account_is_404(client: httpx.AsyncClient, path: str) -> None:
    r = await client.get(f"/accounts/999999/{path}")
    assert r.status_code == 404


async def test_page_size_is_capped(client: httpx.AsyncClient, accounts: dict[str, int]) -> None:
    r = await client.get(f"/accounts/{accounts['alice']}/statement", params={"limit": 501})
    assert r.status_code == 422


async def test_unknown_currency_is_rejected_and_stored(client: httpx.AsyncClient) -> None:
    r = await post(
        client, "/accounts", {"external_ref": "x", "type": "liability", "currency": "XYZ"}
    )
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "unknown_currency"


async def test_transfers_still_work_after_partitioning(
    client: httpx.AsyncClient, accounts: dict[str, int]
) -> None:
    r = await transfer(client, accounts["alice"], accounts["bob"], 1)
    assert r.status_code == 201
