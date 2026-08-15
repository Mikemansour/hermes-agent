from __future__ import annotations

import json

import pytest

from hermes_cli import release_identity


def _write_manifest(tmp_path, sha: str, *, schema_version: int = 1):
    path = tmp_path / "HERMES_RELEASE.json"
    path.write_text(
        json.dumps({"schema_version": schema_version, "release_sha": sha}),
        encoding="utf-8",
    )
    return path


def test_development_checkout_without_manifest_has_no_release_sha(
    tmp_path, monkeypatch
):
    monkeypatch.delenv("HERMES_RELEASE_SHA", raising=False)
    monkeypatch.setattr(
        release_identity, "_RELEASE_MANIFEST_PATH", tmp_path / "missing.json"
    )

    assert release_identity.get_release_sha() is None
    assert release_identity.release_identity_fields() == {}


def test_identity_comes_from_manifest_not_environment(tmp_path, monkeypatch):
    sha = "0123456789abcdef0123456789abcdef01234567"
    monkeypatch.delenv("HERMES_RELEASE_SHA", raising=False)
    monkeypatch.setattr(
        release_identity, "_RELEASE_MANIFEST_PATH", _write_manifest(tmp_path, sha)
    )

    assert release_identity.get_release_sha() == sha


def test_expected_sha_must_match_loaded_manifest(tmp_path, monkeypatch):
    actual = "0123456789abcdef0123456789abcdef01234567"
    expected = "fedcba9876543210fedcba9876543210fedcba98"
    monkeypatch.setenv("HERMES_RELEASE_SHA", expected)
    monkeypatch.setattr(
        release_identity,
        "_RELEASE_MANIFEST_PATH",
        _write_manifest(tmp_path, actual),
    )

    with pytest.raises(release_identity.ReleaseIdentityError, match="mismatch"):
        release_identity.validate_release_identity()


def test_expected_sha_requires_manifest(tmp_path, monkeypatch):
    monkeypatch.setenv(
        "HERMES_RELEASE_SHA", "0123456789abcdef0123456789abcdef01234567"
    )
    monkeypatch.setattr(
        release_identity, "_RELEASE_MANIFEST_PATH", tmp_path / "missing.json"
    )

    with pytest.raises(release_identity.ReleaseIdentityError, match="missing"):
        release_identity.validate_release_identity()


@pytest.mark.parametrize(
    ("payload", "message"),
    [
        ({"schema_version": 2, "release_sha": "0" * 40}, "schema_version"),
        ({"schema_version": 1, "release_sha": "not-a-sha"}, "40-character"),
    ],
)
def test_malformed_manifest_fails_closed(tmp_path, monkeypatch, payload, message):
    path = tmp_path / "HERMES_RELEASE.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    monkeypatch.delenv("HERMES_RELEASE_SHA", raising=False)
    monkeypatch.setattr(release_identity, "_RELEASE_MANIFEST_PATH", path)

    with pytest.raises(release_identity.ReleaseIdentityError, match=message):
        release_identity.validate_release_identity()


def test_manifest_symlink_is_rejected(tmp_path, monkeypatch):
    target = _write_manifest(
        tmp_path, "0123456789abcdef0123456789abcdef01234567"
    )
    link = tmp_path / "release-link.json"
    link.symlink_to(target)
    monkeypatch.delenv("HERMES_RELEASE_SHA", raising=False)
    monkeypatch.setattr(release_identity, "_RELEASE_MANIFEST_PATH", link)

    with pytest.raises(release_identity.ReleaseIdentityError, match="regular file"):
        release_identity.validate_release_identity()


def test_dashboard_startup_fails_before_warmup_on_release_mismatch(
    tmp_path, monkeypatch
):
    from fastapi.testclient import TestClient
    from hermes_cli import web_server

    manifest = _write_manifest(tmp_path, "0" * 40)
    monkeypatch.setattr(release_identity, "_RELEASE_MANIFEST_PATH", manifest)
    monkeypatch.setenv("HERMES_RELEASE_SHA", "1" * 40)
    monkeypatch.setattr(
        web_server,
        "_warm_gateway_module",
        lambda: (_ for _ in ()).throw(AssertionError("warmup must not run")),
    )

    with pytest.raises(release_identity.ReleaseIdentityError, match="mismatch"):
        with TestClient(web_server.app):
            pass


@pytest.mark.asyncio
async def test_gateway_startup_fails_before_boot_side_effects(tmp_path, monkeypatch):
    from gateway import code_skew
    from gateway.run import start_gateway

    manifest = _write_manifest(tmp_path, "0" * 40)
    monkeypatch.setattr(release_identity, "_RELEASE_MANIFEST_PATH", manifest)
    monkeypatch.setenv("HERMES_RELEASE_SHA", "1" * 40)
    monkeypatch.setattr(
        code_skew,
        "record_boot_fingerprint",
        lambda: (_ for _ in ()).throw(AssertionError("boot mutation must not run")),
    )

    with pytest.raises(release_identity.ReleaseIdentityError, match="mismatch"):
        await start_gateway()
