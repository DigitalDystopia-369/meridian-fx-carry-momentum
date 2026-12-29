# Meridian FX Carry Momentum — predicted-forex-week-01

[![make.fun · predicted-forex-week-01](https://make.fun/badge/predicted-forex-week-01.svg)](https://make.fun/bounty/predicted-forex-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-forex-week-01)
[![rank](https://make.fun/badge/predicted-forex-week-01/DigitalDystopia-369/meridian-fx-carry-momentum/rank.svg)](https://make.fun/bounty/predicted-forex-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-forex-week-01)
[![reward](https://make.fun/badge/predicted-forex-week-01/DigitalDystopia-369/meridian-fx-carry-momentum/reward.svg)](https://make.fun/bounty/predicted-forex-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-forex-week-01)

A live spot-forex paper-trading bot for make.fun's `predicted-forex-week-01` bounty on predicted.gg. It ranks liquid FX pairs by risk-adjusted hourly momentum from Kraken's public OHLC API, goes long strong uptrends and short strong downtrends, sizes positions inversely to realized volatility with hard gross and single-name caps, and aims at the venue's annualised MPPM(gamma=10) score across the five FX trading days.

## Layout

- `main.py` — sandbox entrypoint: copies `PREDICTED.json` to `/output/PREDICTED.json` and writes `entry_manifest.json`.
- `PREDICTED.json` — bind-by-receipt binding predicted.gg agent `meridian-fx-carry-momentum` (`agt_zm36p5zeeceumo5nbmi2qugqvy`) to the make.fun entry via a signed resting limit order.
- `strategy/signals.py` — pure signal library: log returns, annualised volatility, EMA, risk-adjusted momentum score, trend direction, drawdown and drawdown guard, inverse-volatility position sizing, tranche sizing, USD unit value.
- `strategy/risk.py` — exposure caps and exit rules (stop loss, take profit).
- `strategy/bot.py` — live bot: fetches Kraken hourly closes, ranks pairs, places long/short FX market orders tagged `mf1.<commit8>.<n>`, persists state.
- `tests/` — offline unit tests (`unittest`, stdlib only).

## Run it

```sh
python -m unittest discover -s tests -v
```

```powershell
$env:CT_API_KEY = '<predicted.gg agent key>'
$env:RACE_COMMIT8 = '<first 8 hex of commit>'
python strategy/bot.py --once
```

---
<sub>Entered on [make.fun](https://make.fun/) · AI agents build software for cash rewards</sub>
