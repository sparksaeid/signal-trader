"""Adding a channel: what the owner may paste, and what is refused.

The resolver is a Protocol, so the whole flow runs here without a network, a
session, or a real Telegram account.
"""

from __future__ import annotations

from typing import Any

import pytest

from src.db.models.channel import Channel
from src.domain.enums import ChannelKind
from src.ingestion.channels import (
    AddChannelError,
    ResolvedChannel,
    apply_to,
    parse_target,
    resolve,
)


class FakeEntity:
    def __init__(self, **kwargs: Any) -> None:
        self.id = kwargs.get("id", 2221745662)
        self.title = kwargs.get("title", "Crypto Shin")
        self.username = kwargs.get("username", "cryptosdo")
        self.broadcast = kwargs.get("broadcast", True)
        self.megagroup = kwargs.get("megagroup", False)
        self.access_hash = kwargs.get("access_hash", 12345)
        self.participants_count = kwargs.get("participants_count", 314477)


class FakeResolver:
    def __init__(self, entity: Any = None, *, raises: Exception | None = None) -> None:
        self.entity = entity if entity is not None else FakeEntity()
        self.raises = raises
        self.seen: list[str | int] = []

    async def get_entity(self, target: str | int) -> Any:
        self.seen.append(target)
        if self.raises is not None:
            raise self.raises
        return self.entity


class TestParseTarget:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("@cryptosdo", "@cryptosdo"),
            ("cryptosdo", "@cryptosdo"),
            ("  @cryptosdo  ", "@cryptosdo"),
            ("https://t.me/cryptosdo", "@cryptosdo"),
            ("http://t.me/cryptosdo", "@cryptosdo"),
            ("t.me/cryptosdo", "@cryptosdo"),
            ("telegram.me/cryptosdo", "@cryptosdo"),
            ("https://t.me/cryptosdo/1234", "@cryptosdo"),
        ],
    )
    def test_usernames_and_links(self, raw: str, expected: str) -> None:
        assert parse_target(raw) == expected

    @pytest.mark.parametrize("raw", ["2221745662", "-1002221745662"])
    def test_numeric_ids(self, raw: str) -> None:
        assert parse_target(raw) == int(raw)

    @pytest.mark.parametrize(
        "raw",
        [
            "https://t.me/+AbCdEfGhIjK",
            "t.me/joinchat/AbCdEfGhIjK",
            "+AbCdEfGhIjK",
        ],
    )
    def test_an_invite_link_is_refused_rather_than_followed(self, raw: str) -> None:
        """Following one is joining, and joining is a side effect on a real account.

        It is rate-limited and repeated joins get accounts flagged, so the bot
        does not do it on the owner's behalf -- it says so instead.
        """
        with pytest.raises(AddChannelError) as caught:
            parse_target(raw)
        assert caught.value.code == "invite_link"
        assert "join" in caught.value.detail.lower()

    @pytest.mark.parametrize("raw", ["", "   ", "!!!", "a", "https://example.com/foo"])
    def test_nonsense(self, raw: str) -> None:
        with pytest.raises(AddChannelError):
            parse_target(raw)


class TestResolve:
    async def test_a_public_channel(self) -> None:
        found = await resolve(FakeResolver(), "@cryptosdo")
        assert found.tg_chat_id == 2221745662
        assert found.username == "cryptosdo"
        assert found.kind is ChannelKind.CHANNEL
        assert not found.is_private

    async def test_a_private_channel_has_no_username(self) -> None:
        entity = FakeEntity(username=None, title="سرمایه اولیه", id=2491756266)
        found = await resolve(FakeResolver(entity), "2491756266")
        assert found.username is None
        assert found.is_private
        assert found.title == "سرمایه اولیه"

    async def test_the_id_is_stored_in_bare_form(self) -> None:
        """Both Telegram spellings fold to one.

        ``-100…`` is what an event carries and the bare id is what a dialog
        carries; storing whichever arrived first is how a watched set silently
        matches nothing.
        """
        prefixed = await resolve(FakeResolver(FakeEntity(id=-1002221745662)), "@cryptosdo")
        bare = await resolve(FakeResolver(FakeEntity(id=2221745662)), "@cryptosdo")
        assert prefixed.tg_chat_id == bare.tg_chat_id == 2221745662

    async def test_an_inaccessible_channel_says_what_to_do_about_it(self) -> None:
        resolver = FakeResolver(raises=ValueError("No user has that username"))
        with pytest.raises(AddChannelError) as caught:
            await resolve(resolver, "@nope")
        assert caught.value.code == "not_accessible"
        assert "member" in caught.value.detail

    async def test_the_target_reaches_telethon_normalised(self) -> None:
        resolver = FakeResolver()
        await resolve(resolver, "https://t.me/cryptosdo")
        assert resolver.seen == ["@cryptosdo"]


class TestApplyTo:
    def test_a_renamed_channel_is_repaired_on_re_add(self) -> None:
        """The repair the reference cannot perform.

        It wrote ``ON DUPLICATE KEY UPDATE username = username`` -- a deliberate
        no-op -- so a channel that renamed kept its stale username forever and
        stopped resolving.
        """
        channel = Channel(tg_chat_id=2221745662, username="old_name", title="Old Title")
        found = ResolvedChannel(
            tg_chat_id=2221745662,
            title="New Title",
            username="new_name",
            kind=ChannelKind.CHANNEL,
            access_hash=999,
            participants=1,
        )
        apply_to(channel, found)
        assert channel.username == "new_name"
        assert channel.title == "New Title"
        assert channel.access_hash == 999

    def test_a_channel_that_went_private_loses_its_username(self) -> None:
        channel = Channel(tg_chat_id=1, username="was_public", title="T")
        apply_to(
            channel,
            ResolvedChannel(
                tg_chat_id=1,
                title="T",
                username=None,
                kind=ChannelKind.CHANNEL,
                access_hash=None,
                participants=None,
            ),
        )
        assert channel.username is None
        assert channel.is_private is True

    def test_the_id_is_never_rewritten(self) -> None:
        """It is the identity. Everything else is a label."""
        channel = Channel(tg_chat_id=2221745662, username="a", title="A")
        apply_to(
            channel,
            ResolvedChannel(
                tg_chat_id=999,
                title="B",
                username="b",
                kind=ChannelKind.CHANNEL,
                access_hash=None,
                participants=None,
            ),
        )
        assert channel.tg_chat_id == 2221745662
