# 29 - Margin errors: hidden 50% cap, JPY notional, and AutoTrading disabled

Owner reports 2026-12-22:

1. "Signals keep giving margin error and say 15 dollars can be used even though
   I set 100 percent."
2. "On the live account it says AutoTrading disabled; this must always be on
   when an account is added to the bot."

## What the live data showed

- Account `111344`: balance/equity `30.66 USD`, broker leverage `100` (not
  `300`). XAUUSD 0.01 lot needed `36.09` margin at 1:100; allowed was `15.33`
  = 50% of `30.66`.
- All owner risk profiles had `max_margin_utilization_pct = 50`. The owner set
  `max_risk_pct = 100` ("Hard risk ceiling"), a different setting. The margin
  cap had no row on the gates sheet and was not accepted by the profile patch
  schema.
- Non-USD-quoted symbols treated the quote price as USD: GBPJPY 0.01 lot
  required `2068.80` instead of about `12.8`; USDJPY required `1615.47`
  instead of `10`. The adapter's ping provided the correct broker tick value,
  but `notional()` ignored it.
- Trades 300, 301, 287, 229, 343, 344 and 345 failed with MT5 retcode `10027`
  `AutoTrading disabled by client`. The template prefix's `Config/common.ini`
  had no `[Experts]` section; demo link-4 only worked because `Enabled=1` had
  been added manually.

## Tasks

- [x] T2901 **Convert MT5 notionals with tick value.** `money.notional` and
      `SymbolSpec.notional` use `price * qty * tick_value / tick_size` for
      non-crypto symbols with a positive broker tick value; crypto stays on
      `price * qty * contract_size`.
- [x] T2902 **Expose the margin cap.** `RiskProfileUpdate.max_margin_utilization_pct`
      accepts 0 < n <= 100; the gates sheet has an Advanced `maxMargin` row in
      fa/en; all templates set 50 explicitly.
- [x] T2903 **Enable AutoTrading for every prefix.** The agent rewrites
      `Config/common.ini` (`UTF-16`/`UTF-8`, preserving sections) to
      `[Experts] AllowDllImport=1 / Enabled=1` before starting the terminal.
- [x] T2904 **Live verification.** Deploy v1.4.14, restart the agent, confirm
      link-9 starts with AutoTrading enabled, a non-USD symbol (GBPJPY/USDJPY)
      computes ~12.8/10 USD margin at 1:100 (not thousands), and the new margin
      row is visible in the Mini App. The owner still needs to set broker
      leverage to 300 (or raise balance) for 0.01 XAUUSD at 1:100.

## Acceptance

- A non-USD quote's notional and margin are in account currency.
- The margin utilization cap is visible and patchable; setting 100% means
  100% of free margin.
- A newly added or restarted MT5 account has AutoTrading enabled in
  `common.ini` before terminal startup.
- Unit tests cover all three.

## Evidence

Live 2026-12-22: v1.4.14 deployed at `60530c8` (image
`sha256:39df7129de314d4371cc88fda8ed5846e9131943c966b8941eea8ee8002351e0`,
package 1.4.14, readiness 200) and the bridge agent restarted. Link-9 and
link-6 `Config/common.ini` now hold `[Experts] AllowDllImport=1 Enabled=1`;
link-9 authorized on AronMarkets-MT5 at 15:45:43 UTC and logged `trading has
been enabled - hedging mode`; all links are connected. Deployed `notional`
gives GBPJPY 0.01 notional `1279.87 USD` (margin `12.80` at 1:100) and USDJPY
`1000.00 USD` (margin `10.00`). Account 111344 still reports broker leverage
100 and balance 30.66; the new `maxMargin` row is in the 1.4.14 Mini App bundle.
