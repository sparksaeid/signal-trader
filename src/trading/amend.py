"""A channel edited a signal this system already acted on.

Telegram edits a message in place; the listener records each real change as a
new revision, and the parser reads it again. Before this module the executor
then treated the new revision as a new signal: it planned it, found the slot
already taken, and wrote a refusal -- "a position is already open on this
symbol and side" -- into the owner's chat, every time. The channel had
corrected its stop (UB, 0.128 to 0.130) or added the stop it had left out (BTW,
two edits), and the correction reached nothing.

**An edit is a correction of the signal, not a management message.** The
client's rule of 2026-08-24 -- channel-side "risk free", "close half" and the
like are not acted on -- is about new posts telling followers what to do with a
position. A channel fixing a typo in the signal it posted is the signal. What
happens is the profile's ``on_edit``: ``amend`` (the default) or ``ignore``.

What amending does, by the state of the trade the earlier revision opened:

* **nothing has filled** -- the resting entry is withdrawn and the edited
  signal is planned from scratch, exactly as if it had been posted that way;
* **a position is open** -- the stop moves to the edited one only if that
  *reduces* the risk (a wider stop was not what the position was sized for),
  and the targets still outstanding move to the edited prices when the count
  matches;
* **the trade is finished** -- nothing, and the reason is recorded;
* **the earlier revision was refused** -- the edit is a new chance, and is
  planned normally.

Every outcome is written onto the edited revision (``route_denial_code``
``edit_applied`` / ``edit_ignored``), which is also what stops the execution
worker's poll from offering the same revision again.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from src.config.logging import get_logger
from src.db.models.trade import Trade
from src.db.uow import UnitOfWorkFactory
from src.domain.brackets import improves, order_targets
from src.domain.enums import (
    ACTIVE_TRADE_STATUSES,
    AuditActor,
    LegKind,
    LegStatus,
    NotificationKind,
    OnEdit,
    TradeStatus,
)
from src.domain.money import ZERO
from src.trading.bracket import BracketManager
from src.trading.closer import Closer
from src.trading.context import SignalNotActionableError, signal_intent_from

log = get_logger(__name__)

#: Statuses of an earlier revision's trade that leave the edit free to trade.
#: A refusal or a failure placed nothing, so there is nothing to amend.
_NOTHING_PLACED = frozenset({TradeStatus.DENIED, TradeStatus.FAILED, TradeStatus.ERROR})

APPLIED = "edit_applied"
IGNORED = "edit_ignored"


@dataclass(slots=True)
class Amendment:
    """What an edit did. ``handled`` means: do not plan this revision."""

    handled: bool = False
    code: str | None = None
    detail: str = ""
    changes: list[str] = field(default_factory=list)


class SignalAmender:
    """Applies an edited signal to the trade its earlier revision opened."""

    def __init__(
        self, uow_factory: UnitOfWorkFactory, closer: Closer, brackets: BracketManager
    ) -> None:
        self._uow = uow_factory
        self._closer = closer
        self._brackets = brackets

    async def consider(self, parsed_signal_id: int) -> Amendment:
        async with self._uow.read_only() as uow:
            signal = await uow.signals.get(parsed_signal_id)
            if signal is None:
                return Amendment()
            raw = await uow.messages.get(signal.raw_message_id)
            if raw is None:
                return Amendment()
            siblings = [
                int(parse.id)
                for parse in await uow.signals.parses_of_message(
                    tg_chat_id=raw.tg_chat_id, tg_message_id=int(raw.tg_message_id)
                )
                if int(parse.id) != parsed_signal_id
            ]
            if not siblings:
                return Amendment()
            earlier = [
                trade
                for trade in await uow.trades.for_signals(siblings)
                if trade.status not in _NOTHING_PLACED
            ]
            if not earlier:
                return Amendment()
            try:
                intent = signal_intent_from(signal, await uow.signals.targets(parsed_signal_id))
            except SignalNotActionableError:
                return Amendment(True, IGNORED, "the edited message is no longer a signal")
            live = [
                (int(trade.id), _on_edit(trade), trade.symbol, trade.side, trade.filled_qty)
                for trade in earlier
                if trade.status in ACTIVE_TRADE_STATUSES
            ]

        if not live:
            return await self._record(
                parsed_signal_id,
                Amendment(True, IGNORED, "the trade this message opened is already finished"),
            )

        outcome = Amendment(True, APPLIED)
        replan = False
        for trade_id, on_edit, symbol, side, filled in live:
            if on_edit is OnEdit.IGNORE:
                outcome.changes.append(f"#{trade_id}: the profile ignores edits")
                continue
            if symbol != intent.symbol or side is not intent.side:
                outcome.changes.append(f"#{trade_id}: the edit changed the coin or direction")
                continue
            if filled <= ZERO and await self._closer.cancel(trade_id, announce=False):
                outcome.changes.append(f"#{trade_id}: resting entry withdrawn, re-planned")
                replan = True
                continue
            outcome.changes.extend(await self._amend_open(trade_id, intent.stop_loss, intent))

        if replan:
            # The slot is free again; the executor plans the edited signal.
            await self._announce(parsed_signal_id, outcome.changes)
            return Amendment(False, APPLIED, "; ".join(outcome.changes), outcome.changes)

        changed = any("->" in change for change in outcome.changes)
        outcome.code = APPLIED if changed else IGNORED
        outcome.detail = "; ".join(outcome.changes) or "nothing in the edit changes the trade"
        if changed:
            await self._announce(parsed_signal_id, outcome.changes)
        return await self._record(parsed_signal_id, outcome)

    async def _amend_open(self, trade_id: int, new_stop: Decimal | None, intent) -> list[str]:
        changes: list[str] = []
        async with self._uow.read_only() as uow:
            trade = await uow.trades.get(trade_id)
            if trade is None:  # pragma: no cover - read a moment ago
                return changes
            current = trade.sl_price
            side = trade.side
            legs = list(await uow.trades.legs(trade_id))
            # Values, not rows: the legs are written in a later transaction.
            outstanding = [
                (int(leg.id), leg.target_price)
                for leg in sorted(legs, key=lambda leg: leg.leg_index)
                if leg.kind is LegKind.TP
                and leg.status not in (LegStatus.FILLED, LegStatus.CANCELLED)
            ]
            outstanding_prices = [price for _, price in outstanding]
            filled_targets = sum(
                1 for leg in legs if leg.kind is LegKind.TP and leg.status is LegStatus.FILLED
            )

        if new_stop is not None and current is not None and new_stop != current:
            if improves(side, current, new_stop):
                change = await self._closer.move_stop(trade_id, new_stop, actor=AuditActor.SYSTEM)
                changes.append(
                    f"#{trade_id}: stop {current} -> {new_stop}"
                    if change.applied
                    else f"#{trade_id}: stop not moved ({change.detail})"
                )
            else:
                changes.append(
                    f"#{trade_id}: wider stop {new_stop} not applied; the position was sized for {current}"
                )

        wanted = list(order_targets(intent.take_profits, side))[filled_targets:]
        if wanted and outstanding and wanted != outstanding_prices:
            if len(wanted) != len(outstanding):
                changes.append(
                    f"#{trade_id}: targets not changed; the edit has {len(wanted)} left, "
                    f"the position {len(outstanding)}"
                )
            else:
                async with self._uow() as uow:
                    for leg in await uow.trades.legs(trade_id):
                        if leg.kind is not LegKind.TP:
                            continue
                        if leg.status in (LegStatus.FILLED, LegStatus.CANCELLED):
                            continue
                        position = next(
                            (i for i, (leg_id, _) in enumerate(outstanding) if leg_id == leg.id),
                            None,
                        )
                        if position is not None:
                            leg.target_price = wanted[position]
                    await uow.audit.record(
                        actor=AuditActor.SYSTEM,
                        action="trade.targets_amended",
                        entity_type="trade",
                        entity_id=trade_id,
                        before={"targets": [str(price) for price in outstanding_prices]},
                        after={"targets": [str(price) for price in wanted]},
                    )
                await self._brackets.sync(trade_id)
                changes.append(
                    f"#{trade_id}: targets {', '.join(map(str, outstanding_prices))} -> "
                    f"{', '.join(map(str, wanted))}"
                )
        return changes

    async def _announce(self, parsed_signal_id: int, changes: list[str]) -> None:
        async with self._uow() as uow:
            signal = await uow.signals.get(parsed_signal_id)
            if signal is None:  # pragma: no cover
                return
            await uow.outbox.enqueue(
                kind=NotificationKind.SIGNAL_AMENDED,
                payload={
                    "symbol": signal.symbol_canonical,
                    "side": signal.side.value if signal.side else None,
                    "changes": changes,
                },
                dedupe_key=f"amended:{parsed_signal_id}",
            )

    async def _record(self, parsed_signal_id: int, outcome: Amendment) -> Amendment:
        async with self._uow() as uow:
            signal = await uow.signals.get(parsed_signal_id)
            if signal is not None and outcome.code is not None:
                signal.route_denial_code = outcome.code
                signal.route_denial_detail = outcome.detail[:2000]
        log.info(
            "amend.done",
            parsed_signal_id=parsed_signal_id,
            code=outcome.code,
            detail=outcome.detail,
        )
        return outcome


def _on_edit(trade: Trade) -> OnEdit:
    """The edit policy frozen onto the trade, falling back to amending."""
    profile = (trade.risk_profile_snapshot or {}).get("profile") or {}
    try:
        return OnEdit(profile.get("on_edit") or OnEdit.AMEND.value)
    except ValueError:
        return OnEdit.AMEND


__all__ = ["APPLIED", "IGNORED", "Amendment", "SignalAmender"]
