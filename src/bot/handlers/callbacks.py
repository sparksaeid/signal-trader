"""What happens when the owner taps a button.

Three rules, each of which is a bug that would otherwise be waiting.

**Answer the callback, always.** Telegram spins a loading indicator on the button
until the bot acknowledges it, and a handler that returns early without doing so
leaves the owner looking at a button that appears stuck.

**Edit the message rather than sending another.** A confirmation and its answer
are one exchange, and replacing the question with its result leaves a chat that
reads as a history instead of a pile of stale prompts with live buttons under
them.

**Act on what the button says, not on where it was shown.** ``close:42`` closes
trade 42 or reports that it cannot. A message that scrolled past three fills ago
therefore does the right thing or nothing, rather than the right thing to the
wrong position.
"""

from __future__ import annotations

import contextlib
import datetime as dt

from aiogram import Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery, InlineKeyboardMarkup

from src.bot import keyboards
from src.bot.context import BotContext
from src.bot.keyboards import CloseCb, PauseCb, RefreshCb, ReleaseCb
from src.config.logging import get_logger
from src.db.base import utcnow
from src.domain.enums import ACTIVE_TRADE_STATUSES, AuditActor, ExitReason, Language
from src.notifications.render import Rendered
from src.reporting.queries import status_snapshot

log = get_logger(__name__)


def build_router() -> Router:
    """A fresh router each time, for the reason ``commands.build_router`` gives."""
    router = Router(name="callbacks")
    router.callback_query.register(refresh, RefreshCb.filter())
    router.callback_query.register(pause, PauseCb.filter())
    router.callback_query.register(release, ReleaseCb.filter())
    router.callback_query.register(close, CloseCb.filter())
    return router


async def refresh(callback: CallbackQuery, ctx: BotContext) -> None:
    language = await ctx.language()
    snapshot = await status_snapshot(ctx.uow)
    rendered = ctx.renderer.message("status", {"s": snapshot}, language=language)
    await _replace(
        callback, rendered, keyboards.status_menu(ctx.settings, language), unchanged_ok=True
    )


async def pause(callback: CallbackQuery, callback_data: PauseCb, ctx: BotContext) -> None:
    language = await ctx.language()
    if callback_data.minutes <= 0:
        await _replace(
            callback, ctx.renderer.message("resumed", {"changed": False}, language=language), None
        )
        return

    until = utcnow() + dt.timedelta(minutes=callback_data.minutes)
    async with ctx.uow() as uow:
        await uow.system.pause_until(until)
        await uow.audit.record(
            actor=AuditActor.OWNER,
            action="pause.set",
            entity_type="system_state",
            entity_id=1,
            after={"soft_pause_until": until.isoformat(), "minutes": callback_data.minutes},
        )
    log.warning("bot.paused", minutes=callback_data.minutes, until=until.isoformat())

    await _replace(
        callback, ctx.renderer.message("paused", {"until": until}, language=language), None
    )


async def release(callback: CallbackQuery, callback_data: ReleaseCb, ctx: BotContext) -> None:
    language = await ctx.language()
    if not callback_data.confirmed:
        await _replace(
            callback,
            ctx.renderer.message("resumed", {"changed": False}, language=language),
            None,
        )
        return

    async with ctx.uow() as uow:
        state = await uow.system.get()
        before = {"reason": state.kill_switch_reason, "by": state.engaged_by}
        await uow.system.release_kill_switch()
        await uow.audit.record(
            actor=AuditActor.OWNER,
            action="kill_switch.released",
            entity_type="system_state",
            entity_id=1,
            before=before,
        )
    log.warning("bot.kill_switch_released")

    await _replace(callback, ctx.renderer.message("kill_released", {}, language=language), None)


async def close(callback: CallbackQuery, callback_data: CloseCb, ctx: BotContext) -> None:
    """Ask, then close. The two halves arrive as the same callback type."""
    language = await ctx.language()

    if callback_data.trade_id == 0:
        # The cancel button on the confirmation.
        await _answer(callback)
        await _drop_keyboard(callback)
        return

    if not callback_data.confirmed:
        await _ask_to_close(callback, callback_data.trade_id, ctx, language)
        return

    if ctx.closer is None:
        await _fail(callback, ctx, language, "trading is not running in this process")
        return

    async with ctx.uow.read_only() as uow:
        trade = await uow.trades.get(callback_data.trade_id)
        unfilled = (
            trade is not None and trade.status in ACTIVE_TRADE_STATUSES and trade.filled_qty <= 0
        )
    if unfilled:
        # The button under "orders registered" is the same close button, and an
        # entry that has not filled has no position to close: this answered
        # "the position is already flat" -- in English, in a Persian chat --
        # and left the order resting. What the owner means is cancel it.
        # `announce=False`: this reply is the announcement, in place of the button.
        cancelled = await ctx.closer.cancel(callback_data.trade_id, announce=False)
        log.warning("bot.cancel_requested", trade_id=callback_data.trade_id, accepted=cancelled)
        rendered = ctx.renderer.message(
            "entry_cancelled",
            {"trade_id": callback_data.trade_id, "accepted": cancelled},
            language=language,
        )
        await _replace(callback, rendered, None)
        return

    result = await ctx.closer.close(callback_data.trade_id, reason=ExitReason.MANUAL)
    log.warning(
        "bot.close_requested",
        trade_id=callback_data.trade_id,
        accepted=result.accepted,
        detail=result.detail,
    )
    rendered = ctx.renderer.message(
        "close_done",
        {
            "trade_id": callback_data.trade_id,
            "accepted": result.accepted,
            "qty": result.requested_qty,
            "detail": result.detail,
        },
        language=language,
    )
    await _replace(callback, rendered, None)


async def _ask_to_close(
    callback: CallbackQuery, trade_id: int, ctx: BotContext, language: Language
) -> None:
    async with ctx.uow.read_only() as uow:
        trade = await uow.trades.get(trade_id)
        if trade is None or trade.remaining_qty <= 0:
            detail = "no such position" if trade is None else "the position is already flat"
            await _fail(callback, ctx, language, detail)
            return
        symbol, side, qty = trade.symbol, trade.side.value, str(trade.remaining_qty)

    rendered = ctx.renderer.message(
        "close_prompt",
        {"trade_id": trade_id, "symbol": symbol, "side": side, "qty": qty},
        language=language,
    )
    await _replace(callback, rendered, keyboards.close_menu(trade_id, language, confirmed=True))


async def _fail(callback: CallbackQuery, ctx: BotContext, language: Language, detail: str) -> None:
    rendered = ctx.renderer.message("action_failed", {"detail": detail}, language=language)
    await _replace(callback, rendered, None)


async def _replace(
    callback: CallbackQuery,
    rendered: Rendered,
    markup: InlineKeyboardMarkup | None,
    *,
    unchanged_ok: bool = False,
) -> None:
    """Put the result where the question was."""
    await _answer(callback)
    message = callback.message
    if message is None or not hasattr(message, "edit_text"):  # pragma: no cover - very old messages
        return
    try:
        await message.edit_text(rendered.text, parse_mode=rendered.parse_mode, reply_markup=markup)
    except TelegramBadRequest as exc:
        # "message is not modified" is what refreshing a status that has not
        # changed looks like, and it is not an error the owner should see.
        if unchanged_ok and "not modified" in str(exc).lower():
            return
        log.warning("bot.edit_failed", error=str(exc))


async def _drop_keyboard(callback: CallbackQuery) -> None:
    message = callback.message
    if message is None or not hasattr(message, "edit_reply_markup"):  # pragma: no cover
        return
    with contextlib.suppress(TelegramBadRequest):  # already gone, which is the goal
        await message.edit_reply_markup(reply_markup=None)


async def _answer(callback: CallbackQuery) -> None:
    with contextlib.suppress(TelegramBadRequest):  # the query expired; nothing to answer
        await callback.answer()


__all__ = ["build_router"]
