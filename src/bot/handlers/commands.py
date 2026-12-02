"""The four commands, and the two that fell out of them.

``/start``, ``/status``, ``/pause`` and ``/kill`` are what the plan asked for.
``/help`` and ``/resume`` exist because the first four are not usable without
them: a command list the owner cannot recall is not a feature, and a pause with
no way to end it early is a trap.

**Every reply is a template.** Nothing here writes a sentence. That is what keeps
Persian and English from drifting apart, and what let the whole vocabulary be
reviewed in one place before any of it was sent.

**Engaging is immediate; releasing asks.** The same asymmetry
``scripts/kill_switch.py`` chose, for the same reason: asking "are you sure?"
in the middle of whatever made the owner reach for the switch is the wrong
moment for a dialogue, and starting to trade again is a decision that deserves
one. There is one switch and three ways to press it -- this, the script, and the
Mini App later -- and all three call the same repository.
"""

from __future__ import annotations

import datetime as dt

from aiogram import Router
from aiogram.filters import Command, CommandStart
from aiogram.types import Message

from src.bot import keyboards
from src.bot.context import BotContext
from src.config.logging import get_logger
from src.db.base import utcnow
from src.domain.enums import AuditActor
from src.reporting.queries import status_snapshot

log = get_logger(__name__)


def build_router() -> Router:
    """A fresh router each time it is asked for.

    A module-level ``Router`` decorated at import is the usual aiogram shape and
    it is a global: attaching it twice raises, and applying the owner filter
    twice stacks it. Building it here also puts the registration order in one
    readable place -- and the order is load-bearing, because the last handler
    matches anything at all.
    """
    router = Router(name="commands")
    router.message.register(start, CommandStart())
    router.message.register(help_, Command("help"))
    router.message.register(status, Command("status"))
    router.message.register(pause, Command("pause"))
    router.message.register(resume, Command("resume"))
    router.message.register(kill, Command("kill"))
    # Last, and only last: it matches every message.
    router.message.register(anything_else)
    return router


async def start(message: Message, ctx: BotContext) -> None:
    language = await ctx.language()
    name = message.from_user.first_name if message.from_user else None
    rendered = ctx.renderer.message("start", {"name": name}, language=language)
    await message.answer(
        rendered.text,
        parse_mode=rendered.parse_mode,
        reply_markup=keyboards.main_menu(ctx.settings, language),
    )


async def help_(message: Message, ctx: BotContext) -> None:
    language = await ctx.language()
    rendered = ctx.renderer.message("help", {}, language=language)
    await message.answer(rendered.text, parse_mode=rendered.parse_mode)


async def status(message: Message, ctx: BotContext) -> None:
    language = await ctx.language()
    snapshot = await status_snapshot(ctx.uow)
    rendered = ctx.renderer.message("status", {"s": snapshot}, language=language)
    await message.answer(
        rendered.text,
        parse_mode=rendered.parse_mode,
        reply_markup=keyboards.status_menu(ctx.settings, language),
    )


async def pause(message: Message, ctx: BotContext) -> None:
    """Ask how long. The duration is a parameter, not a confirmation."""
    language = await ctx.language()
    rendered = ctx.renderer.message("pause_prompt", {}, language=language)
    await message.answer(
        rendered.text,
        parse_mode=rendered.parse_mode,
        reply_markup=keyboards.pause_menu(language),
    )


async def resume(message: Message, ctx: BotContext) -> None:
    """Lift a pause immediately; ask before releasing the kill switch.

    Two different things behind one word, on purpose: from the owner's side both
    mean "start trading again", and which one applies is something the system
    knows and they should not have to.
    """
    language = await ctx.language()

    async with ctx.uow.read_only() as uow:
        state = await uow.system.get()
        engaged = state.kill_switch_engaged
        reason, by, since = state.kill_switch_reason, state.engaged_by, state.engaged_at
        paused_until = state.soft_pause_until

    if engaged:
        rendered = ctx.renderer.message(
            "release_prompt", {"reason": reason, "by": by, "since": since}, language=language
        )
        await message.answer(
            rendered.text,
            parse_mode=rendered.parse_mode,
            reply_markup=keyboards.release_menu(language),
        )
        return

    changed = False
    if paused_until is not None and paused_until > utcnow():
        changed = True
        async with ctx.uow() as uow:
            # The same call the command-line script makes: pausing until now is
            # what "not paused" is spelled as, so there is one column and one
            # meaning rather than a second nullable flag to disagree with it.
            await uow.system.pause_until(utcnow())
            await uow.audit.record(
                actor=AuditActor.OWNER,
                action="pause.cleared",
                entity_type="system_state",
                entity_id=1,
                before={"soft_pause_until": paused_until.isoformat()},
            )
        log.info("bot.pause_cleared")

    rendered = ctx.renderer.message("resumed", {"changed": changed}, language=language)
    await message.answer(rendered.text, parse_mode=rendered.parse_mode)


async def kill(message: Message, ctx: BotContext) -> None:
    """Stop all new trading, now, without asking."""
    language = await ctx.language()

    async with ctx.uow() as uow:
        state = await uow.system.get()
        already = state.kill_switch_engaged
        since = state.engaged_at
        if not already:
            await uow.system.engage_kill_switch(reason="engaged from the bot", by="owner")
            await uow.audit.record(
                actor=AuditActor.OWNER,
                action="kill_switch.engaged",
                entity_type="system_state",
                entity_id=1,
                after={"reason": "engaged from the bot"},
            )
            since = dt.datetime.now(dt.UTC)
        open_positions = len(list(await uow.trades.get_active()))

    if not already:
        log.warning("bot.kill_switch_engaged", open_positions=open_positions)

    rendered = ctx.renderer.message(
        "kill_engaged",
        {"already": already, "since": since, "open_positions": open_positions},
        language=language,
    )
    await message.answer(rendered.text, parse_mode=rendered.parse_mode)


async def anything_else(message: Message, ctx: BotContext) -> None:
    """The owner typed something this bot does not understand.

    Answered rather than ignored: silence from a bot that just accepted four
    other commands reads as "it is broken", and the owner's next move would be
    to try the one command that stops trading.
    """
    language = await ctx.language()
    rendered = ctx.renderer.message("unknown_command", {}, language=language)
    await message.answer(rendered.text, parse_mode=rendered.parse_mode)


__all__ = ["build_router"]
