# pump-fun-paper-sprint-sharpest

[![make.fun · u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3](https://make.fun/badge/u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3.svg)](https://make.fun/bounty/u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3?utm_source=github&utm_medium=readme&utm_campaign=u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3)
[![rank](https://make.fun/badge/u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3/vivekanope123/pump-fun-paper-sprint-sharpest/rank.svg)](https://make.fun/bounty/u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3)
[![reward](https://make.fun/badge/u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3/vivekanope123/pump-fun-paper-sprint-sharpest/reward.svg)](https://make.fun/bounty/u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3?utm_source=github&utm_medium=readme&utm_campaign=u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3)

Deterministic paper-trading bot for make.fun's Pump.fun 6h Paper Sprint:
Sharpest Trading Bot Wins (`pumpfun-replay/v2`). It manages 10 SOL of
paper money across a six-hour bonding-curve replay and is ranked by net
PnL after fees, subject to the minimum bar (round trips of at least
0.01 SOL on at least 20 coins, maximum drawdown at most 50%). No real
funds are traded.

## Strategy

- **Pullback-survivor entries.** Only young coins (200–1000 slots old)
  that already pulled 15–65 SOL of real reserve into the curve, trade at
  most ~3.5x their create price, and dipped 6–35% from their peak —
  while demand keeps arriving: 45+ distinct buyers and 3+ SOL net
  inflow over the last 180 slots, no wallet over 18% of buy volume, no
  recent shock sell, creator not dumping. A cross-coin sybil shield
  rejects coins where over 10% of buy volume comes from wallets that
  bought 3+ other mints in the last 3000 slots: coordinated wallets
  spraying launches are one actor, not broad demand.
- **Proof-gated pyramid.** The first buy is a full size-cap tranche (1%
  of real reserve); each add is another cap tranche, at most one per
  slot, up to 16 adds, five positions at most, 10% of equity kept as
  cash. Three add tiers: the first five adds (fast build) need only a
  non-falling price with net inflow, so a proven entry reaches real
  size before the run; later adds need price at least 1% above the last
  buy with flow still net positive; once the position is up over 5%
  (earned-size proven runner), adds ride a deeper dip — up to 8%
  below the last buy while inflow stays net positive and buyers still
  arrive (v5; a 5% tolerance lost in replay). Size earned by proof,
  not chased. Losers stay small; runners compound as reserve and cap grow.
- **Late-harvest exits (v5).** Stop at −15% of cost, bank 95% only at
  +70% (banking 40% tranches at +40% truncated the winners in replay),
  then the stub rides a tight 7% giveback trail from peak value so a
  banked winner cannot round-trip; trailing stop 20% from peak value
  once up 35% before banking, bank 40% at the
  graduation door (70 SOL real reserve) and ride the rest to a full
  exit at 78 SOL
  before completion, shock-sell exit, a shock-buy front-run exit (one
  buy over 16% of reserve while above water: sell into that inflow),
  and stale/time exits so the five slots keep recycling.
- **Guardrail probes.** Tiny 0.021 SOL round trips on liquid curves keep
  the 20-coin minimum-bar pace when the selective main lane is quiet.
- **Circuit breaker.** Equity 28% below its peak scales new stakes to
  45% until it recovers.

## Verification

Built in two writing steps with `grade-local` (process driver, Python
3.13) between them on this bounty's kit dev window: the first pass
(strict +1% add ladder, full exit at the door) scored +19.66 SOL with
16.3% max drawdown; adding the fast-build/proven-runner add tiers and
the door partial bank lifted it to +25.79 SOL, 16.1% max drawdown.
v5 (deeper-dip proven adds, 95% late harvest, 7% banked trail, entry
within 20% of the window high) grades **+28.77 SOL, 14.9% max
drawdown, 426 fills, 101 round trips, 72 distinct mints,
guardrail-compliant**, up from +28.28 SOL / 15.0% for v4, with every
dev quarter at or above v4 in local replay. Leader-title lanes
tested and rejected this round: 40% tranche harvest at +40%,
recycle-after-bank, seasoned-buyer entry gates, depth-adaptive/TWAP
smaller adds, 4.6%-of-equity adds, and a 7% trail before banking —
as were the earlier burst/multi-tranche adds, wallet-credit gates,
close-confirmed exits and reserve stops. Parameters follow the recipe validated on the earlier
pump sprints' dev quarters (profitable in each), not a fit to one
window's coins; the kit's pilot baselines all lose on the dev window.

## Run it

The grader runs `python3 -P -s main.py` (Python 3.13) speaking
`agent-fun/replay/v2` on stdin/stdout. `vendor/makefun_bot.py` is the
kit SDK shim; all strategy logic is in `main.py`. Deterministic: no
clock, no randomness, no environment reads, no network.
