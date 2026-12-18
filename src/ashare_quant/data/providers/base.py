"""Boundary between a market data source and local snapshot management."""

from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Protocol

Progress = Callable[[str, int], None]


@dataclass(frozen=True)
class Release:
    version: str
    size: int
    sha256: str


class Provider(Protocol):
    key: str
    name: str
    mode: str

    def latest(self) -> Release: ...

    def prepare(self, release: Release, work: Path, progress: Progress, reserve: int) -> Path:
        """Build a new Qlib tree inside work, without touching any live data."""
        ...
