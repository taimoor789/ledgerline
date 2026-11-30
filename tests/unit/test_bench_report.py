from typing import Any

from bench.report import markdown_table, median_of_runs, parse_k6


def summary(ok: int, total: int, duration_ms: float, p95: float, serialization: int = 0) -> Any:
    return {
        "state": {"testRunDurationMs": duration_ms},
        "metrics": {
            "transfers_ok": {"values": {"count": ok}},
            "transfers_503": {"values": {"count": total - ok}},
            "http_reqs": {"values": {"count": total}},
            "latency_ok": {"values": {"med": 2.0, "p(95)": p95, "p(99)": p95 * 2}},
            "http_req_duration": {"values": {"p(99)": p95 * 3}},
            "retries_serialization": {"values": {"count": serialization}},
        },
    }


def test_parse_k6() -> None:
    m = parse_k6(summary(ok=900, total=1000, duration_ms=30_000, p95=4.256, serialization=7))
    assert m["throughput_ok_per_s"] == 30.0
    assert m["error_rate"] == 0.1
    assert m["contention_503"] == 100
    assert m["p95_ms"] == 4.26
    assert m["retries"] == {"serialization": 7, "deadlock": 0, "version": 0}
    assert m["other_errors"] == 0


def test_parse_k6_handles_missing_metrics() -> None:
    m = parse_k6({"state": {"testRunDurationMs": 1000}, "metrics": {}})
    assert m["throughput_ok_per_s"] == 0.0
    assert m["error_rate"] == 0.0
    assert m["p95_ms"] is None


def test_median_of_runs_is_per_field_and_nested() -> None:
    runs = [parse_k6(summary(ok, 1000, 10_000, p95)) for ok, p95 in [(100, 9), (300, 1), (200, 5)]]
    med = median_of_runs(runs)
    assert med["throughput_ok_per_s"] == 20.0
    assert med["p95_ms"] == 5.0
    assert med["retries"]["serialization"] == 0


def test_markdown_table_has_a_row_per_cell() -> None:
    m = median_of_runs([parse_k6(summary(10, 10, 1000, 3))])
    cells = [
        {"strategy": s, "contention": "hot", "trigger": "on", "vus": 4, "median": m}
        for s in ("locking", "optimistic")
    ]
    table = markdown_table(cells).splitlines()
    assert len(table) == 4
    assert table[2].startswith("| locking | hot | on | 4 | 10.0 |")
