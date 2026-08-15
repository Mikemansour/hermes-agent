"""Offline pre-deploy contracts for a Hermes release tree.

Run this from the dependency-only release virtualenv after the source/assets
tree is assembled, before any service is restarted:

    python -m hermes_cli.release_canary

The canary performs imports and route/registry construction only. It opens no
network sockets and does not read user configuration or credentials.
"""

from __future__ import annotations

import argparse
import importlib
import json
import sys
from pathlib import Path
from typing import Any, Iterable

from hermes_cli.release_identity import validate_release_identity

REQUIRED_RELEASE_PATHS = (
    ("hermes_cli/__init__.py", "file"),
    ("gateway/__init__.py", "file"),
    ("hermes_cli/web_dist/index.html", "file"),
    ("hermes_cli/web_dist/assets", "nonempty_dir"),
    ("ui-tui/dist/entry.js", "file"),
    ("skills", "nonempty_dir"),
    ("optional-skills", "nonempty_dir"),
    ("optional-mcps", "nonempty_dir"),
    ("locales", "nonempty_dir"),
    ("plugins", "nonempty_dir"),
    ("plugins/platforms/telegram/plugin.yaml", "file"),
)
REQUIRED_WEBSOCKET_ROUTES = frozenset({"/api/pty", "/api/ws", "/api/events"})
FIRST_PARTY_MODULES = (
    "hermes_cli.web_server",
    "gateway.run",
    "plugins.platforms.telegram.adapter",
)


def _release_root() -> Path:
    return Path(__file__).resolve().parent.parent


def _under(path: Path, root: Path) -> bool:
    try:
        path.resolve(strict=False).relative_to(root.resolve(strict=False))
        return True
    except (OSError, RuntimeError, ValueError):
        return False


def check_release_assets(root: Path) -> dict[str, Any]:
    """Verify every runtime asset family omitted by ordinary wheels."""
    missing: list[str] = []
    for relative, kind in REQUIRED_RELEASE_PATHS:
        path = root / relative
        try:
            if kind == "file":
                valid = path.is_file() and not path.is_symlink()
            else:
                valid = path.is_dir() and any(child.is_file() for child in path.rglob("*"))
        except OSError:
            valid = False
        if not valid:
            missing.append(relative)
    return {"ok": not missing, "missing": missing}


def check_dependency_venv_outside_root(root: Path) -> dict[str, Any]:
    """Prove dependencies are not installed into the mutable source tree."""
    venv_root = Path(sys.prefix).resolve(strict=False)
    outside = not _under(venv_root, root)
    return {
        "ok": outside,
        "venv_root": str(venv_root),
        "reason": None if outside else "dependency virtualenv is inside the release root",
    }


def check_first_party_module_roots(
    root: Path,
    module_names: Iterable[str] = FIRST_PARTY_MODULES,
) -> dict[str, Any]:
    """Import first-party modules and prove they all came from one source root."""
    origins: dict[str, str] = {}
    failures: dict[str, str] = {}
    for name in module_names:
        try:
            module = importlib.import_module(name)
            raw_origin = getattr(module, "__file__", None)
            if not raw_origin:
                raise RuntimeError("module has no __file__")
            origin = Path(raw_origin).resolve(strict=False)
            origins[name] = str(origin)
            if not _under(origin, root):
                failures[name] = "module loaded outside release root"
        except Exception as exc:
            failures[name] = f"{type(exc).__name__}: {exc}"
    return {"ok": not failures, "origins": origins, "failures": failures}


def check_telegram_registry(root: Path) -> dict[str, Any]:
    """Load Telegram through the real PluginContext/PlatformEntry contract."""
    try:
        import yaml
        from gateway import platform_registry as registry_module
        from gateway.platform_registry import PlatformRegistry
        from hermes_cli.plugins import PluginContext, PluginManager, PluginManifest

        manifest_path = root / "plugins" / "platforms" / "telegram" / "plugin.yaml"
        manifest_payload = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
        if not isinstance(manifest_payload, dict):
            raise RuntimeError("Telegram manifest is not a mapping")
        if manifest_payload.get("name") != "telegram-platform":
            raise RuntimeError("Telegram manifest name is invalid")
        if manifest_payload.get("kind") != "platform":
            raise RuntimeError("Telegram manifest kind is not platform")

        adapter = importlib.import_module("plugins.platforms.telegram.adapter")
        origin = Path(adapter.__file__).resolve(strict=False)
        if not _under(origin, root):
            raise RuntimeError("Telegram adapter loaded outside release root")

        fresh_registry = PlatformRegistry()
        previous_registry = registry_module.platform_registry
        registry_module.platform_registry = fresh_registry
        try:
            manager = PluginManager()
            manifest = PluginManifest(
                name="telegram-platform",
                source="bundled",
                path=str(manifest_path.parent),
                key="platforms/telegram",
                kind="platform",
            )
            adapter.register(PluginContext(manifest, manager))
            entry = fresh_registry.get("telegram")
        finally:
            registry_module.platform_registry = previous_registry

        if entry is None:
            raise RuntimeError("Telegram did not register a platform entry")
        if entry.source != "plugin" or entry.plugin_name != "telegram-platform":
            raise RuntimeError("Telegram registry ownership metadata is invalid")
        if not entry.check_fn():
            raise RuntimeError("Telegram runtime dependencies are unavailable")
        return {
            "ok": True,
            "entry": entry.name,
            "origin": str(origin),
        }
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


def check_websocket_routes() -> dict[str, Any]:
    """Prove all three dashboard WebSocket entry points are registered."""
    try:
        from hermes_cli.web_server import app

        observed = {
            route.path
            for route in app.routes
            if route.__class__.__name__ in {"APIWebSocketRoute", "WebSocketRoute"}
        }
        missing = sorted(REQUIRED_WEBSOCKET_ROUTES - observed)
        return {
            "ok": not missing,
            "observed": sorted(observed & REQUIRED_WEBSOCKET_ROUTES),
            "missing": missing,
        }
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


def collect_release_canary(root: Path | None = None) -> dict[str, Any]:
    """Collect a JSON-safe report without mutating services or user state."""
    release_root = (root or _release_root()).resolve(strict=False)
    checks: dict[str, dict[str, Any]] = {
        "assets": check_release_assets(release_root),
        "dependency_venv": check_dependency_venv_outside_root(release_root),
        "first_party_modules": check_first_party_module_roots(release_root),
        "telegram_registry": check_telegram_registry(release_root),
        "websocket_routes": check_websocket_routes(),
    }
    try:
        release_sha = validate_release_identity()
        checks["release_identity"] = {"ok": True, "release_sha": release_sha}
    except Exception as exc:
        checks["release_identity"] = {
            "ok": False,
            "error": f"{type(exc).__name__}: {exc}",
        }
    return {
        "ok": all(check.get("ok") is True for check in checks.values()),
        "root": str(release_root),
        "checks": checks,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root",
        type=Path,
        default=None,
        help="Release source/assets root (defaults beside the loaded hermes_cli)",
    )
    args = parser.parse_args(argv)
    report = collect_release_canary(args.root)
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
