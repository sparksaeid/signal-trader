"""Score the parser against a hand-labelled set of real channel messages.

    uv run python scripts/prompt_eval.py corpus/eval/labeled.jsonl
    uv run python scripts/prompt_eval.py corpus/eval/labeled.jsonl --only 2:21547

Each line of the set is one case::

    {"id": "2:21547", "text": "...", "context": ["..."],
     "expect": {"outcome": "complete", "symbol": "EGLD", "side": "long",
                "entry_type": "market", "entries": ["5.159", "5.018"],
                "tps": ["5.218"], "sl": "4.866", "lev": 10}}

``outcome`` is ``complete``, ``reject:<code>``, ``type:<signal type>`` or
``not_complete``, or a list of those that are all acceptable. Only the fields a
case names are compared, so a case can say "whatever else, this must not trade".

**Why this exists next to** ``parser_report.py``. That script shows what the
model extracted and leaves the judging to whoever reads it. A prompt change
needs a number that goes up or down: this one runs the same path production
runs -- prefilter, model, validator, with the context the worker would pass --
and counts agreement with a person who read every message.

The set itself is the client's channel content, so it lives under ``corpus/``,
which is not committed. It costs one model call per case; the pace follows the
provider's own ``retry-after`` when it pushes back.
"""

from __future__ import annotations

import argparse
import asyncio
import collections
import json
import pathlib
import sys
from decimal import Decimal, InvalidOperation
from typing import Any

from src.config.logging import force_utf8_stdio
from src.config.settings import get_settings
from src.domain.enums import SignalType
from src.parsing.extract import InMemoryBudget, read_message
from src.parsing.llm.openai_compat import build_provider
from src.parsing.llm.port import LLMResult, LLMUnavailableError
from src.parsing.llm.prompt import PROMPT_VERSION
from src.parsing.models import Extraction

FIELDS = ("symbol", "side", "entry_type", "entries", "tps", "sl", "lev")


def outcome_of(found: Extraction) -> str:
    if found.complete:
        return "complete"
    if found.rejection is not None:
        return f"reject:{found.rejection.code}"
    return f"type:{found.signal_type.value}"


def accepts(expected: str | list[str], actual: str) -> bool:
    options = expected if isinstance(expected, list) else [expected]
    for option in options:
        if option == actual:
            return True
        if option == "not_complete" and actual != "complete":
            return True
    return False


def _numbers(values: list[Any]) -> list[Decimal]:
    out: list[Decimal] = []
    for value in values:
        try:
            out.append(Decimal(str(value)))
        except InvalidOperation:
            continue
    return out


def actual_fields(found: Extraction) -> dict[str, Any]:
    return {
        "symbol": found.symbol_raw,
        "side": found.side.value if found.side else None,
        "entry_type": found.order_type.value if found.order_type else None,
        "entries": [zone.price for zone in found.entries],
        "tps": list(found.take_profits),
        "sl": found.stop_loss,
        "lev": found.leverage,
    }


def compare(field: str, expected: Any, actual: Any) -> bool:
    if field in ("entries", "tps"):
        return sorted(_numbers(expected)) == sorted(actual)
    if field == "sl":
        return actual is not None and Decimal(str(expected)) == actual
    if field == "symbol":
        return str(expected).upper() == (actual or "")
    return expected == actual


class Pacer:
    """Wraps a provider: waits out a rate limit instead of scoring it as a failure."""

    def __init__(self, provider: Any, attempts: int = 6) -> None:
        self._provider = provider
        self._attempts = attempts
        self.tokens_in = 0
        self.tokens_out = 0

    @property
    def model(self) -> str:
        return str(self._provider.model)

    async def extract(self, text: str, *, schema: dict, instruction: str) -> LLMResult:
        for attempt in range(self._attempts):
            try:
                result: LLMResult = await self._provider.extract(
                    text, schema=schema, instruction=instruction
                )
            except LLMUnavailableError as exc:
                if attempt == self._attempts - 1:
                    raise
                wait = exc.retry_after or 20.0
                print(f"      (provider pushed back; waiting {wait:.0f}s)", flush=True)
                await asyncio.sleep(min(max(wait, 2.0), 90.0))
                continue
            usage = result.usage
            self.tokens_in += getattr(usage, "input_tokens", 0) or 0
            self.tokens_out += getattr(usage, "output_tokens", 0) or 0
            return result
        raise AssertionError("unreachable")

    async def aclose(self) -> None:
        await self._provider.aclose()


async def run(args: argparse.Namespace, cases: list[dict[str, Any]]) -> dict[str, Any]:
    if args.only:
        cases = [case for case in cases if case["id"] in set(args.only)]
    settings = get_settings()
    provider = Pacer(build_provider(settings))
    budget = InMemoryBudget(len(cases) * 3)

    outcome_ok = 0
    field_hits: collections.Counter[str] = collections.Counter()
    field_seen: collections.Counter[str] = collections.Counter()
    failures: list[str] = []
    results: list[dict[str, Any]] = []
    print(f"\n  prompt {PROMPT_VERSION}, model {provider.model}, {len(cases)} cases\n")
    try:
        for case in cases:
            found = await read_message(
                case["text"],
                provider=provider,
                budget=budget,
                context=case.get("context") or None,
            )
            expect = case["expect"]
            got = outcome_of(found)
            good = accepts(expect["outcome"], got)
            outcome_ok += int(good)
            fields = actual_fields(found)
            wrong: list[str] = []
            for field in FIELDS:
                if field not in expect:
                    continue
                field_seen[field] += 1
                if compare(field, expect[field], fields[field]):
                    field_hits[field] += 1
                else:
                    wrong.append(f"{field}: want {expect[field]} got {fields[field]}")
            mark = "ok " if good and not wrong else "XX "
            detail = (
                got
                if found.signal_type is not SignalType.OPEN
                else (
                    f"{got} {fields['symbol']} {fields['side']} {fields['entry_type']} "
                    f"e={[str(v) for v in fields['entries']]} tp={[str(v) for v in fields['tps']]} "
                    f"sl={fields['sl']}"
                )
            )
            print(f"  {mark}{case['id']:>10}  {detail}", flush=True)
            if not good:
                wrong.insert(0, f"outcome: want {expect['outcome']} got {got}")
            if wrong:
                failures.append(f"{case['id']}: " + "; ".join(wrong))
                for line in wrong:
                    print(f"             - {line}")
            results.append(
                {
                    "id": case["id"],
                    "outcome": got,
                    "ok": good and not wrong,
                    "fields": {
                        k: [str(x) for x in v]
                        if isinstance(v, list)
                        else (str(v) if v is not None else None)
                        for k, v in fields.items()
                    },
                    "raw": found.raw_payload,
                    "notes": list(found.notes),
                }
            )
    finally:
        await provider.aclose()

    print(f"\n  outcome   {outcome_ok}/{len(cases)}  ({outcome_ok / max(len(cases), 1):.0%})")
    for field in FIELDS:
        if field_seen[field]:
            print(f"  {field:<9} {field_hits[field]}/{field_seen[field]}")
    clean = sum(1 for item in results if item["ok"])
    print(f"  all right {clean}/{len(cases)}")
    print(
        f"  tokens    in {provider.tokens_in}  out {provider.tokens_out}  "
        f"(~{(provider.tokens_in + provider.tokens_out) / max(len(cases), 1):.0f} per call)"
    )
    return {"prompt": PROMPT_VERSION, "failures": failures, "results": results}


def main() -> int:
    force_utf8_stdio()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cases", help="labelled JSONL")
    parser.add_argument("--only", action="append", default=[], help="a case id; repeatable")
    parser.add_argument("--out", help="write per-case results as JSON here")
    args = parser.parse_args()
    # File I/O out here, not in the coroutine: blocking calls on the event loop
    # are refused in this project, scripts included.
    cases = [
        json.loads(line)
        for line in pathlib.Path(args.cases).read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    report = asyncio.run(run(args, cases))
    if args.out:
        pathlib.Path(args.out).write_text(
            json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8"
        )
    return 0 if not report["failures"] else 1


if __name__ == "__main__":
    sys.exit(main())
