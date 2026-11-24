"""The PC's tag key: one place that reads, validates and derives from ``DSA_TAG_KEY`` (M7 section 8.4, C7-4, C8-2).

Contract
--------
* ``DSA_TAG_KEY`` is 32 random bytes written as exactly 64 lowercase hex digits. ``read_tag_key(env)`` returns the
  32 decoded bytes from the mapping the caller passes, or from ``os.environ`` when ``env`` is None (the only
  environment read in this module), and raises ``TagKeyError`` when the value is unset, empty or anything else: no
  stripping, no uppercase, no ``0x`` prefix, no 63 or 65 characters, no non-ASCII digits. There is no default and no
  fallback to another key.
* ``derive(key, label)`` is ``HMAC_SHA256(key, label)`` for one of the five ``LABELS``; each use of the key has its
  own label, so neither the tunnel's edge nor Telegram can compute a tag or sign a local initData. It raises
  ``ValueError`` for a key that is not ``bytes`` of length 32 or for any other label (a ``bytearray`` or ``str``
  label included).
* Error messages name ``DSA_TAG_KEY`` and never contain the value or any part of it. The module writes nothing to
  any log or stream and imports nothing from ``ds_agents``, so the api, the gateway, the orchestrator and
  ``dsa console open`` can all import it. Each caller turns ``TagKeyError`` into its own configuration error.
"""

from __future__ import annotations

import hmac
import os
import re
from collections.abc import Mapping

NAME = "DSA_TAG_KEY"

GATE, DOWNLOAD, CHAT = b"dsa:gate:v1", b"dsa:download:v1", b"dsa:chat:v1"
SLOT, LOCAL = b"dsa:slot:v1", b"dsa:local:v1"

LABELS = frozenset({GATE, DOWNLOAD, CHAT, SLOT, LOCAL})

_KEY_BYTES = 32
_HEX = re.compile(r"[0-9a-f]{64}")


class TagKeyError(ValueError):
    """``DSA_TAG_KEY`` is unset, empty or malformed. The message names the variable and never its value."""


def read_tag_key(env: Mapping[str, str] | None = None) -> bytes:
    """Return the 32 decoded bytes of ``DSA_TAG_KEY`` from ``env`` (None reads ``os.environ``), or raise ``TagKeyError``."""
    value = (os.environ if env is None else env).get(NAME)
    if value is None:
        raise TagKeyError(f"{NAME} is not set; it must be 64 lowercase hex digits (32 bytes)")
    if not isinstance(value, str) or _HEX.fullmatch(value) is None:
        raise TagKeyError(f"{NAME} is empty or malformed; it must be exactly 64 lowercase hex digits (32 bytes)")
    return bytes.fromhex(value)


def derive(key: bytes, label: bytes) -> bytes:
    """Return ``HMAC_SHA256(key, label)``; ``key`` must be 32 ``bytes`` and ``label`` ``bytes`` in ``LABELS``."""
    if type(key) is not bytes or len(key) != _KEY_BYTES:
        raise ValueError(f"the tag key must be exactly {_KEY_BYTES} bytes ({NAME} decoded)")
    if type(label) is not bytes or label not in LABELS:
        raise ValueError("unknown tag-key label; it must be one of the five dsa:<use>:v1 labels")
    return hmac.new(key, label, "sha256").digest()
