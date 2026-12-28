from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = (ROOT / ".github" / "workflows" / "proxyip-auto-update.yml").read_text(encoding="utf-8")


class DeployConfigTest(unittest.TestCase):
    def test_ci_e2e_uses_the_unban_edgetunnel_worker(self) -> None:
        self.assertIn('EDT_HOST_VALUE: "unban.181300.xyz"', WORKFLOW)
        self.assertNotIn("secrets.EDT_HOST", WORKFLOW)
        self.assertIn("EDT_UUID_VALUE: ${{ secrets.EDT_UUID }}", WORKFLOW)


if __name__ == "__main__":
    unittest.main()
