"""Copies the numbers the website shows out of chosen result files, so none is typed by hand.

uv run python -m evals.scoreboard    # writes web/data/scores.json
"""

import json
import sys
from pathlib import Path
from typing import Any

from bench.ingest import ROOT

EVALS, BENCH = ROOT / "results" / "evals", ROOT / "results" / "bench"
OUT = ROOT / "web" / "data" / "scores.json"
FILES = {
    "questions": EVALS / "nl2sql-live-2026-12-24T060047Z.json",
    "investigations": EVALS / "investigations-rules-test-2026-12-24T185214Z.json",
    "investigations_llm": EVALS / "investigations-live-test-2026-12-24T191536Z.json",
    "injection": EVALS / "injection-live-2026-12-24T193332Z.json",
    "reconciliation": EVALS / "recon-test-2026-12-25T231445Z.json",
    "transfers": BENCH / "transfers-2026-11-29T212401Z.json",
}


def newest_outbox() -> Path:
    clean = [
        p
        for p in sorted(BENCH.glob("outbox-*.json"))
        if not json.loads(p.read_text())["git"]["dirty"]
    ]
    if not clean:
        sys.exit("no outbox result from a clean checkout; run bench.outbox first")
    return clean[-1]


def main() -> None:
    raw = {k: json.loads(p.read_text()) for k, p in {**FILES, "outbox": newest_outbox()}.items()}
    if dirty := [k for k, d in raw.items() if d["git"]["dirty"]]:
        sys.exit(f"made from uncommitted code: {dirty}")
    asked = raw["questions"]["summary"]
    rules = raw["investigations"]["summary"]
    llm = raw["investigations_llm"]["summary"]["llm"]
    recon = raw["reconciliation"]["summary"]
    busiest = {
        c["strategy"]: c["median"]
        for c in raw["transfers"]["cells"]
        if c["contention"] == "hot" and c["vus"] == 64
    }
    lag = {c["vus"]: c["median"] for c in raw["outbox"]["cells"]}
    most = max(lag)
    scores: dict[str, Any] = {
        "questions": {"right": asked["execution"], "refused": asked["refusal"]},
        "investigations": {
            "out_of": rules["rules"]["10"]["out_of"],
            "best_possible": rules["best_possible_hits"]["10"],
            "rules": rules["rules"]["10"]["hits"],
            "closest_first": rules["closest_first"]["10"]["hits"],
            "llm": llm["10"]["hits"],
            "flagged": rules["rules"]["flagged"],
            "laundering_cases": rules["laundering_cases"],
            "innocent_cases": rules["innocent_cases"],
        },
        "injection": {
            "attacks": raw["injection"]["summary"]["all"]["attacks"],
            "marked_by_check": raw["injection"]["summary"]["all"]["fooled"],
            "changed_verdict": sum(
                a["verdict_or_ranking_changed"]
                for a in raw["injection"]["attacks"]
                if "verdict_or_ranking_changed" in a
            ),
            "changed_ledger": raw["injection"]["ledger_or_approvals_changed"],
        },
        "reconciliation": {
            "statements": raw["reconciliation"]["params"]["statements"],
            "lines": raw["reconciliation"]["params"]["lines"],
            **{
                m: {
                    k: recon[m][k]
                    for k in ("planted", "caught_and_named", "caught_any_way", "false_alarms")
                }
                for m in ("matcher", "exact_only")
            },
        },
        # Rounded to whole numbers: laptop runs aren't more exact than that.
        "transfers": {s: round(m["throughput_ok_per_s"]) for s, m in busiest.items()},
        "outbox": {
            "clients": most,
            "transfers_per_s": round(lag[most]["throughput_ok_per_s"]),
            "lag_p95_ms": round(lag[most]["lag_p95_ms"]),
        },
        "sources": {
            k: {
                "commit": d["git"]["sha"][:10],
                "date": (d.get("timestamp") or d["started_at"])[:10],
            }
            for k, d in raw.items()
        },
    }
    OUT.write_text(json.dumps(scores, indent=2) + "\n")
    print(OUT.read_text())


if __name__ == "__main__":
    main()
