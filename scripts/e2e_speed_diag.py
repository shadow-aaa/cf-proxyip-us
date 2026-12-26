#!/usr/bin/env python3
"""Temporary diagnostic: find a CF-CDN URL reachable through the Worker E2E path."""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import build_dataset as b  # noqa: E402

CASES = [
    ("speed.cloudflare.com", None, 65536),
    ("cdnjs.cloudflare.com", "/ajax/libs/three.js/0.160.0/three.min.js", 1048576),
    ("cdnjs.cloudflare.com", "/ajax/libs/echarts/5.5.1/echarts.min.js", 1048576),
    ("cdnjs.cloudflare.com", "/ajax/libs/pdf.js/3.11.174/pdf.worker.min.js", 1048576),
    ("www.cloudflare.com", "/", 262144),
]


def main() -> None:
    host = os.environ.get("EDT_HOST", "").strip()
    uuid_str = os.environ.get("EDT_UUID", "").strip()
    if not host or not uuid_str:
        raise SystemExit("EDT_HOST/EDT_UUID missing")
    ips = [x.strip() for x in (b.DOCS / "all.txt").read_text(encoding="utf-8").splitlines() if x.strip()]
    if not ips:
        raise SystemExit("all.txt is empty")
    ip = ips[0]
    print(f"candidate={ip} total={len(ips)}", flush=True)
    for target, path, budget in CASES:
        out = b.e2e_download_one(f"{ip}:443", host, target, 20.0, uuid_str, budget, path=path)
        print(
            f"target={target} path={path or '<default>'} ok={out.get('ok')} "
            f"mbps={out.get('mbps')} bytes={out.get('bytes')} complete={out.get('complete')} "
            f"err={out.get('error')}",
            flush=True,
        )


if __name__ == "__main__":
    main()
