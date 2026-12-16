"""Passphrase-encrypted authenticated secret vault (``Scrypt + AES-256-GCM``).

Used on headless hosts (such as shared HPC clusters like Ares) when users or
institutional policy (``mode: "encrypted_or_os"``) require encryption at rest.

Design invariants:
- No self-keyed "transparent" encryption: the derived 256-bit key lives only in
  process memory and is zeroized on ``lock()``.
- Every write generates a fresh random 96-bit AES-GCM nonce and binds the schema
  header as authenticated associated data (AAD), so any ciphertext or envelope
  modification raises ``SecretVaultTamperedError``.
- Cross-process writes are serialized with ``filelock.FileLock``, written atomically
  with ``0600`` / Windows user-only NTFS DACL, and refuse symlinks.
"""

from __future__ import annotations

import base64
import json
import os
import threading
from collections.abc import Mapping
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
from filelock import FileLock

from clio_agent.secrets.windows_acl import (
    ensure_private_dir,
    read_private_text,
    write_private_text,
)

__all__ = [
    "ENCRYPTED_VAULT_FILENAME",
    "ENCRYPTED_VAULT_SCHEMA",
    "EncryptedVault",
    "SecretVaultConflictError",
    "SecretVaultInvalidPassphraseError",
    "SecretVaultLockedError",
    "SecretVaultTamperedError",
]

ENCRYPTED_VAULT_FILENAME = "vault.v2.enc"
ENCRYPTED_VAULT_SCHEMA = "clio.secret_vault.encrypted/v2"
_AAD = ENCRYPTED_VAULT_SCHEMA.encode("utf-8")

_SCRYPT_N = 2**17
_SCRYPT_R = 8
_SCRYPT_P = 1
_KEY_LEN = 32
_SALT_LEN = 16
_NONCE_LEN = 12


class SecretVaultLockedError(RuntimeError):
    """Raised when an encrypted secret vault is accessed before being unlocked."""


class SecretVaultInvalidPassphraseError(RuntimeError):
    """Raised when the supplied passphrase cannot decrypt the vault."""


class SecretVaultTamperedError(RuntimeError):
    """Raised when an encrypted vault envelope is malformed or fails GCM authentication."""


class SecretVaultConflictError(RuntimeError):
    """Raised when a vault lifecycle transition conflicts with the active backend or policy."""


def _derive_key(passphrase: str, salt: bytes, *, n: int, r: int, p: int, dklen: int) -> bytearray:
    kdf = Scrypt(salt=salt, length=dklen, n=n, r=r, p=p)
    return bytearray(kdf.derive(passphrase.encode("utf-8")))


def _zeroize(buf: bytearray | None) -> None:
    if buf is None:
        return
    for i in range(len(buf)):
        buf[i] = 0


def _passphrase_from_env(env: Mapping[str, str] | None = None) -> str | None:
    source = os.environ if env is None else env
    fd_raw = source.get("CLIO_VAULT_PASSPHRASE_FD", "").strip()
    if fd_raw:
        try:
            fd_num = int(fd_raw)
        except ValueError as exc:
            raise ValueError(f"Invalid CLIO_VAULT_PASSPHRASE_FD={fd_raw!r}") from exc
        with os.fdopen(os.dup(fd_num), "r", encoding="utf-8") as stream:
            secret = stream.read().rstrip("\r\n")
        return secret if secret else None
    direct = source.get("CLIO_VAULT_PASSPHRASE", "")
    return direct if direct else None


class EncryptedVault:
    """Thread-safe, cross-process-locked ``Scrypt + AES-256-GCM`` key-value vault."""

    def __init__(
        self,
        secret_dir: Path,
        *,
        env: Mapping[str, str] | None = None,
        scrypt_n: int = _SCRYPT_N,
    ) -> None:
        self._dir = secret_dir
        self._path = secret_dir / ENCRYPTED_VAULT_FILENAME
        self._lock_path = secret_dir / ".vault.lock"
        self._thread_lock = threading.RLock()
        self._scrypt_n = scrypt_n
        self._key: bytearray | None = None
        self._salt: bytes | None = None
        self._kdf_params: dict[str, int] = {
            "n": scrypt_n,
            "r": _SCRYPT_R,
            "p": _SCRYPT_P,
            "dklen": _KEY_LEN,
        }

        initial_passphrase = _passphrase_from_env(env)
        if initial_passphrase:
            self.unlock(initial_passphrase)

    @property
    def path(self) -> Path:
        return self._path

    @property
    def is_locked(self) -> bool:
        with self._thread_lock:
            return self._key is None

    def _file_lock(self) -> FileLock:
        ensure_private_dir(self._dir)
        return FileLock(str(self._lock_path))

    def _read_envelope(self) -> dict[str, object] | None:
        if not self._path.exists():
            return None
        try:
            raw = json.loads(read_private_text(self._path))
        except (OSError, ValueError) as exc:
            raise SecretVaultTamperedError(f"Encrypted vault unreadable: {exc}") from exc
        if not isinstance(raw, dict) or raw.get("schema") != ENCRYPTED_VAULT_SCHEMA:
            raise SecretVaultTamperedError("Encrypted vault schema mismatch")
        if raw.get("kdf") != "scrypt":
            raise SecretVaultTamperedError("Unsupported vault KDF")
        return raw

    def _parse_envelope_crypto(
        self, envelope: dict[str, object]
    ) -> tuple[dict[str, int], bytes, bytes, bytes]:
        params = envelope.get("kdf_params")
        if not isinstance(params, dict):
            raise SecretVaultTamperedError("Missing kdf_params in encrypted vault")
        try:
            n = int(params["n"])
            r = int(params["r"])
            p = int(params["p"])
            dklen = int(params["dklen"])
            salt = base64.b64decode(str(envelope["salt_b64"]), validate=True)
            nonce = base64.b64decode(str(envelope["nonce_b64"]), validate=True)
            ciphertext = base64.b64decode(str(envelope["ciphertext_b64"]), validate=True)
        except (KeyError, TypeError, ValueError) as exc:
            raise SecretVaultTamperedError(f"Malformed encrypted vault envelope: {exc}") from exc
        if len(salt) < 8 or len(nonce) != _NONCE_LEN or dklen != _KEY_LEN or n < 1024:
            raise SecretVaultTamperedError("Invalid cryptographic parameters in vault envelope")
        return {"n": n, "r": r, "p": p, "dklen": dklen}, salt, nonce, ciphertext

    def _decrypt_entries(self, key: bytes, envelope: dict[str, object]) -> dict[str, str]:
        _, _, nonce, ciphertext = self._parse_envelope_crypto(envelope)
        aesgcm = AESGCM(key)
        try:
            plaintext = aesgcm.decrypt(nonce, ciphertext, _AAD)
        except InvalidTag as exc:
            raise SecretVaultTamperedError(
                "Encrypted vault authentication failed (wrong passphrase or tampered file)"
            ) from exc
        try:
            decoded = json.loads(plaintext.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise SecretVaultTamperedError("Decrypted vault payload is not valid JSON") from exc
        if not isinstance(decoded, dict):
            raise SecretVaultTamperedError("Decrypted vault payload must be a JSON object")
        entries = decoded.get("entries")
        if not isinstance(entries, dict):
            raise SecretVaultTamperedError("Decrypted vault missing entries map")
        return {str(k): str(v) for k, v in entries.items() if isinstance(v, str)}

    def _encrypt_and_write(self, entries: dict[str, str]) -> None:
        if self._key is None or self._salt is None:
            raise SecretVaultLockedError("Encrypted vault is locked; unlock before writing")
        nonce = os.urandom(_NONCE_LEN)
        payload = json.dumps({"entries": entries}, separators=(",", ":"), sort_keys=True).encode(
            "utf-8"
        )
        ciphertext = AESGCM(bytes(self._key)).encrypt(nonce, payload, _AAD)
        envelope = {
            "schema": ENCRYPTED_VAULT_SCHEMA,
            "kdf": "scrypt",
            "kdf_params": dict(self._kdf_params),
            "salt_b64": base64.b64encode(self._salt).decode("ascii"),
            "nonce_b64": base64.b64encode(nonce).decode("ascii"),
            "ciphertext_b64": base64.b64encode(ciphertext).decode("ascii"),
        }
        write_private_text(self._path, json.dumps(envelope, indent=2) + "\n")

    def unlock(self, passphrase: str) -> None:
        """Derive and verify the vault key in memory from ``passphrase``."""
        if not passphrase:
            raise SecretVaultInvalidPassphraseError("Vault passphrase must be non-empty")
        with self._thread_lock, self._file_lock():
            envelope = self._read_envelope()
            if envelope is None:
                salt = os.urandom(_SALT_LEN)
                params = {
                    "n": self._scrypt_n,
                    "r": _SCRYPT_R,
                    "p": _SCRYPT_P,
                    "dklen": _KEY_LEN,
                }
                derived = _derive_key(passphrase, salt, **params)
                _zeroize(self._key)
                self._key = derived
                self._salt = salt
                self._kdf_params = params
                self._encrypt_and_write({})
                return

            params, salt, _, _ = self._parse_envelope_crypto(envelope)
            derived = _derive_key(passphrase, salt, **params)
            try:
                self._decrypt_entries(bytes(derived), envelope)
            except SecretVaultTamperedError as exc:
                _zeroize(derived)
                raise SecretVaultInvalidPassphraseError(
                    "Unable to unlock encrypted vault: invalid passphrase or tampered vault"
                ) from exc
            _zeroize(self._key)
            self._key = derived
            self._salt = salt
            self._kdf_params = params

    def lock(self) -> None:
        """Zeroize and discard the in-memory vault key."""
        with self._thread_lock:
            _zeroize(self._key)
            self._key = None

    def initialize_with_entries(self, passphrase: str, entries: Mapping[str, str]) -> None:
        """Create a new encrypted vault containing ``entries`` and verify read-back decryption.

        Refuses to overwrite an existing ``vault.v2.enc``. If writing or decrypt-verifying
        fails partway, removes any newly created vault file and zeroizes derived key material.
        """
        if not passphrase:
            raise ValueError("Vault passphrase must be non-empty")
        expected = {str(k): str(v) for k, v in entries.items()}
        with self._thread_lock, self._file_lock():
            if self._path.exists():
                raise SecretVaultConflictError(
                    "Encrypted vault file already exists; unlock or reset it instead."
                )
            salt = os.urandom(_SALT_LEN)
            params = {
                "n": self._scrypt_n,
                "r": _SCRYPT_R,
                "p": _SCRYPT_P,
                "dklen": _KEY_LEN,
            }
            derived = _derive_key(passphrase, salt, **params)
            old_key = self._key
            old_salt = self._salt
            old_params = dict(self._kdf_params)
            self._key = derived
            self._salt = salt
            self._kdf_params = params
            created_file = False
            try:
                self._encrypt_and_write(expected)
                created_file = True
                # Re-read the persisted envelope from disk and re-derive the key from
                # the stored salt/KDF parameters to verify the written ciphertext end-to-end.
                envelope = self._read_envelope()
                if envelope is None:
                    raise SecretVaultTamperedError("Written encrypted vault could not be read back")
                stored_params, stored_salt, _, _ = self._parse_envelope_crypto(envelope)
                verify_key = _derive_key(passphrase, stored_salt, **stored_params)
                try:
                    decrypted = self._decrypt_entries(bytes(verify_key), envelope)
                finally:
                    _zeroize(verify_key)
                if decrypted != expected:
                    raise SecretVaultTamperedError(
                        "Encrypted vault verification failed: copied entries did not match"
                    )
            except Exception:
                self._key = old_key
                self._salt = old_salt
                self._kdf_params = old_params
                _zeroize(derived)
                if created_file:
                    try:
                        self._path.unlink(missing_ok=True)
                    except OSError:
                        pass
                raise
            _zeroize(old_key)

    def reset(self) -> bool:
        """Zeroize in-memory key material and delete ``vault.v2.enc`` from disk."""
        with self._thread_lock, self._file_lock():
            _zeroize(self._key)
            self._key = None
            self._salt = None
            existed = self._path.exists()
            self._path.unlink(missing_ok=True)
            return existed

    def _require_unlocked_entries(self) -> dict[str, str]:
        if self._key is None:
            raise SecretVaultLockedError(
                "Encrypted secret vault is locked. Run `clio auth unlock` or set CLIO_VAULT_PASSPHRASE."
            )
        envelope = self._read_envelope()
        if envelope is None:
            return {}
        return self._decrypt_entries(bytes(self._key), envelope)

    def get_raw(self, key: str) -> str | None:
        with self._thread_lock, self._file_lock():
            return self._require_unlocked_entries().get(key)

    def set_raw(self, key: str, value: str) -> None:
        with self._thread_lock, self._file_lock():
            entries = self._require_unlocked_entries()
            entries[key] = value
            self._encrypt_and_write(entries)

    def delete_raw(self, key: str) -> bool:
        with self._thread_lock, self._file_lock():
            entries = self._require_unlocked_entries()
            if key not in entries:
                return False
            del entries[key]
            self._encrypt_and_write(entries)
            return True

    def list_keys(self) -> list[str]:
        with self._thread_lock, self._file_lock():
            return sorted(self._require_unlocked_entries().keys())

    def all_values(self) -> dict[str, str]:
        with self._thread_lock, self._file_lock():
            return dict(self._require_unlocked_entries())
