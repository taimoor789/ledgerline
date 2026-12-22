"""Everything a result file needs to say where its numbers came from."""

import json
import platform
import subprocess
from datetime import UTC, datetime
from typing import Any

import asyncpg

PG_SETTINGS = (
    "server_version",
    "max_connections",
    "shared_buffers",
    "work_mem",
    "max_wal_size",
    "max_parallel_workers_per_gather",
    "synchronous_commit",
    "deadlock_timeout",
    "default_transaction_isolation",
)


def _run(*cmd: str) -> str:
    return subprocess.run(cmd, capture_output=True, text=True, check=True).stdout.strip()  # noqa: S603


def git() -> dict[str, Any]:
    return {
        "sha": _run("git", "rev-parse", "HEAD"),
        "branch": _run("git", "rev-parse", "--abbrev-ref", "HEAD"),
        "dirty": bool(_run("git", "status", "--porcelain")),
    }


def machine() -> dict[str, Any]:
    info: dict[str, Any] = {"os": platform.platform(), "python": platform.python_version()}
    if platform.system() == "Darwin":
        info["cpu"] = _run("sysctl", "-n", "machdep.cpu.brand_string")
        info["cores"] = int(_run("sysctl", "-n", "hw.ncpu"))
        info["memory_bytes"] = int(_run("sysctl", "-n", "hw.memsize"))
        # Battery power can throttle the CPU; numbers from different sources don't compare.
        info["power_source"] = _run("pmset", "-g", "batt").splitlines()[0]
    docker = json.loads(_run("docker", "info", "--format", "{{json .}}"))
    info["docker"] = {
        "server_version": docker.get("ServerVersion"),
        "vm_cpus": docker.get("NCPU"),
        "vm_memory_bytes": docker.get("MemTotal"),
    }
    return info


def compose_limits() -> dict[str, Any]:
    config = json.loads(
        _run(
            "docker",
            "compose",
            "--profile",
            "api",
            "--profile",
            "bench",
            "config",
            "--format",
            "json",
        )
    )
    return {
        name: {"cpus": svc.get("cpus"), "image": svc.get("image")}
        for name, svc in config["services"].items()
    }


async def postgres(conn: asyncpg.Connection) -> dict[str, str]:
    rows = await conn.fetch(
        "SELECT name, setting, unit FROM pg_settings WHERE name = ANY($1::text[])",
        list(PG_SETTINGS),
    )
    return {r["name"]: f"{r['setting']}{r['unit'] or ''}" for r in rows}


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")
