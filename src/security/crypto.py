"""Envelope encryption for exchange API credentials.

AES-256-GCM under a master key that lives only in the environment, never in the
database. A stolen ``pg_dump`` therefore contains nothing usable -- and, by the
same token, a database restore is useless without a copy of the key, which is why
``RUNBOOK.md`` insists on backing it up somewhere other than the server.

The additional authenticated data binds each ciphertext to the exact row, column
and key version it was written for::

    exchange_account:{id}:{field}:{key_version}

So moving one account's ``api_secret_ct`` into another row, or into the
``api_key_ct`` column, produces a decryption failure rather than a silent
mix-up -- an attacker with write access to the database still cannot make the
bot trade with a key of their choosing.

Wire format: ``nonce(12) || ciphertext || tag(16)``, as produced by
``AESGCM.encrypt``.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
from dataclasses import dataclass
from typing import Final

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from src.security.scrub import register_secret

NONCE_BYTES: Final = 12
KEY_BYTES: Final = 32
#: Written to ``system_state`` at first boot and decrypted on every start, so a
#: wrong or rotated master key is a loud startup failure rather than a surprise
#: the first time someone tries to place an order.
CANARY_PLAINTEXT: Final = b"sst-master-key-canary-v1"
CANARY_AAD: Final = "system:canary:1"


class CryptoError(Exception):
    """Base for anything wrong with the master key or a ciphertext."""


class MasterKeyMissingError(CryptoError):
    pass


class MasterKeyInvalidError(CryptoError):
    pass


class DecryptionFailedError(CryptoError):
    """Wrong key, wrong AAD, or tampered ciphertext -- deliberately indistinguishable."""


def generate_master_key() -> str:
    """A fresh base64url master key, suitable for ``SST_MASTER_KEY``."""
    return base64.urlsafe_b64encode(os.urandom(KEY_BYTES)).decode()


def _decode_master_key(raw: str | None) -> bytes:
    if not raw:
        raise MasterKeyMissingError(
            "SST_MASTER_KEY is not set. Generate one with: uv run python scripts/gen_master_key.py"
        )
    try:
        key = base64.urlsafe_b64decode(raw.strip() + "=" * (-len(raw.strip()) % 4))
    except Exception as exc:
        raise MasterKeyInvalidError("SST_MASTER_KEY is not valid base64url") from exc
    if len(key) != KEY_BYTES:
        raise MasterKeyInvalidError(
            f"SST_MASTER_KEY must decode to {KEY_BYTES} bytes, got {len(key)}"
        )
    return key


def account_aad(account_id: int, field: str, key_version: int) -> str:
    """The AAD binding a credential ciphertext to its row, column and key version."""
    return f"exchange_account:{account_id}:{field}:{key_version}"


def llm_provider_aad(provider_id: int, key_version: int) -> str:
    """The same binding for a model provider's API key.

    A separate prefix rather than reusing :func:`account_aad` with a different
    number: the AAD is what stops a ciphertext being moved between rows, and two
    tables whose ids both start at 1 would otherwise share a namespace. An
    exchange secret pasted into an LLM row must fail to decrypt, not succeed.
    """
    return f"llm_provider:{provider_id}:api_key:{key_version}"


def telegram_session_aad(owner_id: int, session_id: int, key_version: int) -> str:
    """Bind a Telegram session ciphertext to its tenant and row.

    Both ids are included: the row id alone would let a stolen dump move a
    session between users, and the owner alone would let two sessions of one
    user be swapped.
    """
    return f"telegram_session:{owner_id}:{session_id}:{key_version}"


def mt5_password_aad(owner_id: int, link_id: int, key_version: int) -> str:
    """Bind a hosted MT5 password to its tenant and connector row."""
    return f"mt5_link:{owner_id}:{link_id}:password:{key_version}"


@dataclass(frozen=True, repr=False)
class SecretBox:
    """Encrypts and decrypts credentials under one master key.

    Constructed once, at startup, from ``Settings``. Never a module-level global:
    the rotation script legitimately needs two of these at the same time.
    """

    _key: bytes

    def __repr__(self) -> str:
        """Never the key.

        A dataclass repr would put the master key in every exception message and
        every log line that touches this object -- and an object holding a key is
        exactly the kind of thing that ends up in a traceback.
        """
        return "SecretBox(key=***)"

    __str__ = __repr__

    @classmethod
    def from_settings_value(cls, raw: str | None) -> SecretBox:
        key = _decode_master_key(raw)
        # The master key must never survive a stray log line or an exception repr.
        register_secret(base64.urlsafe_b64encode(key).decode())
        return cls(_key=key)

    def encrypt(self, plaintext: str, *, aad: str) -> bytes:
        nonce = os.urandom(NONCE_BYTES)
        sealed = AESGCM(self._key).encrypt(nonce, plaintext.encode(), aad.encode())
        return nonce + sealed

    def decrypt(self, blob: bytes, *, aad: str) -> str:
        if len(blob) <= NONCE_BYTES:
            raise DecryptionFailedError("ciphertext is too short to contain a nonce")
        nonce, sealed = blob[:NONCE_BYTES], blob[NONCE_BYTES:]
        try:
            plaintext = AESGCM(self._key).decrypt(nonce, sealed, aad.encode())
        except InvalidTag as exc:
            # Do not distinguish "wrong key" from "tampered" from "wrong row":
            # the difference is only useful to an attacker.
            raise DecryptionFailedError(
                "could not decrypt: wrong key, wrong context, or tampered"
            ) from exc
        return plaintext.decode()

    # -- credential helpers -------------------------------------------------

    def encrypt_credential(
        self, plaintext: str, *, account_id: int, field: str, key_version: int
    ) -> bytes:
        return self.encrypt(plaintext, aad=account_aad(account_id, field, key_version))

    def decrypt_credential(
        self, blob: bytes, *, account_id: int, field: str, key_version: int
    ) -> str:
        return self.decrypt(blob, aad=account_aad(account_id, field, key_version))

    def encrypt_telegram_session(
        self, session_string: str, *, owner_id: int, session_id: int, key_version: int
    ) -> bytes:
        return self.encrypt(
            session_string,
            aad=telegram_session_aad(
                owner_id=owner_id, session_id=session_id, key_version=key_version
            ),
        )

    def decrypt_telegram_session(
        self, blob: bytes, *, owner_id: int, session_id: int, key_version: int
    ) -> str:
        return self.decrypt(
            blob,
            aad=telegram_session_aad(
                owner_id=owner_id, session_id=session_id, key_version=key_version
            ),
        )

    def encrypt_mt5_password(
        self, password: str, *, owner_id: int, link_id: int, key_version: int
    ) -> bytes:
        return self.encrypt(
            password,
            aad=mt5_password_aad(owner_id=owner_id, link_id=link_id, key_version=key_version),
        )

    def decrypt_mt5_password(
        self, blob: bytes, *, owner_id: int, link_id: int, key_version: int
    ) -> str:
        return self.decrypt(
            blob,
            aad=mt5_password_aad(owner_id=owner_id, link_id=link_id, key_version=key_version),
        )

    # -- canary -------------------------------------------------------------

    def seal_canary(self) -> bytes:
        return self.encrypt(CANARY_PLAINTEXT.decode(), aad=CANARY_AAD)

    def verify_canary(self, blob: bytes) -> bool:
        """True when this key can still read what it wrote."""
        try:
            return hmac.compare_digest(
                self.decrypt(blob, aad=CANARY_AAD).encode(), CANARY_PLAINTEXT
            )
        except CryptoError:
            return False


def fingerprint(api_key: str) -> str:
    """A short, non-reversible tag for an API key.

    Lets the UI say *which* key is configured, and lets the database reject the
    same key being added twice, without ever storing the key. Truncated to 16
    bytes: this is an identifier, not a security boundary.
    """
    return hashlib.sha256(api_key.encode()).hexdigest()[:32]
