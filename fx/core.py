"""コア口座: 長いデータで安定していた「決め打ちの手法」を全ペアで動かす、比較用の仮想口座（前向き検証）。

なぜ作ったか（2026年12月の調査）:
  本番の口座は、毎回「直近180日の総当たり1位」をペアごとに選び直している。選び直しを毎週再現した検証
  （78週）では PF 1.12 程度で、窓を90日・270日・365日に変えると PF 0.98〜1.06 に落ちる。
  当たり外れが大きく、たまたま180日が良かった可能性がある。
  一方、約2年10か月分を3等分して全7ペア・同じ設定で調べると、次の考え方だけが、どの期間でも崩れにくかった:
    「値動きが荒れている時（ATRが平均より大きい時）に、長めのトレンドの方向へ、行き過ぎた戻りを狙う逆張り」
  （例: 上昇トレンド中に急に売られてボリンジャーバンドの下に飛び出し、内側へ戻ったら買う）
  前半約1.9年の成績で設定を選び、残り約11か月で確かめても PF 1.25〜1.35 を保った。
  設定を少しずらした36通りの中央値も PF 1.16（最低0.96）。
  ただし、この考え方自体は全期間を眺めて見つけたので、本当に通用するかは「これから先」でしか確かめられない。
  そこで本番とは別の仮想口座で、今日から先の相場だけを使って並べて動かし、数字で比べる。

本番への切り替え（自動・人の判断を挟まない）:
  コア口座を始めてから PROMOTE_MIN_DAYS 日以上たち、決済が PROMOTE_MIN_N 件以上あり、
  PF が PROMOTE_MIN_PF 以上・損益がプラスで、同じ期間の本番口座より損益率が高ければ、
  次の実行から本番口座もコアの手法で売買する（ペアごとの総当たり1位の採用をやめる）。
  切り替え後、本番の決済が DEMOTE_MIN_N 件以上たまって PF が DEMOTE_MAX_PF 未満なら、元の選び方に戻す。
"""

import json
import os

from fx.engine import Account, prepare_slot, run_slots, metrics, describe, slot_key
from fx.strategies import STRATEGIES

CORE_SPECS = [
    {"strat": "bollinger_reversion", "params": {"period": 20, "k": 2.5, "f_vol": "high", "f_sma": 200},
     "exit": {"sl_atr": 1.5, "tp_atr": 2.0}},
    {"strat": "bollinger_reversion", "params": {"period": 20, "k": 2.5, "f_vol": "high", "f_sma": 400},
     "exit": {"sl_atr": 1.5, "tp_atr": 2.0}},
    {"strat": "rsi_reversion", "params": {"period": 14, "low": 30, "high": 70, "trend": 200, "f_vol": "high"},
     "exit": {"sl_atr": 1.5, "tp_atr": 2.0, "max_bars": 12}},
]
# 調査時の成績（参考表示用。2024-02〜2026-12 の1時間足、全7ペアを1つの口座で同時に売買）
BACKTEST = {"period": "2024-02〜2026-12（約2年10か月）", "trades": 1043, "pf": 1.26, "net": 391589,
            "max_dd": 120000, "last52w": {"pf": 1.33, "trades": 457}, "holdout_pf": "1.25〜1.35",
            "neighbors": "設定を少しずらした36通りの PF 中央値 1.16（最低0.96）"}

PROMOTE_MIN_DAYS = 56
PROMOTE_MIN_N = 60
PROMOTE_MIN_PF = 1.15
DEMOTE_MIN_N = 60
DEMOTE_MAX_PF = 1.0


def load(path, default):
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    return default


def save(path, obj):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)


def active_list(pairs):
    """コアの手法を本番の「採用中の手法」と同じ形で返す（全ペア × CORE_SPECS）。"""
    out = []
    for p in pairs:
        for s in CORE_SPECS:
            out.append({"pair": p, "strat": s["strat"], "label": STRATEGIES[s["strat"]]["label"],
                        "params": s["params"], "exit": s["exit"], "key": slot_key(p, s["strat"], s["params"], s["exit"]),
                        "desc": describe(s["strat"], s["params"], s["exit"]), "score": None, "dsr": None,
                        "pbo": None, "long": None, "core": True})
    return out


def _pf(ts):
    gw = sum(t["pnl"] for t in ts if t["pnl"] > 0)
    gl = -sum(t["pnl"] for t in ts if t["pnl"] <= 0)
    return round(gw / gl, 2) if gl > 0 else (99.0 if gw > 0 else 0.0)


def run(data, conv, out, now_t, run_id, main_trades, main_initial, watch_windows, watch_enforce):
    """コア口座で前回以降の新しい足を売買し、本番との比較と切り替えの判断をする。"""
    sp = os.path.join(out, "core_state.json")
    tp = os.path.join(out, "core_trades.json")
    state = load(sp, None)
    trades = load(tp, [])
    if state is None:
        state = {"created": now_t, "initial_balance": 200_000, "leverage": 10, "balance": 200_000,
                 "positions": {}, "last_t": {p: (b[-1]["t"] if b else 0) for p, b in data.items()},
                 "next_trade_id": 1, "promoted": None, "events": []}
    acc = Account(state["balance"], state["leverage"], state["positions"], state["next_trade_id"],
                  watch=watch_windows, watch_enforce=watch_enforce)
    for pair, bars in data.items():
        slots = [prepare_slot(pair, bars, s["strat"], s["params"], s["exit"]) for s in CORE_SPECS]
        run_slots(acc, slots, conv, state["last_t"].get(pair, 0))
        if bars:
            state["last_t"][pair] = max(state["last_t"].get(pair, 0), bars[-1]["t"])
    for tr in acc.closed:
        tr["run_id"] = run_id
        tr["desc"] = describe(tr["strat"], tr["params"], tr["exit"])
    trades.extend(acc.closed)

    unrealized, open_list = 0, []
    for key, pos in acc.positions.items():
        last = data[pos["pair"]][-1]
        u = round((last["c"] - pos["entry_px"]) * pos["side"] * pos["units"] * conv.q2jpy(pos["pair"], last["t"]))
        unrealized += u
        open_list.append(dict(pos, key=key, unrealized=u, last_px=round(last["c"], 5),
                              desc=describe(pos["strat"], pos["params"], pos["exit"])))
    state.update(balance=acc.balance, positions=acc.positions, next_trade_id=acc.next_id, updated=now_t)

    # 同じ期間の本番口座（コア口座を始めた後に建てたトレード）と比べる
    since = state["created"]
    mine = [t for t in trades if t["entry_t"] >= since]
    theirs = [t for t in main_trades if t["entry_t"] >= since]
    days = (now_t - since) / 86400
    cmp_ = {
        "days": round(days, 1),
        "core": {"n": len(mine), "net": sum(t["pnl"] for t in mine), "pf": _pf(mine),
                 "ret_pct": round(sum(t["pnl"] for t in mine) / state["initial_balance"] * 100, 2)},
        "main": {"n": len(theirs), "net": sum(t["pnl"] for t in theirs), "pf": _pf(theirs),
                 "ret_pct": round(sum(t["pnl"] for t in theirs) / main_initial * 100, 2)},
    }
    event = None
    if not state.get("promoted"):
        c, m = cmp_["core"], cmp_["main"]
        ok = (days >= PROMOTE_MIN_DAYS and c["n"] >= PROMOTE_MIN_N and c["pf"] >= PROMOTE_MIN_PF
              and c["net"] > 0 and c["ret_pct"] > m["ret_pct"])
        if ok:
            state["promoted"] = {"time": now_t, "compare": cmp_}
            event = {"time": now_t, "kind": "本番に切り替え", "compare": cmp_}
    else:
        after = [t for t in main_trades if t["entry_t"] >= state["promoted"]["time"]]
        if len(after) >= DEMOTE_MIN_N and _pf(after) < DEMOTE_MAX_PF:
            event = {"time": now_t, "kind": "元の選び方に戻す", "main_after": {"n": len(after), "pf": _pf(after)}}
            state["promoted"] = None
    if event:
        state.setdefault("events", []).append(event)

    save(sp, state)
    save(tp, trades)
    summary = {
        "updated": now_t, "started": since, "initial_balance": state["initial_balance"],
        "balance": acc.balance, "unrealized": unrealized, "equity": acc.balance + unrealized,
        "open_positions": open_list, "total": metrics(trades, state["initial_balance"]),
        "specs": [dict(s, desc=describe(s["strat"], s["params"], s["exit"])) for s in CORE_SPECS],
        "compare": cmp_, "promoted": state.get("promoted"), "events": state.get("events", []),
        "rule": {"min_days": PROMOTE_MIN_DAYS, "min_n": PROMOTE_MIN_N, "min_pf": PROMOTE_MIN_PF,
                 "demote_n": DEMOTE_MIN_N, "demote_pf": DEMOTE_MAX_PF},
        "backtest": BACKTEST, "skipped": len(acc.skipped),
    }
    save(os.path.join(out, "core.json"), summary)
    return summary, acc.closed, event
