"""Check the release guardrails and optionally inspect a built bundle."""

import hashlib
import json
import tempfile
import os
import tomllib
import unittest
from email.parser import BytesParser
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from scripts import build_release


class ReleaseTests(unittest.TestCase):
    def test_visible_version_matches_project(self):
        root = build_release.ROOT
        project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]
        for path in ("README.md", "src/ashare_quant/web/static/index.html"):
            with self.subTest(path=path):
                self.assertIn("v" + project["version"], (root / path).read_text(encoding="utf-8"))

    def test_rejects_uncommitted_qlib(self):
        with patch.object(build_release, "git", side_effect=["abc", " M qlib/data/data.py"]):
            with self.assertRaisesRegex(SystemExit, "未提交"):
                build_release.pinned_commit()

    def test_rejects_different_gitlink(self):
        with patch.object(build_release, "git", side_effect=["abc", "", "def"]):
            with self.assertRaisesRegex(SystemExit, "不一致"):
                build_release.pinned_commit()

    def test_rejects_uncommitted_project(self):
        with patch.object(build_release, "git", side_effect=["abc", "", "abc", " M src/ashare_quant/paper.py"]):
            with self.assertRaisesRegex(SystemExit, "主仓库"):
                build_release.build()

    def test_runtime_and_source_metadata_without_wheel(self):
        from ashare_quant import provenance
        from ashare_quant.config import TRADING_DEFAULTS

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("configs", "bundle", "package"):
                (root / name).mkdir()
            runtime = {"trading": {"slippage_bps": 7}, "cleanup": {"auto_clean": True, "days": 30}}
            runtime["market"] = {"auto_update": True, "update_time": "20:30", "retry_count": 2}
            (root / "configs/runtime.json").write_text(json.dumps(runtime))
            with patch.object(build_release, "ROOT", root):
                build_release.write_release_config(root / "bundle", root / "package")
            shipped = json.loads((root / "bundle/configs/runtime.json").read_text())
            self.assertEqual(shipped["trading"], {**TRADING_DEFAULTS, "slippage_bps": 7})
            self.assertFalse(shipped["cleanup"]["auto_clean"])
            self.assertEqual(shipped["cleanup"]["days"], 30)
            self.assertEqual(shipped["resources"]["max_concurrent_jobs"], 1)
            self.assertEqual(shipped["resources"]["job_timeout_minutes"], 30)
            self.assertEqual(shipped["market"], dict(auto_update=False, update_time="20:30", timezone="Asia/Shanghai",
                                                     retry_count=2, retry_interval_minutes=60))
            expected = provenance.project_info()
            with patch.object(provenance, "PACKAGE", root / "package"):
                self.assertEqual(provenance.project_info(), expected)

    @unittest.skipUnless(os.getenv("RELEASE_DIR"), "设置 RELEASE_DIR 以检查发布包")
    def test_release_wheels(self):
        bundle = Path(os.environ["RELEASE_DIR"])
        self.assertTrue((bundle / "config.schema.json").is_file())
        self.assertFalse(json.loads((bundle / "configs/runtime.json").read_text())["cleanup"]["auto_clean"])
        self.assertFalse(json.loads((bundle / "configs/runtime.json").read_text())["market"]["auto_update"])
        self.assertTrue((bundle / "configs/strategies/compare.json").is_file())
        self.assertTrue((bundle / "configs/strategies/allocation.json").is_file())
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
                if metadata["Name"] == "quant-seed":
                    self.assertIn("ashare_quant/_build_info.json", archive.namelist())
                    self.assertIn("ashare_quant/report.css", archive.namelist())
                    self.assertIn("ashare_quant/report.js", archive.namelist())
                    for module in (
                        "qlib_ops.py", "runtime.py", "resources.py", "run_store.py", "signal_tracks.py",
                        "risk.py", "risk_store.py", "risk_engine.py",
                        "allocation.py", "signals.py", "paper.py", "paper_store.py", "paper_schedule.py", "paper_engine.py",
                        "monitoring.py", "web/access.py", "web/tracking.py", "web/combinations.py",
                        "web/research_overview.py", "web/paper.py", "web/factor_ai.py", "web/ai_config.py",
                        "web/candidates.py", "web/candidates_lifecycle.py", "web/screening.py", "web/screening_plan.py",
                        "web/regimes.py", "web/daily.py", "web/research_memory.py",
                        "web/routes/__init__.py", "web/routes/system.py", "web/routes/runs.py",
                        "web/routes/research.py", "web/routes/trading.py",
                        "research/factor.py", "research/labels.py", "research/regime.py",
                        "research/lab.py", "research/lab_catalog.py", "research/lab_compiler.py", "research/lab_store.py",
                        "strategies/_expressions.py",
                    ):
                        self.assertIn(f"ashare_quant/{module}", archive.namelist())
                    for name in ("low_volatility", "multi_factor", "volume_momentum", "amplitude", "ma_deviation",
                                 "volume_ratio", "rsv", "rank", "corr", "sump", "beta", "kmid"):
                        for ext in ("json", "py"):
                            self.assertIn(f"ashare_quant/strategies/{name}.{ext}", archive.namelist())
                    for asset in (
                        "index.html", "http.js", "backtest-views.js", "backtest-form.js", "app.js",
                        "benchmark.js", "batch.js", "market.js", "quality.js", "attribution.js",
                        "factor-charts.js", "factor-lab.js", "factor.js", "factor-ai.js",
                        "candidates.js", "combinations.js", "overview.js", "regimes.js",
                        "screening.js", "daily.js", "signals.js", "paper.js", "style.css",
                    ):
                        self.assertIn(f"ashare_quant/web/static/{asset}", archive.namelist())
        self.assertEqual(set(packages), {"pyqlib", "quant-seed"})
        version = packages["pyqlib"]["Version"]
        self.assertTrue(version.endswith("+quantseed.g" + build_release.pinned_commit()))
        self.assertIn("pyqlib==" + version, packages["quant-seed"].get_all("Requires-Dist"))
