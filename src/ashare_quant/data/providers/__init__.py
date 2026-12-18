"""Registered providers. Only server-side implementations can issue requests."""

from .base import Provider
from .github import GitHubProvider

PROVIDERS: dict[str, Provider] = {GitHubProvider.key: GitHubProvider()}
