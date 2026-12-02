"""``/reports`` -- the window, and the CSV of it.

The range is named rather than sent as two timestamps: ``today``, ``7d``,
``30d``, or an explicit pair. A named range is resolved against the *owner's*
timezone here, which is the only place that knows it -- a client computing
"today" from the device would get the wrong day for anyone travelling, and
"today" is the range the owner asks for most.

**The CSV is the same report, not a second query.** An export that disagrees
with the screen it was exported from is worse than no export, and the only way
to be sure is for both to come from one call.
"""

from __future__ import annotations

import csv
import datetime as dt
import io
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Query, Request, Response

from src.api.deps import ClaimsDep, LanguageDep, ReadDep
from src.api.errors import ApiError, ErrorCode
from src.api.schemas.base import to_wire
from src.api.schemas.reports import (
    BalancePointOut,
    ClosedOut,
    DayOut,
    EquityPoint,
    ReportOut,
    SignalTallyOut,
    SliceOut,
)
from src.config.logging import get_logger
from src.config.timezones import DEFAULT_TIMEZONE, ensure
from src.db.uow import UnitOfWork
from src.domain.enums import Language
from src.reporting.aggregates import Report, build_report
from src.reporting.dashboard import balance_series, daily_results, signal_tally

log = get_logger(__name__)

router = APIRouter(prefix="/reports", tags=["reports"])

# Calendar days including today.  The previous subtraction used ``7`` for a
# seven-day range and therefore returned today plus seven earlier dates: eight
# bars under a control labelled "7 days".
RANGES = {"today": 1, "7d": 7, "30d": 30, "90d": 90}


async def _zone(uow: UnitOfWork) -> ZoneInfo:
    owner = await uow.owners.get(uow.owner_id)
    return await ensure(owner.timezone if owner is not None else DEFAULT_TIMEZONE)


async def _window(
    uow: UnitOfWork, range_: str, since: dt.datetime | None, until: dt.datetime | None
) -> tuple[dt.datetime, dt.datetime]:
    """Resolve a named range in the owner's zone, or take the explicit pair."""
    if since is not None and until is not None:
        return since, until
    if range_ not in RANGES:
        raise ApiError(ErrorCode.VALIDATION_FAILED, field="range", allowed=sorted(RANGES))

    zone = await _zone(uow)

    now = dt.datetime.now(dt.UTC)
    local = now.astimezone(zone)
    midnight = local.replace(hour=0, minute=0, second=0, microsecond=0)
    start = midnight - dt.timedelta(days=RANGES[range_] - 1)
    return start.astimezone(dt.UTC), now


def _project(report: Report) -> ReportOut:
    return ReportOut(
        since=report.since,
        until=report.until,
        trades=report.trades,
        wins=report.wins,
        losses=report.losses,
        win_rate=report.win_rate,
        realized_pnl=report.realized_pnl,
        fees=report.fees,
        net=report.net,
        avg_r=report.avg_r,
        best=report.best,
        worst=report.worst,
        max_drawdown=report.max_drawdown,
        equity=tuple(
            EquityPoint(at=p.at, equity=p.equity, trade_id=p.trade_id) for p in report.equity
        ),
        closed=tuple(
            ClosedOut(
                trade_id=c.trade_id,
                channel=c.channel,
                symbol=c.symbol,
                r=c.r,
                net=c.net,
                exit=c.exit,
            )
            for c in report.closed
        ),
        by_channel=tuple(_slice(s) for s in report.by_channel),
        by_symbol=tuple(_slice(s) for s in report.by_symbol),
        by_account=tuple(_slice(s) for s in report.by_account),
    )


def _slice(item) -> SliceOut:
    return SliceOut(
        key=item.key,
        label=item.label,
        trades=item.trades,
        wins=item.wins,
        win_rate=item.win_rate,
        realized_pnl=item.realized_pnl,
        fees=item.fees,
    )


@router.get("", response_model=ReportOut)
async def read_report(
    _claims: ClaimsDep,
    uow: ReadDep,
    response: Response,
    range: str = Query(default="30d"),
    since: dt.datetime | None = Query(default=None),
    until: dt.datetime | None = Query(default=None),
) -> ReportOut:
    """One window, summarised, with the curve and the three breakdowns."""
    response.headers["Cache-Control"] = "no-store"
    start, end = await _window(uow, range, since, until)
    report = await build_report(uow, since=start, until=end)
    zone = await _zone(uow)
    tally = await signal_tally(uow, since=start, until=end)
    days = daily_results(
        [(c.closed_at, c.net) for c in report.closed if c.closed_at is not None],
        since=start,
        until=end,
        zone=zone,
    )
    balance = await balance_series(uow, since=start, until=end)
    return _project(report).model_copy(
        update={
            "signals": SignalTallyOut(
                signals=tally.signals,
                wins=tally.wins,
                losses=tally.losses,
                rejected=tally.rejected,
                open=tally.open,
            ),
            "daily": tuple(
                DayOut(day=day.day.isoformat(), net=day.net, trades=day.trades, wins=day.wins)
                for day in days
            ),
            "balance": tuple(BalancePointOut(at=point.at, total=point.total) for point in balance),
        }
    )


@router.get("/export")
async def export_csv(
    _claims: ClaimsDep,
    uow: ReadDep,
    range: str = Query(default="30d"),
    since: dt.datetime | None = Query(default=None),
    until: dt.datetime | None = Query(default=None),
) -> Response:
    """The same report, as a file.

    Built from the same ``build_report`` call the screen uses. An export that
    disagrees with the page it came from is worse than no export at all.

    ``QUOTE_NONNUMERIC`` is deliberately *not* used: every number here is a
    Decimal rendered as a string, and letting the csv module decide what looks
    numeric is how an exact price becomes a float in somebody's spreadsheet.
    """
    start, end = await _window(uow, range, since, until)
    report = await build_report(uow, since=start, until=end)
    return Response(
        content=_csv(report),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{_filename(range, end)}"',
            "Cache-Control": "no-store",
        },
    )


@router.post("/export/send")
async def send_export(
    request: Request,
    _claims: ClaimsDep,
    uow: ReadDep,
    language: LanguageDep,
    response: Response,
    range: str = Query(default="30d"),
    since: dt.datetime | None = Query(default=None),
    until: dt.datetime | None = Query(default=None),
) -> dict[str, Any]:
    """The same file, delivered to the owner's chat by the bot.

    **This is the Mini App's export.** Its button said "the CSV is ready to
    download" and sent no request at all -- found on the client's account,
    2026-09-14. A download started inside the Telegram webview is not saved on
    every client, so the file goes where every client can open it.
    """
    response.headers["Cache-Control"] = "no-store"
    files = getattr(request.app.state, "telegram_files", None)
    if files is None:
        raise ApiError(
            ErrorCode.INTERNAL_ERROR,
            status_code=503,
            reason="the bot is not configured, so there is no chat to send the file to",
        )
    start, end = await _window(uow, range, since, until)
    report = await build_report(uow, since=start, until=end)
    filename = _filename(range, end)
    caption = f"📄 {'گزارش' if language is Language.FA else 'Report'} · {range}"
    try:
        await files.send_document(
            filename=filename, content=_csv(report).encode("utf-8"), caption=caption
        )
    except Exception as exc:
        log.warning("reports.export_send_failed", error=str(exc))
        raise ApiError(
            ErrorCode.INTERNAL_ERROR,
            status_code=502,
            reason="telegram did not accept the file",
            messages={
                Language.FA: "فرستادن فایل به تلگرام انجام نشد. دوباره تلاش کنید.",
                Language.EN: "Telegram did not accept the file. Try again.",
            },
        ) from exc
    log.info("reports.export_sent", range=range, trades=report.trades)
    return {"sent": True, "filename": filename}


def _filename(range_: str, end: dt.datetime) -> str:
    return f"sst-{range_}-{end.date().isoformat()}.csv"


def _csv(report: Report) -> str:
    """The report as CSV text, with the BOM Excel needs to read Persian."""
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    # `net` beside `pnl` and `fees`, because the page leads with net: without it
    # the file said +35.39 for a window the page it came from showed as -14.76.
    writer.writerow(["section", "key", "label", "trades", "wins", "win_rate", "pnl", "fees", "net"])
    writer.writerow(
        [
            "total",
            "",
            "",
            report.trades,
            report.wins,
            to_wire(report.win_rate),
            to_wire(report.realized_pnl),
            to_wire(report.fees),
            to_wire(report.net),
        ]
    )
    for section, rows in (
        ("channel", report.by_channel),
        ("symbol", report.by_symbol),
        ("account", report.by_account),
    ):
        for item in rows:
            writer.writerow(
                [
                    section,
                    item.key,
                    item.label,
                    item.trades,
                    item.wins,
                    to_wire(item.win_rate),
                    to_wire(item.realized_pnl),
                    to_wire(item.fees),
                    to_wire(item.realized_pnl - item.fees),
                ]
            )

    # UTF-8 with a BOM, because the labels are Persian channel titles and Excel
    # on Windows reads a BOM-less UTF-8 CSV as the system codepage -- which turns
    # every one of them into mojibake on the client's own machine. The BOM costs
    # three bytes and nothing else reads it wrong.
    return "﻿" + buffer.getvalue()
