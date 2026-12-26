from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("build_dataset", ROOT / "build_dataset.py")
build_dataset = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(build_dataset)


def make_item(
    ip: str,
    bot_score: int = 95,
    latency: int = 100,
    jitter: int = 0,
    country: str = "US",
    colo: str = "IAD",
    stability: dict | None = None,
) -> dict:
    item = {
        "ip": ip,
        "success": True,
        "supports_ipv4": True,
        "latency_ms": latency,
        "rtt_p50_ms": latency,
        "rtt_jitter_ms": jitter,
        "rtt_samples": 3,
        "rtt_ok": True,
        "probe_attempted": True,
        "probe_results": {"ipv4": {"exit": {
            "country": country,
            "colo": colo,
            "asn": 1,
            "botManagement": {"score": bot_score, "corporateProxy": False, "verifiedBot": False},
        }}},
    }
    return build_dataset.enrich(item, {"sources": ["test"]}, stability)


class BuildDatasetLogicTest(unittest.TestCase):
    def test_plain_ipv4_source_is_registered_without_region_filter(self) -> None:
        source = next(s for s in build_dataset.SOURCES if s["url"] == "https://ipdb.api.030101.xyz/?type=proxy")
        self.assertNotIn("countries", source)
        rows = build_dataset.parse_candidates("1.2.3.4\n5.6.7.8:443\n9.9.9.9:8443\n", source["name"], ports=source.get("ports"))
        self.assertEqual([r["ip"] for r in rows], ["1.2.3.4", "5.6.7.8"])
        self.assertTrue(all(r["country_hint"] is None for r in rows))

    def test_direct_https_fallback_is_down_ranked(self) -> None:
        cmliu = build_dataset.enrich({
            "ip": "1.1.1.1",
            "success": True,
            "supports_ipv4": True,
            "latency_ms": 100,
            "probe_results": {"ipv4": {"exit": {
                "country": "US",
                "colo": "IAD",
                "asn": 1,
                "botManagement": {"score": 95, "corporateProxy": False, "verifiedBot": False},
            }}},
        }, {"sources": ["cmliu"]})
        fallback = build_dataset.enrich({
            "ip": "2.2.2.2",
            "success": True,
            "supports_ipv4": True,
            "latency_ms": 100,
            "country": "US",
            "cf_bot_score": 95,
            "method": "direct_https",
            "fallback_unverified": True,
        }, {"sources": ["fallback"]})

        self.assertEqual(fallback["risk"]["grade"], "fallback_unverified")
        self.assertEqual(fallback["risk"]["verification_method"], "direct_https")
        self.assertEqual(cmliu["risk"]["verification_method"], "cmliu")
        self.assertLess(build_dataset.rank_key(cmliu), build_dataset.rank_key(fallback))
        self.assertGreater(cmliu["stable_score"], fallback["stable_score"])

    def test_dns_representatives_keep_sg_selected_when_not_published(self) -> None:
        sg = make_item("1.1.1.1", country="SG", colo="SIN", latency=10)
        de_current = make_item("2.2.2.2", country="DE", colo="FRA", latency=500)
        de_fast = make_item("2.2.2.3", country="DE", colo="FRA", latency=10)
        us = make_item("3.3.3.3", country="US", colo="IAD", latency=30)
        valid = [sg, de_current, de_fast, us]

        all_off, published_off = build_dataset.select_dns_representatives(valid, de_current, include_sg=False)
        self.assertEqual(all_off["SG"]["ip"], "1.1.1.1")
        self.assertEqual(published_off["DE"]["ip"], "2.2.2.2")  # 当前主 IP 沿用，不因更快的同国候选而抖动
        self.assertEqual(set(published_off), {"DE", "US"})
        self.assertEqual([r["country"] for r in build_dataset.build_dns_records(published_off, de_current)], ["DE", "US"])

        all_on, published_on = build_dataset.select_dns_representatives(valid, de_current, include_sg=True)
        self.assertEqual(all_on["SG"]["ip"], "1.1.1.1")
        self.assertEqual([r["content"] for r in build_dataset.build_dns_records(published_on, de_current)],
                         ["2.2.2.2", "3.3.3.3", "1.1.1.1"])

        _, published_us_primary = build_dataset.select_dns_representatives(valid, us, include_sg=True)
        self.assertEqual([r["country"] for r in build_dataset.build_dns_records(published_us_primary, us)], ["US", "DE", "SG"])

    def test_degraded_current_stays_in_dns_until_failover_threshold(self) -> None:
        current = make_item("2.2.2.9", country="DE", colo="FRA")
        us = make_item("3.3.3.3", country="US", colo="IAD")
        all_reps, published = build_dataset.select_dns_representatives([us], current, include_sg=False)
        self.assertEqual(all_reps["DE"]["ip"], "2.2.2.9")
        self.assertEqual([(r["country"], r["content"]) for r in build_dataset.build_dns_records(published, current)],
                         [("DE", "2.2.2.9"), ("US", "3.3.3.3")])

    def test_diverse_candidates_limits_asn(self) -> None:
        current = {"ip": "10.0.0.1", "risk": {"asn": 1}}
        items = [
            {"ip": "10.0.0.2", "risk": {"asn": 1}},
            {"ip": "10.0.0.3", "risk": {"asn": 2}},
            {"ip": "10.0.0.4", "risk": {"asn": 2}},
            {"ip": "10.0.0.5", "risk": {"asn": 3}},
        ]

        top = build_dataset.diverse_candidates(items, current, 4, 1)
        self.assertEqual([x["ip"] for x in top], ["10.0.0.3", "10.0.0.5"])

        standby = build_dataset.diverse_candidates(items, current, 4, 2)
        self.assertEqual([x["ip"] for x in standby], ["10.0.0.2", "10.0.0.3", "10.0.0.4", "10.0.0.5"])


class ProbeTest(unittest.TestCase):
    def test_probe_rtt_reports_p50_and_jitter(self) -> None:
        values = iter([100, 120, 300])
        original = build_dataset.tcp_tls_rtt
        build_dataset.tcp_tls_rtt = lambda ip, timeout=5: next(values)
        try:
            probe = build_dataset.probe_rtt("1.2.3.4", samples=3, timeout=5)
        finally:
            build_dataset.tcp_tls_rtt = original

        self.assertEqual(probe["rtt_p50_ms"], 120)
        self.assertEqual(probe["rtt_jitter_ms"], 200)
        self.assertEqual(probe["rtt_samples"], 3)
        self.assertTrue(probe["rtt_ok"])

    def test_probe_rtt_aborts_after_repeated_failures(self) -> None:
        def boom(*args, **kwargs):
            raise OSError("refused")

        original = build_dataset.tcp_tls_rtt
        build_dataset.tcp_tls_rtt = boom
        try:
            probe = build_dataset.probe_rtt("1.2.3.4", samples=3, timeout=1)
        finally:
            build_dataset.tcp_tls_rtt = original

        self.assertFalse(probe["rtt_ok"])
        self.assertIsNone(probe["rtt_p50_ms"])
        self.assertEqual(probe["rtt_samples"], 0)

    def test_worker_side_latency_sums_checker_fields(self) -> None:
        with mock.patch.object(build_dataset, "IPV6_ENABLED", False):
            item = {"probe_results": {"ipv4": {"ok": True, "connect_ms": 5, "tls_ms": 9, "http_ms": 30}}}
            self.assertEqual(build_dataset.worker_side_latency_ms(item), 44)
            self.assertIsNone(build_dataset.worker_side_latency_ms(
                {"probe_results": {"ipv4": {"ok": False, "connect_ms": 5}}}
            ))
            self.assertIsNone(build_dataset.worker_side_latency_ms({}))

    def test_apply_probe_uses_worker_side_latency_over_runner_p50(self) -> None:
        item = {
            "ip": "1.2.3.4",
            "latency_ms": 640,
            "probe_results": {"ipv4": {"connect_ms": 5, "tls_ms": 9, "http_ms": 20}},
        }
        build_dataset.apply_probe(item, {"rtt_p50_ms": 130, "rtt_jitter_ms": 40, "rtt_samples": 3, "rtt_ok": True})

        self.assertEqual(item["latency_ms"], 34)
        self.assertEqual(item["worker_latency_ms"], 34)
        self.assertEqual(item["rtt_p50_ms"], 130)
        self.assertEqual(item["api_latency_ms"], 640)
        self.assertEqual(item["api_connect_ms"], 5)
        self.assertEqual(item["api_tls_ms"], 9)
        self.assertEqual(item["api_http_ms"], 20)
        self.assertTrue(item["probe_attempted"])

    def test_apply_probe_falls_back_to_runner_p50_without_worker_timings(self) -> None:
        item = {"ip": "1.2.3.4", "latency_ms": 640, "probe_results": {"ipv4": {"exit": {}}}}
        build_dataset.apply_probe(item, {"rtt_p50_ms": 130, "rtt_jitter_ms": 40, "rtt_samples": 3, "rtt_ok": True})

        self.assertEqual(item["latency_ms"], 130)
        self.assertNotIn("worker_latency_ms", item)


class GateThenSpeedTest(unittest.TestCase):
    def test_faster_ip_wins_even_with_lower_bot_score(self) -> None:
        fast = make_item("10.0.0.1", bot_score=85, latency=100)
        slow = make_item("10.0.0.2", bot_score=100, latency=2500)

        self.assertTrue(build_dataset.passes_quality_gate(fast))
        self.assertTrue(build_dataset.passes_quality_gate(slow))
        self.assertLess(build_dataset.rank_key(fast), build_dataset.rank_key(slow))
        self.assertGreater(build_dataset.stable_score(fast), build_dataset.stable_score(slow))

    def test_worker_side_latency_drives_effective_latency_before_runner_rtt(self) -> None:
        worker_fast = make_item("10.0.0.1", latency=1500)
        worker_fast["latency_ms"] = 80
        worker_fast["worker_latency_ms"] = 80
        build_dataset.score_item(worker_fast)

        runner_fast = make_item("10.0.0.2", latency=100)
        runner_fast["latency_ms"] = 400
        runner_fast["worker_latency_ms"] = 400
        build_dataset.score_item(runner_fast)

        self.assertLess(build_dataset.effective_latency_ms(worker_fast),
                        build_dataset.effective_latency_ms(runner_fast))
        self.assertLess(build_dataset.rank_key(worker_fast), build_dataset.rank_key(runner_fast))

    def test_low_bot_score_is_gated_out(self) -> None:
        good = make_item("10.0.0.1", bot_score=90, latency=400)
        bad = make_item("10.0.0.2", bot_score=50, latency=90)

        self.assertTrue(build_dataset.passes_quality_gate(good))
        self.assertFalse(build_dataset.passes_quality_gate(bad))
        self.assertLess(build_dataset.rank_key(good), build_dataset.rank_key(bad))

    def test_high_jitter_is_gated_out(self) -> None:
        steady = make_item("10.0.0.1", latency=150, jitter=20)
        jumpy = make_item("10.0.0.2", latency=150, jitter=build_dataset.MAX_JITTER_MS + 1)

        self.assertTrue(build_dataset.passes_quality_gate(steady))
        self.assertFalse(build_dataset.passes_quality_gate(jumpy))
        self.assertLess(build_dataset.rank_key(steady), build_dataset.rank_key(jumpy))

    def test_unreachable_probe_fails_latency_gate(self) -> None:
        item = make_item("10.0.0.1", latency=100)
        build_dataset.apply_probe(item, {"rtt_p50_ms": None, "rtt_jitter_ms": None, "rtt_samples": 0, "rtt_ok": False})
        build_dataset.score_item(item)

        self.assertEqual(item["latency_ms"], build_dataset.PROBE_TIMEOUT * 1000)
        self.assertFalse(build_dataset.passes_quality_gate(item))

    def test_partial_probe_samples_are_gated_out(self) -> None:
        measured = make_item("10.0.0.1", latency=1100)
        partial = make_item("10.0.0.2", latency=1090)
        partial["rtt_samples"] = 1
        build_dataset.score_item(partial)

        self.assertTrue(build_dataset.passes_quality_gate(measured))
        self.assertFalse(build_dataset.passes_quality_gate(partial))
        self.assertGreater(build_dataset.rank_penalty(partial), build_dataset.rank_penalty(measured))
        self.assertLess(build_dataset.rank_key(measured), build_dataset.rank_key(partial))

    def test_unprobed_item_is_not_penalised_for_sample_deficit(self) -> None:
        item = make_item("10.0.0.1", latency=100)
        item["rtt_samples"] = 1
        item.pop("probe_attempted", None)

        self.assertEqual(build_dataset.probe_sample_deficit(item), 0)
        self.assertTrue(build_dataset.passes_quality_gate(item))


class StabilityHistoryTest(unittest.TestCase):
    def test_stability_for_uses_rolling_window(self) -> None:
        history = {
            "10.0.0.1": {"recent": "1111111111", "lats": "100,110", "last_checked_at": "2026-10-03T00:00:00+00:00"},
            "10.0.0.2": {"recent": "1100110011", "lats": "100,110", "last_checked_at": "2026-10-03T00:00:00+00:00"},
        }

        stable = build_dataset.stability_for(history, "10.0.0.1")
        unstable = build_dataset.stability_for(history, "10.0.0.2")

        self.assertEqual(stable["check_count"], 10)
        self.assertEqual(stable["success_rate_7d"], 1.0)
        self.assertEqual(stable["effective_success_rate"], 1.0)
        self.assertTrue(stable["gate_ok"])
        self.assertFalse(stable["cold_start"])

        self.assertEqual(unstable["success_rate_7d"], 0.6)
        self.assertLess(unstable["effective_success_rate"], 1.0)
        self.assertFalse(unstable["gate_ok"])

    def test_unstable_candidate_ranks_below_stable_at_same_speed(self) -> None:
        history = {
            "10.0.0.1": {"recent": "1111111111", "lats": "100", "last_checked_at": "2026-10-03T00:00:00+00:00"},
            "10.0.0.2": {"recent": "1100110011", "lats": "100", "last_checked_at": "2026-10-03T00:00:00+00:00"},
        }
        stable = make_item("10.0.0.1", latency=100, stability=build_dataset.stability_for(history, "10.0.0.1"))
        unstable = make_item("10.0.0.2", latency=100, stability=build_dataset.stability_for(history, "10.0.0.2"))

        self.assertLess(build_dataset.rank_key(stable), build_dataset.rank_key(unstable))
        self.assertGreater(build_dataset.stable_score(stable), build_dataset.stable_score(unstable))

    def test_cold_start_never_evicts_current_ip(self) -> None:
        cold = build_dataset.stability_for({}, "10.0.0.9")
        sparse = build_dataset.stability_for(
            {"10.0.0.9": {"recent": "0", "lats": "", "last_checked_at": "2026-10-03T00:00:00+00:00"}},
            "10.0.0.9",
        )

        self.assertTrue(cold["gate_ok"])
        self.assertTrue(sparse["gate_ok"])
        self.assertEqual(sparse["check_count"], 1)
        self.assertTrue(build_dataset.current_quality_ok(make_item("10.0.0.9", stability=sparse)))

    def test_established_unstable_current_ip_fails_quality(self) -> None:
        weak = build_dataset.stability_for(
            {"10.0.0.9": {"recent": "111110", "lats": "100", "last_checked_at": "2026-10-03T00:00:00+00:00"}},
            "10.0.0.9",
        )
        item = make_item("10.0.0.9", latency=100, stability=weak)

        self.assertEqual(weak["check_count"], build_dataset.MIN_HISTORY_CHECKS)
        self.assertFalse(weak["gate_ok"])
        self.assertFalse(build_dataset.current_quality_ok(item))


class ThroughputTest(unittest.TestCase):
    def test_unmeasured_throughput_is_the_most_expensive_term(self) -> None:
        self.assertEqual(build_dataset.transfer_ms(None), build_dataset.THROUGHPUT_UNKNOWN_MS)
        self.assertLess(build_dataset.transfer_ms(20), build_dataset.transfer_ms(1))
        self.assertLess(build_dataset.transfer_ms(1), build_dataset.transfer_ms(None))

    def test_measured_fast_pipe_beats_unmeasured_fast_handshake(self) -> None:
        measured = make_item("10.0.0.1", latency=1150)
        measured["eff_throughput_mbps"] = 25.0
        build_dataset.score_item(measured)
        unmeasured = make_item("10.0.0.2", latency=1000)
        build_dataset.score_item(unmeasured)

        self.assertTrue(build_dataset.passes_quality_gate(measured))
        self.assertTrue(build_dataset.passes_quality_gate(unmeasured))
        self.assertLess(build_dataset.rank_key(measured), build_dataset.rank_key(unmeasured))

    def test_fast_handshake_with_slow_pipe_loses(self) -> None:
        fast_handshake = make_item("10.0.0.1", latency=900)
        fast_handshake["eff_throughput_mbps"] = 0.5
        build_dataset.score_item(fast_handshake)
        slow_handshake = make_item("10.0.0.2", latency=1500)
        slow_handshake["eff_throughput_mbps"] = 25.0
        build_dataset.score_item(slow_handshake)

        self.assertLess(build_dataset.rank_key(slow_handshake), build_dataset.rank_key(fast_handshake))

    def test_current_ip_quality_fails_below_min_throughput(self) -> None:
        item = make_item("10.0.0.1", latency=100)
        self.assertTrue(build_dataset.current_quality_ok(item))

        item["eff_throughput_mbps"] = build_dataset.THROUGHPUT_MIN_MBPS / 2
        build_dataset.score_item(item)
        self.assertFalse(build_dataset.current_quality_ok(item))

        item["eff_throughput_mbps"] = build_dataset.THROUGHPUT_MIN_MBPS * 5
        build_dataset.score_item(item)
        self.assertTrue(build_dataset.current_quality_ok(item))

    def test_combine_throughput_prefers_local_measurements(self) -> None:
        combined = build_dataset.combine_throughput(4.0, 8.0, None)
        expected = (4.0 * build_dataset.THROUGHPUT_CI_WEIGHT + 8.0 * build_dataset.LOCAL_THROUGHPUT_WEIGHT) / (
            build_dataset.THROUGHPUT_CI_WEIGHT + build_dataset.LOCAL_THROUGHPUT_WEIGHT
        )
        self.assertAlmostEqual(combined, round(expected, 3))
        self.assertEqual(build_dataset.combine_throughput(None, 8.0, None), 8.0)
        self.assertEqual(build_dataset.combine_throughput(None, None, 3.5), 3.5)
        self.assertIsNone(build_dataset.combine_throughput(None, None, None))

    def test_refresh_throughput_uses_fresh_history_and_expires_stale(self) -> None:
        fresh = make_item("10.0.0.1", latency=100)
        build_dataset.refresh_throughput(
            fresh, {"10.0.0.1": {"mbps": 9.5, "mbps_at": datetime.now(UTC).isoformat()}}, None
        )
        self.assertEqual(fresh["eff_throughput_mbps"], 9.5)
        self.assertEqual(fresh["throughput_source"], "history")

        stale = make_item("10.0.0.2", latency=100)
        build_dataset.refresh_throughput(
            stale, {"10.0.0.2": {"mbps": 9.5, "mbps_at": "2020-01-01T00:00:00+00:00"}}, None
        )
        self.assertIsNone(stale["eff_throughput_mbps"])

    def test_throughput_pool_always_includes_current_ip(self) -> None:
        original = build_dataset.THROUGHPUT_TOP_N
        build_dataset.THROUGHPUT_TOP_N = 2
        try:
            items = [make_item("10.0.0.1"), make_item("10.0.0.2"), make_item("10.0.0.3")]
            pool = build_dataset.throughput_pool(items, "10.0.0.3")
        finally:
            build_dataset.THROUGHPUT_TOP_N = original

        self.assertEqual([x["ip"] for x in pool], ["10.0.0.1", "10.0.0.2", "10.0.0.3"])

    def test_apply_throughput_records_success_and_failure(self) -> None:
        item: dict = {}
        build_dataset.apply_throughput(
            item, {"ok": True, "mbps": 4.2, "bytes": 1048576, "ttfb_ms": 30, "duration_ms": 249, "complete": True}
        )
        self.assertEqual(item["throughput_mbps"], 4.2)
        self.assertTrue(item["throughput_complete"])
        self.assertTrue(item["throughput_attempted"])

        failed: dict = {}
        build_dataset.apply_throughput(failed, {"ok": False, "mbps": None, "error": "timeout"})
        self.assertIsNone(failed["throughput_mbps"])
        self.assertTrue(failed["throughput_attempted"])


class LocalProbeTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._original = build_dataset.LOCAL_PROBE_PATH
        build_dataset.LOCAL_PROBE_PATH = Path(self._tmp.name) / "probe_local.json"
        self.addCleanup(self._restore)

    def _restore(self) -> None:
        build_dataset.LOCAL_PROBE_PATH = self._original
        self._tmp.cleanup()

    def _write(self, payload: dict) -> None:
        build_dataset.LOCAL_PROBE_PATH.write_text(json.dumps(payload), encoding="utf-8")

    def _e2e_payload(self, probed_at: str, **overrides) -> dict:
        payload = {
            "probed_at": probed_at,
            "method": "worker_e2e",
            "target": build_dataset.E2E_TARGET,
            "download_target": build_dataset.E2E_DOWNLOAD_TARGET,
            "download_path": build_dataset.LOCAL_E2E_DOWNLOAD_PATH,
            "ipv6_enabled": build_dataset.IPV6_ENABLED,
            "rtt": {"10.0.0.1": {"rtt_ok": True}},
            "throughput": {},
        }
        payload.update(overrides)
        return payload

    def test_fresh_file_is_loaded_with_age(self) -> None:
        now = datetime.now(UTC)
        self._write(self._e2e_payload(now.isoformat()))

        loaded = build_dataset.load_local_probe(now)

        self.assertIsNotNone(loaded)
        self.assertEqual(loaded["_age_hours"], 0)

    def test_overlay_is_disabled_unless_explicitly_enabled(self) -> None:
        now = datetime.now(UTC)
        self._write(self._e2e_payload(now.isoformat()))

        with mock.patch.object(build_dataset, "LOCAL_PROBE_ENABLED", False):
            self.assertIsNone(build_dataset.load_local_probe_overlay(now))
        with mock.patch.object(build_dataset, "LOCAL_PROBE_ENABLED", True):
            self.assertIsNotNone(build_dataset.load_local_probe_overlay(now))

    def test_stale_file_is_ignored(self) -> None:
        now = datetime.now(UTC)
        stale = now.timestamp() - (build_dataset.LOCAL_PROBE_MAX_AGE_HOURS + 1) * 3600
        self._write(self._e2e_payload(datetime.fromtimestamp(stale, UTC).isoformat()))

        self.assertIsNone(build_dataset.load_local_probe(now))

    def test_legacy_direct_probe_file_is_ignored(self) -> None:
        now = datetime.now(UTC)
        self._write({
            "probed_at": now.isoformat(),
            "site": "local",
            "rtt": {"10.0.0.1": {"rtt_ok": True}},
            "throughput": {},
        })

        self.assertIsNone(build_dataset.load_local_probe(now))

    def test_mismatched_target_or_family_is_ignored(self) -> None:
        now = datetime.now(UTC)
        self._write(self._e2e_payload(now.isoformat(), target="other.example"))
        self.assertIsNone(build_dataset.load_local_probe(now))
        self._write(self._e2e_payload(now.isoformat(), download_target="other.example"))
        self.assertIsNone(build_dataset.load_local_probe(now))
        self._write(self._e2e_payload(now.isoformat(), download_path="/other"))
        self.assertIsNone(build_dataset.load_local_probe(now))
        self._write(self._e2e_payload(now.isoformat(), ipv6_enabled=not build_dataset.IPV6_ENABLED))
        self.assertIsNone(build_dataset.load_local_probe(now))

    def test_merge_local_probe_blends_rtt_and_keeps_worse_jitter(self) -> None:
        item = make_item("10.0.0.1", latency=1000, jitter=50)
        local = {
            "rtt": {"10.0.0.1": {"rtt_p50_ms": 600, "rtt_jitter_ms": 400, "rtt_samples": 3, "rtt_ok": True}},
            "throughput": {"10.0.0.1": {"ok": True, "mbps": 6.0}},
        }

        merged = build_dataset.merge_local_probe([item], local)

        expected = round(
            build_dataset.LOCAL_PROBE_WEIGHT * 600 + (1 - build_dataset.LOCAL_PROBE_WEIGHT) * 1000
        )
        self.assertEqual(merged, 1)
        self.assertEqual(item["rtt_p50_ms"], expected)
        self.assertEqual(item["latency_ms"], expected)
        self.assertEqual(item["rtt_jitter_ms"], 400)
        self.assertEqual(item["rtt_samples_effective"], 3)
        self.assertEqual(item["local_throughput_mbps"], 6.0)
        self.assertEqual(item["local_e2e"]["latency_ms"], 600)

    def test_merge_local_probe_rescues_failed_ci_probe(self) -> None:
        item = make_item("10.0.0.1", latency=1000)
        build_dataset.apply_probe(
            item, {"rtt_p50_ms": None, "rtt_jitter_ms": None, "rtt_samples": 0, "rtt_ok": False}
        )
        local = {"rtt": {"10.0.0.1": {"rtt_p50_ms": 700, "rtt_jitter_ms": 60, "rtt_samples": 3, "rtt_ok": True}}}

        build_dataset.merge_local_probe([item], local)

        self.assertTrue(item["rtt_ok"])
        self.assertEqual(item["rtt_p50_ms"], 700)
        self.assertEqual(item["latency_ms"], 700)
        self.assertEqual(build_dataset.probe_sample_deficit(item), 0)


class Ipv6LandingTest(unittest.TestCase):
    def _patch(self, value: bool) -> None:
        patcher = mock.patch.object(build_dataset, "IPV6_ENABLED", value)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _item(self) -> dict:
        return {
            "ip": "10.0.0.1",
            "success": True,
            "supports_ipv4": False,
            "supports_ipv6": True,
            "probe_results": {
                "ipv4": {"exit": {"ip": "1.1.1.1", "country": "US", "asn": 1}},
                "ipv6": {"exit": {"ip": "2001:db8::1", "country": "DE", "asn": 2, "colo": "FRA"}},
            },
        }

    def test_default_filter_still_requires_ipv4_landing(self) -> None:
        self._patch(False)
        self.assertFalse(build_dataset.landing_supported(self._item()))
        self.assertEqual(build_dataset.exit_info(self._item())["country"], "US")

    def test_ipv6_enabled_requires_ipv6_landing(self) -> None:
        self._patch(True)
        self.assertTrue(build_dataset.landing_supported(self._item()))
        self.assertEqual(build_dataset.exit_info(self._item())["country"], "DE")
        enriched = build_dataset.enrich(self._item(), {"sources": ["s"], "country_hint": "US"}, build_dataset.default_stability())
        self.assertEqual(enriched["risk"]["country"], "DE")
        self.assertEqual(enriched["risk"]["exit_ip"], "2001:db8::1")

    def test_ip_history_success_uses_selected_landing(self) -> None:
        item = self._item()
        self._patch(False)
        self.assertFalse(build_dataset.ip_history_success(item)[0])
        self._patch(True)
        self.assertTrue(build_dataset.ip_history_success(item)[0])

    def test_direct_https_fallback_is_disabled_in_ipv6_mode(self) -> None:
        self._patch(True)
        failed = {"ip": "10.0.0.1", "success": False, "error": "timeout"}
        with mock.patch.object(build_dataset, "check_cmliu", return_value=failed), \
                mock.patch.object(build_dataset, "check_https_direct") as direct:
            result = build_dataset.check_with_fallback("10.0.0.1")
        self.assertFalse(result["success"])
        direct.assert_not_called()


class Socks5ProxyTest(unittest.TestCase):
    def test_parse_socks5_proxy_accepts_host_port_and_scheme(self) -> None:
        self.assertEqual(build_dataset.parse_socks5_proxy("127.0.0.1:7890"), ("127.0.0.1", 7890))
        self.assertEqual(build_dataset.parse_socks5_proxy("socks5://127.0.0.1:7891/"), ("127.0.0.1", 7891))
        self.assertEqual(build_dataset.parse_socks5_proxy("[::1]:7890"), ("::1", 7890))
        self.assertIsNone(build_dataset.parse_socks5_proxy(""))

    def test_parse_socks5_proxy_rejects_bad_values(self) -> None:
        for value in ("127.0.0.1", "127.0.0.1:0", "127.0.0.1:70000", "127.0.0.1:abc"):
            with self.assertRaises(ValueError):
                build_dataset.parse_socks5_proxy(value)


class E2ELocalProbeTest(unittest.TestCase):
    def test_candidate_uses_median_and_jitter_of_ok_samples(self) -> None:
        samples = iter([
            {"verdict": "OK", "sec": 0.40, "colo": "FRA"},
            {"verdict": "OK", "sec": 0.60, "colo": "FRA"},
            {"verdict": "1034", "sec": 0.20, "colo": "FRA"},
        ])
        result = build_dataset.e2e_local_candidate(
            "10.0.0.1", "worker.example", "example.com", 5, "00000000-0000-0000-0000-000000000000",
            samples=3, tester=lambda *args: next(samples),
        )
        self.assertTrue(result["rtt_ok"])
        self.assertEqual(result["rtt_p50_ms"], 500)
        self.assertEqual(result["rtt_jitter_ms"], 200)
        self.assertEqual(result["rtt_samples"], 2)
        self.assertEqual(result["verdict"], "OK")

    def test_candidate_all_failed_records_verdict(self) -> None:
        result = build_dataset.e2e_local_candidate(
            "10.0.0.1", "worker.example", "example.com", 5, "00000000-0000-0000-0000-000000000000",
            samples=2, tester=lambda *args: {"verdict": "timeout", "sec": 5.0, "colo": ""},
        )
        self.assertFalse(result["rtt_ok"])
        self.assertEqual(result["rtt_samples"], 0)
        self.assertEqual(result["verdict"], "timeout")


class IpHistoryStorageTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._original = build_dataset.IP_HISTORY_PATH
        build_dataset.IP_HISTORY_PATH = Path(self._tmp.name) / "ip_history.json"
        self.addCleanup(self._restore)

    def _restore(self) -> None:
        build_dataset.IP_HISTORY_PATH = self._original
        self._tmp.cleanup()

    def _write(self, payload: dict) -> None:
        build_dataset.IP_HISTORY_PATH.write_text(json.dumps(payload), encoding="utf-8")

    def test_success_comes_from_probe_not_from_pool_membership(self) -> None:
        results = [
            {"ip": "1.1.1.1", "success": True, "supports_ipv4": True, "probe_attempted": True, "rtt_ok": True, "rtt_p50_ms": 120},
            {"ip": "2.2.2.2", "success": False, "supports_ipv4": False},
            {"ip": "3.3.3.3", "success": True, "supports_ipv4": True, "probe_attempted": True, "rtt_ok": False},
        ]

        history = build_dataset.update_ip_history(results, "2026-10-03T00:00:00+00:00")

        self.assertEqual(history["1.1.1.1"]["recent"], "1")
        self.assertEqual(history["1.1.1.1"]["lats"], "120")
        self.assertEqual(history["2.2.2.2"]["recent"], "0")
        self.assertEqual(history["3.3.3.3"]["recent"], "0")
        self.assertEqual(history["3.3.3.3"]["lats"], "")
        self.assertEqual(history["1.1.1.1"]["last_checked_at"], "2026-10-03T00:00:00+00:00")

    def test_window_is_bounded(self) -> None:
        checked_at = datetime.now(UTC).isoformat()
        results = [{"ip": "1.1.1.1", "success": True, "supports_ipv4": True, "probe_attempted": True, "rtt_ok": True, "rtt_p50_ms": 100}]
        history: dict = {}
        for _ in range(build_dataset.HISTORY_WINDOW + 10):
            build_dataset.IP_HISTORY_PATH.write_text(json.dumps(history), encoding="utf-8")
            history = build_dataset.update_ip_history(results, checked_at)

        self.assertLessEqual(len(history["1.1.1.1"]["recent"]), build_dataset.HISTORY_WINDOW)
        self.assertLessEqual(len(history["1.1.1.1"]["lats"].split(",")), build_dataset.HISTORY_LAT_WINDOW)

    def test_stale_records_are_pruned_on_load(self) -> None:
        self._write({
            "1.1.1.1": {"recent": "1", "lats": "100", "last_checked_at": "2026-01-01T00:00:00+00:00"},
            "2.2.2.2": {"recent": "1", "lats": "100", "last_checked_at": datetime.now(UTC).isoformat()},
            "3.3.3.3": {"checks": [{"checked_at": "2026-01-01T00:00:00+00:00", "success": True, "latency_ms": 50}]},
        })

        loaded = build_dataset.load_ip_history()

        self.assertNotIn("1.1.1.1", loaded)
        self.assertIn("2.2.2.2", loaded)
        self.assertNotIn("3.3.3.3", loaded)

    def test_legacy_checks_record_is_migrated(self) -> None:
        checked_at = datetime.now(UTC).isoformat()
        self._write({
            "5.5.5.5": {
                "checks": [
                    {"checked_at": checked_at, "success": True, "latency_ms": 80},
                    {"checked_at": checked_at, "success": False, "latency_ms": None},
                ],
                "last_checked_at": checked_at,
            },
        })

        loaded = build_dataset.load_ip_history()
        record = loaded["5.5.5.5"]

        self.assertNotIn("checks", record)
        self.assertEqual(record["recent"], "10")
        self.assertEqual(record["lats"], "80")
        self.assertEqual(record["success_rate_7d"], 0.5)
        self.assertEqual(record["avg_latency_ms_recent"], 80.0)

    def test_throughput_is_recorded_carried_forward_and_expired(self) -> None:
        checked_at = datetime.now(UTC).isoformat()
        results = [
            {"ip": "1.1.1.1", "success": True, "supports_ipv4": True, "probe_attempted": True, "rtt_ok": True, "rtt_p50_ms": 100}
        ]

        recorded = build_dataset.update_ip_history(
            results, checked_at, {"1.1.1.1": {"ok": True, "mbps": 7.5, "bytes": 10485760}}
        )
        self.assertEqual(recorded["1.1.1.1"]["mbps"], 7.5)
        self.assertEqual(recorded["1.1.1.1"]["mbps_at"], checked_at)

        self._write(recorded)
        carried = build_dataset.update_ip_history(results, checked_at, {"1.1.1.1": {"ok": False, "mbps": None}})
        self.assertEqual(carried["1.1.1.1"]["mbps"], 7.5)

        self._write(recorded)
        reloaded = build_dataset.load_ip_history()
        self.assertEqual(reloaded["1.1.1.1"]["mbps"], 7.5)

        recorded["1.1.1.1"]["mbps_at"] = "2020-01-01T00:00:00+00:00"
        self._write(recorded)
        expired = build_dataset.update_ip_history(results, checked_at, {})
        self.assertIsNone(expired["1.1.1.1"]["mbps"])
        self.assertIsNone(expired["1.1.1.1"]["mbps_at"])


class RegressionP0Test(unittest.TestCase):
    """2026-10 审计发现的 P0/P1 问题回归测试。"""

    def _with_docs(self, files: dict):
        tmp = tempfile.TemporaryDirectory()
        docs = Path(tmp.name)
        for name, payload in files.items():
            (docs / name).write_text(payload if isinstance(payload, str) else json.dumps(payload), encoding="utf-8")
        saved = (build_dataset.DOCS, build_dataset.STATE_PATH, build_dataset.CURRENT_PATH, build_dataset.HISTORY_PATH)
        build_dataset.DOCS = docs
        build_dataset.STATE_PATH = docs / "state.json"
        build_dataset.CURRENT_PATH = docs / "current.txt"
        build_dataset.HISTORY_PATH = docs / "history.json"

        def restore():
            build_dataset.DOCS, build_dataset.STATE_PATH, build_dataset.CURRENT_PATH, build_dataset.HISTORY_PATH = saved
            tmp.cleanup()
        self.addCleanup(restore)

    def test_degraded_current_keeps_last_known_country_and_counts_failure(self) -> None:
        self._with_docs({
            "state.json": {"current_ip": "9.9.9.9", "status": "healthy", "failure_count": 0},
            "current.txt": "9.9.9.9\n",
            "history.json": [],
            "current.json": {"current": {"ip": "9.9.9.9", "risk": {"country": "US", "asn": 16276, "colo": "SEA"}}},
        })
        other = make_item("10.0.0.1")
        current, state, _ = build_dataset.select_current([other], [{"ip": "9.9.9.9", "success": False, "error": "timeout"}])
        self.assertEqual(current["ip"], "9.9.9.9")
        self.assertEqual(state["status"], "degraded")
        self.assertEqual(state["failure_count"], 1)
        self.assertEqual(current["risk"]["country"], "US")  # 审计国家门不再因 None 失败
        self.assertTrue(current["risk"]["stale"])

    def test_second_consecutive_failure_fails_over(self) -> None:
        self._with_docs({
            "state.json": {"current_ip": "9.9.9.9", "status": "degraded", "failure_count": 1},
            "current.txt": "9.9.9.9\n",
            "history.json": [],
        })
        other = make_item("10.0.0.1")
        current, state, history = build_dataset.select_current([other], [{"ip": "9.9.9.9", "success": False}])
        self.assertEqual(current["ip"], "10.0.0.1")
        self.assertEqual(state["failure_count"], 0)
        self.assertEqual(history[0]["from"], "9.9.9.9")

    def test_hard_failed_current_switches_immediately(self) -> None:
        self._with_docs({
            "state.json": {"current_ip": "9.9.9.9", "status": "healthy", "failure_count": 0},
            "current.txt": "9.9.9.9\n",
            "history.json": [],
        })
        other = make_item("10.0.0.1")
        current, state, history = build_dataset.select_current([other], [], hard_failed={"9.9.9.9"})
        self.assertEqual(current["ip"], "10.0.0.1")
        self.assertEqual(state["failure_count"], 0)
        self.assertEqual(history[0]["reason"], "current_failed_e2e_1034")

    def test_candidate_budget_is_not_ip_string_ordered(self) -> None:
        rows = [{"ip": f"{a}.0.0.{b}", "sources": ["s"]} for a in (1, 50, 99, 150, 216) for b in range(1, 21)]
        key = build_dataset.candidate_priority_key({}, day="20261017")
        kept = sorted(rows, key=key)[:50]
        first_octets = {r["ip"].split(".")[0] for r in kept}
        self.assertTrue({"50", "99"} & first_octets)  # 旧逻辑只会留下 1.x 和 150/216 之前的地址
        self.assertNotEqual([r["ip"] for r in kept], sorted(r["ip"] for r in rows)[:50])

    def test_candidate_budget_priority_order(self) -> None:
        hist = {"8.8.8.8": {"recent": "1"}}
        rows = [
            {"ip": "7.7.7.7", "sources": ["s"]},
            {"ip": "8.8.8.8", "sources": ["s"]},
            {"ip": "6.6.6.6", "sources": ["s"], "country_hint": "US"},
            {"ip": "5.5.5.5", "sources": ["current_dns"]},
        ]
        ordered = [r["ip"] for r in sorted(rows, key=build_dataset.candidate_priority_key(hist, day="20261017"))]
        self.assertEqual(ordered[:3], ["5.5.5.5", "8.8.8.8", "6.6.6.6"])

    def test_non_target_region_domains_are_detected(self) -> None:
        self.assertEqual(build_dataset.domain_region_hint("ProxyIP.SG.CMLiussss.net"), "SG")
        self.assertEqual(build_dataset.domain_region_hint("ProxyIP.US.CMLiussss.net"), "US")
        self.assertEqual(build_dataset.domain_region_hint("us-proxyip.bestcf.eu.cc"), "US")
        self.assertEqual(build_dataset.domain_region_hint("de-proxyip.bestcf.eu.cc"), "DE")
        self.assertEqual(build_dataset.domain_region_hint("sg-proxyip.bestcf.eu.cc"), "SG")
        self.assertIsNone(build_dataset.domain_region_hint("ts.hpc.tw"))
        self.assertIsNone(build_dataset.domain_region_hint("sjc.o00o.ooo"))
        domains = {
            domain
            for source in build_dataset.PROXYIP_DOMAIN_SOURCES
            for domain in source["domains"]
        }
        for domain in (
            "us-proxyip.bestcf.eu.cc",
            "de-proxyip.bestcf.eu.cc",
            "sg-proxyip.bestcf.eu.cc",
            "sjc.o00o.ooo",
            "pyip.ygkkk.dpdns.org",
            "bpb.yousef.isegaro.com",
            "ip.111000.de5.net",
        ):
            self.assertIn(domain, domains)

    def test_asn_cap_never_drops_current_ip(self) -> None:
        items = [make_item(f"10.0.0.{i}") for i in range(1, 6)]  # 同 ASN=1
        kept = build_dataset.limit_asn_spread(items, max_per_asn=2, keep={"10.0.0.5"})
        self.assertIn("10.0.0.5", [x["ip"] for x in kept])
        dropped = build_dataset.limit_asn_spread(items, max_per_asn=2)
        self.assertNotIn("10.0.0.5", [x["ip"] for x in dropped])

    def test_fallback_never_counts_as_healthy_current_or_history_success(self) -> None:
        fallback = build_dataset.enrich({
            "ip": "2.2.2.2", "success": True, "supports_ipv4": True, "latency_ms": 100,
            "country": "US", "cf_bot_score": 95, "method": "direct_https", "fallback_unverified": True,
        }, {"sources": ["fallback"]})
        self.assertFalse(build_dataset.current_quality_ok(fallback))
        self.assertFalse(build_dataset.ip_history_success(fallback)[0])


class ScrubPublishedTest(unittest.TestCase):
    def test_removes_checker_at_every_level(self) -> None:
        payload = {
            "summary": {"checker": "https://check.example.com/check",
                        "checkers": ["https://check.example.com/check"], "valid_count": 1},
            "valid_ips": [{"ip": "1.2.3.4", "checker": "https://check.example.com/check", "latency_ms": 10}],
            "current": {"ip": "1.2.3.4", "checker": "https://check.example.com/check"},
            "standby": [{"ip": "5.6.7.8", "checker_error": False}],
        }
        scrubbed = build_dataset.scrub_published(payload)
        self.assertNotIn("checker", scrubbed["summary"])
        self.assertNotIn("checkers", scrubbed["summary"])
        self.assertNotIn("checker", scrubbed["valid_ips"][0])
        self.assertNotIn("checker", scrubbed["current"])
        self.assertEqual(scrubbed["summary"]["valid_count"], 1)
        self.assertEqual(scrubbed["valid_ips"][0]["latency_ms"], 10)
        # checker_error 不是接口地址，保留
        self.assertIn("checker_error", scrubbed["standby"][0])

    def test_does_not_mutate_input(self) -> None:
        payload = {"valid_ips": [{"ip": "1.2.3.4", "checker": "https://check.example.com/check"}]}
        build_dataset.scrub_published(payload)
        self.assertEqual(payload["valid_ips"][0]["checker"], "https://check.example.com/check")

    def _patch_checker_apis(self) -> None:
        saved = {"CHECK_APIS": build_dataset.CHECK_APIS, "CHECK_API": build_dataset.CHECK_API}
        for name, value in {"CHECK_APIS": ["https://check.example.com/check"],
                            "CHECK_API": "https://check.example.com/check"}.items():
            setattr(build_dataset, name, value)

        def restore() -> None:
            for name, value in saved.items():
                setattr(build_dataset, name, value)
        self.addCleanup(restore)

    def test_redacts_checker_url_inside_strings(self) -> None:
        self._patch_checker_apis()
        payload = {
            "error": "HTTPError: https://check.example.com/check?proxyip=1.2.3.4 failed",
            "nested": [{"note": "via https://check.example.com/check"}],
        }
        scrubbed = build_dataset.scrub_published(payload)
        self.assertNotIn("check.example.com", json.dumps(scrubbed))
        self.assertEqual(scrubbed["error"], "HTTPError: <checker-api>?proxyip=1.2.3.4 failed")
        self.assertEqual(scrubbed["nested"][0]["note"], "via <checker-api>")
        # 输入不变
        self.assertIn("check.example.com", payload["error"])

    def test_redacts_bare_checker_host_case_insensitively(self) -> None:
        self._patch_checker_apis()
        for text in ("check.example.com DNS fail", "HTTPS://CHECK.EXAMPLE.COM/other"):
            scrubbed = build_dataset.scrub_published(text)
            self.assertNotIn("example.com", scrubbed.lower())

    def test_log_checker_errors_does_not_print_checker_address(self) -> None:
        self._patch_checker_apis()
        results = [{
            "checker_error": True,
            "checker": "https://check.example.com/check",
            "error": "boom https://check.example.com/check?proxyip=1.2.3.4",
        }]
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            build_dataset.log_checker_errors(results, "final")
        text = out.getvalue()
        self.assertNotIn("check.example.com", text)
        self.assertIn("checker#0", text)

    def test_write_outputs_published_jsons_are_scrubbed(self) -> None:
        self._patch_checker_apis()
        with tempfile.TemporaryDirectory() as tmp:
            docs = Path(tmp) / "docs"
            saved = {"DOCS": build_dataset.DOCS, "IP_HISTORY_PATH": build_dataset.IP_HISTORY_PATH}
            for name, value in {"DOCS": docs, "IP_HISTORY_PATH": docs / "ip_history.json"}.items():
                setattr(build_dataset, name, value)

            def restore_docs() -> None:
                for name, value in saved.items():
                    setattr(build_dataset, name, value)
            self.addCleanup(restore_docs)
            checker = "https://check.example.com/check"
            current = {"ip": "1.2.3.4", "checker": checker, "risk": {"asn": 1},
                       "portRemote": 443, "selection_reason": "test"}
            valid_item = {**current, "error": f"via {checker}"}
            out = {
                "valid_ips": [valid_item],
                "summary": {"checked_at": "2026-12-19T00:00:00+00:00", "checker": checker, "checkers": [checker]},
                "all_results": [{"ip": "1.2.3.4", "success": True, "supports_ipv4": True, "checker": checker}],
            }
            build_dataset.write_outputs(out, current, {"current_ip": "1.2.3.4", "checker": checker},
                                        [{"ip": "1.2.3.4", "checker": checker}])
            for name in ("full.json", "current.json", "state.json", "history.json", "ip_history.json"):
                text = (docs / name).read_text(encoding="utf-8")
                self.assertNotIn("check.example.com", text, name)
                self.assertNotIn('"checker"', text, name)
                self.assertNotIn('"checkers"', text, name)
            full = json.loads((docs / "full.json").read_text(encoding="utf-8"))
            self.assertEqual(len(full["valid_ips"]), 1)
            self.assertEqual(full["valid_ips"][0]["error"], "via <checker-api>")

    def test_enrich_publishes_exit_colo_not_candidate_colo(self) -> None:
        item = {
            "ip": "1.2.3.4",
            "success": True,
            "supports_ipv4": True,
            "latency_ms": 100,
            "colo": "IAD",
            "probe_results": {"ipv4": {"exit": {
                "country": "SG",
                "colo": "SIN",
                "asn": 1,
                "botManagement": {"score": 95, "corporateProxy": False, "verifiedBot": False},
            }}},
        }
        enriched = build_dataset.enrich(item, {"sources": ["test"]})
        self.assertEqual(enriched["colo"], "SIN")
        self.assertEqual(enriched["risk"]["colo"], "SIN")
        self.assertEqual(enriched["risk"]["exit_colo"], "SIN")
        self.assertEqual(enriched["risk"]["candidate_colo"], "IAD")

    def test_write_outputs_writes_sg_de_us_lists_and_dns_toggle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            docs = Path(tmp) / "docs"
            saved = {"DOCS": build_dataset.DOCS, "IP_HISTORY_PATH": build_dataset.IP_HISTORY_PATH}
            for name, value in {"DOCS": docs, "IP_HISTORY_PATH": docs / "ip_history.json"}.items():
                setattr(build_dataset, name, value)

            def restore_docs() -> None:
                for name, value in saved.items():
                    setattr(build_dataset, name, value)
            self.addCleanup(restore_docs)

            sg = make_item("1.1.1.1", country="SG", colo="SIN")
            de = make_item("2.2.2.2", country="DE", colo="FRA")
            us = make_item("3.3.3.3", country="US", colo="IAD")
            out = {
                "valid_ips": [sg, de, us],
                "summary": {"checked_at": "2026-12-24T00:00:00+00:00"},
                "all_results": [],
            }
            build_dataset.write_outputs(out, de, {"current_ip": "2.2.2.2"}, [], include_sg=False)

            self.assertEqual((docs / "sg.txt").read_text(encoding="utf-8"), "1.1.1.1\n")
            self.assertEqual((docs / "de.txt").read_text(encoding="utf-8"), "2.2.2.2\n")
            self.assertEqual((docs / "us.txt").read_text(encoding="utf-8"), "3.3.3.3\n")
            self.assertEqual((docs / "all.txt").read_text(encoding="utf-8").splitlines(), ["1.1.1.1", "2.2.2.2", "3.3.3.3"])
            records = json.loads((docs / "dns-records.json").read_text(encoding="utf-8"))
            self.assertEqual([(r["country"], r["content"]) for r in records], [("DE", "2.2.2.2"), ("US", "3.3.3.3")])
            state = json.loads((docs / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(state["selected_by_country"], {"DE": "2.2.2.2", "US": "3.3.3.3", "SG": "1.1.1.1"})
            self.assertEqual(state["dns_ips"], ["2.2.2.2", "3.3.3.3"])
            self.assertFalse(state["dns_include_sg"])
            manifest = json.loads((docs / "kv-manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["sg_txt"], "docs/sg.txt")
            self.assertEqual(manifest["de_txt"], "docs/de.txt")
            self.assertEqual(manifest["us_txt"], "docs/us.txt")

            build_dataset.write_outputs(out, de, {"current_ip": "2.2.2.2"}, [], include_sg=True)
            records = json.loads((docs / "dns-records.json").read_text(encoding="utf-8"))
            self.assertEqual([(r["country"], r["content"]) for r in records],
                             [("DE", "2.2.2.2"), ("US", "3.3.3.3"), ("SG", "1.1.1.1")])
            state = json.loads((docs / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(state["selected_by_country"]["SG"], "1.1.1.1")
            self.assertEqual(state["dns_ips"], ["2.2.2.2", "3.3.3.3", "1.1.1.1"])
            self.assertTrue(state["dns_include_sg"])


class E2EFilterTest(unittest.TestCase):
    def test_filter_excludes_non_ok_and_records_verdicts(self) -> None:
        items = [{"ip": "1.1.1.1"}, {"ip": "2.2.2.2"}, {"ip": "3.3.3.3"}, {"ip": "4.4.4.4"}]
        fake = {
            "1.1.1.1": {"verdict": "OK", "sec": 1.234, "colo": "SIN"},
            "2.2.2.2": {"verdict": "1034", "sec": 0.5, "colo": "FRA"},
            "3.3.3.3": {"verdict": "timeout", "sec": 12.0, "colo": ""},
            "4.4.4.4": {"verdict": "ws-fail", "sec": 0.1, "colo": ""},
        }
        kept, stats = build_dataset.filter_e2e_verified(
            items,
            host="worker.example",
            uuid_str="00000000-0000-0000-0000-000000000000",
            target="example.com",
            workers=2,
            timeout=1,
            tester=lambda ip, *args: fake[ip],
        )
        self.assertEqual([x["ip"] for x in kept], ["1.1.1.1"])
        self.assertEqual(kept[0]["e2e"], {"verdict": "OK", "latency_ms": 1234, "colo": "SIN"})
        self.assertEqual(stats["tested"], 4)
        self.assertEqual(stats["passed"], 1)
        self.assertEqual(stats["excluded"], 3)
        self.assertEqual(stats["verdicts"], {"OK": 1, "1034": 1, "timeout": 1, "ws-fail": 1})
        self.assertEqual(stats["excluded_ips"], ["2.2.2.2", "3.3.3.3", "4.4.4.4"])

    def test_filter_checks_all_target_regions(self) -> None:
        items = [
            {"ip": "1.1.1.1", "risk": {"country": "US"}},
            {"ip": "2.2.2.2", "risk": {"country": "DE"}},
            {"ip": "3.3.3.3", "risk": {"country": "SG"}},
            {"ip": "4.4.4.4", "risk": {"country": "US"}},
        ]
        fake = {
            "1.1.1.1": {"verdict": "OK", "sec": 0.5, "colo": "IAD"},
            "2.2.2.2": {"verdict": "1034", "sec": 0.5, "colo": "FRA"},
            "3.3.3.3": {"verdict": "OK", "sec": 0.7, "colo": "SIN"},
            "4.4.4.4": {"verdict": "1034", "sec": 0.5, "colo": "IAD"},
        }
        kept, stats = build_dataset.filter_e2e_verified(
            items,
            host="worker.example",
            uuid_str="00000000-0000-0000-0000-000000000000",
            target="example.com",
            workers=2,
            timeout=1,
            tester=lambda ip, *args: fake[ip],
            countries={"US", "DE", "SG"},
        )
        self.assertEqual([x["ip"] for x in kept], ["1.1.1.1", "3.3.3.3"])
        self.assertEqual(kept[0]["e2e"], {"verdict": "OK", "latency_ms": 500, "colo": "IAD"})
        self.assertEqual(kept[1]["e2e"], {"verdict": "OK", "latency_ms": 700, "colo": "SIN"})
        self.assertEqual(stats["countries"], ["DE", "SG", "US"])
        self.assertEqual(stats["tested"], 4)
        self.assertEqual(stats["passed"], 2)
        self.assertEqual(stats["excluded"], 2)
        self.assertEqual(stats["verdicts"], {"OK": 2, "1034": 2})
        self.assertEqual(stats["excluded_ips"], ["2.2.2.2", "4.4.4.4"])

    def test_tester_exception_excludes_candidate(self) -> None:
        def broken(ip, *args):
            raise RuntimeError("boom")

        items = [{"ip": "1.1.1.1"}, {"ip": "2.2.2.2"}]
        kept, stats = build_dataset.filter_e2e_verified(
            items,
            host="worker.example",
            uuid_str="00000000-0000-0000-0000-000000000000",
            target="example.com",
            workers=2,
            timeout=1,
            tester=broken,
        )
        self.assertEqual(kept, [])
        self.assertEqual(stats["verdicts"], {"err": 2})
        self.assertEqual(stats["excluded_ips"], ["1.1.1.1", "2.2.2.2"])


if __name__ == "__main__":
    unittest.main()
