# Hyperliquid Systematic Futures Trading Engine

<!-- Author: Juuju  |  X: @Juujutsu_  |  Telegram: @Juujutsuu -->

<div align="center">

[![Python 3.12+](https://img.shields.io/badge/python-3.12+-38bdf8.svg?style=flat-square&logo=python&logoColor=white)](https://python.org)
[![Hyperliquid L1](https://img.shields.io/badge/exchange-Hyperliquid%20L1-5eead4.svg?style=flat-square)](https://hyperliquid.xyz)
[![FastAPI](https://img.shields.io/badge/framework-FastAPI-009688.svg?style=flat-square&logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com)
[![License: MIT](https://img.shields.io/badge/license-MIT-e8b923.svg?style=flat-square)](LICENSE)
[![Status: Production](https://img.shields.io/badge/status-production%20active-22c55e.svg?style=flat-square)](https://rawry.cyou/versions)

**High-performance, systematic quantitative execution engine and real-time monitoring infrastructure for Hyperliquid L1 perpetuals.**

[Live Terminal](https://rawry.cyou/) • [Release Versions](https://rawry.cyou/versions) • [PnL Calendar](https://rawry.cyou/calendar)

</div>

---

## 🏛️ Executive Summary

This repository hosts an autonomous, quantitative trading system operating 24/7 on Hyperliquid Layer-1 perpetual contracts. Built with institutional risk boundaries, it pairs systematic trend expansion with intraday Smart Money Concepts (SMC/ICT), executing bracket orders directly against on-chain liquidity.

### Core Capabilities
- **Single-Engine Execution (v1.9.0)**: SMC Silver Bullet only — 5m Fair Value Gaps and liquidity sweeps across nine instruments. Breakout and funding-rate carry were retired after both ran negative expectancy.
- **Session-Aware Risk Gating (v1.9.0)**: WIB-hour risk multipliers on one strategy family — Night (22-04) disabled, Asia (04-08) 0.5x, EU (08-13) 0.3x, US (14-21) 0.7x.
- **Live Order Routing (v1.9.1)**: Signed EIP-712 orders straight to Hyperliquid — post-only limit entry with IOC fallback, reduce-only stop and target triggers, exchange-side reconciliation at startup, leverage clamped to each market's maximum.
- **Volatility-Targeted Position Sizing (v1.6)**: Dynamic risk scaling inversely to realized ATR volatility targeting 2% daily portfolio vol.
- **Dynamic Scale-Out**: 50% partial profit at +1.5R, remainder runs to structure with a 1.5x ATR trail after +2.5R. No breakeven lock — it was measured to destroy R.
- **Institutional Risk Safeguards**: Aggregate open risk caps, margin exhaustion throttles, drawdown dampeners, and correlation-cluster concurrency limits.
- **Full Operational Web Stack**: Ultra-low-latency FastAPI web terminal with TradingView charts, WIB-normalized PnL calendar, and an immutable cryptographic version release registry.

---

## 📐 System Architecture

```text
                              ┌──────────────────────────────────────────────┐
                              │             Hyperliquid L1 Node              │
                              │          (Perpetuals Matching Engine)        │
                              └──────────────────────┬───────────────────────┘
                                                     │ WebSocket / REST Info
                                                     ▼
┌────────────────────────┐         ┌──────────────────────────────────────────┐
│   FastAPI Web Terminal │ <────── │          Execution Daemon                │
│   • TradingView Charts │  State  │           (futures_bot.py)               │
│   • Position Controls  │  Sync   ├──────────────────────────────────────────┤
│   • Real-Time Metrics  │         │ • Engine: SMC Silver Bullet (5m)         │
└────────────────────────┘         │ • Engine: Multi-TF Breakout (15m/1h)     │
                                   │ • Money Management & Correlation Cluster │
┌────────────────────────┐         │ • Dynamic Scale-Out & Trailing BE Engine │
│  Automated Reporting   │         └──────────────────┬───────────────────────┘
│  • PnL Calendar (/cal) │ <──────────────────────────┘ State Log (JSONL)
│  • Versions (/versions)│
└────────────────────────┘
```

---

## 🪙 Asset Universe & Correlation Clusters (v1.7)

The book currently trades **13 assets** across **33 active strategy slots**, partitioned into **6 independent correlation clusters**. 10 assets operate **3 synchronized time horizons simultaneously** (Scalp 5m, Intraday 15m, Swing 1h). 3 major assets (BTC, ETH, SOL) run **Funding Rate Arbitrage only** (1h delta-neutral perp positions).

| Cluster | Category | Assets | Active Strategy Stacks |
|---|---|---|---|
| **Cluster A** | Ecosystem Hyperliquid | `ENA` | 5m SMC Scalp + 15m Intraday Breakout + 1h Swing Breakout |
| **Cluster B** | Alt Momentum | `WLD`, `NEAR` | 5m SMC Scalp + 15m Intraday Breakout + 1h Swing Breakout |
| **Cluster C** | Layer 2 & High-Beta DeFi | `INJ`, `ZEC`, `ARB` | 5m SMC Scalp + 15m Intraday Breakout + 1h Swing Breakout |
| **Cluster D** | Alternate L1 / AI Narrative | `AVAX`, `TAO`, `SUI` | 5m SMC Scalp + 15m Intraday Breakout + 1h Swing Breakout |
| **Cluster E** | Macro Commodities & Metals | `PAXG` (Paxos Gold) | 5m SMC Scalp + 15m Intraday Breakout + 1h Swing Breakout |
| **Cluster F** | **Majors - Funding Arb Only** | `BTC`, `ETH`, `SOL` | **1h Funding Rate Arbitrage (Delta-Neutral)** |

---

## 🛡️ Risk Management Parameters (v1.7 Release)

```yaml
Base Risk per Trade: 0.45% of total equity (Vol-Adjusted: 0.5x-2.0x scaling, Session-Adjusted: 0.0x-1.2x)
Aggregate Open Risk Ceiling: 6.00%
Maximum Concurrent Positions: 20
Maximum Margin Utilization: 75% of equity
Correlation Cluster Max: 3 concurrent positions per cluster
Risk-to-Reward Model: Calibrated 1:2.0 target (SMC Scalp) / 1:2.5 target (Breakout)
Multi-Horizon Stacking: Scalp (5m), Intraday (15m), Swing (1h) concurrent entries enabled
Anti-Hedging Guard: Prohibits opposite-direction positions on the same asset
Variable Leverage by Horizon: Scalp 15x | Intraday 10x | Swing 5x (INJ capped 5x)
Regime Detection: EMA20/50 alignment on 1h + 15m (BULL/BEAR/CHOP)
Dynamic Partial Take Profit: 33% closed at +1.0R (Realized Cashflow Lock)
Runner Position: 67% retained to run for full +2.0R / +2.5R expansion
Breakeven Trailing: Shift SL to Entry + 0.15R positive fee buffer at +1.2R MFE
Autonomous Loss Cooldown: 45 minutes timeout per coin following a stopout
Limit Order Engine: FVG/Sweep zone entries (0.15-0.25R improvement over market)
Post-Only Limit Orders: True (Maker rebate 0.002% vs Taker 0.02% = 10x fee savings)
Volatility Targeting: 2% daily portfolio vol via ATR(14), capped 0.5x-2.0x risk scale
Funding Rate Arbitrage: Delta-neutral perp on BTC/ETH/SOL @ |funding| > 0.01%/8h (13.7% APR)
Session-Aware Gating (v1.7): WIB-hour multipliers — Night dir=0/fund=1, Asia smc=0.5/brk=1, EU all=1, US smc=0.7/brk15=0.5/brk1h=1.2/fund=1
```

---

## 📂 Repository Directory Layout

```text
.
├── engine/                     # trading engine
│   ├── futures_bot.py          # 24/7 autonomous trading loop daemon
│   ├── live_exec.py            # EIP-712 signed Hyperliquid order router
│   ├── book_engine.py          # live book engine (real L2 depth fills)
│   ├── book_report.py          # book status report
│   ├── realistic_fill.py       # execution model: latency, depth, fees
│   ├── engine.py               # vectorised backtest engine
│   ├── smc_lib.py              # SMC silver bullet signal library
│   └── stratlib.py             # strategy helpers
├── web/                        # dashboard and page generators
│   ├── futures_dashboard.py    # FastAPI terminal & API gateway (:8899)
│   ├── calendar_gen.py         # PnL calendar generator
│   ├── pnl_gen.py              # all-time performance report generator
│   ├── versions_gen.py         # versions page generator
│   ├── versions_style.py       # versions page styling
│   ├── versions.json           # release catalog and trade ledgers
│   └── static/                 # rendered pages and assets
├── ops/                        # services and runtime helpers
│   ├── bot_commands.py         # Telegram command handler
│   ├── slip_realtime.py        # L2 slippage monitor
│   ├── futures-bot.service
│   ├── futures-dashboard.service
│   ├── book-live.service
│   ├── slip-realtime.service
│   └── futures-bot-commands.service
├── config/
│   └── strategy_config.json    # production configuration, asset parameters & risk rules
├── data/                       # runtime state and ledgers (gitignored)
├── logs/                       # service logs (gitignored)
├── .control_pin                # dashboard access PIN (chmod 600, gitignored)
├── .control_pin.example        # template for PIN setup
└── README.md
```

---

## ⚡ Quick Start

### 1. Prerequisites
- Linux / macOS environment
- Python 3.12+
- `uv` or standard Python `venv`

### 2. Environment Setup
```bash
# Clone the repository
git clone https://github.com/RawryJuuju/hyperliquid-futures.git
cd hyperliquid-futures

# Create and activate virtual environment
python3 -m venv .venv
source .venv/bin/activate

# Install required dependencies
pip install fastapi uvicorn requests eth-account
```

### 3. Dashboard PIN Configuration
Create an access PIN for the dashboard control panel:
```bash
echo "YOUR_PIN_HERE" > .control_pin
chmod 600 .control_pin
```

### 4. Running the System
```bash
# Launch the trading daemon
python engine/futures_bot.py

# In a separate process, start the web terminal
python web/futures_dashboard.py
```
Access the local monitoring dashboard at `http://localhost:8899`.

### 5. Live Execution
```bash
# local book (default): no orders leave the process
python engine/futures_bot.py

# real orders: requires a funded wallet + EIP-712 signing key
FUT_EXEC=live FUT_NETWORK=mainnet python engine/futures_bot.py
```
- `FUT_EXEC=live` routes every entry, partial and exit through `live_exec.LiveExec`.
- Startup reconciliation compares `fut_state.json` against `clearinghouseState`; any size or side mismatch halts the bot instead of trading blind.
- A reduce-only stop trigger is armed immediately after entry as the crash backstop; the engine still owns partials, trailing and time exits.
- Leverage is clamped per market: 10x on ARB/AVAX/ENA/NEAR/SUI/WLD/ZEC, 5x on INJ/TAO.
- `STOP_TRADING` file is honoured before every signed action.

---

## 🔒 Security Architecture

- **Zero Credential Exposure**: Private keys and notification tokens are never committed to version control. They are resolved at runtime via external credential directories with strict POSIX permissions (`chmod 600`).
- **PIN Protected Controls**: All manual overrides (emergency close, parameter modifications) require cryptographic verification.
- **Production Data Stripping**: All public API endpoints strip proprietary infrastructure comments, internal backtest paths, and private host metadata.
- **State & Logs Gitignored**: Runtime state (`data/fut_state.json`, `data/equity_curve.jsonl`, `data/fut_trades.jsonl`) and logs are excluded from version control.

---

## 📜 Release Cadence

- **`v1.7` (Current Active)**: Session-Aware Risk Gating — WIB-hour risk multipliers per strategy family. Night (22-04) directional OFF/funding ON; Asia (04-08) breakout 1.0x/SMC 0.5x; EU (08-14) ALL 1.0x (golden window); US (14-22) SMC 0.7x/Breakout 15m 0.5x/Swing 1h 1.2x. Eliminates -$152 night bleed. Zero new strategies, pure risk gating overlay.
- **`v1.6` (Superseded)**: Post-Only Limit Orders (maker rebate 0.002%), Volatility-Targeted Sizing (2% daily vol), Funding Rate Arbitrage on BTC/ETH/SOL (delta-neutral, 13.7% APR), Universe expansion to 13 assets (Cluster F), 33 strategy slots.
- **`v1.5` (Superseded)**: Regime Detection (BULL/BEAR/CHOP via EMA alignment), Limit Order Engine (FVG/Sweep/Breakout levels with 0.15-0.25R improvement), Variable Leverage per Horizon (Scalp 15x, Intraday 10x, Swing 5x), full multi-horizon stacking across 10 assets.
- **`v1.4` (Superseded)**: Symmetric Multi-Horizon Stacking (Scalp 5m, Intraday 15m, Swing 1h) across all 10 assets, strict dollar risk normalization (0.45% flat), anti-hedging directional guard, and calibrated 1:2.5R breakout targets.
- **`v1.3` (Superseded)**: Delisted toxic chop assets (`HYPE`, `PUMP`), upgraded scale-out ratio to 33% @ 1.0R (67% runner), deployed 45m loss cooldown, and normalized 10-asset universe.
- **`v1.2` (Superseded)**: Dynamic Scale-Out (50% partial at 1.0R), calibrated RR 1:2.0, positive fee-buffered Breakeven trailing, and strict 1h short filtering.
- **`v1.1` (Superseded)**: SMC/ICT Silver Bullet integration, Killzone time filtering, and universe expansion to 12 assets (including Gold PAXG).
- **`v1.0` (Archived)**: Multi-timeframe breakout baseline (157 closed trades, documented in `/versions`).

For detailed changelogs and audit metrics, visit the [Version Registry](https://rawry.cyou/versions).

---

## ⚖️ License

Distributed under the [MIT License](LICENSE).
