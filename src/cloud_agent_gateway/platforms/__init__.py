"""
Cloud platform auto-detection.

Follows the data-driven registry pattern from ``nanobot.providers.registry``
(ProviderSpec + PROVIDERS tuple) and the auto-discovery pattern from
``nanobot.channels.registry`` (pkgutil.iter_modules).

Detection is evaluated on first access of ``platform`` (PEP 562 module
``__getattr__``); importing a submodule such as
``cloud_agent_gateway.platforms.hf_staging`` has no side effects.
The winning platform implementation is lazy-imported only after detection
succeeds.  No match ⇒ fail-closed (diagnostics to stderr + ``SystemExit(1)``);
there is no fallback platform.

Usage::

    from platforms import platform
    print(platform.name, platform.data_root)
"""

from __future__ import annotations

import os
import sys
from importlib import import_module

from cloud_agent_gateway.platforms.base import CloudPlatformProtocol, PlatformSpec

# ── Platform registry ──

PLATFORM_SPECS: tuple[PlatformSpec, ...] = (
    PlatformSpec(
        name="modelscope-squad",
        platform="ms", engine="nanobot", squad=True,
        display_name="ModelScope Staging (Squad)",
        detect_env="MODELSCOPE_ENVIRONMENT",
        detect_env_value="studio",
        module=".modelscope_squad",
        priority=5,
    ),
    PlatformSpec(
        name="modelscope",
        platform="ms", engine="nanobot", squad=False,
        display_name="ModelScope",
        detect_env="MODELSCOPE_ENVIRONMENT",
        detect_env_value="studio",
        detect_url_contains="modelscope",
        module=".modelscope",
        priority=10,
    ),
    PlatformSpec(
        name="hf-staging",
        platform="hf", engine="nanobot", squad=True,
        display_name="HF Staging",
        detect_env="HF_SPACE",
        detect_env_alt="SPACE_ID",
        module=".hf_staging",
        priority=20,
    ),
    PlatformSpec(
        name="hf-spaces",
        platform="hf", engine="nanobot", squad=False,
        display_name="HF Spaces (Cloud Demo)",
        detect_env="HF_SPACE",
        detect_env_alt="SPACE_ID",
        module=".hf_spaces",
        priority=30,
    ),
)

platform: CloudPlatformProtocol


# ── Detection ──


def _detect() -> CloudPlatformProtocol:
    """Evaluate specs in priority order; first match wins.

    Fail-closed: no match raises ``SystemExit(1)`` with diagnostics.  There is
    deliberately no catch-all fallback platform — a silent fallback would run
    an unauthenticated platform whenever detection breaks (env var renamed,
    new host, ...).  Use ``DEPLOY_PLATFORM=<name>`` to be explicit.
    """
    ordered = sorted(PLATFORM_SPECS, key=lambda s: s.priority)

    for spec in ordered:
        if spec.matches():
            _log(spec.name)
            return _load_platform(spec)

    _fail_no_platform(ordered)


def _fail_no_platform(ordered: list[PlatformSpec]) -> "NoReturn":
    """Print diagnostics and exit — see ``_detect()``."""
    lines = ["[PLATFORM] ERROR: no platform matched — refusing to fall back"]
    forced = os.environ.get("DEPLOY_PLATFORM", "").strip()
    if forced:
        lines.append(
            f"[PLATFORM]   DEPLOY_PLATFORM='{forced}' does not match any registered spec"
        )
    lines.append("[PLATFORM]   registered platforms:")
    for spec in ordered:
        rules = []
        if spec.detect_env:
            if spec.detect_env_value:
                rules.append(f"{spec.detect_env}={spec.detect_env_value!r}")
            else:
                rules.append(spec.detect_env)
        if spec.detect_env_alt:
            rules.append(spec.detect_env_alt)
        if spec.detect_url_contains:
            rules.append(f"{spec.detect_url_env}~{spec.detect_url_contains!r}")
        lines.append(
            f"[PLATFORM]     - {spec.name}: " + (", ".join(rules) or "(any env)")
        )
    lines.append(
        "[PLATFORM]   fix: run on a supported platform, or set DEPLOY_PLATFORM=<name>."
    )
    sys.stderr.write("\n".join(lines) + "\n")
    sys.stderr.flush()
    raise SystemExit(1)


def _load_platform(spec: PlatformSpec) -> CloudPlatformProtocol:
    """Lazy-import the platform module and instantiate its implementation."""
    mod = import_module(spec.module, __package__)
    cls = _find_platform_class(mod)
    return cls()


def _find_platform_class(mod):
    """Find the first non-Protocol class in *mod* that has a ``name`` attribute."""
    for attr_name in dir(mod):
        obj = getattr(mod, attr_name)
        if (
            isinstance(obj, type)
            and hasattr(obj, "name")
            and obj.__name__ not in ("CloudPlatformProtocol", "PlatformProtocol")
        ):
            return obj
    raise ImportError(f"No platform class found in {mod.__name__}")


def _log(name: str) -> None:
    sys.stderr.write(f"[PLATFORM] detected → {name}\n")
    sys.stderr.flush()


def __getattr__(name: str):
    """Resolve ``platform`` lazily (PEP 562) — see module docstring."""
    if name == "platform":
        proto = _detect()
        globals()["platform"] = proto
        return proto
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
