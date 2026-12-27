from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class ValidateOutputsTest(unittest.TestCase):
    def test_validate_outputs_script_passes(self) -> None:
        docs = ROOT / "docs"
        full = json.loads((docs / "full.json").read_text(encoding="utf-8"))
        state = json.loads((docs / "state.json").read_text(encoding="utf-8"))
        dns_record = json.loads((docs / "dns-records.json").read_text(encoding="utf-8"))[0]

        # 产物已按部署目标地区生成；测试脚本不能假设默认 US / proxyip。
        env = os.environ.copy()
        countries = [str(x).upper() for x in full.get("summary", {}).get("target_countries") or [] if x]
        if countries:
            env["PROXYIP_TARGET_COUNTRIES"] = ",".join(countries)
        record_label = str(dns_record.get("name") or "").split(".")[0]
        if record_label:
            env["PROXYIP_RECORD_NAME"] = f"{record_label}.example.com"
        if "dns_include_jp" in state:
            env["PROXYIP_DNS_INCLUDE_JP"] = "true" if state.get("dns_include_jp") else "false"
        else:
            env["PROXYIP_DNS_INCLUDE_SG"] = "true" if state.get("dns_include_sg") else "false"

        result = subprocess.run(
            [sys.executable, "scripts/validate_outputs.py"],
            cwd=ROOT,
            env=env,
            text=True,
            capture_output=True,
            check=True,
        )
        data = json.loads(result.stdout)
        self.assertTrue(data["ok"])
        self.assertGreaterEqual(data["valid_count"], 5)


if __name__ == "__main__":
    unittest.main()
