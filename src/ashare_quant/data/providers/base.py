"""Boundary between a market data source and local snapshot management."""

from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Protocol

Progress = Callable[[str, int], None]


@dataclass(frozen=True)
class Release:
    version: str  # publication tag, used only to name the snapshot directory
    size: int
    sha256: str
    target: str = ""  # last trading day the archive covers, from its manifest


class Provider(Protocol):
    key: str
    name: str
    mode: str

    def latest(self) -> Release: ...

    def prepare(self, release: Release, work: Path, progress: Progress, reserve: int, previous: Path | None = None) -> Path:
        """Build a new Qlib tree inside work, without touching any live data."""
        ...
