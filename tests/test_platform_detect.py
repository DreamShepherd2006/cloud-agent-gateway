"""Platform detection is fail-closed — no catch-all fallback platform.

Regression lock for the removal of ``hf_direct`` / ``FALLBACK``: an unknown or
missing platform environment must exit(1) with diagnostics instead of silently
running an unauthenticated dev platform.
"""

import importlib

import pytest

from cloud_agent_gateway import platforms


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for key in (
        "DEPLOY_PLATFORM",
        "HF_SPACE",
        "SPACE_ID",
        "MODELSCOPE_ENVIRONMENT",
        "OIDC_CONFIG_URL",
        "SQUAD_LEGION",
    ):
        monkeypatch.delenv(key, raising=False)


def test_no_platform_match_exits_with_diagnostics(capsys):
    with pytest.raises(SystemExit) as exc:
        platforms._detect()
    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "no platform matched" in err
    for name in ("modelscope-squad", "modelscope", "hf-staging", "hf-spaces"):
        assert name in err


def test_no_hf_direct_spec_registered():
    assert "hf-direct" not in {s.name for s in platforms.PLATFORM_SPECS}
    assert not hasattr(platforms, "FALLBACK")
    assert not hasattr(platforms.PLATFORM_SPECS[0], "is_fallback")


def test_hf_direct_module_removed():
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("cloud_agent_gateway.platforms.hf_direct")


def test_unknown_deploy_platform_override_exits(monkeypatch, capsys):
    monkeypatch.setenv("DEPLOY_PLATFORM", "hf-nightly")
    with pytest.raises(SystemExit) as exc:
        platforms._detect()
    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "DEPLOY_PLATFORM='hf-nightly'" in err


def test_detect_loads_matched_spec(monkeypatch):
    monkeypatch.setenv("DEPLOY_PLATFORM", "hf-staging")
    seen = {}
    monkeypatch.setattr(
        platforms,
        "_load_platform",
        lambda spec: seen.setdefault("name", spec.name),
    )
    assert platforms._detect() == "hf-staging"
    assert seen["name"] == "hf-staging"


def test_platform_attribute_is_lazy(monkeypatch):
    monkeypatch.setenv("DEPLOY_PLATFORM", "hf-spaces")
    monkeypatch.setattr(platforms, "_load_platform", lambda spec: f"<{spec.name}>")
    monkeypatch.delitem(platforms.__dict__, "platform", raising=False)
    assert platforms.platform == "<hf-spaces>"
