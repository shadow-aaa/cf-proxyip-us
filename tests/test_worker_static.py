from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKER = (ROOT / "worker.js").read_text(encoding="utf-8")


class WorkerStaticTest(unittest.TestCase):
    def test_token_uses_no_store_and_no_default_legacy(self) -> None:
        self.assertIn("private, no-store", WORKER)
        self.assertIn("ALLOW_LEGACY_DATE_TOKEN", WORKER)
        self.assertIn("PROXYIP_SECRET is not configured", WORKER)
        self.assertNotIn("return reply(json({ token: today", WORKER)

    def test_bearer_auth_and_cors_are_scoped(self) -> None:
        self.assertIn("Authorization: Bearer TOKEN", WORKER)
        self.assertIn("function bearerToken", WORKER)
        self.assertIn("if (allowCors) headers.set(\"access-control-allow-origin\", \"*\")", WORKER)
        bare_cors_lines = [line for line in WORKER.splitlines() if line.strip() == 'headers.set("access-control-allow-origin", "*");']
        self.assertEqual(bare_cors_lines, [])

    def test_lightweight_kv_paths_are_configured(self) -> None:
        for key in ["current_txt", "standby_txt", "all_txt", "jp_txt", "de_txt", "us_txt", "top5_txt", "base64_txt", "v2ray_txt"]:
            self.assertIn(key, WORKER)
        self.assertIn("RESULT_CACHE_TTL_MS", WORKER)
        self.assertIn("loadTextKey", WORKER)

    def test_homepage_shows_jp_de_us_and_exit_colo(self) -> None:
        self.assertNotIn("ProxyIP US IPv4", WORKER)
        self.assertNotIn("proxyip.leilaomi.cc.cd", WORKER)
        for needle in ['href="/jp.txt"', 'href="/de.txt"', 'href="/us.txt"', '"/jp.txt": "JP"', '"/us.txt": "US"', "risk.exit_colo", "出口 Colo"]:
            self.assertIn(needle, WORKER)

    def test_dns_a_records_have_copy_button(self) -> None:
        self.assertIn('id="dns-ips"', WORKER)
        self.assertIn('id="copy-dns-btn"', WORKER)
        self.assertIn("function copyDnsIps()", WORKER)
        self.assertIn("function copyTextWithFallback(text, done)", WORKER)

    def test_homepage_latency_column_uses_worker_side_latency(self) -> None:
        self.assertIn("Worker 延迟 (ms)", WORKER)
        self.assertIn("item.worker_latency_ms", WORKER)
        self.assertIn("平均 Worker 延迟", WORKER)
        self.assertNotIn('escapeHtml(item.latency_ms ?? "")', WORKER)

    def test_access_cookie_is_signed_and_parsed_exactly(self) -> None:
        self.assertNotIn('ACCESS_VALUE', WORKER)
        self.assertNotIn('.includes(`${ACCESS_COOKIE}=', WORKER)
        self.assertIn("function verifyAccessCookie", WORKER)
        self.assertIn("function readCookie", WORKER)
        self.assertIn("cookie|${exp}", WORKER)

    def test_token_compare_is_constant_time_with_day_grace(self) -> None:
        self.assertIn("function timingSafeEqual", WORKER)
        self.assertIn("utcDay(-1)", WORKER)


if __name__ == "__main__":
    unittest.main()
