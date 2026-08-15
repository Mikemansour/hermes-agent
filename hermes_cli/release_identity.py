"""Fail-closed identity for a sealed Hermes release tree.

Production release assembly writes ``HERMES_RELEASE.json`` beside the loaded
source tree.  ``HERMES_RELEASE_SHA`` is only an independently supplied
expectation (for example from systemd), never the identity source itself.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

_RELEASE_MANIFEST_PATH = Path(__file__).resolve().parent.parent / "HERMES_RELEASE.json"
_RELEASE_SHA_RE = re.compile(r"^[0-9a-f]{40}$")


class ReleaseIdentityError(RuntimeError):
    """The loaded source tree cannot prove its expected release identity."""


def _validated_sha(value: object, *, field: str) -> str:
    if not isinstance(value, str) or not _RELEASE_SHA_RE.fullmatch(value):
        raise ReleaseIdentityError(f"{field} must be a lowercase 40-character git SHA")
    return value


def _expected_release_sha() -> str | None:
    value = os.environ.get("HERMES_RELEASE_SHA", "").strip()
    if not value:
        return None
    return _validated_sha(value, field="HERMES_RELEASE_SHA")


def _manifest_release_sha() -> str | None:
    """Read identity only from the manifest anchored to this loaded module."""
    path = _RELEASE_MANIFEST_PATH
    try:
        if not path.exists():
            return None
        if path.is_symlink() or not path.is_file():
            raise ReleaseIdentityError("HERMES_RELEASE.json must be a regular file")
        payload = json.loads(path.read_text(encoding="utf-8"))
    except ReleaseIdentityError:
        raise
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ReleaseIdentityError(f"HERMES_RELEASE.json is unreadable: {exc}") from exc

    if not isinstance(payload, dict):
        raise ReleaseIdentityError("HERMES_RELEASE.json must contain a JSON object")
    if payload.get("schema_version") != 1:
        raise ReleaseIdentityError("HERMES_RELEASE.json has an unsupported schema_version")
    return _validated_sha(payload.get("release_sha"), field="manifest release_sha")


def validate_release_identity() -> str | None:
    """Return the loaded release SHA, failing when an expected release differs.

    A source checkout without either a manifest or an expectation remains a
    valid development runtime.  Production sets ``HERMES_RELEASE_SHA`` and
    therefore cannot start from an unsealed, malformed, or mismatched tree.
    """
    expected = _expected_release_sha()
    actual = _manifest_release_sha()
    if expected is not None and actual is None:
        raise ReleaseIdentityError(
            "HERMES_RELEASE_SHA is set but HERMES_RELEASE.json is missing"
        )
    if expected is not None and actual != expected:
        raise ReleaseIdentityError(
            f"release identity mismatch: expected {expected}, loaded {actual}"
        )
    return actual


def get_release_sha() -> str | None:
    """Return the SHA sealed into the loaded source tree."""
    return validate_release_identity()


def release_identity_fields() -> dict[str, Any]:
    """Return optional public health fields after validating the release."""
    release_sha = get_release_sha()
    return {"release_sha": release_sha} if release_sha is not None else {}
