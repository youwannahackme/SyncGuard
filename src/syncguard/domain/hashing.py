"""Deterministic canonical JSON hashing for retry-safe idempotency."""

from __future__ import annotations

import hashlib
import json
from typing import Any


def compute_request_hash(canonical_input: dict[str, Any]) -> str:
    """Compute a deterministic SHA-256 hex digest over normalized JSON input.

    Key ordering is sorted recursively and whitespace is stripped so semantically
    identical JSON payloads always produce the same 64-character hex digest.
    """
    serialized = json.dumps(
        canonical_input,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(serialized).hexdigest()
