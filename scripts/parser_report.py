"""Measure the two-stage parser against the real corpus.

    uv run python scripts/parser_report.py                  # stage 1 only, free
    uv run python scripts/parser_report.py --recall         # what the filter drops
    uv run python scripts/parser_report.py --llm --limit 40 # stage 2, costs money

Two different questions, and they need different numbers.

**Stage one is measured by cost and recall.** Every message it passes is a model
call, so the pass rate *is* the bill. But dropping a real signal is invisible and
permanent, so recall matters more than cost: ``--recall`` lists the messages the
filter rejected that still contain a stop and a direction, which is the shape a
missed signal would have. That list should be empty.

**Stage two is measured by agreement.** ``--llm`` runs the model over a sample
and prints what it extracted, so the numbers can be read against the message
they came from. It is capped and opt-in because it spends real quota; the
default run touches no network at all.
"""

from __future__ import annotations

import argparse
import asyncio
import collections
import json
import pathlib
import sys

from src.config.logging import force_utf8_stdio
from src.config.settings import get_settings
from src.domain.enums import SignalType
from src.parsing import lexicon as lex
from src.parsing.extract import InMemoryBudget, read_message
from src.parsing.llm.openai_compat import build_fallback, build_provider
from src.parsing.normalize import normalize
from src.parsing.prefilter import looks_like_signal


def load(path: pathlib.Path) -> list[dict]:
    return [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]


def signal_shaped(text: str) -> bool:
    """Carries a stop label and a direction word -- what a real signal looks like.

    Used only as a *recall probe*, never as the parser. It is a deliberately
    crude test: if the filter drops something matching it, that is worth a human
    look regardless of whether it turns out to be tradable.
    """
    norm = normalize(text)
    return bool(
        lex.STOP_TERM.search(norm)
        and (lex.LONG_STRICT.search(norm) or lex.SHORT_STRICT.search(norm))
    )


def stage_one(files: list[pathlib.Path], *, show_recall: int) -> None:
    grand: collections.Counter[str] = collections.Counter()
    print(f"\n  {'channel':24}{'msgs':>7}{'to model':>10}{'rate':>8}   dropped as")
    print(f"  {'-' * 74}")

    misses: list[tuple[str, dict, str]] = []
    for path in files:
        rows = load(path)
        counts: collections.Counter[str] = collections.Counter()
        for row in rows:
            text = row.get("text") or ""
            verdict = looks_like_signal(text)
            counts["passed" if verdict.passed else verdict.reason] += 1
            if not verdict.passed and signal_shaped(text):
                counts["MISSED_SIGNAL_SHAPED"] += 1
                misses.append((path.stem, row, verdict.reason))

        passed = counts["passed"]
        total = len(rows)
        dropped = ", ".join(
            f"{v} {k}"
            for k, v in counts.most_common()
            if k not in {"passed", "MISSED_SIGNAL_SHAPED"}
        )
        print(f"  {path.stem:24}{total:>7}{passed:>10}{passed / total * 100:>7.1f}%   {dropped}")
        grand.update(counts)

    total = sum(v for k, v in grand.items() if k != "MISSED_SIGNAL_SHAPED")
    passed = grand["passed"]
    print(f"  {'-' * 74}")
    print(f"  {'ALL':24}{total:>7}{passed:>10}{passed / total * 100:>7.1f}%")
    print(f"\n  {total - passed} messages never reach the model -- that is the saving.")

    missed = grand["MISSED_SIGNAL_SHAPED"]
    if missed:
        print(f"\n  *** {missed} dropped messages still look like signals. Investigate. ***")
        for channel, row, reason in misses[:show_recall]:
            print(f"\n  --- {channel} {row['id']}  [dropped: {reason}]")
            for line in (row["text"] or "").strip().splitlines()[:10]:
                print(f"    | {line}")
    else:
        print("\n  No dropped message carries both a stop and a direction: recall is clean.")


async def stage_two(files: list[pathlib.Path], limit: int, pace: float) -> None:
    """Run the model over a sample, slowly enough not to trip the token limit.

    Groq's free tier meters **tokens** per minute, not requests: 8000 TPM, and
    one extraction costs roughly 900 with reasoning included. That is about
    eight a minute, so a bulk run has to pace itself or it spends the first
    nine calls succeeding and the rest collecting 429s.

    Production never hits this -- signals arrive one at a time, minutes apart.
    It is purely an artefact of evaluating a corpus in one go.
    """
    settings = get_settings()
    provider = build_provider(settings)
    fallback = build_fallback(settings)
    budget = InMemoryBudget(limit * 2)

    candidates = [
        (path.stem, row)
        for path in files
        for row in load(path)
        if looks_like_signal(row.get("text") or "").passed
    ][:limit]

    print(f"\n  Running the model over {len(candidates)} messages that passed the filter\n")
    counts: collections.Counter[str] = collections.Counter()
    try:
        for index, (channel, row) in enumerate(candidates):
            if index and pace:
                await asyncio.sleep(pace)
            found = await read_message(
                row.get("text") or "", provider=provider, fallback=fallback, budget=budget
            )
            if found.complete:
                key = "OPEN (complete)"
            elif found.rejection is not None:
                key = f"reject:{found.rejection.code}"
            else:
                key = f"type:{found.signal_type.value}"
            counts[key] += 1

            marker = "OK " if found.complete else "   "
            summary = (
                f"{found.symbol_raw} {found.side.value if found.side else '-'} "
                f"entries={[str(z.price) for z in found.entries]} "
                f"tp={[str(t) for t in found.take_profits]} sl={found.stop_loss}"
                if found.signal_type is SignalType.OPEN
                else key
            )
            print(f"  {marker}{channel[:14]:15} {row['id']:>7}  {summary}")
    finally:
        await provider.aclose()
        if fallback is not None:
            await fallback.aclose()

    print(f"\n  {'-' * 74}")
    for key, value in counts.most_common():
        print(f"    {value:>4}  {key}")
    print(f"\n  model calls spent: {budget.spent}")


def main() -> int:
    force_utf8_stdio()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", default="corpus")
    parser.add_argument("--channel", help="only files whose name contains this")
    parser.add_argument(
        "--recall",
        type=int,
        nargs="?",
        const=10,
        default=0,
        help="print dropped messages that still look like signals",
    )
    parser.add_argument("--llm", action="store_true", help="run stage two (spends quota)")
    parser.add_argument("--limit", type=int, default=25, help="messages to send in --llm mode")
    parser.add_argument(
        "--pace",
        type=float,
        default=7.5,
        help="seconds between model calls; the free tier is 8000 tokens/minute",
    )
    args = parser.parse_args()

    corpus = pathlib.Path(args.corpus)
    if not corpus.is_dir():
        print(f"No corpus at {corpus}/. Run: uv run python scripts/export_corpus.py --all")
        return 1
    files = sorted(corpus.glob("*.jsonl"))
    if args.channel:
        files = [f for f in files if args.channel in f.stem]
    if not files:
        print("No matching corpus files.")
        return 1

    stage_one(files, show_recall=args.recall)
    if args.llm:
        asyncio.run(stage_two(files, args.limit, args.pace))
    return 0


if __name__ == "__main__":
    sys.exit(main())
