import base64
from datetime import UTC, datetime, timedelta, timezone

import pytest
from hypothesis import given
from hypothesis import strategies as st

from ledgerline.ledger.errors import RequestError
from ledgerline.ledger.queries import decode_cursor, encode_cursor


@given(
    when=st.datetimes(timezones=st.sampled_from([UTC, timezone(timedelta(hours=-5))])),
    posting_id=st.integers(1, 2**63 - 1),
)
def test_cursor_round_trips(when: datetime, posting_id: int) -> None:
    assert decode_cursor(encode_cursor(when, posting_id)) == (when, posting_id)


def b64(s: str) -> str:
    return base64.urlsafe_b64encode(s.encode()).decode()


@pytest.mark.parametrize(
    "cursor",
    ["", "!!!", b64("2030-01-01T00:00:00|1|2"), b64("2030-01-01T00:00:00|1"), b64("x|1"),
     b64("2030-01-01T00:00:00+00:00|one"), "/w=="],
)  # fmt: skip
def test_bad_cursors_are_rejected(cursor: str) -> None:
    with pytest.raises(RequestError) as e:
        decode_cursor(cursor)
    assert (e.value.status, e.value.code) == (422, "invalid_cursor")
