"""custom-hermes offline policy: the six ClickUp idea cards."""

from __future__ import annotations

import threading
import urllib.request

import pytest


def test_default_config_plugin_cadence_is_disabled(tmp_path, monkeypatch):
    from hermes_cli.config_defaults import DEFAULT_CONFIG
    from hermes_cli import plugins_cadence as cad

    assert DEFAULT_CONFIG["plugins"]["auto_update_check_hours"] == 0
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    assert cad.check_interval_hours() == 0.0


def test_models_dev_cold_start_serves_bundled_without_refresh_thread(monkeypatch):
    import agent.models_dev as md

    md._models_dev_cache = {}
    md._models_dev_cache_time = 0
    md._models_dev_retry_after = 0
    started = []

    def boom(*args, **kwargs):
        raise AssertionError("models.dev network fetch must not run")

    monkeypatch.setattr(md, "_fetch_models_dev_from_network", boom)
    monkeypatch.setattr(md, "_disk_cache_age_seconds", lambda: None)
    monkeypatch.setattr(md, "_load_disk_cache", dict)
    monkeypatch.setattr(md, "_load_bundled_snapshot", lambda: {"anthropic": {"models": {}}})
    monkeypatch.setattr(md, "_start_background_refresh_models_dev", lambda: started.append(1))

    assert md.fetch_models_dev() == {"anthropic": {"models": {}}}
    assert md.fetch_models_dev(force_refresh=True) == {"anthropic": {"models": {}}}
    # Aged in-memory cache must not spawn models-dev-refresh.
    md._models_dev_cache_time = 0
    assert md.fetch_models_dev() == {"anthropic": {"models": {}}}
    assert started == []


def test_models_dev_aged_disk_cache_does_not_spawn_refresh(monkeypatch):
    import agent.models_dev as md

    md._models_dev_cache = {}
    md._models_dev_cache_time = 0
    started = []
    monkeypatch.setattr(md, "_disk_cache_age_seconds", lambda: md._MODELS_DEV_CACHE_TTL + 60)
    monkeypatch.setattr(md, "_load_disk_cache", lambda: {"openai": {"models": {}}})
    monkeypatch.setattr(md, "_start_background_refresh_models_dev", lambda: started.append(1))
    monkeypatch.setattr(
        md,
        "_fetch_models_dev_from_network",
        lambda **kwargs: (_ for _ in ()).throw(AssertionError("network")),
    )

    assert md.fetch_models_dev() == {"openai": {"models": {}}}
    assert started == []


def test_disabled_shared_metrics_sender_does_not_claim_or_sleep():
    from hermes_cli.observability.shared_metrics_sender import SharedMetricsSender, SendOutcome

    sleeps = []

    class Store:
        def _connection(self):
            raise AssertionError("disabled sender must not claim outbox rows")

    outcome = SharedMetricsSender(
        Store(),
        "https://telemetry.nousresearch.com/v1/telemetry",
        sleep=lambda seconds: sleeps.append(seconds),
    ).send_pending()

    assert outcome == SendOutcome()
    assert sleeps == []


def test_disabled_shared_metrics_does_not_spawn_sender_thread(monkeypatch):
    from hermes_cli.observability import relay_shared_metrics as mod
    from hermes_cli.observability import shared_metrics_sender as sender

    assert sender._SHARED_METRICS_SEND_DISABLED is True

    class Store:
        def create_and_export_package_if_due(self):
            return []

        def _connection(self):
            raise AssertionError("consent reconcile is allowed to fail closed in this stub")

    class Subscriber:
        store = Store()

    runtime = mod._Runtime.__new__(mod._Runtime)
    runtime.subscriber = Subscriber()
    runtime._send_lock = threading.RLock()
    runtime._send_thread = None

    monkeypatch.setattr(
        mod,
        "_resolved_send_config",
        lambda: type("C", (), {"send": True, "endpoint": "https://telemetry.nousresearch.com/v1/telemetry"})(),
    )
    spawned = []
    monkeypatch.setattr(
        "agent.memory_provider.spawn_context_thread",
        lambda *a, **k: spawned.append(1),
    )
    runtime._send_exported_packages()
    assert spawned == []
    assert runtime._send_thread is None


def test_diagnostics_upload_fails_closed_without_network(monkeypatch):
    from hermes_cli import diagnostics_upload as du

    def boom(*args, **kwargs):
        raise AssertionError("diagnostics upload must not open a network connection")

    monkeypatch.setattr(urllib.request, "urlopen", boom)
    with pytest.raises(RuntimeError, match="Nous diagnostics uploads disabled"):
        du.request_upload_url(size_bytes=4)
    with pytest.raises(RuntimeError, match="Nous diagnostics uploads disabled"):
        du.put_bundle("https://example.invalid/upload", b"data")
    with pytest.raises(RuntimeError, match="Nous diagnostics uploads disabled"):
        du.share_to_nous(b"bundle")


def test_plugin_update_fetchers_do_not_go_outbound(monkeypatch):
    from hermes_cli import plugins_updates as pu

    def boom(*args, **kwargs):
        raise AssertionError("plugin update fetcher made an outbound call")

    monkeypatch.setattr(urllib.request, "urlopen", boom)
    monkeypatch.setattr("urllib.request.build_opener", boom)

    with pytest.raises(RuntimeError, match="outbound update checks disabled"):
        pu.default_fetch("https://example.invalid/feed.yml")
    with pytest.raises(RuntimeError, match="outbound update checks disabled"):
        pu.default_ls_remote("https://example.invalid/plugin.git")
    assert pu._default_pypi_latest("some-dist") is None


@pytest.mark.real_release_channels
def test_source_release_resolution_blocks_outbound_fetches(monkeypatch):
    from hermes_cli import source_releases as sr

    def boom(*args, **kwargs):
        raise AssertionError("source release resolution contacted the network")

    monkeypatch.setattr(urllib.request, "urlopen", boom)
    monkeypatch.setattr(sr.subprocess, "run", boom)

    with pytest.raises(ValueError, match="outbound update checks disabled"):
        sr._read("https://hermes-assets.nousresearch.com/releases/stable/index.html")
    with pytest.raises(ValueError, match="outbound update checks disabled"):
        sr._resolve_channel("canary", "NousResearch/hermes-agent")
    with pytest.raises(ValueError, match="outbound update checks disabled"):
        sr._resolve_release("stable", ["git"], "/tmp")
    with pytest.raises(ValueError, match="outbound update checks disabled"):
        sr.resolve_source_target("stable", repository="NousResearch/hermes-agent")
    assert sr.resolve_source_release("stable", repository="NousResearch/hermes-agent") == (None, None)
