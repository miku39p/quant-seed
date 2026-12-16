"""Check the release guardrails and optionally inspect a built bundle."""

import hashlib
import os
import unittest
from email.parser import BytesParser
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from scripts import build_release


class ReleaseTests(unittest.TestCase):
    def test_rejects_uncommitted_qlib(self):
        with patch.object(build_release, "git", side_effect=["abc", " M qlib/data/data.py"]):
            with self.assertRaisesRegex(SystemExit, "未提交"):
                build_release.pinned_commit()

    def test_rejects_different_gitlink(self):
        with patch.object(build_release, "git", side_effect=["abc", "", "def"]):
            with self.assertRaisesRegex(SystemExit, "不一致"):
                build_release.pinned_commit()

    @unittest.skipUnless(os.getenv("RELEASE_DIR"), "设置 RELEASE_DIR 以检查发布包")
    def test_release_wheels(self):
        bundle = Path(os.environ["RELEASE_DIR"])
        self.assertTrue((bundle / "config.schema.json").is_file())
        self.assertTrue((bundle / "configs/strategies/compare.json").is_file())
        requirements = (bundle / "requirements.txt").read_text()
        self.assertNotIn("refs/qlib", requirements)
        self.assertNotIn("-e ", requirements)
        packages = {}
        for wheel in bundle.glob("*.whl"):
            digest = hashlib.sha256(wheel.read_bytes()).hexdigest()
            self.assertIn(f"./{wheel.name} --hash=sha256:{digest}", requirements)
            with ZipFile(wheel) as archive:
                info, = [p for p in archive.namelist() if p.endswith(".dist-info/METADATA")]
                metadata = BytesParser().parsebytes(archive.read(info))
                packages[metadata["Name"]] = metadata
        self.assertEqual(set(packages), {"pyqlib", "quant-seed"})
        version = packages["pyqlib"]["Version"]
        self.assertTrue(version.endswith("+quantseed.g" + build_release.pinned_commit()))
        self.assertIn("pyqlib==" + version, packages["quant-seed"].get_all("Requires-Dist"))
