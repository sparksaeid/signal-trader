"""Re-encrypt every stored exchange credential under a new master key.

    SST_MASTER_KEY=<old>  uv run python scripts/rotate_keys.py --new-key <new>

Reads with the old key, writes with the new one, and bumps ``key_version`` so the
AAD of the new ciphertext differs from the old -- old ciphertext cannot be
replayed even if someone keeps a copy of the previous key.

The whole rotation is one transaction. Either every account moves to the new key
or none does; a half-rotated set of credentials would leave accounts that no
single key can read.

After it succeeds, replace ``SST_MASTER_KEY`` in the environment and restart. The
startup canary check will fail loudly if you forget.
"""

from __future__ import annotations

import argparse
import asyncio
import sys

from sqlalchemy import select

from src.config.logging import configure_logging, get_logger
from src.config.settings import get_settings
from src.db.models.account import ExchangeAccount
from src.db.session import create_engine, create_session_factory
from src.security.crypto import CryptoError, SecretBox, generate_master_key

log = get_logger(__name__)

FIELDS = ("api_key", "api_secret", "api_passphrase")


async def rotate(new_key: str, *, dry_run: bool) -> int:
    settings = get_settings()
    configure_logging(settings)

    old_box = SecretBox.from_settings_value(
        settings.sst_master_key.get_secret_value() if settings.sst_master_key else None
    )
    new_box = SecretBox.from_settings_value(new_key)

    engine = create_engine(settings)
    factory = create_session_factory(engine)
    rotated = 0

    try:
        async with factory() as session, session.begin():
            accounts = (await session.execute(select(ExchangeAccount))).scalars().all()
            for account in accounts:
                next_version = account.key_version + 1
                for field in FIELDS:
                    blob = getattr(account, f"{field}_ct")
                    if blob is None:
                        continue
                    plaintext = old_box.decrypt_credential(
                        blob,
                        account_id=account.id,
                        field=field,
                        key_version=account.key_version,
                    )
                    setattr(
                        account,
                        f"{field}_ct",
                        new_box.encrypt_credential(
                            plaintext,
                            account_id=account.id,
                            field=field,
                            key_version=next_version,
                        ),
                    )
                account.key_version = next_version
                rotated += 1
                log.info("rotate.account", account=account.label, key_version=next_version)

            if dry_run:
                await session.rollback()
                print(f"Dry run: {rotated} account(s) would be rotated. Nothing written.")
                return 0
    except CryptoError as exc:
        print(f"Rotation aborted, nothing written: {exc}")
        print("The current SST_MASTER_KEY cannot read the stored credentials.")
        return 1
    finally:
        await engine.dispose()

    print(f"Rotated {rotated} account(s).")
    print("Now set this in .env and restart:")
    print()
    print(f"SST_MASTER_KEY={new_key}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--new-key",
        help="the new base64url master key; one is generated if omitted",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="decrypt and re-encrypt without writing, to prove the old key still works",
    )
    args = parser.parse_args()
    new_key = args.new_key or generate_master_key()
    return asyncio.run(rotate(new_key, dry_run=args.dry_run))


if __name__ == "__main__":
    sys.exit(main())
