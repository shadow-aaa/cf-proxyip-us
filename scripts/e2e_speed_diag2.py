#!/usr/bin/env python3
"""Temporary diagnostic: verify a larger CF CDN file through Worker E2E."""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import build_dataset as b  # noqa: E402

CASES = [
    ("cdnjs.cloudflare.com", "/ajax/libs/onnxruntime-web/1.20.1/ort-wasm-simd-threaded.wasm", 10 * 1024 * 1024),
    ("cdnjs.cloudflare.com", "/ajax/libs/plotly.js/2.35.2/plotly.min.js", 10 * 1024 * 1024),
]


def main() -> None:
    host = os.environ.get("EDT_HOST", "").strip()
    uuid_str = os.environ.get("EDT_UUID", "").strip()
    if not host or not uuid_str:
        raise SystemExit("EDT_HOST/EDT_UUID missing")
    ips = [x.strip() for x in (b.DOCS / "all.txt").read_text(encoding="utf-8").splitlines() if x.strip()]
    ip = ips[0]
    print(f"candidate={ip} total={len(ips)}", flush=True)
    for target, path, budget in CASES:
        out = b.e2e_download_one(f"{ip}:443", host, target, 30.0, uuid_str, budget, path=path)
        print(
            f"target={target} path={path} ok={out.get('ok')} mbps={out.get('mbps')} "
            f"bytes={out.get('bytes')} complete={out.get('complete')} err={out.get('error')}",
            flush=True,
        )


if __name__ == "__main__":
    main()
