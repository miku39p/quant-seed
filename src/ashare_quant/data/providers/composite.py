"""Composable multi-source publishing with overlap validation."""

import hashlib
import math
import shutil
from pathlib import Path

import numpy as np

from .. import snapshot
from . import github as github_module
from .base import Progress, Provider, Release
from .tushare import FIELDS


class CompositeProvider:
    """Build from a primary source and validate it against full snapshots."""

    mode = "dual"

    def __init__(self, primary: Provider, validators: tuple[Provider, ...], overlap_days=3):
        if not validators:
            raise ValueError("组合来源至少需要一个校验来源")
        if any(provider.mode != "full" for provider in validators):
            raise ValueError("组合来源的校验来源必须支持全量快照")
        self.primary = primary
        self.validators = validators
        self.overlap_days = overlap_days
        self.key = "composite-" + "-".join(provider.key for provider in (primary, *validators))
        self.name = " + ".join(provider.name for provider in (primary, *validators))
        self._releases = None
        self.last_validation = None

    def latest(self):
        self.last_validation = None
        primary = self.primary.latest()
        validators = tuple(provider.latest() for provider in self.validators)
        self._releases = primary, validators
        digest = ":".join([self.key, primary.version, primary.sha256,
                            *(value for release in validators for value in (release.version, release.sha256))])
        size = max([primary.size, *(release.size for release in validators)])
        return Release(primary.target, size, hashlib.sha256(digest.encode()).hexdigest(), primary.target)

    @staticmethod
    def required_space(size, reserve):
        """Peak disk holds both the copied primary baseline and the validator archive + extract."""
        try:
            local_size = snapshot.describe(snapshot.current()).get("size", 0)
        except (OSError, ValueError):
            local_size = 0
        return github_module.required_space(size, reserve) + max(64 * 1024**2, int(local_size * 1.15))

    @staticmethod
    def _series(root, code, field, dates):
        path = root / "features" / code.lower() / f"{field}.day.bin"
        if not path.is_file() or path.is_symlink():
            return [math.nan] * len(dates)
        values = np.fromfile(path, dtype="<f4")
        if len(values) < 2 or not float(values[0]).is_integer():
            raise ValueError(f"行情文件偏移无效：{path}")
        offset = int(values[0])
        return [float(values[i - offset + 1]) if offset <= i < offset + len(values) - 1 else math.nan
                for i in dates]

    @staticmethod
    def _codes(root: Path):
        codes = []
        seen = set()
        for line in (root / "instruments/all.txt").read_text().splitlines():
            parts = line.split()
            if len(parts) == 3 and parts[0] not in seen:
                seen.add(parts[0])
                codes.append(parts[0])
        return codes

    def _compare(self, validation_root, candidate_root, previous, source):
        validation_days = (validation_root / "calendars/day.txt").read_text().split()
        candidate_days = (candidate_root / "calendars/day.txt").read_text().split()
        validation_pos = {day: idx for idx, day in enumerate(validation_days)}
        candidate_pos = {day: idx for idx, day in enumerate(candidate_days)}
        # Compare the latest shared trading days between validator and candidate,
        # covering newly added days whenever the validator also includes them.
        common = [day for day in candidate_days if day in validation_pos][-self.overlap_days:]
        if len(common) < self.overlap_days:
            check = dict(status="failed", source=source, overlap_days=len(common), securities=0,
                         compared=0, mismatches=0, samples=[])
            self.last_validation = dict(
                status="failed", sources=[source], overlap_days=len(common),
                securities=0, compared=0, mismatches=0, samples=[], checks=[check],
            )
            raise ValueError("双来源校验失败：没有足够的重叠交易日")
        codes = self._codes(candidate_root if (candidate_root / "instruments/all.txt").is_file() else previous)
        compared = mismatches = 0
        samples = []
        validation_index = [validation_pos[day] for day in common]
        candidate_index = [candidate_pos[day] for day in common]
        for code in codes:
            for field in FIELDS:
                left = self._series(validation_root, code, field, validation_index)
                right = self._series(candidate_root, code, field, candidate_index)
                for day, a, b in zip(common, left, right, strict=True):
                    if math.isnan(a) and math.isnan(b):
                        continue
                    compared += 1
                    tolerance = max(0.02 if field in {"open", "close", "high", "low"} else 0.0,
                                    abs(a) * 1e-4, abs(b) * 1e-4)
                    if not (math.isfinite(a) and math.isfinite(b) and abs(a - b) <= tolerance):
                        mismatches += 1
                        if len(samples) < 8:
                            samples.append(dict(code=code, field=field, date=day,
                                                validator=a if math.isfinite(a) else None,
                                                candidate=b if math.isfinite(b) else None))
        check = dict(status="passed" if not mismatches else "failed", source=source, overlap_days=len(common),
                     securities=len(codes), compared=compared, mismatches=mismatches, samples=samples)
        if mismatches:
            self.last_validation = dict(
                status="failed", sources=[source], overlap_days=len(common),
                securities=len(codes), compared=compared, mismatches=mismatches,
                samples=samples, checks=[check],
            )
            raise ValueError(f"双来源校验失败：{mismatches} 个字段不一致，请核对价格口径和复权因子")
        return check

    def prepare(self, release: Release, work: Path, progress: Progress, reserve: int, previous=None) -> Path:
        if previous is None or not previous.is_dir():
            raise ValueError("组合来源增量更新需要当前已发布快照作为基线")
        if self._releases is None:
            self.latest()
        primary_release, validator_releases = self._releases
        self.last_validation = None
        primary_dir = work / "primary"
        primary_dir.mkdir(parents=True, exist_ok=True)
        candidate = self.primary.prepare(
            primary_release, primary_dir,
            lambda stage, pct: progress(stage, min(58, 5 + pct * 53 // 100)), reserve, previous=previous,
        )
        checks = []
        for validator, validator_release in zip(self.validators, validator_releases, strict=True):
            validator_dir = work / validator.key
            validator_dir.mkdir(parents=True, exist_ok=True)
            full = validator.prepare(
                validator_release, validator_dir,
                lambda stage, pct: progress("准备校验来源 · " + stage, 60 + pct * 30 // 100),
                reserve, previous=previous,
            )
            progress("双来源校验 · " + validator.name, 92)
            checks.append(self._compare(full, candidate, previous, validator.key))
            shutil.rmtree(full.parent, ignore_errors=True)
        self.last_validation = dict(
            status="passed", sources=[check["source"] for check in checks],
            overlap_days=min(check["overlap_days"] for check in checks),
            securities=min(check["securities"] for check in checks),
            compared=sum(check["compared"] for check in checks),
            mismatches=sum(check["mismatches"] for check in checks),
            samples=[],
            checks=checks,
        )
        return candidate
