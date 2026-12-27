#!/usr/bin/env python3
from __future__ import annotations

import ipaddress
import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
TARGET_COUNTRIES = {x.strip().upper() for x in os.environ.get("PROXYIP_TARGET_COUNTRIES", "US").split(",") if x.strip()}
PROXYIP_RECORD_NAME = os.environ.get("PROXYIP_RECORD_NAME", "proxyip.leilaomi.cc.cd")


def read_json(name: str):
    return json.loads((DOCS / name).read_text(encoding="utf-8"))


def read_lines(name: str) -> list[str]:
    return [x.strip() for x in (DOCS / name).read_text(encoding="utf-8").splitlines() if x.strip()]


# 可选第三地区由当前产物决定：新产物是 JP；兼容尚未重新生成时的历史 SG 产物。
OPTIONAL_COUNTRY = "JP" if (DOCS / "jp.txt").exists() else "SG"
OPTIONAL_KEY = OPTIONAL_COUNTRY.lower()


def optional_env_flag() -> bool:
    for name in (
        f"PROXYIP_DNS_INCLUDE_{OPTIONAL_COUNTRY}",
        "PROXYIP_DNS_INCLUDE_JP",
        "PROXYIP_DNS_INCLUDE_SG",
    ):
        value = os.environ.get(name)
        if value is not None and value.strip():
            return value.strip().lower() in {"1", "true", "yes", "on"}
    return False


DNS_INCLUDE_OPTIONAL = optional_env_flag()


def require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def require_ipv4(value: str, label: str) -> None:
    try:
        ip = ipaddress.ip_address(value)
    except ValueError as exc:
        raise RuntimeError(f"{label} is not an IP address: {value}") from exc
    require(ip.version == 4, f"{label} is not IPv4: {value}")


def main() -> None:
    current_lines = read_lines("current.txt")
    all_ips = read_lines("all.txt")
    optional_ips = read_lines(f"{OPTIONAL_KEY}.txt")
    de_ips = read_lines("de.txt")
    us_ips = read_lines("us.txt")
    top5 = read_lines("top5.txt")
    standby_lines = read_lines("standby.txt")
    full = read_json("full.json")
    current_json = read_json("current.json")
    state = read_json("state.json")
    dns_records = read_json("dns-records.json")

    require(len(current_lines) == 1, "docs/current.txt must contain exactly one IP")
    current = current_lines[0]
    require_ipv4(current, "current.txt")

    require(len(all_ips) >= 5, "docs/all.txt has too few valid IPs")
    require(len(all_ips) == len(set(all_ips)), "docs/all.txt contains duplicate IPs")
    for index, ip in enumerate(all_ips, 1):
        require_ipv4(ip, f"all.txt line {index}")
    for filename, ips in ((f"{OPTIONAL_KEY}.txt", optional_ips), ("de.txt", de_ips), ("us.txt", us_ips)):
        require(len(ips) == len(set(ips)), f"docs/{filename} contains duplicate IPs")
        for index, ip in enumerate(ips, 1):
            require_ipv4(ip, f"{filename} line {index}")

    require(top5, "docs/top5.txt is empty")
    require(top5[0] == current, "docs/top5.txt first row must match current.txt")
    for index, ip in enumerate(top5, 1):
        require_ipv4(ip, f"top5.txt line {index}")
    require(current not in standby_lines, "docs/standby.txt must not contain current IP")

    summary = full.get("summary", {})
    valid_ips = full.get("valid_ips", [])
    require(summary.get("current_ip") == current, "full.json summary current_ip does not match current.txt")
    require(summary.get("cmliu_ipv4_valid") == len(all_ips), "full.json valid count does not match all.txt")
    require(len(valid_ips) == len(all_ips), "full.json valid_ips length does not match all.txt")
    ipv6_enabled = bool(summary.get("ipv6_enabled"))
    landing_key = "supports_ipv6" if ipv6_enabled else "supports_ipv4"
    bad_landing = [
        item.get("ip") for item in valid_ips
        if item.get(landing_key) is not True
    ]
    require(not bad_landing, f"valid_ips does not match landing family {landing_key}: {bad_landing[:5]}")
    require([item.get("ip") for item in valid_ips] == all_ips, "full.json valid_ips order does not match all.txt")
    countries = (OPTIONAL_COUNTRY, "DE", "US")
    expected_by_country = {
        country: [
            item.get("ip") for item in valid_ips
            if (item.get("risk", {}).get("country") or "").upper() == country
        ]
        for country in countries
    }
    require(optional_ips == expected_by_country[OPTIONAL_COUNTRY], f"docs/{OPTIONAL_KEY}.txt does not match valid_ips filtered by {OPTIONAL_COUNTRY}")
    require(de_ips == expected_by_country["DE"], "docs/de.txt does not match valid_ips filtered by DE")
    require(us_ips == expected_by_country["US"], "docs/us.txt does not match valid_ips filtered by US")
    if TARGET_COUNTRIES and TARGET_COUNTRIES <= set(countries):
        require(
            len(all_ips) == len(optional_ips) + len(de_ips) + len(us_ips),
            f"docs/all.txt must equal the union of {OPTIONAL_KEY}.txt, de.txt and us.txt when targets are {','.join(countries)}",
        )

    require("latency_metric" in summary, "full.json summary is missing latency_metric")
    require(isinstance(summary.get("probe"), dict), "full.json summary is missing probe settings")
    require(isinstance(summary.get("stability_history"), dict), "full.json summary is missing stability_history settings")
    require(isinstance(summary.get("throughput"), dict), "full.json summary is missing throughput settings")
    require(isinstance(summary.get("local_probe"), dict), "full.json summary is missing local_probe settings")

    missing_probe = [
        item.get("ip") for item in valid_ips
        if "rtt_p50_ms" not in item or "rtt_ok" not in item or "stability" not in item
        or not isinstance(item.get("latency_ms"), int)
        or "eff_throughput_mbps" not in item
    ]
    require(not missing_probe, f"valid_ips entries missing probe/stability/throughput fields: {missing_probe[:5]}")

    probe_local = DOCS / "probe_local.json"
    if probe_local.exists():
        payload = json.loads(probe_local.read_text(encoding="utf-8"))
        require(isinstance(payload, dict), "probe_local.json must be an object")
        require(bool(payload.get("probed_at")), "probe_local.json is missing probed_at")
        require(isinstance(payload.get("rtt"), dict), "probe_local.json is missing rtt map")
        require(isinstance(payload.get("throughput"), dict), "probe_local.json is missing throughput map")
        require(len(payload["rtt"]) > 0, "probe_local.json rtt map is empty")
        if payload.get("method") == "worker_e2e":
            require(bool(payload.get("target")), "worker_e2e probe_local.json is missing target")
            require(bool(payload.get("download_target")), "worker_e2e probe_local.json is missing download_target")
            require(bool(payload.get("download_path")), "worker_e2e probe_local.json is missing download_path")
            require(isinstance(payload.get("ipv6_enabled"), bool), "worker_e2e probe_local.json is missing ipv6_enabled")

    require(state.get("current_ip") == current, "state.json current_ip does not match current.txt")
    require(current_json.get("current", {}).get("ip") == current, "current.json current IP does not match current.txt")

    bad_countries = []
    for item in valid_ips:
        country = (item.get("risk", {}).get("country") or "").upper()
        if TARGET_COUNTRIES and country not in TARGET_COUNTRIES:
            bad_countries.append((item.get("ip"), country))
    require(not bad_countries, f"valid_ips contains non-target countries: {bad_countries[:5]}")

    degraded = (
        state.get("status") == "degraded"
        and int(state.get("failure_count") or 0) < int(state.get("failover_threshold") or 2)
    )
    current_json_item = current_json.get("current") or {}
    current_item = next((item for item in valid_ips if item.get("ip") == current), {})
    current_country = (
        (current_item.get("risk") or {}).get("country")
        or (current_json_item.get("risk") or {}).get("country")
        or ""
    ).upper()
    require(current_country in {"DE", "US"}, f"current primary IP must be DE or US, got {current_country!r}")

    selected = state.get("selected_by_country")
    require(isinstance(selected, dict), "state.json is missing selected_by_country")
    for country, ips in ((OPTIONAL_COUNTRY, optional_ips), ("DE", de_ips), ("US", us_ips)):
        if ips:
            selected_ip = selected.get(country)
            if selected_ip in ips:
                continue
            # 主 IP 本轮验证失败但仍未到 failover 阈值时，会不在 valid_ips/all.txt 里，
            # 此时允许它继续作为本国 DNS 代表，等 failure_count 推进后再切换。
            require(
                degraded and country == current_country and selected_ip == current,
                f"state.json selected_by_country[{country!r}] must be a selected {country} IP "
                f"({OPTIONAL_COUNTRY} stays selected even when omitted from DNS)",
            )

    require(len(dns_records) in (2, 3), "dns-records.json must contain 2 or 3 DNS records")
    include_key = f"dns_include_{OPTIONAL_KEY}"
    require(include_key in state, f"state.json is missing {include_key}")
    require(bool(state.get(include_key)) == DNS_INCLUDE_OPTIONAL, f"state.json {include_key} does not match PROXYIP_DNS_INCLUDE_{OPTIONAL_COUNTRY}")

    record_countries: list[str] = []
    contents: list[str] = []
    for record in dns_records:
        require(record.get("type") == "A", "dns-records.json record must be A")
        require(record.get("proxied") is False, "dns-records.json record must be DNS-only/proxied=false")
        require(record.get("ttl") == 300, "dns-records.json ttl must be 300")
        require(
            PROXYIP_RECORD_NAME.split(".")[0] in {record.get("name"), PROXYIP_RECORD_NAME},
            "dns-records.json name does not align with PROXYIP_RECORD_NAME",
        )
        country = str(record.get("country") or ((record.get("risk") or {}).get("country")) or "").upper()
        risk_country = str((record.get("risk") or {}).get("country") or "").upper()
        require(country in {OPTIONAL_COUNTRY, "DE", "US"}, f"dns-records.json has unexpected country: {country!r}")
        require(not risk_country or risk_country == country, f"dns-records.json country mismatch: {country} != {risk_country}")
        require(country not in record_countries, f"dns-records.json has duplicate country: {country}")
        content = str(record.get("content") or "")
        if not (degraded and content == current):
            require(content in all_ips, f"dns-records.json content is not in all.txt: {content}")
        require(content == selected.get(country), f"dns-records.json {country} content must equal selected_by_country")
        record_countries.append(country)
        contents.append(content)

    require(len(contents) == len(set(contents)), "dns-records.json contains duplicate IPs")
    expected_countries = ["DE", "US"]
    if DNS_INCLUDE_OPTIONAL and selected.get(OPTIONAL_COUNTRY):
        expected_countries.append(OPTIONAL_COUNTRY)
    require(
        sorted(record_countries) == sorted(expected_countries),
        f"dns-records.json countries {sorted(record_countries)} must match expected {sorted(expected_countries)} for PROXYIP_DNS_INCLUDE_{OPTIONAL_COUNTRY}={DNS_INCLUDE_OPTIONAL}",
    )
    require(current in contents, "dns-records.json must contain the current primary IP (current.txt)")
    require(state.get("dns_ips") == contents, "state.json dns_ips does not match dns-records.json")
    require(state.get("dns_countries") == record_countries, "state.json dns_countries does not match dns-records.json")

    print(json.dumps({
        "ok": True,
        "current": current,
        "valid_count": len(all_ips),
        "target_countries": sorted(TARGET_COUNTRIES),
        "country_counts": {OPTIONAL_COUNTRY: len(optional_ips), "DE": len(de_ips), "US": len(us_ips)},
        "dns_ips": contents,
        "optional_country": OPTIONAL_COUNTRY,
        "dns_include_optional": DNS_INCLUDE_OPTIONAL,
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
