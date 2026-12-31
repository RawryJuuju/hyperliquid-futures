#!/usr/bin/env python3
"""Real-time slippage monitor — polls live L2 book and measures round-trip
slippage for the actual notional we trade. Writes a rolling log.

Usage:
  python3 slip_realtime.py            # one snapshot
  python3 slip_realtime.py --watch    # continuous, 10s interval
"""
import json, urllib.request, time, sys, statistics, os
from datetime import datetime, timezone, timedelta

HL = "https://api.hyperliquid.xyz/info"
WIB = timezone(timedelta(hours=7))
LOG = "/home/ubuntu/hl-futures-engine/data/slippage_log.jsonl"

# our trade weights from the ledger
COINS = ["INJ", "ENA", "ZEC", "NEAR", "WLD", "ARB", "TAO", "SUI", "AVAX",
         "HYPE", "BTC", "ETH", "SOL", "PUMP", "PAXG", "XRP"]
WEIGHTS = {"INJ": 157, "ENA": 155, "ZEC": 150, "NEAR": 145, "WLD": 135,
           "ARB": 118, "TAO": 112, "SUI": 108, "AVAX": 100, "HYPE": 46,
           "BTC": 42, "ETH": 37, "SOL": 35, "PUMP": 23, "PAXG": 16, "XRP": 4}

NOTIONAL = float(os.environ.get("NOTIONAL", "246"))


def post(payload, retries=3):
    for i in range(retries):
        try:
            req = urllib.request.Request(
                HL, data=json.dumps(payload).encode(),
                headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=10) as r:
                return json.load(r)
        except Exception:
            if i == retries - 1:
                return None
            time.sleep(0.5)
    return None


def avg_fill(levels, target_usd):
    """Walk the book, return volume-weighted avg price for target USD notional."""
    rem = target_usd
    filled_sz = 0.0
    cost = 0.0
    for lvl in levels:
        px = float(lvl["px"])
        sz = float(lvl["sz"])
        lvl_usd = px * sz
        take = min(lvl_usd, rem)
        if take <= 0:
            break
        filled_sz += take / px
        cost += take
        rem -= take
        if rem <= 1e-9:
            break
    if filled_sz == 0 or rem > 1e-9:
        return None          # book too thin for this size
    return cost / filled_sz


def measure(coin, notional):
    bk = post({"type": "l2Book", "coin": coin})
    if not bk:
        return None
    lv = bk.get("levels")
    if not lv or len(lv) < 2 or not lv[0] or not lv[1]:
        return None
    bids, asks = lv[0], lv[1]
    best_bid, best_ask = float(bids[0]["px"]), float(asks[0]["px"])
    mid = (best_bid + best_ask) / 2

    buy = avg_fill(asks, notional)
    sell = avg_fill(bids, notional)
    if buy is None or sell is None:
        return None

    slip_buy = (buy - mid) / mid * 100
    slip_sell = (mid - sell) / mid * 100

    # depth within 10 bps of mid
    def depth(side, sign):
        tot = 0.0
        for lvl in side:
            px, sz = float(lvl["px"]), float(lvl["sz"])
            if abs(px - mid) / mid * 10000 > 10:
                break
            tot += px * sz
        return tot

    return dict(
        coin=coin, mid=mid, spread_bps=(best_ask - best_bid) / mid * 10000,
        buy_bps=slip_buy * 100, sell_bps=slip_sell * 100,
        rt_bps=(slip_buy + slip_sell) * 100,
        depth_bid_usd=depth(bids, -1), depth_ask_usd=depth(asks, +1),
        ts=datetime.now(WIB).isoformat(timespec="seconds"),
    )


def snapshot():
    rows = []
    for c in COINS:
        r = measure(c, NOTIONAL)
        if r:
            rows.append(r)
        time.sleep(0.05)
    return rows


def weighted(rows, key):
    tw = sum(WEIGHTS.get(r["coin"], 1) for r in rows)
    return sum(r[key] * WEIGHTS.get(r["coin"], 1) for r in rows) / tw


def print_table(rows):
    print(f"{'coin':6s} {'mid':>11s} {'spread':>8s} {'buy':>8s} {'sell':>8s} "
          f"{'RT bps':>8s} {'depth bid':>10s} {'depth ask':>10s}")
    print("-" * 78)
    for r in sorted(rows, key=lambda z: -WEIGHTS.get(z["coin"], 1)):
        print(f"{r['coin']:6s} {r['mid']:11.6g} {r['spread_bps']:7.2f}b "
              f"{r['buy_bps']:7.3f}b {r['sell_bps']:7.3f}b {r['rt_bps']:7.2f}b "
              f"${r['depth_bid_usd']:9,.0f} ${r['depth_ask_usd']:9,.0f}")
    print("-" * 78)
    print(f"{'WEIGHTED':6s} {'':11s} {'':8s} {weighted(rows,'buy_bps'):7.3f}b "
          f"{weighted(rows,'sell_bps'):7.3f}b {weighted(rows,'rt_bps'):7.2f}b")
    print(f"\nnotional used: ${NOTIONAL:,.0f}")
    print(f"round-trip slippage: {weighted(rows,'rt_bps'):.2f} bps "
          f"= {weighted(rows,'rt_bps')/100:.4f}%")


if __name__ == "__main__":
    if "--watch" in sys.argv:
        print(f"watching live L2 book, notional ${NOTIONAL:,.0f}, 10s interval")
        print(f"log -> {LOG}\n")
        while True:
            try:
                rows = snapshot()
                if not rows:
                    time.sleep(10)
                    continue
                rt = weighted(rows, "rt_bps")
                ts = datetime.now(WIB).strftime("%H:%M:%S")
                rec = {"ts": datetime.now(WIB).isoformat(timespec="seconds"),
                       "rt_bps": round(rt, 3),
                       "spread_bps": round(weighted(rows, "spread_bps"), 3),
                       "buy_bps": round(weighted(rows, "buy_bps"), 3),
                       "sell_bps": round(weighted(rows, "sell_bps"), 3),
                       "n_coins": len(rows)}
                with open(LOG, "a") as f:
                    f.write(json.dumps(rec) + "\n")
                print(f"[{ts}] RT {rt:6.2f} bps ({rt/100:.4f}%)  "
                      f"spread {rec['spread_bps']:5.2f}b  coins {len(rows)}")
                time.sleep(10)
            except KeyboardInterrupt:
                print("\nstopped")
                break
            except Exception as e:
                print(f"err {e}")
                time.sleep(10)
    else:
        rows = snapshot()
        print(f"snapshot {datetime.now(WIB).strftime('%Y-%m-%d %H:%M:%S WIB')}\n")
        print_table(rows)
