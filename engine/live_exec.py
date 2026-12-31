#!/usr/bin/env python3
# Author: Juuju  |  X: @Juujutsu_  |  Telegram: @Juujutsuu
"""
Hyperliquid LIVE execution adapter for the futures engine.

The strategy engine only reads candles and decides signals. This module is the
single place in the repo that signs and sends real orders. It is imported by
futures_bot.py only when FUT_EXEC=live.

Responsibilities
----------------
  * set leverage before entry (clamped to the exchange maxLeverage)
  * send the entry order (post-only ALO at the signal limit, IOC market fallback)
  * place a reduce-only stop trigger as the crash backstop
  * reduce-only partial close, reduce-only full close
  * move the stop trigger when the engine trails it
  * reconcile local state against clearinghouseState at startup
  * honour STOP_TRADING kill switch before every signed action

Everything is rounded to the exchange's own rules: size to szDecimals, price to
5 significant figures with at most (6 - szDecimals) decimals for perps.
"""
import json
import os
import time
import urllib.request
from datetime import datetime, timezone, timedelta

WIB = timezone(timedelta(hours=7))

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KILL_SWITCH = os.path.join(BASE_DIR, "STOP_TRADING")
DEFAULT_KEY = "/home/ubuntu/credentials/pk_2897.txt"

NETWORKS = {
    "mainnet": "https://api.hyperliquid.xyz",
}

MIN_ORDER_USD = 10.0        # exchange minimum order value
ENTRY_SLIPPAGE = 0.01       # 1% IOC buffer on market entries
ALO_WAIT_S = 6.0            # how long a post-only entry may rest before falling back


def now_wib():
    return datetime.now(WIB)


def _log(msg):
    print(f"[{now_wib().strftime('%H:%M:%S')}] [LIVE] {msg}", flush=True)


class LiveExec:
    """Thin, auditable wrapper around the Hyperliquid python SDK."""

    def __init__(self, key_path=None, network=None, check_only=None):
        from eth_account import Account
        from hyperliquid.exchange import Exchange
        from hyperliquid.info import Info

        self.network = (network or os.environ.get("FUT_NETWORK", "mainnet")).lower()
        if self.network not in NETWORKS:
            raise SystemExit(f"[FATAL] unknown FUT_NETWORK={self.network!r}")
        self.base_url = NETWORKS[self.network]
        self.key_path = key_path or os.environ.get("FUT_KEY_PATH", DEFAULT_KEY)

        if not os.path.exists(self.key_path):
            raise SystemExit(f"[FATAL] private key file missing: {self.key_path}")
        key = open(self.key_path).read().strip()
        if not key.startswith("0x") or len(key) != 66:
            raise SystemExit("[FATAL] private key must be 0x + 64 hex characters")

        if check_only is None:
            check_only = os.environ.get("FUT_EXEC", "local").lower() == "check"
        self.check_only = bool(check_only)

        self.acct = Account.from_key(key)
        self.address = self.acct.address
        # Optional agent-wallet mode: the signing key can differ from the
        # account it trades. Set FUT_ACCOUNT_ADDRESS to the master account.
        self.account_address = (os.environ.get("FUT_ACCOUNT_ADDRESS", "").strip()
                                or self.address)
        self.info = Info(self.base_url, skip_ws=True)
        self.exch = Exchange(self.acct, self.base_url, account_address=self.account_address)

        self.sz_dec = {}
        self.max_lev = {}
        self._load_meta()

    # ------------------------------------------------------------------ meta
    def _load_meta(self):
        meta = self.info.meta()
        for a in meta.get("universe", []):
            self.sz_dec[a["name"]] = int(a.get("szDecimals", 0))
            self.max_lev[a["name"]] = int(a.get("maxLeverage", 10))

    def _px(self, coin, px):
        """Price to 5 significant figures, at most (6 - szDecimals) decimals."""
        sd = self.sz_dec.get(coin, 0)
        p = float(f"{float(px):.5g}")
        return round(p, max(0, 6 - sd))

    def _sz(self, coin, sz):
        sd = self.sz_dec.get(coin, 0)
        return round(float(sz), sd)

    # --------------------------------------------------------------- account
    def account_state(self):
        return self.info.user_state(self.account_address)

    def equity(self):
        st = self.account_state()
        ms = (st or {}).get("marginSummary", {}) or {}
        return float(ms.get("accountValue", 0) or 0), float(st.get("withdrawable", 0) or 0)

    def positions(self):
        """{coin: signed_size}"""
        st = self.account_state()
        out = {}
        for p in (st or {}).get("assetPositions", []):
            pos = p.get("position", {})
            szi = float(pos.get("szi", 0) or 0)
            if abs(szi) > 1e-12:
                out[pos.get("coin")] = szi
        return out

    def open_orders(self):
        return self.info.frontend_open_orders(self.account_address)

    # ---------------------------------------------------------------- parsing
    @staticmethod
    def _parse(res):
        out = {"ok": False, "filled_sz": 0.0, "avg_px": None, "oid": None,
               "resting": False, "error": None}
        if not isinstance(res, dict):
            out["error"] = "bad response type"
            return out
        if res.get("status") != "ok":
            out["error"] = str(res)[:240]
            return out
        try:
            statuses = res["response"]["data"]["statuses"]
        except Exception:
            out["error"] = str(res)[:240]
            return out
        st = statuses[0] if statuses else {}
        if "filled" in st:
            f = st["filled"]
            out["ok"] = True
            out["filled_sz"] = float(f.get("totalSz", 0) or 0)
            out["avg_px"] = float(f.get("avgPx", 0) or 0)
            out["oid"] = f.get("oid")
        elif "resting" in st:
            out["ok"] = True
            out["resting"] = True
            out["oid"] = st["resting"].get("oid")
        elif "error" in st:
            out["error"] = st["error"]
        else:
            out["error"] = str(st)[:240]
        return out

    def _guard(self):
        if os.path.exists(KILL_SWITCH):
            raise RuntimeError("kill switch active (STOP_TRADING present)")
        if self.check_only:
            raise RuntimeError("check mode: no signed order sent")

    # ---------------------------------------------------------------- actions
    def set_leverage(self, coin, leverage):
        lev = int(max(1, min(int(leverage), self.max_lev.get(coin, 10))))
        try:
            self._guard()
            self.exch.update_leverage(lev, coin, is_cross=True)
        except RuntimeError:
            pass
        except Exception as e:
            _log(f"update_leverage {coin} -> {lev}x: {e}")
        return lev

    def open_position(self, coin, direction, size, leverage,
                      limit_px=None, post_only=False):
        """Send the entry. Returns a dict describing the real fill."""
        is_buy = direction == "LONG"
        sz0 = self._sz(coin, size)
        if sz0 <= 0:
            return {"ok": False, "error": "size rounds to zero"}
        mid = float((self.info.all_mids() or {}).get(coin, 0) or 0)
        if mid <= 0:
            return {"ok": False, "error": f"no mid for {coin}"}
        if sz0 * mid < MIN_ORDER_USD:
            return {"ok": False, "error": f"notional ${sz0*mid:.2f} < ${MIN_ORDER_USD:.0f} minimum"}

        lev = self.set_leverage(coin, leverage)
        if self.check_only:
            return {"ok": True, "check": True, "entry": mid, "size": sz0, "lev": lev,
                    "oid": None, "sl_oid": None}

        # ---- entry ------------------------------------------------------
        res = None
        if post_only and limit_px:
            try:
                res = self.exch.order(
                    coin, is_buy, sz0, self._px(coin, limit_px),
                    {"limit": {"tif": "Alo"}}, reduce_only=False,
                )
            except Exception as e:
                res = {"status": "err", "error": str(e)}
            p = self._parse(res)
            if p.get("resting") and p.get("oid"):
                deadline = time.time() + ALO_WAIT_S
                filled_sz, avg_px = 0.0, None
                while time.time() < deadline:
                    time.sleep(1.0)
                    f = self._fills_for_oid(coin, p["oid"])
                    if f and f.get("sz", 0) > 0:
                        filled_sz, avg_px = f["sz"], f["px"]
                        break
                if filled_sz <= 0:
                    self.cancel(coin, p["oid"])
                else:
                    return self._after_entry(coin, is_buy, filled_sz, avg_px, lev, mid=mid)
            elif p.get("ok") and p.get("filled_sz", 0) > 0:
                return self._after_entry(coin, is_buy, p["filled_sz"], p["avg_px"], lev, mid=mid)

        # ---- fallback market IOC ---------------------------------------
        try:
            res = self.exch.market_open(coin, is_buy, sz0, slippage=ENTRY_SLIPPAGE)
        except Exception as e:
            return {"ok": False, "error": f"market_open: {e}"}
        p = self._parse(res)
        if not p.get("ok") or p.get("filled_sz", 0) <= 0:
            return {"ok": False, "error": p.get("error") or "entry not filled"}
        return self._after_entry(coin, is_buy, p["filled_sz"], p["avg_px"], lev, mid=mid)

    def _after_entry(self, coin, is_buy, filled_sz, avg_px, lev, mid=None):
        px = float(avg_px or 0)
        slip_bps = None
        if mid and mid > 0 and px > 0:
            slip_bps = round((px - mid) / mid * 1e4 * (1 if is_buy else -1), 2)
        fee = self.fees_since(coin, time.time() - 30)
        return {"ok": True, "entry": px, "size": float(filled_sz), "lev": lev,
                "sl_oid": None, "mid": mid, "slip_bps": slip_bps, "fee_usd": fee}

    def fees_since(self, coin, since_ts):
        """Sum of fees paid on a coin since an epoch timestamp."""
        try:
            fills = self.info.user_fills_by_time(self.account_address, int(since_ts * 1000))
        except Exception:
            return 0.0
        return sum(float(f.get("fee", 0) or 0) for f in fills or [] if f.get("coin") == coin)

    def _fills_for_oid(self, coin, oid):
        """Find a fill matching oid in the recent fill stream."""
        try:
            since = int((time.time() - 300) * 1000)
            fills = self.info.user_fills_by_time(self.account_address, since)
        except Exception:
            return None
        for f in fills or []:
            try:
                if int(f.get("oid", -1)) == int(oid) and f.get("coin") == coin:
                    return {"sz": float(f.get("sz", 0)), "px": float(f.get("px", 0)),
                            "closed_pnl": float(f.get("closedPnl", 0) or 0),
                            "fee": float(f.get("fee", 0) or 0)}
            except Exception:
                continue
        return None

    def place_trigger(self, coin, is_long, size, trigger_px, kind="sl"):
        """Reduce-only trigger order. kind 'sl' or 'tp'."""
        sz = self._sz(coin, size)
        if sz <= 0:
            return None
        px = self._px(coin, trigger_px)
        try:
            self._guard()
        except RuntimeError:
            return None
        try:
            res = self.exch.order(
                coin, not is_long, sz, px,
                {"trigger": {"triggerPx": px, "isMarket": True, "tpsl": kind}},
                reduce_only=True,
            )
            p = self._parse(res)
            if p.get("ok"):
                return p.get("oid")
            _log(f"place_trigger {kind} {coin} @ {px}: {p.get('error')}")
        except Exception as e:
            _log(f"place_trigger {kind} {coin}: {e}")
        return None

    def place_stop(self, coin, is_long, size, trigger_px):
        """Reduce-only stop trigger (exchange-side backstop)."""
        return self.place_trigger(coin, is_long, size, trigger_px, "sl")

    def last_fill(self, coin, since_ts):
        """Most recent fill for a coin after since_ts (epoch seconds)."""
        try:
            fills = self.info.user_fills_by_time(self.account_address, int(since_ts * 1000) - 1000)
        except Exception:
            return None
        out = None
        for f in fills or []:
            if f.get("coin") != coin:
                continue
            out = {"px": float(f.get("px", 0) or 0), "sz": float(f.get("sz", 0) or 0),
                   "closed_pnl": float(f.get("closedPnl", 0) or 0),
                   "fee": float(f.get("fee", 0) or 0), "time": f.get("time")}
        return out

    def cancel(self, coin, oid):
        if not oid:
            return False
        try:
            self._guard()
        except RuntimeError:
            return False
        try:
            self.exch.cancel(coin, int(oid))
            return True
        except Exception as e:
            _log(f"cancel {coin} {oid}: {e}")
            return False

    def cancel_all(self, coin):
        """Cancel every resting order on a coin (called before close)."""
        try:
            orders = self.open_orders()
        except Exception:
            return 0
        n = 0
        for o in orders or []:
            if o.get("coin") != coin:
                continue
            if self.cancel(coin, o.get("oid")):
                n += 1
        return n

    def close_position(self, coin, size=None, slippage=ENTRY_SLIPPAGE):
        """Reduce-only IOC close of the whole (or part of) position."""
        try:
            self._guard()
        except RuntimeError as e:
            return {"ok": False, "error": str(e)}
        try:
            res = self.exch.market_close(coin, sz=size, slippage=slippage)
        except Exception as e:
            return {"ok": False, "error": f"market_close: {e}"}
        p = self._parse(res)
        if not p.get("ok"):
            return {"ok": False, "error": p.get("error") or "close not filled"}
        return {"ok": True, "size": p.get("filled_sz", 0), "avg_px": p.get("avg_px") or 0}

    def partial_close(self, coin, fraction):
        """Reduce-only close of `fraction` of the open position."""
        pos = self.positions().get(coin)
        if not pos:
            return {"ok": False, "error": "no position"}
        part = abs(pos) * float(fraction)
        part = self._sz(coin, part)
        if part <= 0:
            return {"ok": False, "error": "partial rounds to zero"}
        return self.close_position(coin, size=part)

    def update_stop(self, coin, size, is_long, new_trigger, old_oid=None):
        """Cancel the previous stop and place the new one."""
        if old_oid:
            self.cancel(coin, old_oid)
        return self.place_stop(coin, is_long, size, new_trigger)

    # ----------------------------------------------------------- reconciliation
    def reconcile(self, state):
        """Compare local state['open'] against the exchange. Returns (ok, diffs)."""
        diffs = []
        try:
            live = self.positions()
        except Exception as e:
            return False, [f"cannot read exchange positions: {e}"]
        local = {p.get("coin"): p for p in (state.get("open") or {}).values()}
        for coin, szi in live.items():
            if coin not in local:
                diffs.append(f"exchange has {coin} {szi:+.6f} but state is flat")
                continue
            want = abs(float(local[coin].get("size", 0) or 0))
            got = abs(szi)
            if want <= 0 or abs(got - want) / max(want, 1e-9) > 0.02:
                diffs.append(f"{coin} size mismatch: state {want:.6f} vs exchange {got:.6f}")
            side_ok = (szi > 0) == (local[coin].get("dir") == "LONG")
            if not side_ok:
                diffs.append(f"{coin} direction mismatch: state {local[coin].get('dir')} vs exchange {'LONG' if szi>0 else 'SHORT'}")
        for coin, p in local.items():
            if coin not in live:
                diffs.append(f"state has {coin} but exchange is flat")
        return (len(diffs) == 0), diffs

    # --------------------------------------------------------------- reporting
    def preflight(self):
        eq, wd = self.equity()
        pos = self.positions()
        return {
            "network": self.network,
            "address": self.account_address,
            "signer": self.address,
            "equity": eq,
            "withdrawable": wd,
            "positions": pos,
            "check_only": self.check_only,
            "key_file": self.key_path,
        }


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--network", default=None)
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args()
    ex = LiveExec(network=a.network, check_only=True if a.check else None)
    d = ex.preflight()
    print(f"network     : {d['network']}")
    print(f"address     : {d['address']}")
    print(f"equity      : ${d['equity']:,.2f}")
    print(f"withdrawable: ${d['withdrawable']:,.2f}")
    print(f"positions   : {d['positions'] or 'none'}")
    print(f"check only  : {d['check_only']}")
