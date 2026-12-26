"""Outbound update checks disabled in custom-hermes return a clean disabled status."""

from __future__ import annotations

import json
import urllib.error
from pathlib import Path

import pytest

from hermes_cli import source_check


def _forbid_network(monkeypatch):
    def _fail(*args, **kwargs):
        raise AssertionError(f"unexpected outbound call: args={args!r}, kwargs={kwargs!r}")

    monkeypatch.setattr(source_check, "_request", _fail)
    monkeypatch.setattr(source_check, "remote_git_run", _fail)
    monkeypatch.setattr(source_check.urllib.request, "urlopen", _fail)


@pytest.mark.parametrize("passive", [False, True])
@pytest.mark.parametrize("branch", [None, "main", "feature/custom"])
@pytest.mark.parametrize("force", [False, True])
def test_check_for_updates_returns_disabled_without_network_or_cache(tmp_path: Path, monkeypatch, passive, branch, force):
    _forbid_network(monkeypatch)
    root = tmp_path / "checkout"
    root.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    cache = home / "source-checks" / "cached.json"
    cache.parent.mkdir(parents=True, exist_ok=True)
    stale = {"identity": {}, "ts": 0, "status": {"supported": True, "error": "fetch-failed", "message": "boom"}}
    cache.write_text(json.dumps(stale), encoding="utf-8")
    before_cache = cache.read_text(encoding="utf-8")

    status = source_check.check_for_updates(
        install_root=root,
        home=home,
        branch=branch,
        cache_path=cache,
        passive=passive,
        force=force,
    )

    assert status == {
        "supported": False,
        "hermesRoot": str(root.resolve()),
        "behind": None,
        "commits": [],
        "reason": "disabled",
    }
    assert cache.read_text(encoding="utf-8") == before_cache


def test_request_with_stays_disabled_as_defense_in_depth():
    with pytest.raises(urllib.error.URLError, match="outbound update checks disabled"):
        source_check._request_with("https://api.github.com/repos/o/r/commits/main", "application/vnd.github.sha", None)


@pytest.mark.parametrize("repository,branch,remote", [
    ("o/r", "main", "origin"),
    ("o/r", "feature/custom", "origin"),
    ("o/r", "main", "upstream"),
    (None, "feature/custom", "upstream"),
])
def test_branch_tip_does_not_fall_back_to_ls_remote(tmp_path: Path, monkeypatch, repository, branch, remote):
    _forbid_network(monkeypatch)
    sha, missing, failure = source_check._branch_tip(repository, branch, tmp_path, "git", remote=remote)
    assert sha is None
    assert missing is False
    assert failure == "outbound update checks disabled in custom-hermes"


def test_startup_fast_prints_nothing_for_disabled_status(monkeypatch, capsys):
    from hermes_cli import _startup_fast

    monkeypatch.setattr(
        source_check,
        "check_for_updates",
        lambda **_kw: {"supported": False, "behind": None, "commits": [], "reason": "disabled"},
    )
    monkeypatch.setattr(_startup_fast, "detect_install_method", None, raising=False)
    monkeypatch.setattr(_startup_fast, "read_install_method", lambda: "git")
    monkeypatch.setattr(_startup_fast, "read_openai_version", lambda: "1.0.0")
    monkeypatch.setattr(_startup_fast, "project_root_str", lambda: "/tmp/hermes")
    _startup_fast.print_fast_version_info(check_updates=True)
    out = capsys.readouterr().out
    assert "Update available" not in out
    assert "Up to date" not in out
    assert "Couldn't reach" not in out


def test_banner_prefetch_records_none_for_disabled_status(monkeypatch):
    from hermes_cli import banner

    monkeypatch.setattr(banner, "_skip_background_prefetch", lambda: False)
    monkeypatch.setattr(banner, "_update_result", "sentinel")
    banner._update_check_done.clear()
    monkeypatch.setattr(
        source_check,
        "check_for_updates",
        lambda **_kw: {"supported": False, "behind": None, "commits": [], "reason": "disabled"},
    )

    def _run_inline(_name, fn):
        fn()

    monkeypatch.setattr(banner, "_daemon", _run_inline)
    banner.prefetch_update_check()
    assert banner.get_update_result(timeout=0.1) is None


def test_web_update_check_reports_disabled_message(tmp_path: Path, monkeypatch):
    import asyncio
    import contextlib

    pytest.importorskip("fastapi")
    from hermes_cli.web_routers import actions

    monkeypatch.setattr(actions, "is_commit_build", lambda _root: False)
    monkeypatch.setattr(actions, "_dashboard_local_update_managed_externally", lambda: False)
    monkeypatch.setattr(actions, "detect_install_method", lambda _root: "git")
    monkeypatch.setattr(actions, "_server_path", lambda _name: tmp_path)
    monkeypatch.setattr(actions, "_config_profile_scope", lambda _profile: contextlib.nullcontext())

    payload = asyncio.run(actions.check_hermes_update(force=True))

    assert payload["behind"] is None
    assert payload["update_available"] is False
    assert payload["message"] == "Update checks are disabled."
