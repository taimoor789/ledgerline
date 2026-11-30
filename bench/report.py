"""Turn k6 summaries into per-run metrics, medians and a Markdown table."""

import statistics
from typing import Any

RETRY_REASONS = ("serialization", "deadlock", "version")


def _count(metrics: dict[str, Any], name: str) -> int:
    return int(metrics.get(name, {}).get("values", {}).get("count", 0))


def _trend(metrics: dict[str, Any], name: str, stat: str) -> float | None:
    value = metrics.get(name, {}).get("values", {}).get(stat)
    return None if value is None else round(float(value), 2)


def parse_k6(summary: dict[str, Any]) -> dict[str, Any]:
    metrics = summary["metrics"]
    duration_s = float(summary["state"]["testRunDurationMs"]) / 1000
    ok = _count(metrics, "transfers_ok")
    total = _count(metrics, "http_reqs")
    errors = _count(metrics, "transfers_503") + _count(metrics, "transfers_other")
    return {
        "duration_s": round(duration_s, 2),
        "requests": total,
        "ok": ok,
        "rejected_409": _count(metrics, "transfers_409"),
        "contention_503": _count(metrics, "transfers_503"),
        "other_errors": _count(metrics, "transfers_other"),
        "error_rate": round(errors / total, 4) if total else 0.0,
        "throughput_ok_per_s": round(ok / duration_s, 2) if duration_s else 0.0,
        "p50_ms": _trend(metrics, "latency_ok", "med"),
        "p95_ms": _trend(metrics, "latency_ok", "p(95)"),
        "p99_ms": _trend(metrics, "latency_ok", "p(99)"),
        "p99_all_ms": _trend(metrics, "http_req_duration", "p(99)"),
        "retries": {r: _count(metrics, f"retries_{r}") for r in RETRY_REASONS},
    }


def median_of_runs(runs: list[dict[str, Any]]) -> dict[str, Any]:
    """Median of each numeric field across runs (percentiles: median of per-run values)."""
    out: dict[str, Any] = {}
    for key, value in runs[0].items():
        if isinstance(value, dict):
            out[key] = median_of_runs([r[key] for r in runs])
        elif isinstance(value, int | float):
            values = [r[key] for r in runs if r[key] is not None]
            out[key] = round(statistics.median(values), 2) if values else None
    return out


def markdown_table(cells: list[dict[str, Any]]) -> str:
    header = (
        "| strategy | contention | trigger | VUs | ok/s | p50 ms | p95 ms | p99 ms "
        "| serialization retries | deadlock retries | version retries | 503s |\n"
        "|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|\n"
    )
    rows = []
    for c in cells:
        m = c["median"]
        rows.append(
            f"| {c['strategy']} | {c['contention']} | {c['trigger']} | {c['vus']} "
            f"| {m['throughput_ok_per_s']} | {m['p50_ms']} | {m['p95_ms']} | {m['p99_ms']} "
            f"| {m['retries']['serialization']} | {m['retries']['deadlock']} "
            f"| {m['retries']['version']} | {m['contention_503']} |"
        )
    return header + "\n".join(rows) + "\n"
