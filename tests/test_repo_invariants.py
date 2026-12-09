"""Repository hygiene, security and brand-asset invariant tests."""

from __future__ import annotations

import re
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class RepoInvariantTests(unittest.TestCase):
    def test_gitignore_excludes_secrets_and_local_media(self):
        ignore = (ROOT / ".gitignore").read_text(encoding="utf-8")
        lines = {line.strip() for line in ignore.splitlines() if line.strip() and not line.strip().startswith("#")}
        self.assertIn(".env", lines)
        self.assertTrue("_local/" in lines or "_local" in lines)
        self.assertIn("site/es-ley/data/", lines)

    def test_no_tracked_env_or_local_artifacts_or_hardcoded_api_keys(self):
        tracked = subprocess.check_output(["git", "ls-files"], cwd=ROOT, text=True).splitlines()
        self.assertNotIn(".env", tracked)
        self.assertFalse(any(p.startswith("_local/") for p in tracked), "tracked file under _local/")
        self.assertFalse(any(p.startswith("site/es-ley/data/") for p in tracked), "tracked audit export")
        secret_re = re.compile(r"(?:MISTRAL|ANTHROPIC)_API_KEY\s*=\s*['\"]?[A-Za-z0-9_\-]{20,}")
        for rel in tracked:
            path = ROOT / rel
            if path.suffix in {".py", ".js", ".html", ".css", ".json", ".toml", ".sh", ".zsh", ".yml", ".yaml"}:
                content = path.read_text(encoding="utf-8", errors="ignore")
                self.assertIsNone(secret_re.search(content), f"possible API key literal in {rel}")

    def test_audit_tests_are_discoverable(self):
        suite = unittest.TestLoader().discover(str(ROOT / "tests/audit_es"), top_level_dir=str(ROOT / "tests"))
        self.assertGreater(suite.countTestCases(), 0)

    def test_brand_lever_and_assets_exist(self):
        brand_js = (ROOT / "web" / "brand.js").read_text(encoding="utf-8")
        lever_match = re.search(r"const\s+BRAND_LEVER\s*=\s*(\d+)\s*;", brand_js)
        self.assertIsNotNone(lever_match, "BRAND_LEVER declaration missing from web/brand.js")
        lever = int(lever_match.group(1))
        assets = re.findall(r'(?:logo|icon):\s*"([^"]+)"', brand_js)
        self.assertGreaterEqual(len(assets), 4)
        self.assertIn(lever, (0, 1))
        for rel in assets:
            self.assertTrue((ROOT / "web" / rel).is_file(), f"missing brand asset web/{rel}")


if __name__ == "__main__":
    unittest.main()
