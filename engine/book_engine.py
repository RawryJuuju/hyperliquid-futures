#!/usr/bin/env python3
"""
book_engine.py — live book that fills against real order-book depth.

The existing futures_bot.py assumes:
  - entry fills at the exact close price
  - SL/TP fill at the exact level
  - zero slippage
  - a flat fee

This runner reuses the SAME signal engines but routes every fill through
realistic_fill.ExecutionSim, which polls the live L2 book, applies latency,
walks depth, and charges maker/taker correctly.

Run:
  python3 book_engine.py                 # continuous
  python3 book_engine.py --once          # single scan
  python3 book_engine.py --coin INJ      # single coin
"""
import json, os, sys, time, statistics
from datetime import datetime, timezone, timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import futures_bot as fb
from realistic_fill import ExecutionSim, TAKER_FEE, MAKER_FEE

WIB = timezone(timedelta(hours=7))
BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(BASE, "data")
STATE = os.path.join(DATA, "book_state.json")
TRADES = os.path.join(DATA, "book_trades.jsonl")
FILLS = os.path.join(DATA, "book_fills.jsonl")

RISK_PCT = 0.0045          # 0.45% equity per trade (matches live config)
START_EQUITY = 1000.0
MAX_OPEN = 6
HOLD_S = 48 * 300          # 48 bars of 5m = 4 hours


def log(m):
    ts = datetime.now(WIB).strftime("%H:%M:%S")
    print(f"[{ts}] {m}", flush=True)


def load_state():
    if os.path.exists(STATE):
        try:
            return json.load(open(STATE))
        except Exception:
            pass
    return {"equity": START_EQUITY, "peak": START_EQUITY,
            "open": {}, "day": datetime.now(WIB).strftime("%Y-%m-%d"),
            "day_pnl": 0.0, "n": 0, "wins": 0}


def save_state(s):
    tmp = STATE + ".tmp"
    json.dump(s, open(tmp, "w"), indent=1)
    os.replace(tmp, STATE)


def append(path, rec):
    rec["ts"] = datetime.now(WIB).isoformat(timespec="seconds")
    with open(path, "a") as f:
        f.write(json.dumps(rec) + "\n")


SIGMAP = {
    "smc_silver_bullet": "sig_smc",
    "breakout": "sig_breakout",
    "sweep_fade": "sig_sweep",
    "bollinger": "sig_bollinger",
    "funding_arb": "sig_funding_arb",
}


def signals(cfg, coins):
    """Collect live signals using each coin's configured strategy list."""
    out = []
    for coin in coins:
        spec = cfg["coins"].get(coin)
        if not spec:
            continue
        for st in spec.get("strategies", []):
            fn_name = SIGMAP.get(st["name"])
            if not fn_name:
                continue
            fn = getattr(fb, fn_name, None)
            if not fn:
                continue
            params = dict(st.get("params") or {})
            params.setdefault("timeframe", st.get("timeframe", "5m"))
            try:
                s, why = fn(coin, params)
            except Exception as e:
                log(f"  {coin}/{st['name']} err: {e}")
                continue
            if s:
                s["_strategy"] = st["name"]
                s["_tf"] = st.get("timeframe", "5m")
                out.append((coin, s, st["name"]))
                break        # one position per coin
    return out


def open_trade(state, sim, coin, sig, strategy):
    entry_px = sig["entry"]
    sl_px = sig["sl"]
    tp_px = sig["tp"]
    side = sig["dir"]
    risk_px = abs(entry_px - sl_px)
    if risk_px <= 0:
        return False
    risk_usd = state["equity"] * RISK_PCT
    notional = risk_usd * entry_px / risk_px
    if notional < 20:
        return False

    # maker entry: post 0.05% inside the spread, fall back to market after 45s
    bk = sim.book(coin)
    if not bk:
        return False
    mid = sim.mid(bk)
    px = mid * (1 - 0.0005) if side == "LONG" else mid * (1 + 0.0005)
    px = round(px, 8)

    fill = sim.limit_order(coin, side, px, notional, ttl_s=45, poll_s=3, bk0=bk)
    entry_kind = "limit"
    if not fill.filled:
        fill = sim.market_order(coin, side, notional)
        entry_kind = "market"
        if not fill.filled:
            log(f"  {coin} entry failed: {fill.reason}")
            return False

    # re-derive SL/TP from the actual fill, preserving the R distance
    actual_risk = risk_px
    if side == "LONG":
        sl = fill.px - actual_risk
        tp = fill.px + actual_risk * abs(tp_px - entry_px) / actual_risk
    else:
        sl = fill.px + actual_risk
        tp = fill.px - actual_risk * abs(tp_px - entry_px) / actual_risk

    state["open"][coin] = {
        "coin": coin, "side": side, "strategy": strategy,
        "entry_px": fill.px, "sz": fill.sz, "notional": fill.notional,
        "sl": sl, "tp": tp, "risk_usd": risk_usd,
        "entry_kind": entry_kind, "entry_fee": fill.fee,
        "entry_slip_bps": fill.slip_bps, "opened": time.time(),
        "latency_ms": fill.latency_ms,
    }
    append(FILLS, {"event": "open", "coin": coin, **fill.as_dict()})
    log(f"OPEN {coin} {side} {entry_kind} @ {fill.px:.6g} "
        f"slip {fill.slip_bps:+.2f}bps fee ${fill.fee:.4f} "
        f"notional ${fill.notional:.0f}")
    return True


def check_open(state, sim):
    for coin in list(state["open"].keys()):
        pos = state["open"][coin]
        bk = sim.book(coin)
        if not bk:
            continue
        bb = float(bk["bids"][0]["px"])
        ba = float(bk["asks"][0]["px"])
        side = pos["side"]
        age = time.time() - pos["opened"]

        hit, kind, level = None, None, None
        if side == "LONG":
            if bb <= pos["sl"]:
                hit, kind, level = "SL", "stop", pos["sl"]
            elif ba >= pos["tp"]:
                hit, kind, level = "TP", "limit", pos["tp"]
        else:
            if ba >= pos["sl"]:
                hit, kind, level = "SL", "stop", pos["sl"]
            elif bb <= pos["tp"]:
                hit, kind, level = "TP", "limit", pos["tp"]
        if not hit and age > HOLD_S:
            hit, kind = "TIME", "market"

        if not hit:
            continue

        if kind == "stop":
            xf = sim.stop_market(coin, side, level, pos["notional"], bk0=bk)
        elif kind == "limit":
            xf = sim.limit_order(coin, "SHORT" if side == "LONG" else "LONG",
                                 level, pos["notional"], ttl_s=8, poll_s=2, bk0=bk)
        else:
            xf = sim.market_order(coin, "SHORT" if side == "LONG" else "LONG",
                                  pos["notional"], bk0=bk)

        if not xf.filled:
            xf = sim.market_order(coin, "SHORT" if side == "LONG" else "LONG",
                                  pos["notional"])
        if not xf.filled:
            continue

        gross = ((xf.px - pos["entry_px"]) if side == "LONG"
                 else (pos["entry_px"] - xf.px)) * pos["sz"]
        fees = pos["entry_fee"] + xf.fee
        net = gross - fees
        state["equity"] += net
        state["peak"] = max(state["peak"], state["equity"])
        state["day_pnl"] += net
        state["n"] += 1
        if net > 0:
            state["wins"] += 1

        append(TRADES, {"event": "close", "coin": coin, "side": side,
                        "strategy": pos["strategy"], "outcome": hit,
                        "entry_px": pos["entry_px"], "exit_px": xf.px,
                        "entry_kind": pos["entry_kind"], "sz": pos["sz"],
                        "gross": round(gross, 4), "fees": round(fees, 4),
                        "net": round(net, 4), "equity": round(state["equity"], 2),
                        "entry_slip_bps": round(pos["entry_slip_bps"], 2),
                        "exit_slip_bps": round(xf.slip_bps, 2),
                        "hold_s": int(age)})
        append(FILLS, {"event": "close", "coin": coin, **xf.as_dict()})
        log(f"CLOSE {coin} {hit} @ {xf.px:.6g} net ${net:+.2f} "
            f"(fees ${fees:.3f}, slip {xf.slip_bps:+.2f}bps) eq ${state['equity']:.2f}")
        del state["open"][coin]
        save_state(state)


def report(state):
    n = state["n"]
    if not n:
        log("no closed trades yet")
        return
    rows = []
    if os.path.exists(TRADES):
        for line in open(TRADES):
            line = line.strip()
            if line:
                try:
                    rows.append(json.loads(line))
                except Exception:
                    pass
    if not rows:
        return
    nets = [r["net"] for r in rows]
    fees = sum(r["fees"] for r in rows)
    gross = sum(r["gross"] for r in rows)
    slip = statistics.mean([r["entry_slip_bps"] + r["exit_slip_bps"] for r in rows])
    log(f"--- {n} trades | net ${sum(nets):+.2f} | gross ${gross:+.2f} "
        f"| fees ${fees:.2f} | avg slip {slip:.2f}bps | "
        f"win {state['wins']/n*100:.1f}% | eq ${state['equity']:.2f}")


def main():
    once = "--once" in sys.argv
    coin_filter = None
    if "--coin" in sys.argv:
        coin_filter = sys.argv[sys.argv.index("--coin") + 1]

    sim = ExecutionSim(log_path=FILLS)
    state = load_state()
    cfg = fb.load_cfg()
    coins = list(cfg["coins"].keys())
    if coin_filter:
        coins = [coin_filter]

    log(f"book engine | {len(coins)} coins | equity ${state['equity']:.2f} "
        f"| open {len(state['open'])}")

    while True:
        try:
            check_open(state, sim)
            if len(state["open"]) < MAX_OPEN:
                for coin, sig, strategy in signals(cfg, coins):
                    if coin in state["open"]:
                        continue
                    if len(state["open"]) >= MAX_OPEN:
                        break
                    open_trade(state, sim, coin, sig, strategy)
                    save_state(state)
            report(state)
            if once:
                break
            time.sleep(20)
        except KeyboardInterrupt:
            log("stopped")
            break
        except Exception as e:
            log(f"ERR {e}")
            time.sleep(20)


if __name__ == "__main__":
    main()
