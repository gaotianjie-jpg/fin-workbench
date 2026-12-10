"""在临时仓库内验证公开边界，样例文件随测试结束清理。"""

import os
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/check_public.py"


class PublicFilesTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(dir=ROOT)
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.repo = self.base / "repo"
        self.repo.mkdir()
        self.deny = self.base / "list.txt"
        self.git("init", "-q")

    def git(self, *args):
        subprocess.run(["git", *args], cwd=self.repo, check=True, capture_output=True)

    def scan(self, *args):
        return subprocess.run(
            [sys.executable, "-B", str(SCRIPT), "--denylist", str(self.deny), *args],
            cwd=self.repo, capture_output=True, text=True, check=False,
            env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"},
        )

    def test_staged_content_and_optional_denylist(self):
        name = self.repo / "example.txt"
        name.write_text("虚构样本甲")
        self.git("add", "example.txt")
        name.write_text("已修改")
        self.assertEqual(self.scan("--staged").returncode, 0)
        self.deny.write_text("虚构样本甲\n")
        result = self.scan("--staged")
        self.assertEqual(result.returncode, 1)
        self.assertNotIn("虚构样本甲", result.stderr)
        self.assertEqual(self.scan().returncode, 0)

    def test_pdf_and_size(self):
        (self.repo / "fake.PdF").touch()
        (self.repo / "renamed.txt").write_bytes(b"%PDF-1.4")
        with (self.repo / "large.bin").open("wb") as stream:
            stream.truncate(5 * 1024 * 1024 + 1)
        result = self.scan()
        self.assertEqual(result.returncode, 1)
        for filename in ("fake.PdF", "renamed.txt", "large.bin"):
            self.assertIn(filename, result.stderr)
