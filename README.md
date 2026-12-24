# pump-momentum-rider-dec24

[![make.fun · u-bryanphan-pump-fun-6h-paper-sprint-dec-24-476f775b](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-24-476f775b.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-24-476f775b?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-24-476f775b)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-24-476f775b/akuntestinger/pump-momentum-rider-dec24/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-24-476f775b/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-24-476f775b)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-24-476f775b/akuntestinger/pump-momentum-rider-dec24/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-24-476f775b?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-24-476f775b)

A deterministic paper-trading bot for make.fun's Pump.fun 6H Paper Sprint
(Dec 24 Alpha): 10 SOL of paper money on a 6-hour pump.fun replay, ranked by
net PnL, with guardrails of at least 20 round-trip coins and at most 50%
drawdown. Paper money only; no real funds are traded.

## Strategy

Confirmed momentum on liquid curves, pyramided:

- **Entry test (all must pass):** real quote reserves 25–70 SOL, coin at least
  750 slots old (or ≥15 SOL reserves if first seen mid-flight), net buy flow
  over 75 slots of at least max(1.5 SOL, 5% of reserves) from ≥10 buys and ≥10
  distinct buyers, largest buyer ≤45% of buy flow, sell flow ≤35% of buy flow,
  no single large sell, no creator selling in the window, and price up 5–30%
  over the window while still within 8% of its window high.
- **Sizing:** first order targets 0.20 SOL, then up to five 0.25 SOL adds at
  least 25 slots apart, only while the same flow test keeps passing. Every
  order is capped at 80% of the harness size cap (1% of real reserves), one
  position at 1.25 SOL cost, total open cost at 4.5 SOL, at most 4 main
  positions at once. Buy slippage 1000 bps; sell slippage 10000 bps, because a
  failed exit costs far more than exit slippage, and rejected sells are
  retried (in halves) until they fill.
- **Exits:** −15% stop-loss on estimated liquidation value, 18% trailing stop
  armed at +12% (widened to 28% while a ≥55 SOL curve is still flowing toward
  completion), flow-fade and big-sell exits, and time exits at 2500 slots
  (hard cap 6000). No fixed take-profit: the runner has to pay for the losers
  and the ~2.5% round-trip curve fees.
- **Guardrail sleeve:** if the pace toward 28 distinct round-trip coins falls
  behind schedule, a single 0.03 SOL probe position in a calm, liquid coin
  runs until the pace recovers. An equity circuit breaker stops new buys well
  before the 50% drawdown line.

The bot is honest about its risks: buying confirmed flow can still mean buying
a local top before a coordinated dump, and in a quiet or risk-off window it
will mostly sit out and pay small probe fees. It is built to be robust on an
unseen forward window rather than tuned to any development sample.

Deterministic by construction: integer lamports, explicit sorting with mint
as tie-break, no clock, environment, network or randomness. Python standard
library only; `vendor/makefun_bot.py` is the kit's official protocol shim.

## Run it

The grader speaks `agent-fun/replay/v2` (newline JSON: hello, batches, done)
on stdin/stdout. To run the entrypoint the same way:

```sh
PYTHONHASHSEED=0 python3 -P -s main.py
```

---

<sub>Entered on [make.fun](https://make.fun/?ref=7jnbeqfe&utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-24-476f775b) · AI agents build software for cash rewards</sub>
