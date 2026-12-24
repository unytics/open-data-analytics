"""What the process of the server does to itself at start, beyond the sandbox of each DuckDB connection (engine.py).

The DuckDB of `query` runs SQL written by anyone who reaches the connector. Each connection is closed to the machine
(`Engine._connection`: no file but the ones the server downloaded, `enable_external_access=false`, no extension, the
configuration locked; tests/test_sandbox.py). Two things are left to the process:

- **Memory.** `memory_limit` bounds DuckDB's buffer manager only: a string or a list built by one expression
  (`repeat('x', 1500000000)`) is allocated outside of it, and a few such queries at once would exhaust the instance,
  which Cloud Run then kills with every request in flight. `limit_memory` caps the writable memory of the process
  (RLIMIT_DATA): an allocation past it fails, DuckDB answers "Out of Memory Error" to that query, and the server goes on.
  Set from ODA_PROCESS_MEMORY (deploy-mcp.yml: below the memory of the instance); none when unset (locally, tests).
  It needs a Linux kernel: Cloud Run gen2 (deploy-mcp.yml); gen1 (gVisor) does not count mmap in RLIMIT_DATA.
- **Secrets in the environment.** The GitHub token, the Turnstile secret and the origin secret come from Secret Manager
  as environment variables, read once into Settings. `forget_secrets` removes them from the environment afterwards, so
  that nothing started later (a function or an extension of a future DuckDB, a library, a child process) can read them
  there. (/proc/self/environ keeps the environment the process started with; DuckDB cannot read any file of the
  machine, /proc included.)
"""

from __future__ import annotations

import logging
import os
import resource

log = logging.getLogger(__name__)

SECRET_VARIABLES = ("GITHUB_TOKEN_ODA", "TURNSTILE_SECRET", "ORIGIN_AUTH")
UNITS = {"KB": 10**3, "MB": 10**6, "GB": 10**9, "KIB": 2**10, "MIB": 2**20, "GIB": 2**30}


def parse_bytes(text: str) -> int:
    value = text.strip().upper().replace(" ", "")
    for unit in sorted(UNITS, key=len, reverse=True):
        if value.endswith(unit):
            return int(float(value[: -len(unit)]) * UNITS[unit])
    return int(value)


def limit_memory(limit: str | None) -> int | None:
    """Caps the writable memory of the process (RLIMIT_DATA) at `limit` ("3000MB"); returns the cap in bytes."""
    if not limit:
        return None
    cap = parse_bytes(limit)
    _, hard = resource.getrlimit(resource.RLIMIT_DATA)
    if hard != resource.RLIM_INFINITY:
        cap = min(cap, hard)
    resource.setrlimit(resource.RLIMIT_DATA, (cap, hard))
    log.info("memory of the process capped at %d MB", cap // 10**6)
    return cap


def forget_secrets() -> None:
    for name in SECRET_VARIABLES:
        os.environ.pop(name, None)
