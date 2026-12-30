"""The demo bank: practice customers on the real ledger, one visitor sealed off from another."""

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import asyncpg
import httpx
import pytest

from ledgerline.agent.ratelimit import Rates
from ledgerline.api.app import create_app
from ledgerline.api.routes import bank as routes
from ledgerline.bank import practice
from ledgerline.bank.starter import starter
from ledgerline.config import Settings
from ledgerline.ledger.concurrency import Strategy
from ledgerline.ledger.consistency import find_violations

pytestmark = pytest.mark.db


@pytest.fixture
async def site(
    pool: asyncpg.Pool, clean: None, strategy: Strategy
) -> AsyncIterator[httpx.AsyncClient]:
    settings = Settings(
        database_url="unused", public_demo=True, transfer_strategy=strategy, max_attempts=100
    )
    app = create_app(settings, pool, practice=pool)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        yield c


class Visitor:
    def __init__(self, site: httpx.AsyncClient, opened: dict[str, Any]) -> None:
        self.site, self.opened = site, opened
        self.headers = {"X-Visitor": opened["token"]}
        self.sent = 0

    async def post(self, path: str, body: Any = None, key: str | None = None) -> httpx.Response:
        self.sent += 1
        headers = {**self.headers, "Idempotency-Key": key or f"k{self.sent}"}
        return await self.site.post(f"/bank/{path}", json=body or {}, headers=headers)

    async def state(self) -> dict[str, Any]:
        r = await self.site.get("/bank", headers=self.headers)
        assert r.status_code == 200
        got: dict[str, Any] = r.json()
        return got

    async def account(self, name: str, kind: str = "checking") -> dict[str, Any]:
        customer = next(c for c in (await self.state())["customers"] if c["name"] == name)
        found: dict[str, Any] = next(a for a in customer["accounts"] if a["kind"] == kind)
        return found

    async def pay(
        self, source: int, target: int, amount: int, key: str | None = None
    ) -> httpx.Response:
        body = {"from_account_id": source, "to_account_id": target, "amount": amount}
        return await self.post("payments", body, key)

    async def payments(self, customer: int, **query: Any) -> dict[str, Any]:
        r = await self.site.get(
            f"/bank/customers/{customer}/payments", params=query, headers=self.headers
        )
        assert r.status_code == 200, r.text
        got: dict[str, Any] = r.json()
        return got


async def arrive(site: httpx.AsyncClient) -> Visitor:
    r = await site.post("/bank/visitors")
    assert r.status_code == 201, r.text
    return Visitor(site, r.json())


async def test_a_new_bank_has_customers_with_a_history(
    site: httpx.AsyncClient, pool: asyncpg.Pool
) -> None:
    v = await arrive(site)
    maya, tomas, north = v.opened["customers"]
    assert [c["name"] for c in (maya, tomas, north)] == [n for _, n, _ in practice.CUSTOMERS]
    assert [a["balance"] for c in (maya, tomas, north) for a in c["accounts"]] == list(
        practice.BALANCES.values()
    )
    assert {p["name"] for p in v.opened["payees"]} == {
        name for name, payable in practice.OUTSIDE.values() if payable
    }
    listed = (await v.payments(maya["id"]))["items"]
    assert listed[0]["name"] == "Corner Bakery"
    assert listed[0]["balance"] == practice.BALANCES["maya"]
    assert min(p["balance"] for p in listed) >= 0
    savings = next(p for p in listed if p["note"] == "Monthly saving" and p["amount"] < 0)
    assert savings["name"] == "Savings"
    async with pool.acquire() as conn:
        assert await find_violations(conn) == {}


async def test_paying_another_customer_moves_real_money_once(
    site: httpx.AsyncClient, pool: asyncpg.Pool
) -> None:
    v = await arrive(site)
    north, maya = await v.account("Northgate Cycles"), await v.account("Maya Okafor")
    twice = await asyncio.gather(*(v.pay(north["id"], maya["id"], 2_000, "one") for _ in range(5)))
    assert [r.status_code for r in twice] == [201] * 5
    assert len({r.json()["entry_id"] for r in twice}) == 1
    assert (await v.account("Maya Okafor"))["balance"] == maya["balance"] + 2_000
    assert (await v.account("Northgate Cycles"))["balance"] == north["balance"] - 2_000
    too_much = await v.pay(maya["id"], north["id"], maya["balance"] + 2_001)
    assert too_much.status_code == 409
    assert too_much.json()["error"]["code"] == "insufficient_funds"
    async with pool.acquire() as conn:
        assert await find_violations(conn) == {}


async def test_adding_a_customer_then_savings(site: httpx.AsyncClient) -> None:
    v = await arrive(site)
    r = await v.post("customers", {"name": "  Zoë & <b>Co</b> ", "kind": "business"})
    assert r.status_code == 201
    customer = r.json()["customer_id"]
    checking = await v.account("Zoë & <b>Co</b>")
    assert (checking["label"], checking["balance"]) == ("Business checking", practice.WELCOME)
    assert (await v.post(f"customers/{customer}/savings")).status_code == 201
    savings = await v.account("Zoë & <b>Co</b>", "savings")
    assert savings["balance"] == 0
    again = await v.post(f"customers/{customer}/savings")
    assert again.json()["error"]["code"] == "savings_exists"
    assert (await v.pay(checking["id"], savings["id"], 100)).status_code == 201
    names = [p["name"] for p in (await v.payments(customer))["items"]]
    assert sorted(names) == ["Business checking", "Ledgerline", "Savings"]


async def test_removing_and_restoring(site: httpx.AsyncClient) -> None:
    v = await arrive(site)
    maya, north = await v.account("Maya Okafor"), await v.account("Northgate Cycles")
    customer = v.opened["customers"][0]["id"]
    left = (await v.post(f"customers/{customer}/remove")).json()["customers"]
    assert [c["name"] for c in left] == ["Tomás Reyes", "Northgate Cycles"]
    assert (await v.post(f"customers/{customer}/remove")).status_code == 404
    for source, target in ((maya, north), (north, maya)):
        assert (await v.pay(source["id"], target["id"], 1)).status_code == 404
    assert (await v.post(f"customers/{customer}/savings")).status_code == 404
    assert (await v.payments(customer))["items"] == []
    back = (await v.post(f"customers/{customer}/restore")).json()["customers"]
    assert back[0]["accounts"][0]["balance"] == maya["balance"]


async def test_visitors_cannot_touch_each_other(site: httpx.AsyncClient) -> None:
    a, b = await arrive(site), await arrive(site)
    mine, theirs = await a.account("Maya Okafor"), await b.account("Maya Okafor")
    customer = a.opened["customers"][0]["id"]
    assert (await b.pay(mine["id"], theirs["id"], 1)).status_code == 404
    assert (await b.pay(theirs["id"], mine["id"], 1)).status_code == 404
    for change in ("remove", "restore", "savings"):
        assert (await b.post(f"customers/{customer}/{change}")).status_code == 404
    assert (await b.payments(customer))["items"] == []
    own = b.opened["customers"][0]["id"]
    assert (await b.payments(own, account_id=mine["id"]))["items"] == []
    # The same key from two visitors is two payments.
    assert (await a.pay(mine["id"], a.opened["payees"][0]["id"], 5, "same")).status_code == 201
    assert (await b.pay(theirs["id"], b.opened["payees"][0]["id"], 7, "same")).status_code == 201
    assert (await a.account("Maya Okafor"))["balance"] == mine["balance"] - 5


async def test_only_listed_outside_accounts_can_be_paid(
    site: httpx.AsyncClient, pool: asyncpg.Pool
) -> None:
    v = await arrive(site)
    maya = await v.account("Maya Okafor")
    hidden = await pool.fetchval(
        "SELECT account_id FROM bank.outside_accounts WHERE key = 'studio'"
    )
    assert (await v.pay(maya["id"], hidden, 1)).status_code == 404
    assert (await v.pay(hidden, maya["id"], 1)).status_code == 404


@pytest.mark.parametrize("token", [None, "wrong", "x" * 101])
async def test_a_wrong_token_gets_nothing(site: httpx.AsyncClient, token: str | None) -> None:
    headers = {"X-Visitor": token} if token else {}
    for r in (
        await site.get("/bank", headers=headers),
        await site.get("/bank/customers/1/payments", headers=headers),
        await site.post("/bank/customers/1/remove", headers=headers),
        await site.post("/bank/customers", json={"name": "A", "kind": "personal"}, headers=headers),
    ):
        assert r.status_code == (422 if token and len(token) > 100 else 401)


async def test_payments_a_day(site: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(practice, "MAX_PAYMENTS_A_DAY", 3)
    v = await arrive(site)
    maya, north = await v.account("Maya Okafor"), await v.account("Northgate Cycles")
    # A refused payment doesn't use up the day.
    assert (await v.pay(maya["id"], north["id"], 10**9)).status_code == 409
    got = await asyncio.gather(*(v.pay(maya["id"], north["id"], 1, f"p{i}") for i in range(6)))
    assert sorted(r.status_code for r in got) == [201] * 3 + [429] * 3
    over = next(r for r in got if r.status_code == 429)
    assert 0 < int(over.headers["Retry-After"]) <= 86_401
    # Asking again about one that went through still answers.
    done = next(i for i, r in enumerate(got) if r.status_code == 201)
    assert (await v.pay(maya["id"], north["id"], 1, f"p{done}")).status_code == 201
    assert (await v.account("Maya Okafor"))["balance"] == maya["balance"] - 3


async def test_six_customers_at_once(site: httpx.AsyncClient) -> None:
    v = await arrive(site)
    got = await asyncio.gather(
        *(v.post("customers", {"name": f"C{i}", "kind": "personal"}, f"c{i}") for i in range(5))
    )
    assert sorted(r.status_code for r in got) == [201] * 3 + [409] * 2
    first = v.opened["customers"][0]["id"]
    await v.post(f"customers/{first}/remove")
    assert (await v.post("customers", {"name": "New", "kind": "personal"})).status_code == 201
    assert (await v.post(f"customers/{first}/restore")).status_code == 409


async def test_customers_ever(site: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(practice, "MAX_CUSTOMERS_EVER", 3)
    v = await arrive(site)
    await v.post(f"customers/{v.opened['customers'][0]['id']}/remove")
    r = await v.post("customers", {"name": "One more", "kind": "personal"})
    assert r.json()["error"]["code"] == "limit_reached"


@pytest.mark.parametrize(
    "body",
    [
        {"name": "", "kind": "personal"},
        {"name": "   ", "kind": "personal"},
        {"name": "x" * 41, "kind": "personal"},
        {"name": "a\x00b", "kind": "personal"},
        {"name": "A", "kind": "staff"},
    ],
)
async def test_bad_customers(site: httpx.AsyncClient, body: dict[str, str]) -> None:
    assert (await (await arrive(site)).post("customers", body)).status_code == 422


async def test_finding_payments(site: httpx.AsyncClient) -> None:
    v = await arrive(site)
    maya = v.opened["customers"][0]
    everything = (await v.payments(maya["id"], limit=100))["items"]
    pages, cursor = [], None
    while True:
        page = await v.payments(maya["id"], limit=4, **({"cursor": cursor} if cursor else {}))
        pages += page["items"]
        if not (cursor := page["next_cursor"]):
            break
    assert pages == everything
    rent = (await v.payments(maya["id"], search="RENT"))["items"]
    assert [p["name"] for p in rent] == ["Riverside Lettings"]
    assert (await v.payments(maya["id"], search="100%"))["items"] == []
    money_in = (await v.payments(maya["id"], direction="in"))["items"]
    assert money_in == [p for p in everything if p["amount"] > 0]
    one = maya["accounts"][1]["id"]
    only = (await v.payments(maya["id"], account_id=one))["items"]
    assert only == [p for p in everything if p["account_id"] == one]


async def test_decisions_are_kept_per_visitor(
    site: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    a, b = await arrive(site), await arrive(site)
    for choice in ("escalated", "fine"):
        r = await a.post("decisions", {"account_id": 7, "decision": choice})
        assert r.json()["decisions"] == {"7": choice}
    assert (await a.state())["decisions"] == {"7": "fine"}
    assert (await b.state())["decisions"] == {}
    monkeypatch.setattr(practice, "MAX_DECISIONS", 1)
    assert (await a.post("decisions", {"account_id": 7, "decision": "new"})).status_code == 200
    assert (await a.post("decisions", {"account_id": 8, "decision": "new"})).status_code == 409


async def test_a_full_demo_still_reads(
    pool: asyncpg.Pool, clean: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = create_app(Settings(database_url="unused", public_demo=True), pool, practice=pool)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        v = await arrive(c)
        maya, north = await v.account("Maya Okafor"), await v.account("Northgate Cycles")
        app.state.practice_max_mb, app.state.practice_checked = 0, float("-inf")
        for r in (await v.pay(maya["id"], north["id"], 1), await c.post("/bank/visitors")):
            assert (r.status_code, r.json()["error"]["code"]) == (503, "bank_full")
        assert (await v.state())["customers"]
        app.state.practice = None
        assert (await c.get("/bank")).json()["error"]["code"] == "bank_unavailable"


async def test_opening_and_changing_are_rate_limited(
    site: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(routes, "NEW_BANKS", Rates(visitor_per_minute=1))
    monkeypatch.setattr(routes, "CHANGES", Rates(visitor_per_minute=2))
    v = await arrive(site)
    assert (await site.post("/bank/visitors")).status_code == 429
    body = {"account_id": 7, "decision": "fine"}
    assert [(await v.post("decisions", body)).status_code for _ in range(3)] == [200, 200, 429]


async def test_many_visitors_arrive_and_pay_at_once(
    site: httpx.AsyncClient, pool: asyncpg.Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(routes, "NEW_BANKS", Rates(1000, 1000, 1000))
    first = await arrive(site)
    maya, rent = await first.account("Maya Okafor"), first.opened["payees"][-1]["id"]
    async with asyncio.timeout(30):
        done = await asyncio.gather(
            *(arrive(site) for _ in range(6)),
            *(first.pay(maya["id"], rent, 1, f"r{i}") for i in range(10)),
        )
    assert all(r.status_code == 201 for r in done if isinstance(r, httpx.Response))
    async with pool.acquire() as conn:
        assert await find_violations(conn) == {}


async def test_the_agent_cannot_see_the_bank_schema(agent_pool: asyncpg.Pool) -> None:
    for table in ("holders", "customers", "visitors"):
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await agent_pool.fetch(f"SELECT * FROM bank.{table}")


async def test_the_site_shows_the_same_bank_before_the_real_one_opens(
    site: httpx.AsyncClient,
) -> None:
    today = datetime.now(UTC).date()
    visitor = await arrive(site)
    real, shown = visitor.opened, starter()

    def bank(b: dict[str, Any]) -> Any:
        return (
            [
                (
                    c["name"],
                    c["kind"],
                    [(a["kind"], a["label"], a["balance"]) for a in c["accounts"]],
                )
                for c in b["customers"]
            ],
            [p["name"] for p in b["payees"]],
            b["decisions"],
            b["max_customers"],
            b["hold_from"],
            b["holds"],
        )

    assert bank(real) == bank(shown["bank"])
    for mine, theirs in zip(shown["bank"]["customers"], real["customers"], strict=True):
        ids = {a["id"]: b["id"] for a, b in zip(mine["accounts"], theirs["accounts"], strict=True)}
        expected = [
            (
                ids[p["account_id"]],
                f"{today - timedelta(days=p['days_ago'])}T{p['time']}:00+00:00",
                p["name"],
                p["note"],
                p["amount"],
                p["balance"],
            )
            for p in shown["payments"]
            if p["account_id"] in ids
        ]
        got = await visitor.payments(theirs["id"], limit=100)
        fields = ("account_id", "at", "name", "note", "amount", "balance")
        assert [tuple(p[f] for f in fields) for p in got["items"]] == expected


async def held(v: Visitor, amount: int = 250_000) -> tuple[dict[str, Any], int]:
    north, tomas = await v.account("Northgate Cycles"), await v.account("Tomás Reyes")
    r = await v.pay(north["id"], tomas["id"], amount, "big")
    assert (r.status_code, r.json()["held"]) == (201, True)
    return north, (await v.state())["holds"][0]["id"]


@pytest.mark.parametrize("decision", ["approve", "block"])
async def test_a_large_payment_waits_for_staff(
    site: httpx.AsyncClient, pool: asyncpg.Pool, decision: str
) -> None:
    v = await arrive(site)
    tomas = await v.account("Tomás Reyes")
    north, hold = await held(v)
    # A retry of the same payment can't hold it twice.
    assert (await v.pay(north["id"], tomas["id"], 250_000, "big")).status_code == 201
    state = await v.state()
    assert len(state["holds"]) == 1
    shown = state["holds"][0]
    assert (shown["from_name"], shown["to_name"], shown["status"]) == (
        "Northgate Cycles",
        "Tomás Reyes",
        "held",
    )
    # From the starting history: a shop rent of $4,200.00, and one payment of wages to Tomás.
    assert (shown["largest_before"], shown["paid_before"]) == (420_000, 1)
    assert (await v.account("Northgate Cycles"))["balance"] == north["balance"] - 250_000
    assert (await v.account("Tomás Reyes"))["balance"] == tomas["balance"]

    r = await v.post(f"holds/{hold}", {"decision": decision})
    assert r.status_code == 200
    approved = decision == "approve"
    assert r.json()["holds"][0]["status"] == ("approved" if approved else "blocked")
    sent, got = (250_000, 250_000) if approved else (0, 0)
    assert (await v.account("Northgate Cycles"))["balance"] == north["balance"] - sent
    assert (await v.account("Tomás Reyes"))["balance"] == tomas["balance"] + got

    ids = {c["name"]: c["id"] for c in v.opened["customers"]}
    theirs = [
        (p["name"], p["amount"], p["hold"])
        for p in (await v.payments(ids["Northgate Cycles"]))["items"][: 1 if approved else 2]
    ]
    if approved:
        assert theirs == [("Tomás Reyes", -250_000, "approved")]
        first = (await v.payments(ids["Tomás Reyes"]))["items"][0]
        assert (first["name"], first["amount"], first["hold"]) == (
            "Northgate Cycles",
            250_000,
            None,
        )
    else:
        assert theirs == [
            ("Tomás Reyes", 250_000, "returned"),
            ("Tomás Reyes", -250_000, "blocked"),
        ]
    # Deciding the same again is harmless; changing your mind is too late.
    assert (await v.post(f"holds/{hold}", {"decision": decision})).status_code == 200
    other = "block" if approved else "approve"
    late = await v.post(f"holds/{hold}", {"decision": other})
    assert (late.status_code, late.json()["error"]["code"]) == (409, "hold_decided")
    async with pool.acquire() as conn:
        assert await find_violations(conn) == {}
        assert await conn.fetchval(HELD_BALANCE) == 0


HELD_BALANCE = """
SELECT b.balance FROM ledger.account_balances b
JOIN bank.outside_accounts o USING (account_id) WHERE o.key = 'held'
"""


async def test_approving_and_blocking_at_once_moves_the_money_once(
    site: httpx.AsyncClient, pool: asyncpg.Pool
) -> None:
    v = await arrive(site)
    tomas = await v.account("Tomás Reyes")
    north, hold = await held(v)
    async with asyncio.timeout(30):
        got = await asyncio.gather(
            *(v.post(f"holds/{hold}", {"decision": d}) for d in ("approve", "block") * 5)
        )
    assert sorted(r.status_code for r in got) == [200] * 5 + [409] * 5
    ends = (
        (await v.account("Northgate Cycles"))["balance"],
        (await v.account("Tomás Reyes"))["balance"],
    )
    assert ends in (
        (north["balance"] - 250_000, tomas["balance"] + 250_000),
        (north["balance"], tomas["balance"]),
    )
    async with pool.acquire() as conn:
        assert await find_violations(conn) == {}
        assert await conn.fetchval(HELD_BALANCE) == 0


async def test_what_is_held(site: httpx.AsyncClient) -> None:
    v = await arrive(site)
    checking, savings = await v.account("Maya Okafor"), await v.account("Maya Okafor", "savings")
    rent = v.opened["payees"][-1]["id"]
    limit = v.opened["hold_from"]
    for source, target, amount, wait in (
        (savings["id"], checking["id"], limit, False),  # their own money
        (checking["id"], rent, limit - 1, False),
        (checking["id"], rent, limit, True),
    ):
        r = await v.pay(source, target, amount)
        assert (r.status_code, r.json()["held"]) == (201, wait)
    # The held money is gone from the account, so it can't be spent again.
    left = (await v.account("Maya Okafor"))["balance"]
    assert left == checking["balance"] - limit + 1
    assert (await v.pay(checking["id"], rent, left + 1)).status_code == 409


async def test_only_your_own_held_payments(site: httpx.AsyncClient) -> None:
    a, b = await arrive(site), await arrive(site)
    _, hold = await held(a)
    assert (await b.post(f"holds/{hold}", {"decision": "approve"})).status_code == 404
    assert (await b.state())["holds"] == []
    assert (await a.post(f"holds/{hold}", {"decision": "maybe"})).status_code == 422
    assert (await a.state())["holds"][0]["status"] == "held"
