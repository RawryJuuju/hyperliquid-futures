#!/usr/bin/env python3
"""
realistic_fill.py — realistic execution simulator for Hyperliquid perps.

Models what the current paper ledger ignores:
  1. latency      — signal to order arrival, price drifts
  2. book walk    — market orders fill across real depth, not at mid
  3. maker queue  — limit orders only fill if price trades through
  4. stop-market  — triggered stops walk the book during a run
  5. fees         — maker 0.015% / taker 0.045% per side, applied per leg

Drop-in: replace the naive `entry = close` assumption in futures_bot.py.

    from realistic_fill import ExecutionSim
    sim = ExecutionSim()
    fill = sim.market_order("INJ", "LONG", notional_usd=246)
    fill = sim.limit_order("INJ", "LONG", px=6.30, notional_usd=246, ttl_s=120)
    fill = sim.stop_market("INJ", "LONG", stop_px=6.25, notional_usd=246)
"""
import json, time, urllib.request, random, math
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone, timedelta
from typing import Optional

HL = "https://api.hyperliquid.xyz/info"
WIB = timezone(timedelta(hours=7))

TAKER_FEE = 0.00045
MAKER_FEE = 0.00015

# latency distribution measured against live book drift (see latency_probe.py)
DEFAULT_LATENCY_MS = 350
LATENCY_JITTER_MS = 250


@dataclass
class Fill:
    coin: str
    side: str                  # LONG / SHORT
    kind: str                  # market / limit / stop
    filled: bool
    px: float = 0.0
    sz: float = 0.0
    notional: float = 0.0
    fee: float = 0.0
    fee_rate: float = 0.0
    is_maker: bool = False
    slip_bps: float = 0.0      # vs mid at decision time
    latency_ms: int = 0
    reason: str = ""
    mid_at_decision: float = 0.0
    book_after: dict = field(default_factory=dict)

    def as_dict(self):
        return asdict(self)


class ExecutionSim:
    def __init__(self, latency_ms=DEFAULT_LATENCY_MS, jitter_ms=LATENCY_JITTER_MS,
                 log_path=None, seed=None):
        self.latency_ms = latency_ms
        self.jitter_ms = jitter_ms
        self.log_path = log_path
        if seed is not None:
            random.seed(seed)

    # ── book ────────────────────────────────────────────────────
    def book(self, coin, retries=3):
        for i in range(retries):
            try:
                req = urllib.request.Request(
                    HL, data=json.dumps({"type": "l2Book", "coin": coin}).encode(),
                    headers={"Content-Type": "application/json"})
                with urllib.request.urlopen(req, timeout=8) as r:
                    d = json.load(r)
                lv = d.get("levels")
                if lv and len(lv) >= 2 and lv[0] and lv[1]:
                    return {"bids": lv[0], "asks": lv[1],
                            "ts": d.get("time", int(time.time() * 1000))}
            except Exception:
                if i == retries - 1:
                    return None
                time.sleep(0.3)
        return None

    @staticmethod
    def mid(bk):
        return (float(bk["bids"][0]["px"]) + float(bk["asks"][0]["px"])) / 2

    # ── book walking ────────────────────────────────────────────
    @staticmethod
    def _walk(levels, target_usd):
        """Fill target USD across levels. Returns (avg_px, filled_usd, worst_px)."""
        rem, sz_sum, cost, worst = target_usd, 0.0, 0.0, None
        for lvl in levels:
            px, sz = float(lvl["px"]), float(lvl["sz"])
            lvl_usd = px * sz
            take = min(lvl_usd, rem)
            if take <= 0:
                break
            sz_sum += take / px
            cost += take
            worst = px
            rem -= take
            if rem <= 1e-9:
                break
        if sz_sum == 0 or rem > 1e-9:
            return None, cost, worst
        return cost / sz_sum, cost, worst

    # ── latency ─────────────────────────────────────────────────
    def _sleep_latency(self):
        ms = max(20, int(random.gauss(self.latency_ms, self.jitter_ms)))
        time.sleep(ms / 1000.0)
        return ms

    # ── market order ────────────────────────────────────────────
    def market_order(self, coin, side, notional_usd, bk0=None):
        bk0 = bk0 or self.book(coin)
        if not bk0:
            return Fill(coin, side, "market", False, reason="no_book")
        mid0 = self.mid(bk0)

        lat = self._sleep_latency()
        bk = self.book(coin) or bk0

        levels = bk["asks"] if side == "LONG" else bk["bids"]
        avg, filled_usd, worst = self._walk(levels, notional_usd)
        if avg is None:
            return Fill(coin, side, "market", False, reason="insufficient_depth",
                        latency_ms=lat, mid_at_decision=mid0)

        slip = ((avg - mid0) / mid0 * 1e4) if side == "LONG" \
            else ((mid0 - avg) / mid0 * 1e4)
        sz = filled_usd / avg
        f = Fill(coin, side, "market", True, px=avg, sz=sz, notional=filled_usd,
                 fee=filled_usd * TAKER_FEE, fee_rate=TAKER_FEE, is_maker=False,
                 slip_bps=slip, latency_ms=lat, mid_at_decision=mid0,
                 book_after={"best_bid": float(bk["bids"][0]["px"]),
                             "best_ask": float(bk["asks"][0]["px"])})
        self._log(f)
        return f

    # ── limit (maker) order ─────────────────────────────────────
    def limit_order(self, coin, side, px, notional_usd, ttl_s=120,
                    poll_s=3.0, bk0=None):
        """Post-only limit. Fills only if price trades through our level."""
        bk0 = bk0 or self.book(coin)
        if not bk0:
            return Fill(coin, side, "limit", False, reason="no_book")

        best_bid = float(bk0["bids"][0]["px"])
        best_ask = float(bk0["asks"][0]["px"])
        mid0 = (best_bid + best_ask) / 2

        # post-only would cross -> rejected as taker
        if side == "LONG" and px >= best_ask:
            return Fill(coin, side, "limit", False, reason="would_cross",
                        mid_at_decision=mid0)
        if side == "SHORT" and px <= best_bid:
            return Fill(coin, side, "limit", False, reason="would_cross",
                        mid_at_decision=mid0)

        lat = self._sleep_latency()
        t0 = time.time()
        queue_checked = False

        while time.time() - t0 < ttl_s:
            bk = self.book(coin)
            if bk:
                bb = float(bk["bids"][0]["px"])
                ba = float(bk["asks"][0]["px"])
                # price traded through our level => we are filled
                if side == "LONG" and bb < px:
                    sz = notional_usd / px
                    f = Fill(coin, side, "limit", True, px=px, sz=sz,
                             notional=notional_usd, fee=notional_usd * MAKER_FEE,
                             fee_rate=MAKER_FEE, is_maker=True,
                             slip_bps=((mid0 - px) / mid0 * 1e4),
                             latency_ms=int((time.time() - t0) * 1000),
                             mid_at_decision=mid0,
                             book_after={"best_bid": bb, "best_ask": ba})
                    self._log(f)
                    return f
                if side == "SHORT" and ba > px:
                    sz = notional_usd / px
                    f = Fill(coin, side, "limit", True, px=px, sz=sz,
                             notional=notional_usd, fee=notional_usd * MAKER_FEE,
                             fee_rate=MAKER_FEE, is_maker=True,
                             slip_bps=((px - mid0) / mid0 * 1e4),
                             latency_ms=int((time.time() - t0) * 1000),
                             mid_at_decision=mid0,
                             book_after={"best_bid": bb, "best_ask": ba})
                    self._log(f)
                    return f
            time.sleep(poll_s)

        f = Fill(coin, side, "limit", False, reason="expired", latency_ms=lat,
                 mid_at_decision=mid0)
        self._log(f)
        return f

    # ── stop-market ─────────────────────────────────────────────
    def stop_market(self, coin, side, stop_px, notional_usd, bk0=None):
        """Simulate a stop triggering: exit order becomes market, walks the book."""
        bk0 = bk0 or self.book(coin)
        if not bk0:
            return Fill(coin, side, "stop", False, reason="no_book")
        mid0 = self.mid(bk0)

        lat = self._sleep_latency()
        bk = self.book(coin) or bk0

        # closing a LONG = sell into bids; closing a SHORT = buy from asks
        exit_side = "SHORT" if side == "LONG" else "LONG"
        levels = bk["bids"] if exit_side == "SHORT" else bk["asks"]

        avg, filled_usd, worst = self._walk(levels, notional_usd)
        if avg is None:
            return Fill(coin, side, "stop", False, reason="insufficient_depth",
                        latency_ms=lat, mid_at_decision=mid0)

        # slippage vs the stop price we expected to get
        slip = ((stop_px - avg) / stop_px * 1e4) if side == "LONG" \
            else ((avg - stop_px) / stop_px * 1e4)
        f = Fill(coin, exit_side, "stop", True, px=avg, sz=filled_usd / avg,
                 notional=filled_usd, fee=filled_usd * TAKER_FEE,
                 fee_rate=TAKER_FEE, is_maker=False, slip_bps=slip,
                 latency_ms=lat, mid_at_decision=mid0,
                 book_after={"best_bid": float(bk["bids"][0]["px"]),
                             "best_ask": float(bk["asks"][0]["px"]),
                             "expected_stop": stop_px})
        self._log(f)
        return f

    # ── round trip ──────────────────────────────────────────────
    def round_trip(self, coin, side, notional_usd, sl_px, tp_px,
                   entry_kind="market", hold_s=120, poll_s=3.0):
        """Open, watch until SL or TP, close. Returns full trade record."""
        if entry_kind == "market":
            e = self.market_order(coin, side, notional_usd)
        else:
            e = self.limit_order(coin, side, entry_kind, notional_usd)
        if not e.filled:
            return {"ok": False, "reason": "entry_" + e.reason, "entry": e.as_dict()}

        t0 = time.time()
        outcome, exit_fill = "TIMEOUT", None
        while time.time() - t0 < hold_s:
            bk = self.book(coin)
            if not bk:
                time.sleep(poll_s)
                continue
            bb = float(bk["bids"][0]["px"])
            ba = float(bk["asks"][0]["px"])
            if side == "LONG":
                if bb <= sl_px:
                    exit_fill = self.stop_market(coin, side, sl_px, notional_usd, bk0=bk)
                    outcome = "SL"
                    break
                if ba >= tp_px:
                    exit_fill = self.limit_order(coin, "SHORT", tp_px,
                                                 notional_usd, ttl_s=5, bk0=bk)
                    outcome = "TP"
                    break
            else:
                if ba >= sl_px:
                    exit_fill = self.stop_market(coin, side, sl_px, notional_usd, bk0=bk)
                    outcome = "SL"
                    break
                if bb <= tp_px:
                    exit_fill = self.limit_order(coin, "LONG", tp_px,
                                                 notional_usd, ttl_s=5, bk0=bk)
                    outcome = "TP"
                    break
            time.sleep(poll_s)

        if exit_fill is None or not exit_fill.filled:
            exit_fill = self.market_order(
                coin, "SHORT" if side == "LONG" else "LONG", notional_usd)
            outcome = "TIME"

        pnl = ((exit_fill.px - e.px) if side == "LONG" else (e.px - exit_fill.px)) * e.sz
        fees = e.fee + exit_fill.fee
        return {"ok": True, "coin": coin, "side": side, "outcome": outcome,
                "entry": e.as_dict(), "exit": exit_fill.as_dict(),
                "gross_pnl": round(pnl, 4), "fees": round(fees, 4),
                "net_pnl": round(pnl - fees, 4),
                "entry_slip_bps": round(e.slip_bps, 2),
                "exit_slip_bps": round(exit_fill.slip_bps, 2),
                "total_friction_bps": round(
                    (e.slip_bps + exit_fill.slip_bps
                     + (e.fee_rate + exit_fill.fee_rate) * 1e4), 2)}

    def _log(self, f):
        if not self.log_path:
            return
        rec = f.as_dict()
        rec["ts"] = datetime.now(WIB).isoformat(timespec="milliseconds")
        with open(self.log_path, "a") as fh:
            fh.write(json.dumps(rec) + "\n")


if __name__ == "__main__":
    import sys
    coin = sys.argv[1] if len(sys.argv) > 1 else "INJ"
    side = sys.argv[2] if len(sys.argv) > 2 else "LONG"
    notional = float(sys.argv[3]) if len(sys.argv) > 3 else 246

    sim = ExecutionSim(log_path="/tmp/exec_sim_log.jsonl")
    print(f"=== {coin} {side} ${notional:.0f} ===")
    for kind in ("market", "limit"):
        if kind == "market":
            f = sim.market_order(coin, side, notional)
        else:
            bk = sim.book(coin)
            m = sim.mid(bk)
            px = m * (0.9995 if side == "LONG" else 1.0005)
            f = sim.limit_order(coin, side, round(px, 6), notional, ttl_s=20)
        print(f"{kind:8s} filled={f.filled} px={f.px:.6g} "
              f"slip={f.slip_bps:+.2f}bps fee=${f.fee:.4f} "
              f"({'maker' if f.is_maker else 'taker'}) lat={f.latency_ms}ms "
              f"{f.reason}")
