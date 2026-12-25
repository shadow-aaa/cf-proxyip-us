#!/usr/bin/env python3
"""Temporary Stage 4 diagnostics: check the E2E download path via the Worker."""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import build_dataset as b  # noqa: E402


def main() -> None:
    host = os.environ.get("EDT_HOST", "").strip()
    uuid_str = os.environ.get("EDT_UUID", "").strip()
    if not host or not uuid_str:
        raise SystemExit("EDT_HOST/EDT_UUID missing")
    ips = [x.strip() for x in (b.DOCS / "all.txt").read_text(encoding="utf-8").splitlines() if x.strip()]
    ip = os.environ.get("STAGE4_IP", "").strip() or (ips[0] if ips else "")
    if not ip:
        raise SystemExit("no candidate IP")
    proxyip = f"{ip}:443"
    print(f"candidate={ip}", flush=True)
    for target in ("speed.cloudflare.com", "urlimage.cc"):
        probe = b.e2e_test_one(proxyip, host, target, 12.0, uuid_str)
        print(f"test target={target} verdict={probe.get('verdict')} sec={float(probe.get('sec') or 0):.2f}", flush=True)
        for size in (65536, 262144):
            out = b.e2e_download_one(proxyip, host, target, 20.0, uuid_str, size)
            print(
                f"download target={target} bytes={size} ok={out.get('ok')} "
                f"mbps={out.get('mbps')} got={out.get('bytes')} err={out.get('error')}",
                flush=True,
            )


if __name__ == "__main__":
    main()
