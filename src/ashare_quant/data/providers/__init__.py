"""Registered providers. Only server-side implementations can issue requests."""

from .base import Provider
from .github import GitHubProvider
from .tushare import TushareProvider
from .composite import CompositeProvider

GITHUB = GitHubProvider()
TUSHARE = TushareProvider()
PROVIDERS: dict[str, Provider] = {
    GITHUB.key: GITHUB,
    TUSHARE.key: TUSHARE,
}
