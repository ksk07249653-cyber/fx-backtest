"""世界情勢ウォッチ: エージェントがニュースや指標発表の予定を調べて書く「注意期間」と、その効果の測定。

注意期間（docs/data/watch.json の windows）:
  {"id", "made": 書いた時刻, "from", "until": 期間（UNIX秒）, "cur": ["USD", "JPY"], "level": "high"|"mid", "reason"}
  - 書けるのは「これから先」の期間だけ（note.py watch が確認する）。過去にさかのぼって塗り替えられない。
  - その期間に、関係する通貨のペアで建てたトレードには "watch" の印が付く（fx/engine.py）。

測定と、自動の切り替え（人の判断を挟まず、数字で決める）:
  - はじめは「記録だけ」（印を付けるが、売買は変えない）。
  - 印の付いた決済が WATCH_MIN_N 件以上たまり、そのPFが WATCH_MAX_PF 未満で、
    印の無いトレードより WATCH_GAP 以上悪ければ、level="high" の期間は新規に建てないように自動で切り替える。
  - 判断の材料は本番の口座とコア口座（fx/core.py）の両方の決済。
"""

import json
import os

WATCH_MIN_N = 30
WATCH_MAX_PF = 0.9
WATCH_GAP = 0.2
CURRENCIES = ("USD", "EUR", "GBP", "AUD", "JPY")
MAX_HOURS = 72


def load(out, now_t=None):
    p = os.path.join(out, "watch.json")
    if os.path.exists(p):
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    return {"since": now_t, "windows": [], "enforce": False, "decided": None, "stats": None}


def save(out, w):
    with open(os.path.join(out, "watch.json"), "w", encoding="utf-8") as f:
        json.dump(w, f, ensure_ascii=False, indent=1)


def _pf(ts):
    gw = sum(t["pnl"] for t in ts if t["pnl"] > 0)
    gl = -sum(t["pnl"] for t in ts if t["pnl"] <= 0)
    return round(gw / gl, 2) if gl > 0 else (99.0 if gw > 0 else 0.0)


def measure(trades, since):
    """印の付いたトレードと付いていないトレードの成績（ウォッチの仕組みができた後に建てたものだけ）。"""
    era = [t for t in trades if since and t["entry_t"] >= since]
    flagged = [t for t in era if t.get("watch")]
    plain = [t for t in era if not t.get("watch")]
    def s(ts):
        return {"n": len(ts), "net": sum(t["pnl"] for t in ts), "pf": _pf(ts),
                "win_rate": round(sum(1 for t in ts if t["pnl"] > 0) / len(ts) * 100, 1) if ts else 0.0}
    return {"flagged": s(flagged), "plain": s(plain)}


def decide(w, stats, now_t):
    """数字が条件を満たしたら、注意期間（high）の新規を見送るように切り替える。一度切り替えたら戻さない。"""
    if w.get("enforce"):
        return False
    f, p = stats["flagged"], stats["plain"]
    if f["n"] >= WATCH_MIN_N and f["pf"] < WATCH_MAX_PF and f["pf"] < p["pf"] - WATCH_GAP:
        w["enforce"] = True
        w["decided"] = {"time": now_t, "flagged": f, "plain": p}
        return True
    return False
