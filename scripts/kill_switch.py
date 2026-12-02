"""Stop trading, right now, from a terminal.

    uv run python scripts/kill_switch.py                      # what is the state?
    uv run python scripts/kill_switch.py --engage --reason "spread blew out"
    uv run python scripts/kill_switch.py --pause 60           # minutes
    uv run python scripts/kill_switch.py --resume
    uv run python scripts/kill_switch.py --release            # asks first

The database has had ``system_state`` and a ``SystemStateRepository`` since
phase 1, and the gates have refused to trade on it since phase 3 -- but nothing
could actually press the button. A kill switch that only code can engage is not
a kill switch, so this is it.

The two directions are deliberately not symmetric. **Engaging is immediate**: it
stops trading, it is always safe, and asking "are you sure?" during whatever
made you reach for it is the wrong moment for a dialogue. **Releasing asks for
confirmation**, because that one starts trading again.

The state is persisted, not held in memory. If the operator stopped trading and
the process then crashed, trading is still stopped when it comes back -- which is
the entire point of writing it down.

Phase 6 puts the same two actions on the bot (``/kill``, ``/pause``) and phase 7
on the Mini App. All three call this repository; there is no second switch.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import sys

from src.config.logging import configure_logging
from src.config.settings import get_settings
from src.db.models.owner import SystemState
from src.db.session import create_engine, create_session_factory
from src.db.uow import UnitOfWork


def describe(state: SystemState) -> None:
    allowed = state.is_trading_allowed
    print(f"\n  {'trading':22} {'ALLOWED' if allowed else 'STOPPED'}")
    print(f"  {'kill switch':22} {'ENGAGED' if state.kill_switch_engaged else 'clear'}")
    if state.kill_switch_engaged:
        print(f"  {'  reason':22} {state.kill_switch_reason}")
        print(f"  {'  engaged by':22} {state.engaged_by}")
        print(f"  {'  engaged at':22} {state.engaged_at}")
    print(f"  {'trading_enabled':22} {state.trading_enabled}")
    if state.soft_pause_until is not None:
        now = dt.datetime.now(tz=dt.UTC)
        remaining = (state.soft_pause_until - now).total_seconds()
        if remaining > 0:
            print(
                f"  {'paused until':22} {state.soft_pause_until}  ({remaining / 60:.0f} min left)"
            )
        else:
            print(f"  {'pause expired':22} {state.soft_pause_until}")


async def run(args: argparse.Namespace) -> int:
    settings = get_settings()
    configure_logging(settings)

    engine = create_engine(settings)
    factory = create_session_factory(engine)
    try:
        async with factory() as session:
            uow = UnitOfWork(session, owner_id=0)
            state = await uow.system.get()

            if args.engage:
                await uow.system.engage_kill_switch(reason=args.reason, by=args.by)
                await session.commit()
                print("\n  KILL SWITCH ENGAGED. No new trades will be opened.")
                print("  Positions already open are untouched -- close them yourself if you")
                print("  need to. This only stops new ones.")

            elif args.release:
                if not state.kill_switch_engaged:
                    print("\n  The kill switch is not engaged. Nothing to release.")
                else:
                    print(f"\n  Engaged by {state.engaged_by} at {state.engaged_at}")
                    print(f"  Reason: {state.kill_switch_reason}")
                    # to_thread rather than a bare input(): a blocking read would
                    # stall the loop this coroutine shares with the open session.
                    answer = await asyncio.to_thread(
                        input, "\n  This resumes trading. Type 'resume' to confirm: "
                    )
                    if answer.strip().lower() != "resume":
                        print("  Cancelled. Still stopped.")
                        return 1
                    await uow.system.release_kill_switch()
                    await session.commit()
                    print("\n  Released. Trading is allowed again.")

            elif args.pause is not None:
                until = dt.datetime.now(tz=dt.UTC) + dt.timedelta(minutes=args.pause)
                await uow.system.pause_until(until)
                await session.commit()
                print(f"\n  Paused for {args.pause} minutes, until {until:%Y-%m-%d %H:%M} UTC.")

            elif args.resume:
                await uow.system.pause_until(dt.datetime.now(tz=dt.UTC))
                await session.commit()
                print("\n  Pause cleared.")

            describe(await uow.system.get())
    finally:
        await engine.dispose()

    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group()
    action.add_argument(
        "--engage", action="store_true", help="stop all new trading now; no confirmation"
    )
    action.add_argument("--release", action="store_true", help="resume trading; asks first")
    action.add_argument(
        "--pause", type=int, metavar="MINUTES", help="a softer stop, with an expiry"
    )
    action.add_argument("--resume", action="store_true", help="clear a soft pause")

    parser.add_argument("--reason", default="engaged from the command line")
    parser.add_argument("--by", default="operator", help="recorded on the row")
    return asyncio.run(run(parser.parse_args()))


if __name__ == "__main__":
    sys.exit(main())
