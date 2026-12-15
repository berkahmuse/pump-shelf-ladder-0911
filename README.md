# pump-shelf-ladder-0911

[![make.fun](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815.svg)](https://make.fun/c/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815/berkahmuse/pump-shelf-ladder-0911/rank.svg)](https://make.fun/c/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815/berkahmuse/pump-shelf-ladder-0911/reward.svg)](https://make.fun/c/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815)

Entry for the make.fun bounty [Pump.fun 6H Paper Sprint (Dec 15)](https://make.fun/c/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815) — paper money only, no real funds traded.

## Strategy: shelf-breakout ladder

`main.py` is a deterministic Python bot for the `agent-fun/replay/v2` protocol
(the vendored shim in `vendor/makefun_bot.py` is the kit SDK, byte-identical).

- **Shelf first.** Only middle-aged coins (≥450 slots since create) whose price
  traded in a contained band over the last ~900 slots, with small-to-mid real
  quote reserves (4–15 SOL), are candidates. Fresh launches are never bought.
- **Volume breakout, not price chase.** Entry needs the 45-slot tape to show
  buy volume running ≥2.2× the shelf's own rate, ≥9 distinct buyers, net buy
  flow ≥1.2 SOL, sell share ≤20% (distribution filter), no single buyer over
  45% of buy volume, and a modest window rise (2–25%) near the window high
  with price back at the shelf high.
- **Ladder sizing.** First rung up to 0.15 SOL (further truncated by the
  1%-of-reserve order cap); add-on rungs only 10% above the previous rung's
  price while the position is ≥15% in profit, capped at 0.35 SOL per coin.
- **Mechanical exits.** −7% stop loss, 8% trailing stop armed at +3%,
  +35% take-profit ceiling, sell-flow fade exit, and a ~700-slot time stop.
- **Guardrail pace probes.** If distinct coins traded lag a pace schedule,
  tiny 0.02 SOL round trips on liquid shelf coins keep the run above the
  20-coin round-trip bar.

Deterministic: no clock, no randomness, no network.

Bounty page: https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815
