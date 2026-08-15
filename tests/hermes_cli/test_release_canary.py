from __future__ import annotations

import sys
import types
from pathlib import Path

from hermes_cli import release_canary


def _create_required_assets(root: Path) -> None:
    for relative, kind in release_canary.REQUIRED_RELEASE_PATHS:
        path = root / relative
        if kind == "file":
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("asset", encoding="utf-8")
        else:
            path.mkdir(parents=True, exist_ok=True)
            (path / "asset").write_text("asset", encoding="utf-8")


def test_release_assets_cover_every_non_wheel_runtime_family(tmp_path):
    _create_required_assets(tmp_path)

    assert release_canary.check_release_assets(tmp_path) == {
        "ok": True,
        "missing": [],
    }

    (tmp_path / "ui-tui" / "dist" / "entry.js").unlink()
    result = release_canary.check_release_assets(tmp_path)
    assert result["ok"] is False
    assert result["missing"] == ["ui-tui/dist/entry.js"]


def test_first_party_module_check_rejects_split_roots(tmp_path, monkeypatch):
    inside = tmp_path / "inside.py"
    inside.write_text("", encoding="utf-8")
    outside = tmp_path.parent / "outside.py"
    outside.write_text("", encoding="utf-8")
    inside_module = types.ModuleType("canary_inside")
    inside_module.__file__ = str(inside)
    outside_module = types.ModuleType("canary_outside")
    outside_module.__file__ = str(outside)
    monkeypatch.setitem(sys.modules, "canary_inside", inside_module)
    monkeypatch.setitem(sys.modules, "canary_outside", outside_module)

    result = release_canary.check_first_party_module_roots(
        tmp_path, ("canary_inside", "canary_outside")
    )

    assert result["ok"] is False
    assert result["failures"] == {
        "canary_outside": "module loaded outside release root"
    }


def test_dependency_venv_must_be_outside_release_root(tmp_path, monkeypatch):
    venv = tmp_path / ".venv"
    venv.mkdir()
    monkeypatch.setattr(sys, "prefix", str(venv))

    result = release_canary.check_dependency_venv_outside_root(tmp_path)

    assert result["ok"] is False
    assert "inside the release root" in result["reason"]


def test_actual_telegram_plugin_registers_offline_from_first_party_root():
    root = Path(__file__).resolve().parents[2]

    result = release_canary.check_telegram_registry(root)

    assert result["ok"] is True, result
    assert result["entry"] == "telegram"


def test_dashboard_registers_all_canary_websocket_routes():
    result = release_canary.check_websocket_routes()

    assert result == {
        "ok": True,
        "observed": ["/api/events", "/api/pty", "/api/ws"],
        "missing": [],
    }
