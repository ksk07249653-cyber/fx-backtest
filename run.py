"""FX バックテスト 1回分の実行。

  python run.py              # 本番: 価格取得 → 手法の総当たり検証 → 仮想口座の売買 → ダッシュボード用データ更新
  python run.py --offline    # ダミー価格で動作確認（docs/data は書き換えない）
  python run.py --selftest   # 手法の追加後の簡易チェック

実際の注文は一切行いません。すべて過去・直近の価格データを使ったシミュレーションです。
"""

import argparse
import json
import os
import sys
import tempfile
import time
from datetime import datetime, timezone, timedelta

from fx import core as corefx, watch as watchfx
from fx.data import PAIRS, fetch_hourly, synthetic_hourly, pip_size
from fx.engine import (Account, Converter, prepare_slot, run_slots,
                       metrics, describe)
from fx.indicators import ema, rsi, atr
from fx.research import (research_all, select, INITIAL_BALANCE, LEVERAGE,  # 初期資金20万円・レバレッジ上限10倍
                         USE_PBO, USE_LONG)
from fx.strategies import STRATEGIES

MAX_ACTIVE = 4              # 同時に採用する手法の数
PRICE_CACHE = os.path.join(".cache", "prices.json")
JST = timezone(timedelta(hours=9))


def load(path, default):
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    return default


def save(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)


def get_prices(offline):
    data, errors = {}, []
    for p in PAIRS:
        try:
            data[p] = synthetic_hourly(p) if offline else fetch_hourly(p)
        except Exception as e:  # noqa: BLE001
            errors.append(str(e))
    return data, errors


# ---------------------------------------------------------------- 研究（総当たりバックテスト）
def research(data, conv, long_data, long_conv):
    """直近 WINDOW_DAYS 日で総当たり検証し、過剰最適化のチェック（PBO）で外れなかったペアから採用する。
    全期間で通した成績（長期）は参考として付ける（fx/research.py）。"""
    results, info = research_all(data, conv)
    ranked, active = select(results, MAX_ACTIVE, long_data, long_conv, use_pbo=USE_PBO, use_long=USE_LONG)
    return results, ranked, active, info


# ---------------------------------------------------------------- 相場の概況
def market_summary(data):
    out = []
    for pair, bars in data.items():
        if len(bars) < 120:
            continue
        c = [b["c"] for b in bars]
        e20, e100 = ema(c, 20), ema(c, 100)
        r = rsi(c, 14)[-1]
        a = atr(bars, 14)[-1]
        last = bars[-1]

        def chg(hours):
            past = [b for b in bars if b["t"] <= last["t"] - hours * 3600]
            return round((last["c"] / past[-1]["c"] - 1) * 100, 2) if past else None

        slope = (e100[-1] - e100[-25]) / a if a and e100[-25] else 0
        if e20[-1] > e100[-1] and slope > 0.5:
            trend = "上昇"
        elif e20[-1] < e100[-1] and slope < -0.5:
            trend = "下降"
        else:
            trend = "レンジ"
        out.append({
            "pair": pair, "price": round(last["c"], 3 if pair.endswith("JPY") else 5), "time": last["t"],
            "chg_24h": chg(24), "chg_5d": chg(24 * 5), "trend": trend,
            "rsi": round(r, 1) if r else None, "atr_pips": round(a / pip_size(pair), 1) if a else None,
            "spark": [round(x, 5) for x in c[-120:]],
        })
    return out


# ---------------------------------------------------------------- メイン
def market_open(t):
    """FX市場が開いているか（UTC: 日曜21時〜金曜22時をおおよその目安。夏時間/冬時間の差は余裕を持たせる）。"""
    g = time.gmtime(t)
    if g.tm_wday == 5:
        return False
    if g.tm_wday == 4 and g.tm_hour >= 22:
        return False
    if g.tm_wday == 6 and g.tm_hour < 21:
        return False
    return True


WINDOW_DAYS = 180  # 採用する手法を選ぶ総当たり検証に使う直近の期間（長期の裏付けと改善実験は取得できる全期間を使う）
STEP_HOURS = 4     # 定期実行の間隔（バックフィルもこの刻みで再現する）


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--offline", action="store_true")
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--backfill", type=int, default=0,
                    help="口座がまだ無いとき、過去N日分を4時間刻みで再現してから開始する")
    ap.add_argument("--force", action="store_true", help="市場が閉まっていても実行する")
    ap.add_argument("--out", default=os.path.join("docs", "data"))
    args = ap.parse_args()

    if args.selftest or args.offline:
        if args.out == os.path.join("docs", "data"):
            args.out = tempfile.mkdtemp(prefix="fx-offline-")
    offline = args.offline or args.selftest

    full, errors = get_prices(offline)
    if "USDJPY" not in full:
        print("USDJPY が取得できないため中止します:", errors, file=sys.stderr)
        sys.exit(2)

    # 改善実験（experiment.py）が同じ価格データを使えるように保存しておく（Gitには含めない）
    save(PRICE_CACHE if not offline else os.path.join(args.out, "prices.json"),
         {"fetched": int(time.time()), "offline": offline, "data": full})

    now = int(time.time())
    if not market_open(now) and not (args.force or offline):
        print("FX市場が閉まっている時間帯のため、何もせず終了します（--force で強制実行）")
        return
    cutoffs = [now]
    if args.backfill and not os.path.exists(os.path.join(args.out, "state.json")):
        start = now - args.backfill * 86400
        cutoffs = [c for c in range(start, now, STEP_HOURS * 3600) if market_open(c)] + [now]
    for cut in cutoffs:
        long_data = {p: [b for b in bars if b["t"] + 3600 <= cut] for p, bars in full.items()}
        data = {p: [b for b in bars if cut - WINDOW_DAYS * 86400 < b["t"]] for p, bars in long_data.items()}
        run_once(data, long_data, errors, cut, args.out, quiet=len(cutoffs) > 1 and cut != now)

    if args.selftest:
        print("selftest OK")


def run_once(data, long_data, errors, now_t, out, quiet=False):
    started = time.time()
    conv = Converter(data["USDJPY"])
    state = load(os.path.join(out, "state.json"), None)
    trades = load(os.path.join(out, "trades.json"), [])
    runs = load(os.path.join(out, "runs.json"), [])
    if state is None:
        state = {
            "created": now_t, "initial_balance": INITIAL_BALANCE, "leverage": LEVERAGE,
            "balance": INITIAL_BALANCE, "positions": {}, "last_t": {}, "active": [],
            "next_trade_id": 1, "run_count": 0,
        }
        # 仮想口座は初回実行の時点からスタート（それ以前の足では売買しない）
        state["last_t"] = {p: (bars[-1]["t"] if bars else 0) for p, bars in data.items()}
    run_id = state["run_count"] + 1
    watch = watchfx.load(out, now_t)  # 世界情勢ウォッチの注意期間（fx/watch.py）

    # 1) 前回までに採用されていた手法で、前回以降の新しい足を売買
    acc = Account(state["balance"], state["leverage"], state["positions"], state["next_trade_id"],
                  watch=watch["windows"], watch_enforce=watch["enforce"])
    active_keys = {a["key"] for a in state["active"]}
    slots = []
    for a in state["active"]:
        if a["pair"] in data:
            slots.append(prepare_slot(a["pair"], data[a["pair"]], a["strat"], a["params"], a["exit"]))
    for key, pos in state["positions"].items():  # 不採用になった手法の建玉は決済まで管理だけ続ける
        if key not in active_keys and pos["pair"] in data:
            slots.append(prepare_slot(pos["pair"], data[pos["pair"]], pos["strat"], pos["params"], pos["exit"], entries=False))
    bars_processed = 0
    for s in slots:
        after = state["last_t"].get(s["pair"], 0)
        bars_processed += sum(1 for b in s["bars"] if b["t"] > after)
    for pair in {s["pair"] for s in slots}:
        ps = [s for s in slots if s["pair"] == pair]
        run_slots(acc, ps, conv, state["last_t"].get(pair, 0))
    for p, bars in data.items():
        if bars:
            state["last_t"][p] = max(state["last_t"].get(p, 0), bars[-1]["t"])

    new_trades = []
    for tr in acc.closed:
        tr["run_id"] = run_id
        tr["desc"] = describe(tr["strat"], tr["params"], tr["exit"])
        new_trades.append(tr)
    trades.extend(new_trades)

    # 含み損益
    unrealized = 0
    open_list = []
    for key, pos in acc.positions.items():
        last = data[pos["pair"]][-1]
        diff = (last["c"] - pos["entry_px"]) * pos["side"]
        u = round(diff * pos["units"] * conv.q2jpy(pos["pair"], last["t"]))
        unrealized += u
        open_list.append(dict(pos, key=key, unrealized=u, last_px=round(last["c"], 5),
                              desc=describe(pos["strat"], pos["params"], pos["exit"])))

    # 1b) コア口座（比較用の仮想口座・fx/core.py）も同じ足で売買し、本番との比較・切り替えを判断する
    core_sum, core_closed, core_event = corefx.run(data, conv, out, now_t, run_id, trades, state["initial_balance"],
                                                   watch["windows"], watch["enforce"])
    # 1c) 世界情勢ウォッチの効果を測り、数字が条件を満たせば注意期間の新規を見送るように切り替える
    all_trades = trades + load(os.path.join(out, "core_trades.json"), [])
    watch["stats"] = watchfx.measure(all_trades, watch.get("since"))
    watch_switched = watchfx.decide(watch, watch["stats"], now_t)
    watch["skipped"] = (watch.get("skipped", []) + acc.skipped)[-500:]
    watchfx.save(out, watch)

    # 2) 総当たりバックテストで、次回から使う手法を選び直す（コアが本番に切り替わっていればコアの手法を使う）
    results, ranked, new_active, info = research(data, conv, long_data, Converter(long_data["USDJPY"]))
    core_mode = bool(core_sum.get("promoted"))
    if core_mode:
        new_active = corefx.active_list([p for p in PAIRS if p in data])
    rejected = [r for r in ranked if r.get("reject")]
    info.update(window_days=WINDOW_DAYS, long_days=round((long_data["USDJPY"][-1]["t"] - long_data["USDJPY"][0]["t"]) / 86400),
                use_pbo=USE_PBO, use_long=USE_LONG, core_mode=core_mode)
    prev_keys = [a["key"] for a in state["active"]]
    state["active"] = new_active

    state.update(balance=acc.balance, positions=acc.positions, next_trade_id=acc.next_id,
                 run_count=run_id, updated=now_t)

    run_pnl = sum(t["pnl"] for t in new_trades)
    runs.append({
        "run_id": run_id, "time": now_t, "elapsed_s": round(time.time() - started, 1),
        "bars_processed": bars_processed, "trade_ids": [t["id"] for t in new_trades],
        "trades": len(new_trades), "pnl": run_pnl,
        "wins": sum(1 for t in new_trades if t["pnl"] > 0),
        "balance": acc.balance, "equity": acc.balance + unrealized, "open_positions": len(open_list),
        "tested": len(results), "passed": len(ranked),
        "top": [{k: r.get(k) for k in ("pair", "label", "desc", "score", "train", "test", "dsr", "pbo", "long", "reject")}
                for r in ranked[:10]],
        "rejected": [{k: r.get(k) for k in ("pair", "desc", "score", "reject")} for r in rejected[:10]],
        "overfit": info,
        "active": [a["desc"] + f"［{a['pair']}］" for a in new_active],
        "active_changed": prev_keys != [a["key"] for a in new_active],
        "core": {"trades": len(core_closed), "pnl": sum(t["pnl"] for t in core_closed),
                 "balance": core_sum["balance"], "event": core_event},
        "core_mode": core_mode, "watch_enforce": watch["enforce"], "watch_switched": watch_switched,
        "errors": errors, "note": "",
    })

    save(os.path.join(out, "state.json"), state)
    save(os.path.join(out, "trades.json"), trades)
    save(os.path.join(out, "runs.json"), runs)
    save(os.path.join(out, "market.json"), {"time": now_t, "pairs": market_summary(data)})
    save(os.path.join(out, "summary.json"), {
        "updated": now_t, "initial_balance": state["initial_balance"], "leverage": state["leverage"],
        "balance": acc.balance, "unrealized": unrealized, "equity": acc.balance + unrealized,
        "open_positions": open_list, "active": new_active, "run_count": run_id,
        "started": state["created"], "total": metrics(trades, state["initial_balance"]), "research": info,
        "core_mode": core_mode,
    })

    if not results:
        raise RuntimeError("検証結果が空です（価格データ不足の可能性）")
    if quiet:
        return
    print(f"実行 #{run_id}: 処理した足 {bars_processed} 本 / 新規決済 {len(new_trades)} 件 / 損益 {run_pnl:+,} 円")
    print(f"  残高 {acc.balance:,} 円 / 含み損益 {unrealized:+,} 円 / 保有 {len(open_list)} 件")
    print(f"  検証した組み合わせ {len(results)} 件 / 合格 {len(ranked)} 件 / 採用 {len(new_active)} 件")
    print("  過剰最適化チェック PBO: " + " / ".join(f"{p} {v}" for p, v in info["pbo"].items())
          + (f"（{info['pbo_max']} 以上のペアからは採用しない）" if USE_PBO else "（参考値。採用の判定には使わない）"))
    if core_mode:
        print(f"    採用: コア口座の手法（{len(corefx.CORE_SPECS)} 手法 × {len(new_active) // len(corefx.CORE_SPECS)} ペア）")
    for a in ([] if core_mode else new_active):
        lg = a.get("long") or {}
        print(f"    採用: [{a['pair']}] {a['desc']} score={a['score']} DSR={a.get('dsr')} "
              f"長期{lg.get('days', '-')}日 {lg.get('net', 0):+,}円 PF{lg.get('pf', '-')}")
    for r in rejected[:5]:
        print(f"    見送り: [{r['pair']}] {r['desc']} score={r['score']} → {r['reject']}")
    c = core_sum["compare"]
    print(f"  コア口座（比較用）: 今回 {len(core_closed)} 件 {sum(t['pnl'] for t in core_closed):+,} 円 / 残高 {core_sum['balance']:,} 円"
          f" / 開始から{c['days']}日: コア {c['core']['n']}件 PF{c['core']['pf']} {c['core']['ret_pct']:+}%"
          f" ・本番 {c['main']['n']}件 PF{c['main']['pf']} {c['main']['ret_pct']:+}%"
          + ("（本番もコアの手法で売買中）" if core_mode else ""))
    if core_event:
        print(f"  ★ コア口座: {core_event['kind']}")
    ws = watch["stats"]
    print(f"  世界情勢ウォッチ: 注意期間 {sum(1 for w in watch['windows'] if w['until'] > now_t)} 件が有効"
          f" / 印付き決済 {ws['flagged']['n']}件 PF{ws['flagged']['pf']}・印なし {ws['plain']['n']}件 PF{ws['plain']['pf']}"
          + ("（high の期間は新規を見送り中）" if watch["enforce"] else "（記録のみ）"))
    if watch_switched:
        print("  ★ 世界情勢ウォッチ: 数字が条件を満たしたため、high の注意期間は新規を見送るように切り替えました")
    if errors:
        print("  取得エラー:", errors)
    print(f"  出力先: {out}")
    for name, spec in STRATEGIES.items():
        if not spec.get("trial") and not any(r["strat"] == name for r in results):
            raise RuntimeError(f"{name} が検証されていません")


if __name__ == "__main__":
    main()
