"""売買シミュレーター（仮想口座・円建て）。

約定ルール:
  - シグナルは足の終値で確定し、次の足の始値で約定（先読みしない）
  - 価格データは仲値とみなし、買いはスプレッド分高く約定・売りの決済もスプレッド分不利に
  - 損切り/利確は ATR の倍数。同じ足で両方に触れた場合は損切りを優先（保守的）
  - 1トレードのリスクは残高の RISK_PCT、建玉の合計は残高 × レバレッジ上限まで
"""

from bisect import bisect_right

from fx.data import SPREAD_PIPS, pip_size
from fx.filters import apply_filters, jst_hour, split_params
from fx.indicators import atr, ema, sma
from fx.strategies import STRATEGIES

RISK_PCT = 0.01
LOT = 1000  # 1000通貨単位


def slot_key(pair, strat, params, exit_rule):
    p = ",".join(f"{k}={params[k]}" for k in sorted(params))
    e = "/".join(f"{k}={exit_rule[k]}" for k in sorted(exit_rule))
    return f"{pair}|{strat}|{p}|{e}"


EXIT_LABELS = {"trail_atr": "トレール ATR×", "max_bars": "最長保有 {}本"}


def describe(strat, params, exit_rule):
    label = STRATEGIES[strat]["label"] if strat in STRATEGIES else strat
    p = " ".join(f"{k}={v}" for k, v in params.items())
    e = f"損切りATR×{exit_rule['sl_atr']}・利確ATR×{exit_rule['tp_atr']}"
    if exit_rule.get("trail_atr"):
        e += f"・トレールATR×{exit_rule['trail_atr']}"
    if exit_rule.get("max_bars"):
        e += f"・最長{exit_rule['max_bars']}本"
    return f"{label}（{p}／{e}）"


class Converter:
    """クォート通貨→円の換算（USD建てペアは同時刻のUSDJPYを使う）。"""

    def __init__(self, usdjpy_bars):
        self.ts = [b["t"] for b in usdjpy_bars]
        self.cs = [b["c"] for b in usdjpy_bars]

    def q2jpy(self, pair, t):
        if pair.endswith("JPY"):
            return 1.0
        i = bisect_right(self.ts, t) - 1
        return self.cs[max(i, 0)]


_CTX_CACHE = {}


def market_context(bars):
    """エントリー時点の相場状態（分析用）。同じ価格配列には使い回す。"""
    key = (id(bars), len(bars), bars[0]["t"], bars[-1]["t"], bars[-1]["c"]) if bars else None
    if key not in _CTX_CACHE:
        c = [b["c"] for b in bars]
        a = atr(bars, 14)
        _CTX_CACHE.clear()
        _CTX_CACHE[key] = (ema(c, 20), ema(c, 100), a, sma([x or 0 for x in a], 100))
    return _CTX_CACHE[key]


def prepare_slot(pair, bars, strat, params, exit_rule, entries=True):
    core, flt = split_params(params)
    sig = STRATEGIES[strat]["func"](bars, **core) if strat in STRATEGIES else [0] * len(bars)
    sig = apply_filters(bars, sig, flt)
    e20, e100, a, a_avg = market_context(bars)
    return {
        "key": slot_key(pair, strat, params, exit_rule),
        "pair": pair, "strat": strat, "params": params, "exit": exit_rule,
        "bars": bars, "sig": sig, "atr": a, "e20": e20, "e100": e100, "atr_avg": a_avg,
        "index": {b["t"]: i for i, b in enumerate(bars)},
        "entries": entries,
    }


def entry_context(slot, i):
    j = i - 1
    e20, e100 = slot["e20"][j], slot["e100"][j]
    if e20 is None or e100 is None:
        trend = "不明"
    else:
        gap = (e20 - e100) / (slot["atr"][j] or 1)
        trend = "上昇" if gap > 0.5 else "下降" if gap < -0.5 else "レンジ"
    a, avg = slot["atr"][j], slot["atr_avg"][j]
    vol = "不明" if not a or not avg else ("高" if a > avg else "低")
    h = jst_hour(slot["bars"][j]["t"])
    session = "東京" if 9 <= h < 16 else "ロンドン" if 16 <= h < 21 else "NY" if (h >= 21 or h < 6) else "早朝"
    return {"hour": h, "session": session, "trend": trend, "vol": vol}


def watch_hits(windows, pair, t):
    """建てる時刻 t に有効だった「世界情勢ウォッチ」の注意期間（fx/watch.py）のうち、pair の通貨に関係するもの。
    注意期間を書いた時刻（made）より後の足だけが対象（後から過去を塗り替えられないようにする）。"""
    return [w for w in windows or ()
            if w["from"] <= t < w["until"] and w["made"] <= t and any(c in pair for c in w["cur"])]


class Account:
    def __init__(self, balance, leverage, positions=None, next_id=1, watch=None, watch_enforce=False):
        self.balance = balance
        self.leverage = leverage
        self.positions = dict(positions or {})  # slot_key -> position dict
        self.closed = []
        self.next_id = next_id
        self.watch = watch or []            # 世界情勢ウォッチの注意期間
        self.watch_enforce = watch_enforce  # True なら level="high" の期間は新規に建てない
        self.skipped = []                   # 注意期間のため見送った新規（記録用）

    def notional(self, conv):
        return sum(p["units"] * p["entry_px"] * conv.q2jpy(p["pair"], p["entry_t"]) for p in self.positions.values())

    def _close(self, slot, pos, t, px, reason, conv):
        if reason == "損切り" and pos.get("trailed"):
            reason = "トレール決済"
        spread = SPREAD_PIPS[pos["pair"]] * pip_size(pos["pair"])
        exit_px = px if pos["side"] == 1 else px + spread
        diff = (exit_px - pos["entry_px"]) * pos["side"]
        pnl = round(diff * pos["units"] * conv.q2jpy(pos["pair"], t))
        self.balance += pnl
        tr = dict(pos)
        tr.update(
            id=self.next_id, exit_t=t, exit_px=round(exit_px, 5), reason=reason,
            pnl=pnl, pips=round(diff / pip_size(pos["pair"]), 1), balance_after=round(self.balance),
        )
        self.next_id += 1
        self.closed.append(tr)
        del self.positions[slot["key"]]

    def _open(self, slot, i, side, conv):
        bar = slot["bars"][i]
        a = slot["atr"][i - 1]
        if not a or a <= 0:
            return
        pair = slot["pair"]
        hits = watch_hits(self.watch, pair, bar["t"])
        if self.watch_enforce and any(w.get("level") == "high" for w in hits):
            self.skipped.append({"key": slot["key"], "t": bar["t"], "side": side, "watch": [w["id"] for w in hits]})
            return
        spread = SPREAD_PIPS[pair] * pip_size(pair)
        entry = bar["o"] + spread if side == 1 else bar["o"]
        stop_dist = a * slot["exit"]["sl_atr"]
        q = conv.q2jpy(pair, bar["t"])
        units = self.balance * RISK_PCT / (stop_dist * q)
        room = self.balance * self.leverage - self.notional(conv)
        units = min(units, room / (entry * q)) if room > 0 else 0
        units = int(units // LOT) * LOT
        if units <= 0:
            return
        self.positions[slot["key"]] = {
            "pair": pair, "strat": slot["strat"], "params": slot["params"], "exit": slot["exit"],
            "side": side, "units": units, "entry_t": bar["t"], "entry_px": round(entry, 5),
            "sl": round(entry - side * stop_dist, 5),
            "tp": round(entry + side * a * slot["exit"]["tp_atr"], 5),
            "entry_atr": a, "bars_held": 0, "ctx": entry_context(slot, i),
        }
        if hits:
            self.positions[slot["key"]]["watch"] = [w["id"] for w in hits]

    def step(self, slot, i, conv):
        """slot の i 本目の足を処理する。"""
        bar = slot["bars"][i]
        pos = self.positions.get(slot["key"])
        want = slot["sig"][i - 1] if i > 0 else 0

        # 1) 前の足のシグナル → この足の始値で反対売買・新規
        if pos and want and want != pos["side"]:
            self._close(slot, pos, bar["t"], bar["o"], "反対シグナル", conv)
            pos = None
        ex = slot["exit"]
        if pos and ex.get("max_bars") and pos.get("bars_held", 0) >= ex["max_bars"]:
            self._close(slot, pos, bar["t"], bar["o"], "時間切れ", conv)
            pos = None
        if not pos and want and slot["entries"]:
            self._open(slot, i, want, conv)
            pos = self.positions.get(slot["key"])

        # 2) トレーリングストップ: 前の足の終値から ATR×trail_atr の位置まで損切りを引き上げる（不利な方向には動かさない）
        if pos and ex.get("trail_atr") and pos["entry_t"] < bar["t"] and i > 0:
            prev_c = slot["bars"][i - 1]["c"]
            dist = pos.get("entry_atr", slot["atr"][i - 1] or 0) * ex["trail_atr"]
            new_sl = round(prev_c - pos["side"] * dist, 5)
            if (pos["side"] == 1 and new_sl > pos["sl"]) or (pos["side"] == -1 and new_sl < pos["sl"]):
                pos["sl"] = new_sl
                pos["trailed"] = True

        # 3) 損切り・利確（窓開けは始値で約定）
        if pos:
            pos["bars_held"] = pos.get("bars_held", 0) + 1
            spread = SPREAD_PIPS[pos["pair"]] * pip_size(pos["pair"])
            if pos["side"] == 1:
                lo, hi, op = bar["l"], bar["h"], bar["o"]
                if lo <= pos["sl"]:
                    self._close(slot, pos, bar["t"], min(op, pos["sl"]), "損切り", conv)
                elif hi >= pos["tp"]:
                    self._close(slot, pos, bar["t"], max(op, pos["tp"]), "利確", conv)
            else:
                lo, hi, op = bar["l"] + spread, bar["h"] + spread, bar["o"] + spread
                if hi >= pos["sl"]:
                    self._close(slot, pos, bar["t"], max(op, pos["sl"]) - spread, "損切り", conv)
                elif lo <= pos["tp"]:
                    self._close(slot, pos, bar["t"], min(op, pos["tp"]) - spread, "利確", conv)


def run_slots(account, slots, conv, after_t, until_t=None):
    """after_t より後（until_t 以下）の足を時刻順に処理する。"""
    times = sorted({b["t"] for s in slots for b in s["bars"] if b["t"] > after_t and (until_t is None or b["t"] <= until_t)})
    for t in times:
        for s in slots:
            i = s["index"].get(t)
            if i is not None:
                account.step(s, i, conv)
    return times[-1] if times else after_t


def close_all(account, slots, conv, t_limit, reason="期間終了"):
    by_key = {s["key"]: s for s in slots}
    for key, pos in list(account.positions.items()):
        s = by_key[key]
        bars = [b for b in s["bars"] if b["t"] <= t_limit]
        last = bars[-1]
        account._close(s, pos, last["t"], last["c"], reason, conv)


def metrics(trades, start_balance):
    n = len(trades)
    wins = [t["pnl"] for t in trades if t["pnl"] > 0]
    losses = [t["pnl"] for t in trades if t["pnl"] <= 0]
    gross_w, gross_l = sum(wins), -sum(losses)
    bal = peak = start_balance
    mdd = 0.0
    for t in trades:
        bal += t["pnl"]
        peak = max(peak, bal)
        mdd = max(mdd, (peak - bal) / peak if peak else 0)
    net = sum(t["pnl"] for t in trades)
    return {
        "trades": n,
        "net": round(net),
        "ret_pct": round(net / start_balance * 100, 2),
        "win_rate": round(len(wins) / n * 100, 1) if n else 0.0,
        "pf": round(gross_w / gross_l, 2) if gross_l > 0 else (99.0 if gross_w > 0 else 0.0),
        "max_dd_pct": round(mdd * 100, 2),
    }
