"""Shared fixtures for the research-index tests (no network, no real home)."""

import pytest


@pytest.fixture
def ri_env(tmp_path, monkeypatch):
    """Point the index home at a temp dir and forbid network access."""
    monkeypatch.setenv("RESEARCH_INDEX_HOME", str(tmp_path / "home"))
    import requests

    def _no_network(*a, **k):
        raise AssertionError("network access attempted in a unit test")

    monkeypatch.setattr(requests, "get", _no_network)
    return tmp_path
