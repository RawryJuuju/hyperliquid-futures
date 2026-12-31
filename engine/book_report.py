#!/usr/bin/env python3
"""book_report.py — status + performance of the trading book."""
import json, os, statistics, sys
from datetime import datetime, timezone, timedelta

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WIB = timezone(timedelta(hours=7))
DATA = os.path.join(BASE, "data")
STATE = os.path.join(DATA, "book_state.json")
TRADES = os.path.join(DATA, "book_trades.jsonl")
FILLS = os.path.join(DATA, "book_fills.jsonl")


def load_jsonl(p):
    out = []
    if not os.path.exists(p):
        return out
    for line in open(p):
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except Exception:
            pass
    return out


state = json.load(open(STATE)) if os.path.exists(STATE) else {}
trades = [r for r in load_jsonl(TRADES) if r.get("event") == "close"]
fills = load_jsonl(FILLS)

eq = state.get("equity", 1000)
start = 1000.0
n = len(trades)
print(f"═══ TRADING BOOK — {datetime.now(WIB).strftime('%Y-%m-%d %H:%M:%S WIB')} ═══")
print(f"equity      ${eq:,.2f}  ({eq-start:+,.2f} / {(eq/start-1)*100:+.2f}%)")
print(f"peak        ${state.get('peak', start):,.2f}")
print(f"trades      {n} closed, {len(state.get('open', {}))} open")
print(f"today       ${state.get('day_pnl', 0):+,.2f}")
print()

if state.get("open"):
    print("OPEN POSITIONS")
    print(f"{'coin':6s} {'side':6s} {'strategy':16s} {'entry':>11s} {'sl':>11s} "
          f"{'tp':>11s} {'kind':7s} {'age':>7s}")
    for c, p in state["open"].items():
        age = int((datetime.now(WIB).timestamp() - p["opened"]) / 60)
        print(f"{c:6s} {p['side']:6s} {p['strategy']:16s} {p['entry_px']:11.6g} "
              f"{p['sl']:11.6g} {p['tp']:11.6g} {p['entry_kind']:7s} {age:5d}m")
    print()

if n:
    nets = [t["net"] for t in trades]
    gross = [t["gross"] for t in trades]
    fees = [t["fees"] for t in trades]
    wins = [x for x in nets if x > 0]
    losses = [x for x in nets if x <= 0]
    outcomes = {}
    for t in trades:
        outcomes[t["outcome"]] = outcomes.get(t["outcome"], 0) + 1

    print("PERFORMANCE")
    print(f"net PnL        ${sum(nets):+,.2f}")
    print(f"gross PnL      ${sum(gross):+,.2f}")
    print(f"fees paid      ${sum(fees):,.2f}   ({sum(fees)/abs(sum(gross))*100 if sum(gross) else 0:.1f}% of gross)")
    print(f"win rate       {len(wins)/n*100:.1f}%  ({len(wins)}W / {len(losses)}L)")
    if wins:
        print(f"avg win        ${statistics.mean(wins):+,.2f}")
    if losses:
        print(f"avg loss       ${statistics.mean(losses):+,.2f}")
    if wins and losses:
        print(f"profit factor  {abs(sum(wins)/sum(losses)):.2f}")
    print(f"expectancy     ${statistics.mean(nets):+,.3f}/trade")
    print()

    es = [t["entry_slip_bps"] for t in trades if "entry_slip_bps" in t]
    xs = [t["exit_slip_bps"] for t in trades if "exit_slip_bps" in t]
    print("EXECUTION QUALITY")
    print(f"entry slip     {statistics.mean(es):+.2f} bps" if es else "entry slip n/a")
    print(f"exit slip      {statistics.mean(xs):+.2f} bps" if xs else "exit slip n/a")
    mk = sum(1 for f in fills if f.get("is_maker"))
    tk = sum(1 for f in fills if f.get("filled") and not f.get("is_maker"))
    print(f"maker fills    {mk}  (fee 0.015%)")
    print(f"taker fills    {tk}  (fee 0.045%)")
    print(f"maker share    {mk/(mk+tk)*100:.0f}%" if (mk+tk) else "")
    print()

    print("BY OUTCOME")
    for k, v in sorted(outcomes.items(), key=lambda z: -z[1]):
        sub = [t["net"] for t in trades if t["outcome"] == k]
        print(f"  {k:8s} {v:4d} trades  net ${sum(sub):+8.2f}  avg ${statistics.mean(sub):+.3f}")
    print()

    print("BY STRATEGY")
    strat = {}
    for t in trades:
        strat.setdefault(t["strategy"], []).append(t["net"])
    for s, v in sorted(strat.items(), key=lambda z: -sum(z[1])):
        print(f"  {s:18s} {len(v):4d} trades  net ${sum(v):+8.2f}  "
              f"avg ${statistics.mean(v):+.3f}  win {sum(1 for x in v if x>0)/len(v)*100:.0f}%")
else:
    print("no closed trades yet — positions still open")
