"""手法を「本採用するか」「外すか」を、実際の運用と同じ選び方で過去にさかのぼって確かめる。

  # 試験中の手法（STRATEGIES で "trial": True）を入れた場合と入れない場合を比べる
  python walkforward.py --candidate london_breakout

  # 今使っている手法を外した場合と外さない場合を比べる
  python walkforward.py --drop rsi_reversion

  # 過去の結果の一覧
  python walkforward.py --history

やっていること（ウォークフォワード検証）:
  過去 WEEKS 週のそれぞれについて、その時点までのデータだけで run.py と同じ選び方
  （直近 run.WINDOW_DAYS 日の総当たり検証 → PBO で外す → 点数順に最大4件）で手法を選び、
  翌1週間を売買した損益を合計する（各手法は20万円の口座で計算）。
  手法1つの成績ではなく「その手法が候補にいることで、選ばれる手法の顔ぶれがどう変わり、
  結果として儲かるようになるか」を見るので、本採用・取り外しの判断に向いている。

判定:
  改善     : 損益が増え、かつ最大の落ち込み（週ごとの損益を足していったときの最大の下落）が
             1割以上は悪化していない
  悪化     : 損益が減った
  判定保留 : 損益は増えたが、落ち込みが1割以上大きくなった
  「改善」のときだけ反映する（--candidate なら "trial" を消す、--drop なら手法を "trial": True にする）。

  WEEKS（52）週未満で動かした場合は、試し用として必ず「判定保留」になる。
時間がかかる（52週で15〜20分程度）。同じ検証は RETEST_DAYS 日以内に繰り返せない（終了コード3）。
結果は docs/data/walkforward.json に追記される。
"""

import argparse
import json
import os
import sys
import time

from fx.data import PAIRS, fetch_hourly
from fx.engine import Account, Converter, prepare_slot, run_slots, close_all
from fx.research import research_all, select, INITIAL_BALANCE, LEVERAGE, USE_PBO
from fx.strategies import STRATEGIES

CACHE = os.path.join(".cache", "prices.json")
OUT = os.path.join("docs", "data", "walkforward.json")
WEEKS = 52
RETEST_DAYS = 14
MAX_ACTIVE = 4
WEEK = 7 * 86400


def load_prices():
    if os.path.exists(CACHE):
        return json.load(open(CACHE, encoding="utf-8"))["data"]
    full = {p: fetch_hourly(p) for p in PAIRS}
    os.makedirs(".cache", exist_ok=True)
    json.dump({"fetched": int(time.time()), "data": full}, open(CACHE, "w", encoding="utf-8"))
    return full


def summarize(weekly, trades):
    cum = peak = mdd = 0
    for x in weekly:
        cum += x
        peak = max(peak, cum)
        mdd = max(mdd, peak - cum)
    return {"pnl": sum(weekly), "trades": trades, "weeks_pos": sum(1 for x in weekly if x > 0),
            "weeks": len(weekly), "max_dd": mdd}


def forward_week(active, fwd, conv, cut):
    pnl = n = 0
    for a in active:
        slot = prepare_slot(a["pair"], fwd[a["pair"]], a["strat"], a["params"], a["exit"])
        acc = Account(INITIAL_BALANCE, LEVERAGE)
        run_slots(acc, [slot], conv, cut, cut + WEEK)
        close_all(acc, [slot], conv, cut + WEEK)
        pnl += sum(t["pnl"] for t in acc.closed)
        n += len(acc.closed)
    return pnl, n


def main():
    import run  # WINDOW_DAYS を run.py と揃える
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--candidate", help="本採用を検討する試験中の手法")
    g.add_argument("--drop", help="外すことを検討する採用候補の手法")
    g.add_argument("--history", action="store_true")
    ap.add_argument("--weeks", type=int, default=WEEKS)
    ap.add_argument("--out", default=OUT)
    args = ap.parse_args()

    recs = json.load(open(args.out, encoding="utf-8")) if os.path.exists(args.out) else []
    if args.history:
        if not recs:
            print("まだ記録はありません")
        for r in reversed(recs):
            day = time.strftime("%m/%d", time.gmtime(r["time"] + 9 * 3600))
            print(f"#{r['id']} {day} [{r['verdict']}] {r['mode']} {r['strategy']}（{r['weeks']}週）: "
                  f"入れた場合 {r['with']['pnl']:+,}円 / 入れない場合 {r['without']['pnl']:+,}円")
        return

    name = args.candidate or args.drop
    mode = "candidate" if args.candidate else "drop"
    if name not in STRATEGIES:
        sys.exit(f"手法 {name!r} はありません。使えるのは {', '.join(STRATEGIES)}")
    trial = bool(STRATEGIES[name].get("trial"))
    if mode == "candidate" and not trial:
        sys.exit(f"{name} は試験中ではありません（すでに採用候補）。外すか確かめるなら --drop を使う")
    if mode == "drop" and trial:
        sys.exit(f"{name} は試験中です。本採用するか確かめるなら --candidate を使う")
    now = int(time.time())
    prev = [r for r in recs if r["mode"] == mode and r["strategy"] == name and r["weeks"] == args.weeks
            and now - r["time"] < RETEST_DAYS * 86400]
    if prev:
        p = prev[-1]
        print(f"この検証は #{p['id']} で実施済み（判定: {p['verdict']}）。{RETEST_DAYS} 日経つまで繰り返せません。")
        sys.exit(3)

    full = load_prices()
    end = max(b[-1]["t"] for b in full.values())
    win_days = run.WINDOW_DAYS
    weekly = {"with": [], "without": []}
    trades = {"with": 0, "without": 0}
    t0 = time.time()
    for w in range(args.weeks, 0, -1):
        cut = end - w * WEEK
        win = {p: [b for b in bs if cut - win_days * 86400 < b["t"] <= cut] for p, bs in full.items()}
        fwd = {p: [b for b in bs if cut - win_days * 86400 < b["t"] <= cut + WEEK] for p, bs in full.items()}
        conv, fconv = Converter(win["USDJPY"]), Converter(fwd["USDJPY"])
        if mode == "candidate":
            sets = {"with": research_all(win, conv, include_trial=(name,))[0], "without": research_all(win, conv)[0]}
        else:
            sets = {"with": research_all(win, conv)[0], "without": research_all(win, conv, exclude=(name,))[0]}
        for k, rows in sets.items():
            _, active = select(rows, MAX_ACTIVE, use_pbo=USE_PBO, use_long=False)
            pnl, n = forward_week(active, fwd, fconv, cut)
            weekly[k].append(pnl)
            trades[k] += n
        done = args.weeks - w + 1
        print(f"  {done}/{args.weeks}週 {time.strftime('%Y-%m-%d', time.gmtime(cut))} "
              f"入れた場合 {weekly['with'][-1]:+,} / 入れない場合 {weekly['without'][-1]:+,}（{time.time() - t0:.0f}秒）", flush=True)

    W, WO = summarize(weekly["with"], trades["with"]), summarize(weekly["without"], trades["without"])
    better, base = (W, WO) if mode == "candidate" else (WO, W)
    if args.weeks < WEEKS:
        verdict, reason = "判定保留", f"{WEEKS}週未満の検証は、試しに動かすためのもので判定に使わない"
    elif better["pnl"] > base["pnl"] and better["max_dd"] <= base["max_dd"] * 1.1:
        verdict, reason = "改善", "損益が増え、最大の落ち込みも1割以上は悪化していない"
    elif better["pnl"] > base["pnl"]:
        verdict, reason = "判定保留", "損益は増えたが、最大の落ち込みが1割以上大きくなった"
    else:
        verdict, reason = "悪化", "損益が減った"
    rec = {"id": (recs[-1]["id"] + 1) if recs else 1, "time": now, "mode": mode, "strategy": name,
           "label": STRATEGIES[name]["label"], "weeks": args.weeks, "window_days": win_days,
           "with": W, "without": WO, "verdict": verdict, "reason": reason}
    recs.append(rec)
    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as fh:
        json.dump(recs, fh, ensure_ascii=False, indent=1)

    what = "本採用" if mode == "candidate" else "取り外し"
    print(f"\nウォークフォワード #{rec['id']}: {STRATEGIES[name]['label']}（{name}）の{what}（過去{args.weeks}週）")
    for k, s in (("入れた場合", W), ("入れない場合", WO)):
        print(f"  {k}: 損益 {s['pnl']:+,} 円 / 決済 {s['trades']} 件 / プラスの週 {s['weeks_pos']}/{s['weeks']} / 最大の落ち込み {s['max_dd']:,} 円")
    print(f"  判定: {verdict}（{reason}）")
    if verdict == "改善":
        if mode == "candidate":
            print(f"  → fx/strategies.py の {name} から \"trial\": True の行を消して本採用する")
        else:
            print(f"  → fx/strategies.py の {name} に \"trial\": True を足して採用候補から外す")


if __name__ == "__main__":
    main()
