"""Deterministic two-phase UTF-16 credential chunking for OS keyrings.

Windows Credential Manager enforces ``CRED_MAX_CREDENTIAL_BLOB_SIZE = 2,560`` bytes
(1,280 UTF-16LE code units). Large Globus multi-resource token bundles, OIDC JWTs,
MCP registration blobs, and SSH private keys routinely reach 4-16 KB.

This module implements one identical chunking wire format across Windows, macOS,
and Linux:

- Inline fast path (``<= 960`` UTF-16 units = ``<= 1,920`` bytes):
  writes ``clio-inline:v1:<payload>`` directly at ``<scope_key>``.
- Chunked path (``> 960`` UTF-16 units, up to 64 chunks = ~60 KB):
  1. Split on valid Unicode code-point boundaries into slices of ``<= 960`` UTF-16 units.
  2. Mint a random 16-byte hex generation ``gen`` (32 lowercase hex chars).
  3. Write ``<scope_key>#<gen>#0`` .. ``<scope_key>#<gen>#<N-1>``.
  4. Write manifest ``clio-chunked:v1:<gen>:<N>`` to ``<scope_key>`` (atomic commit point).
  5. Best-effort delete prior generation chunks ``<scope_key>#<old_gen>#*``.
- Delete: read manifest, delete ``<scope_key>`` first, then delete all chunk keys.
"""

from __future__ import annotations

import logging
import secrets
from typing import Protocol

logger = logging.getLogger(__name__)

__all__ = [
    "CHUNKED_PREFIX",
    "INLINE_PREFIX",
    "MAX_CHUNKS",
    "MAX_CHUNK_UTF16_UNITS",
    "RawKVBackend",
    "SecretChunkCorruptedError",
    "chunk_key",
    "delete_chunked",
    "parse_chunked_manifest",
    "read_chunked",
    "split_utf16_chunks",
    "utf16_len",
    "write_chunked",
]

INLINE_PREFIX = "clio-inline:v1:"
CHUNKED_PREFIX = "clio-chunked:v1:"
MAX_CHUNK_UTF16_UNITS = 960
MAX_CHUNKS = 64


class SecretChunkCorruptedError(RuntimeError):
    """Raised when a chunked credential manifest is malformed or missing a chunk."""


class RawKVBackend(Protocol):
    """Minimal raw key-value operations provided by a secret storage backend."""

    def get_raw(self, key: str) -> str | None: ...
    def set_raw(self, key: str, value: str) -> None: ...
    def delete_raw(self, key: str) -> bool: ...


def utf16_len(text: str) -> int:
    """Return the exact number of UTF-16LE code units in ``text``."""
    return len(text.encode("utf-16-le")) // 2


def chunk_key(scope_key: str, generation: str, index: int) -> str:
    """Return the deterministic chunk key ``<scope_key>#<gen>#<index>``."""
    return f"{scope_key}#{generation}#{index}"


def split_utf16_chunks(text: str, *, max_units: int = MAX_CHUNK_UTF16_UNITS) -> list[str]:
    """Split ``text`` on valid code-point boundaries with each slice ``<= max_units`` UTF-16 units."""
    if max_units < 2:
        raise ValueError("max_units must be at least 2 to fit surrogate pairs")
    if not text:
        return [""]

    chunks: list[str] = []
    current: list[str] = []
    units = 0

    for ch in text:
        ch_units = 2 if ord(ch) > 0xFFFF else 1
        if units + ch_units > max_units:
            chunks.append("".join(current))
            if len(chunks) >= MAX_CHUNKS:
                raise ValueError(
                    f"Secret exceeds maximum chunked size ({MAX_CHUNKS} chunks x {max_units} UTF-16 units)"
                )
            current = [ch]
            units = ch_units
        else:
            current.append(ch)
            units += ch_units

    if current:
        chunks.append("".join(current))
    if len(chunks) > MAX_CHUNKS:
        raise ValueError(
            f"Secret exceeds maximum chunked size ({MAX_CHUNKS} chunks x {max_units} UTF-16 units)"
        )
    return chunks


def parse_chunked_manifest(raw: str) -> tuple[str, int] | None:
    """Parse ``clio-chunked:v1:<gen>:<count>`` or return ``None`` if not a chunked manifest.

    Raises:
        SecretChunkCorruptedError: When ``raw`` starts with ``clio-chunked:v1:``
            but has an invalid generation or chunk count.
    """
    if not raw.startswith(CHUNKED_PREFIX):
        return None
    rest = raw[len(CHUNKED_PREFIX) :]
    parts = rest.split(":")
    if len(parts) != 2:
        raise SecretChunkCorruptedError("Malformed chunked credential manifest")
    generation, count_text = parts
    if len(generation) != 32 or not all(c in "0123456789abcdef" for c in generation):
        raise SecretChunkCorruptedError("Invalid generation identifier in chunked manifest")
    if not count_text.isdigit():
        raise SecretChunkCorruptedError("Invalid chunk count in chunked manifest")
    count = int(count_text)
    if count < 1 or count > MAX_CHUNKS:
        raise SecretChunkCorruptedError(f"Chunk count out of bounds: {count}")
    return generation, count


def _best_effort_delete_chunks(
    backend: RawKVBackend, scope_key: str, generation: str, count: int
) -> None:
    for idx in range(count):
        try:
            backend.delete_raw(chunk_key(scope_key, generation, idx))
        except Exception as exc:  # noqa: BLE001
            logger.debug(
                "secret_chunk_gc_failed scope_key=%s generation=%s idx=%d error=%s",
                scope_key,
                generation,
                idx,
                type(exc).__name__,
            )


def write_chunked(
    backend: RawKVBackend,
    scope_key: str,
    value: str,
    *,
    max_units: int = MAX_CHUNK_UTF16_UNITS,
) -> int:
    """Write ``value`` at ``scope_key`` atomically via inline or two-phase generation chunking.

    Returns:
        The number of stored segments (``1`` for inline, ``N`` for chunked).
    """
    old_manifest: tuple[str, int] | None = None
    existing = backend.get_raw(scope_key)
    if existing is not None:
        try:
            old_manifest = parse_chunked_manifest(existing)
        except SecretChunkCorruptedError:
            old_manifest = None

    if utf16_len(value) <= max_units:
        backend.set_raw(scope_key, f"{INLINE_PREFIX}{value}")
        if old_manifest is not None:
            _best_effort_delete_chunks(backend, scope_key, old_manifest[0], old_manifest[1])
        return 1

    chunks = split_utf16_chunks(value, max_units=max_units)
    generation = secrets.token_hex(16)
    written_count = 0
    try:
        for idx, part in enumerate(chunks):
            backend.set_raw(chunk_key(scope_key, generation, idx), part)
            written_count += 1

        # Atomic commit point: readers see the old generation until this manifest write lands.
        backend.set_raw(scope_key, f"{CHUNKED_PREFIX}{generation}:{len(chunks)}")
    except Exception:
        if written_count > 0:
            _best_effort_delete_chunks(backend, scope_key, generation, written_count)
        raise

    if old_manifest is not None:
        _best_effort_delete_chunks(backend, scope_key, old_manifest[0], old_manifest[1])
    return len(chunks)


def read_chunked(backend: RawKVBackend, scope_key: str) -> str | None:
    """Read and reassemble the value at ``scope_key``, or ``None`` if absent."""
    raw = backend.get_raw(scope_key)
    if raw is None:
        return None
    if raw.startswith(INLINE_PREFIX):
        return raw[len(INLINE_PREFIX) :]
    manifest = parse_chunked_manifest(raw)
    if manifest is None:
        return raw
    generation, count = manifest
    parts: list[str] = []
    for idx in range(count):
        part = backend.get_raw(chunk_key(scope_key, generation, idx))
        if part is None:
            raise SecretChunkCorruptedError(
                f"Missing chunk {idx}/{count} for credential key {scope_key}"
            )
        parts.append(part)
    return "".join(parts)


def delete_chunked(backend: RawKVBackend, scope_key: str) -> bool:
    """Delete ``scope_key`` first (atomic logical removal), then remove any chunk entries."""
    existing = backend.get_raw(scope_key)
    manifest: tuple[str, int] | None = None
    if existing is not None:
        try:
            manifest = parse_chunked_manifest(existing)
        except SecretChunkCorruptedError:
            manifest = None

    deleted = backend.delete_raw(scope_key)
    if manifest is not None:
        _best_effort_delete_chunks(backend, scope_key, manifest[0], manifest[1])
    return deleted or (existing is not None)
