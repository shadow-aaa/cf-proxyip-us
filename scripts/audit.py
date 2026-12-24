#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

from _common import LIST_DOMAIN, PROXY_DOMAIN, fetch, hmac_token, kv_namespace_id, wrangler_cmd

HEALTH_RETRY_ATTEMPTS = 10
HEALTH_RETRY_DELAY_S = 10
TARGET_COUNTRIES = {x.strip().upper() for x in os.environ.get("PROXYIP_TARGET_COUNTRIES", "US").split(",") if x.strip()}


def assert_true(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def read_json(path: str) -> dict | list:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def dns_ips() -> list[str]:
    return sorted({info[4][0] for info in socket.getaddrinfo(PROXY_DOMAIN, 443, family=socket.AF_INET, type=socket.SOCK_STREAM)})


def kv_get(key: str) -> str:
    return subprocess.check_output([
        wrangler_cmd(), "kv", "key", "get", key,
        "--namespace-id", kv_namespace_id(),
        "--remote",
    ], text=True).strip()


def main() -> None:
    token = hmac_token()
    current = Path("docs/current.txt").read_text(encoding="utf-8").strip()
    current_json = read_json("docs/current.json")
    state = read_json("docs/state.json")
    full = read_json("docs/full.json")
    dns_records = read_json("docs/dns-records.json")

    # Local file consistency checks
    assert_true(bool(current), "docs/current.txt is empty")
    assert_true(state.get("current_ip") == current, "state current_ip does not match current.txt")
    assert_true(current_json.get("current", {}).get("ip") == current, "current.json does not match current.txt")
    assert_true(full.get("summary", {}).get("current_ip") == current, "full.json summary current_ip does not match current.txt")
    dns_ips_expected = [str(record.get("content") or "") for record in dns_records]
    assert_true(len(dns_records) in (2, 3), "dns-records.json must contain 2 or 3 IPs")
    assert_true(len(dns_ips_expected) == len(set(dns_ips_expected)) and all(dns_ips_expected), "dns-records.json contains duplicates or empty IPs")
    assert_true(current in dns_ips_expected, "dns-records.json must contain the current primary IP")
    dns_countries = {str(record.get("country") or (record.get("risk") or {}).get("country") or "").upper() for record in dns_records}
    assert_true({"DE", "US"} <= dns_countries, f"dns-records.json must contain a DE and a US IP: {sorted(dns_countries)}")
    assert_true(dns_countries <= {"DE", "US", "SG"}, f"dns-records.json contains unexpected countries: {sorted(dns_countries)}")

    country = (current_json.get("current", {}).get("risk", {}).get("country") or "").upper()
    degraded = state.get("status") == "degraded" and int(state.get("failure_count") or 0) < int(state.get("failover_threshold") or 2)
    if degraded and not country:
        # 主 IP 本轮验证失败但未达 failover 阈值：允许通过，让 failure_count 被提交，下一轮才能真正切换。
        print(f"WARN: current IP is degraded (failure_count={state.get('failure_count')}); country check skipped", flush=True)
    else:
        assert_true(country in TARGET_COUNTRIES, f"current IP country {country!r} is outside target countries {sorted(TARGET_COUNTRIES)}")

    standby = full.get("standby", [])
    bad_standby = [(x.get("ip"), x.get("risk", {}).get("country")) for x in standby if (x.get("risk", {}).get("country") or "").upper() not in TARGET_COUNTRIES]
    assert_true(not bad_standby, f"standby contains non-target countries: {bad_standby[:5]}")

    # DNS resolution check (multi A: DE + US, optionally SG)
    expected_dns = sorted(dns_ips_expected)
    resolved: list[str] = []
    for attempt in range(1, 7):
        resolved = dns_ips()
        if resolved == expected_dns:
            break
        if attempt < 6:
            print(f"  DNS resolution attempt {attempt}/6: got {resolved}, want {expected_dns}", flush=True)
            time.sleep(10)
    assert_true(resolved == expected_dns, f"DNS must resolve to exactly the published IPs: {resolved} != {expected_dns}")

    # Live endpoint checks (using HMAC token)
    status, body = fetch(f"{LIST_DOMAIN}/current.txt?r={int(time.time())}", token)
    assert_true(status == 200 and body.strip() == current, f"live current.txt mismatch: {status} {body[:120]}")

    # Country list endpoints: all.txt is the SG+DE+US union; sg.txt/de.txt/us.txt are per-country subsets.
    for path, filename in (("/all.txt", "docs/all.txt"), ("/sg.txt", "docs/sg.txt"), ("/de.txt", "docs/de.txt"), ("/us.txt", "docs/us.txt")):
        status, body = fetch(f"{LIST_DOMAIN}{path}?r={int(time.time())}", token)
        expected = [x.strip() for x in Path(filename).read_text(encoding="utf-8").splitlines() if x.strip()]
        live = [x.strip() for x in body.splitlines() if x.strip()]
        assert_true(status == 200, f"live {path} failed: {status} {body[:120]}")
        assert_true(live == expected, f"live {path} mismatch: got {len(live)}, want {len(expected)}")

    # Worker isolate 会把 result_json 缓存 60 秒（RESULT_CACHE_TTL_MS），刚同步完 KV 时可能读到旧值；
    # 最多重试约 90 秒，仍不一致才判失败。
    health: dict = {}
    status, body = 0, ""
    for attempt in range(1, HEALTH_RETRY_ATTEMPTS + 1):
        status, body = fetch(f"{LIST_DOMAIN}/health/full?r={int(time.time())}", token)
        if status == 200:
            try:
                health = json.loads(body)
            except json.JSONDecodeError:
                health = {}
            if health.get("current") == current:
                break
        if attempt < HEALTH_RETRY_ATTEMPTS:
            print(f"  health/full attempt {attempt}/{HEALTH_RETRY_ATTEMPTS}: status={status} current={health.get('current')}, want {current}", flush=True)
            time.sleep(HEALTH_RETRY_DELAY_S)
    assert_true(status == 200, f"live health failed: {status} {body[:120]}")
    assert_true(health.get("current") == current, f"live health current mismatch: {health.get('current')} != {current}")

    # Token rejection check: old YYYYMMDD token should now be rejected
    old_token = time.strftime("%Y%m%d", time.gmtime())
    status_bad, _ = fetch(f"{LIST_DOMAIN}/all.txt?t={old_token}&r={int(time.time())}")
    assert_true(status_bad == 403, f"Old YYYYMMDD token should be rejected but got HTTP {status_bad}")

    # 无 cookie/token 的直连应被拦（防爬减速带是否生效；不代表数据保密，首页会给任何访客发 cookie）
    status_noauth, _ = fetch(f"{LIST_DOMAIN}/all.txt?r={int(time.time())}")
    assert_true(status_noauth == 403, f"Unauthenticated request should be rejected but got HTTP {status_noauth}")

    # KV consistency check
    kv_checks = [("current_txt", "docs/current.txt"), ("sg_txt", "docs/sg.txt"), ("de_txt", "docs/de.txt"), ("us_txt", "docs/us.txt")]
    for key, filename in kv_checks:
        try:
            kv_value = kv_get(key)
            expected = Path(filename).read_text(encoding="utf-8").strip()
            assert_true(kv_value.strip() == expected, f"KV {key} mismatch")
        except Exception as exc:
            raise RuntimeError(f"KV audit failed for {key}: {exc}") from exc

    print(json.dumps({
        "ok": True,
        "current": current,
        "country": country,
        "dns": resolved,
        "standby_count": len(standby),
        "health_count": health.get("count"),
        "token": "hmac",
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"AUDIT FAILED: {exc}", file=sys.stderr)
        raise
