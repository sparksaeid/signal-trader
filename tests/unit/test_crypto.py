"""Envelope encryption of exchange credentials."""

from __future__ import annotations

import base64

import pytest

from src.security.crypto import (
    CANARY_AAD,
    DecryptionFailedError,
    MasterKeyInvalidError,
    MasterKeyMissingError,
    SecretBox,
    account_aad,
    fingerprint,
    generate_master_key,
)

pytestmark = pytest.mark.unit


@pytest.fixture
def box() -> SecretBox:
    return SecretBox.from_settings_value(generate_master_key())


def test_round_trip(box: SecretBox) -> None:
    blob = box.encrypt("hunter2", aad="ctx")
    assert box.decrypt(blob, aad="ctx") == "hunter2"


def test_ciphertext_never_contains_the_plaintext(box: SecretBox) -> None:
    blob = box.encrypt("SUPER-SECRET-API-KEY", aad="ctx")
    assert b"SUPER-SECRET-API-KEY" not in blob


def test_the_same_plaintext_encrypts_differently_every_time(box: SecretBox) -> None:
    """A fresh nonce per call. Identical ciphertext would leak that two accounts
    share a key."""
    first = box.encrypt("same", aad="ctx")
    second = box.encrypt("same", aad="ctx")
    assert first != second
    assert box.decrypt(first, aad="ctx") == box.decrypt(second, aad="ctx")


def test_another_key_cannot_read_it(box: SecretBox) -> None:
    blob = box.encrypt("hunter2", aad="ctx")
    other = SecretBox.from_settings_value(generate_master_key())
    with pytest.raises(DecryptionFailedError):
        other.decrypt(blob, aad="ctx")


def test_tampering_is_detected(box: SecretBox) -> None:
    """GCM authenticates; a flipped bit must fail rather than decrypt to garbage."""
    blob = bytearray(box.encrypt("hunter2", aad="ctx"))
    blob[-1] ^= 0x01
    with pytest.raises(DecryptionFailedError):
        box.decrypt(bytes(blob), aad="ctx")


def test_a_truncated_blob_is_rejected(box: SecretBox) -> None:
    with pytest.raises(DecryptionFailedError):
        box.decrypt(b"short", aad="ctx")


# --------------------------------------------------------------------------
# AAD binding -- the part that survives an attacker with database write access
# --------------------------------------------------------------------------


def test_a_secret_cannot_be_moved_to_another_account(box: SecretBox) -> None:
    """Copying account 1's ciphertext into account 2's row must not work.

    Otherwise someone with write access to the database could point the bot at
    an API key of their choosing.
    """
    blob = box.encrypt_credential("key-1", account_id=1, field="api_key", key_version=1)
    with pytest.raises(DecryptionFailedError):
        box.decrypt_credential(blob, account_id=2, field="api_key", key_version=1)


def test_a_secret_cannot_be_moved_to_another_column(box: SecretBox) -> None:
    blob = box.encrypt_credential("key-1", account_id=1, field="api_key", key_version=1)
    with pytest.raises(DecryptionFailedError):
        box.decrypt_credential(blob, account_id=1, field="api_secret", key_version=1)


def test_ciphertext_from_a_previous_key_version_cannot_be_replayed(box: SecretBox) -> None:
    """What makes rotation meaningful: old ciphertext is not valid under the new version."""
    blob = box.encrypt_credential("key-1", account_id=1, field="api_key", key_version=1)
    with pytest.raises(DecryptionFailedError):
        box.decrypt_credential(blob, account_id=1, field="api_key", key_version=2)


def test_aad_is_the_documented_shape() -> None:
    assert account_aad(7, "api_secret", 3) == "exchange_account:7:api_secret:3"


# --------------------------------------------------------------------------
# canary
# --------------------------------------------------------------------------


def test_the_canary_confirms_the_key_still_works(box: SecretBox) -> None:
    assert box.verify_canary(box.seal_canary()) is True


def test_the_canary_fails_for_a_different_key(box: SecretBox) -> None:
    """The startup check that turns a swapped master key into a loud failure
    rather than a surprise at the first order."""
    sealed = box.seal_canary()
    assert SecretBox.from_settings_value(generate_master_key()).verify_canary(sealed) is False


def test_the_canary_returns_false_rather_than_raising(box: SecretBox) -> None:
    assert box.verify_canary(b"nonsense") is False


def test_the_canary_is_bound_to_its_own_context(box: SecretBox) -> None:
    assert box.decrypt(box.seal_canary(), aad=CANARY_AAD)


# --------------------------------------------------------------------------
# master key handling
# --------------------------------------------------------------------------


def test_a_missing_key_says_how_to_make_one() -> None:
    with pytest.raises(MasterKeyMissingError, match="gen_master_key"):
        SecretBox.from_settings_value(None)


def test_an_empty_key_is_missing_not_invalid() -> None:
    with pytest.raises(MasterKeyMissingError):
        SecretBox.from_settings_value("")


def test_a_wrong_length_key_is_rejected() -> None:
    short = base64.urlsafe_b64encode(b"too-short").decode()
    with pytest.raises(MasterKeyInvalidError, match="32 bytes"):
        SecretBox.from_settings_value(short)


def test_a_generated_key_is_32_bytes() -> None:
    raw = generate_master_key()
    assert len(base64.urlsafe_b64decode(raw)) == 32


def test_generated_keys_are_unique() -> None:
    assert len({generate_master_key() for _ in range(50)}) == 50


def test_the_key_never_appears_in_a_repr_or_str(box: SecretBox) -> None:
    """An object holding a key is exactly what ends up in a traceback.

    The default dataclass repr would print the raw key bytes, so it is overridden.
    """
    for rendered in (repr(box), str(box), f"{box}"):
        assert "***" in rendered
        assert box._key.hex() not in rendered
        assert str(box._key) not in rendered


# --------------------------------------------------------------------------
# fingerprints
# --------------------------------------------------------------------------


def test_a_fingerprint_is_stable_and_not_the_key() -> None:
    key = "AKIAIOSFODNN7EXAMPLE"
    assert fingerprint(key) == fingerprint(key)
    assert key not in fingerprint(key)
    assert len(fingerprint(key)) == 32


def test_different_keys_fingerprint_differently() -> None:
    assert fingerprint("key-a") != fingerprint("key-b")
