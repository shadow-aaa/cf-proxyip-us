#!/usr/bin/env python3
"""One-off IPv6 landing feasibility probe (CI diagnostics only).

Checks a small candidate sample through the cmliu checker, then runs the real
edgetunnel Worker E2E path against IPv4-only, IPv6-only, and dual-stack
targets.  Prints only candidate IPs, boolean capabilities, and E2E verdicts;
never prints worker host, UUID, checker URLs, or other secrets.
"""
from __future__ import annotations

import concurrent.futures
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import build_dataset as b  # noqa: E402


def main() -> None:
    host = os.environ.get("EDT_HOST", "").strip()
    uuid_str = os.environ.get("EDT_UUID", "").strip()
    if not host or not uuid_str:
        raise SystemExit("EDT_HOST/EDT_UUID missing")

    b.TIMEOUT = 12
    candidates, _ = b.collect_candidates()
    sample = candidates[:120]
    print(f"sample={len(sample)}", flush=True)

    results: list[dict] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        futures = {pool.submit(b.check_cmliu, row["ip"], 1): row["ip"] for row in sample}
        for future in concurrent.futures.as_completed(futures):
            results.append(future.result())

    buckets: dict[str, list[dict]] = {"v6only": [], "both": [], "v4only": [], "other": []}
    for row in results:
        if not row.get("success"):
            continue
        s4 = bool(row.get("supports_ipv4"))
        s6 = bool(row.get("supports_ipv6"))
        if s6 and not s4:
            buckets["v6only"].append(row)
        elif s6 and s4:
            buckets["both"].append(row)
        elif s4:
            buckets["v4only"].append(row)
        else:
            buckets["other"].append(row)
    print(
        "counts=" + str({k: len(v) for k, v in buckets.items()}),
        flush=True,
    )

    picks: list[tuple[str, dict]] = []
    for kind in ("v6only", "both", "v4only"):
        if buckets[kind]:
            picks.append((kind, buckets[kind][0]))
    targets = ["urlimage.cc", "ipv6.090227.xyz", "ipv4.090227.xyz"]
    for kind, row in picks:
        ip = row["ip"]
        print(
            f"pick kind={kind} ip={ip} supports_ipv4={row.get('supports_ipv4')} "
            f"supports_ipv6={row.get('supports_ipv6')} inferred_stack={row.get('inferred_stack')}",
            flush=True,
        )
        for target in targets:
            result = b.e2e_test_one(f"{ip}:443", host, target, 12.0, uuid_str)
            print(
                f"e2e kind={kind} ip={ip} target={target} verdict={result.get('verdict')} "
                f"sec={float(result.get('sec') or 0):.2f} colo={result.get('colo') or '-'}",
                flush=True,
            )


if __name__ == "__main__":
    main()
