"""Show exactly what a signal would do, against real market rules. Places nothing.

    uv run python scripts/simulate_signal.py
    uv run python scripts/simulate_signal.py --symbol ETH/USDT:USDT --side short \
        --entry 3100 --stop 3180 --tp 3000 --tp 2900 --risk-pct 1 --equity 5000

This is phase 3's exit criterion made runnable, and it is the same code path the
executor will use in phase 5 -- ``trading.planner.plan_trade`` and nothing else.
There is no second sizing implementation, so what this prints is what would be
traded.

It uses the venue's **real** tick size, step size and minimum notional, fetched
from public endpoints with no API key, so the quantities below are the exact
quantities that would be sent. The account balance is a parameter rather than a
lookup: the point is to answer "what would this profile do with 5,000 USDT",
which is a question you want to ask before funding an account.

It is also the fastest way to see a deny reason. Try ``--risk-pct 50`` or
``--stop`` far from the entry, and the refusal comes back in both languages.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import sys
from decimal import Decimal, InvalidOperation

from src.config.logging import configure_logging
from src.config.settings import get_settings
from src.domain.enums import EntryMode, Language, RiskMode, Side
from src.domain.money import ZERO
from src.domain.risk import RiskSettings
from src.domain.signal import EntryZone, SignalIntent
from src.exchanges.paper import CcxtPublicMarketData
from src.net.http import ccxt_proxy_kwargs
from src.trading.gates import GateContext, GateSettings
from src.trading.planner import PlanResult, plan_trade

DEFAULT_SYMBOL = "BTC/USDT:USDT"


def decimal_arg(raw: str) -> Decimal:
    try:
        return Decimal(raw)
    except InvalidOperation as exc:  # pragma: no cover - argparse surfaces this
        raise argparse.ArgumentTypeError(f"{raw!r} is not a number") from exc


def show(label: str, value: object) -> None:
    print(f"  {label:24} {value}")


def render(result: PlanResult, language: Language) -> int:
    if result.denial is not None:
        print("\n  DENIED")
        show("code", result.denial.code.value)
        show("reason", result.denial.message(language))
        if result.denial.detail:
            for key, value in sorted(result.denial.detail.items()):
                show(f"  {key}", value)
        show("checks passed", f"{len(result.gates_passed)} before this")
        return 1

    assert result.plan is not None
    plan = result.plan
    sizing = plan.sizing

    print("\n  PLAN")
    show("side / leverage", f"{plan.side.value} @ {sizing.leverage}x")
    show("weighted entry", sizing.weighted_entry)
    show("stop", f"{sizing.stop_price}   (distance {sizing.stop_distance})")
    show("cost buffer", f"{sizing.cost_buffer}   (fees in + out, plus slippage)")
    show("total quantity", sizing.qty_total)
    show("notional", f"{sizing.notional_usd:.2f}")
    show("margin held", f"{sizing.margin_usd:.2f}")
    show("risk budget", f"{sizing.risk_budget_usd:.2f}")
    show("loss at the stop", f"{sizing.projected_loss_usd:.2f}  ({sizing.risk_pct_of:.1f}% of it)")

    print("\n  ENTRIES")
    for index, leg in enumerate(sizing.legs, start=1):
        show(f"{index}.", f"{leg.qty} @ {leg.price}   ({leg.share_pct:.1f}% of the position)")

    print("\n  TARGETS")
    if not plan.targets:
        show("--", "none; the position runs to its stop")
    for target in plan.targets:
        show(f"TP{target.index}", f"{target.qty} @ {target.price}   ({target.share_pct:.1f}%)")

    if plan.warnings:
        print("\n  WORTH KNOWING")
        for warning in plan.warnings:
            show("--", warning)

    print(f"\n  Passed {len(plan.gates_passed)} checks.")
    return 0


async def run(args: argparse.Namespace) -> int:
    settings = get_settings()
    configure_logging(settings)

    data = CcxtPublicMarketData(args.venue, proxy_kwargs=ccxt_proxy_kwargs(settings))
    try:
        await data.load()
        try:
            market = data.spec(args.symbol)
        except Exception as exc:
            print(f"\n  {exc}")
            return 1
        mark = await data.price(args.symbol)
    finally:
        await data.close()

    print(f"\n{'=' * 68}")
    print(f"{args.symbol}  on {args.venue}")
    print("=" * 68)
    show("mark price", mark)
    show("tick / step", f"{market.tick_size} / {market.step_size}")
    show("min notional", market.min_notional)
    show("equity", f"{args.equity} (assumed)")

    side = Side.LONG if args.side == "long" else Side.SHORT
    entries = tuple(EntryZone(price=price) for price in (args.entry or [mark]))

    signal = SignalIntent(
        symbol=args.symbol,
        side=side,
        entries=entries,
        take_profits=tuple(args.tp or ()),
        stop_loss=args.stop,
        leverage=args.leverage,
    )
    risk = RiskSettings(
        risk_mode=RiskMode(args.risk_mode),
        risk_value=args.risk_value,
        entry_mode=EntryMode.LADDER if len(entries) > 1 else EntryMode.FIRST_ONLY,
        taker_fee_bps=args.taker_fee_bps,
        slippage_bps=args.slippage_bps,
        max_leverage=args.max_leverage,
    )
    context = GateContext(
        now=dt.datetime.now(tz=dt.UTC),
        signal=signal,
        settings=GateSettings(timezone=settings.timezone),
        market=market,
        signal_received_at=dt.datetime.now(tz=dt.UTC),
    )

    result = plan_trade(
        signal=signal,
        risk=risk,
        context=context,
        market=market,
        equity=args.equity,
        free_margin=args.free_margin if args.free_margin > ZERO else args.equity,
        reference_price=mark,
        market_max_leverage=market.max_leverage,
    )
    return render(result, Language(args.language))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--venue", default="bingx")
    parser.add_argument("--symbol", default=DEFAULT_SYMBOL)
    parser.add_argument("--side", choices=("long", "short"), default="long")
    parser.add_argument(
        "--entry",
        type=decimal_arg,
        action="append",
        help="repeatable; several entries become a ladder. Defaults to the mark price.",
    )
    parser.add_argument("--tp", type=decimal_arg, action="append", help="repeatable")
    parser.add_argument("--stop", type=decimal_arg, help="omit to use the profile's default %")
    parser.add_argument("--leverage", type=int, help="what the signal asked for")

    parser.add_argument("--equity", type=decimal_arg, default=Decimal(10_000))
    parser.add_argument(
        "--free-margin", type=decimal_arg, default=ZERO, help="defaults to the equity"
    )
    parser.add_argument(
        "--risk-mode", choices=[mode.value for mode in RiskMode], default=RiskMode.PERCENT_BALANCE
    )
    parser.add_argument(
        "--risk-value",
        type=decimal_arg,
        default=Decimal(1),
        help="a percentage, a USD amount or a quantity, per --risk-mode",
    )
    parser.add_argument("--max-leverage", type=int, default=20)
    parser.add_argument("--taker-fee-bps", type=decimal_arg, default=Decimal(5))
    parser.add_argument("--slippage-bps", type=decimal_arg, default=Decimal(20))
    parser.add_argument("--language", choices=("fa", "en"), default="en")

    return asyncio.run(run(parser.parse_args()))


if __name__ == "__main__":
    sys.exit(main())
