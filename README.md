# Second-Wave Survivor — Pump.fun 6h Paper Replay Bot

[![make.fun competition](https://make.fun/badge/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750/linjiangyu52-coder/pump6h-dec13-p298/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750/linjiangyu52-coder/pump6h-dec13-p298/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750)

A deterministic paper-trading bot for the
[make.fun Pump.fun 6h Free Paper Replay](https://make.fun/bounty/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750)
competition (`pumpfun-replay` template, ranked by net PnL). Paper money only;
no real funds are traded.

## Strategy

- **Second-wave sleeve** — seasoned coins (age >= 1500 slots) with broad
  demand (40+ distinct buyers, 12-50 SOL real reserves) trading in a dip
  band (55-97% of peak price) while recent net inflow is strong. Sell
  share, top-wallet share and creator share filters reject bundle and
  dev-dump shapes; a creator sell or a reserve-shaking sell exits at once.
- **Guarded adds** — small first tickets, pyramid adds only when the
  position's realizable (constant-product) value is already in profit
  and flow stays positive. Exits: value stop, trailing stop, take-profit,
  time stop.
- **Probe sleeve** — tiny tickets on younger broad-demand coins only until
  the 20-coin guardrail is covered, exited fast.

On the published dev window the bot grades at about -0.24 SOL net PnL with
roughly 5% maximum drawdown and the guardrails met (40 coins).

## Layout

- `main.py` — the bot (Python 3.13, standard library only)
- `vendor/makefun_bot.py` — the make.fun replay protocol shim from the kit

## License

MIT — see `LICENSE`.
