"""改善の実験: 仮説を立てて「今のやり方」と「改良版」を同じデータでバックテストして比べる。

手法の指定（SPEC）は JSON で書きます。
  {"strat": "breakout", "params": {"lookback": 40}, "exit": {"sl_atr": 1.5, "tp_atr": 2.0}}
  - params に f_session / f_trend / f_vol を足すと絞り込み条件（fx/filters.py）
  - exit に trail_atr（トレーリングストップ）/ max_bars（最長保有本数）を足すと決済方法の変更

使い方:
  # 1) 診断: ある手法を全ペアで回し、どの条件で勝ち負けしているかを大きなサンプルで見る（記録はしない）
  python experiment.py diagnose --spec SPEC [--pairs USDJPY,EURUSD]

  # 2) 比較: 仮説を検証して docs/data/experiments.json に記録（判定は自動）
  python experiment.py compare --title "短い題名" --hypothesis "なぜ良くなると考えたか" \
      --base SPEC --variant SPEC [--pairs ...]

判定ルール（過剰最適化を避けるため、学習期間と検証期間の両方で確認する）:
  改善       : 検証期間の損益が上がり、学習期間でも悪化しない、かつ検証期間の取引が10件以上
  悪化       : 学習期間・検証期間の両方で損益が下がった
  判定保留   : それ以外（片方の期間だけ良い・取引が少ない）
価格データは run.py が保存した .cache/prices.json を使います（無ければ取得します）。
"""

import argparse
import json
import os
import sys
import time

from analyze import analyze, stats
from fx.data import PAIRS, fetch_hourly
from fx.engine import Converter, describe
from fx.research import evaluate, score, INITIAL_BALANCE

CACHE = os.path.join(".cache", "prices.json")
OUT = os.path.join("docs", "data")
WINDOW_DAYS = 60


def load_prices():
    if os.path.exists(CACHE):
        full = json.load(open(CACHE, encoding="utf-8"))["data"]
    else:
        full = {p: fetch_hourly(p) for p in PAIRS}
        os.makedirs(".cache", exist_ok=True)
        json.dump({"fetched": int(time.time()), "data": full}, open(CACHE, "w", encoding="utf-8"))
    end = max(b["t"] for bars in full.values() for b in bars[-1:])
    return {p: [b for b in bars if b["t"] > end - WINDOW_DAYS * 86400] for p, bars in full.items()}


def parse_spec(s):
    if s.startswith("@"):
        s = open(s[1:], encoding="utf-8").read()
    spec = json.loads(s)
    spec.setdefault("params", {})
    if "exit" not in spec or "sl_atr" not in spec["exit"] or "tp_atr" not in spec["exit"]:
        sys.exit("exit に sl_atr と tp_atr を指定してください")
    return spec


def run_spec(spec, data, conv, pairs):
    per_pair, tr_all, te_all = {}, [], []
    for p in pairs:
        if len(data.get(p, [])) < 300:
            continue
        ev = evaluate(p, data[p], spec["strat"], spec["params"], spec["exit"], conv, keep_trades=True)
        per_pair[p] = {"train": ev["train"], "test": ev["test"], "score": score(ev)}
        tr_all += ev["train_trades"]
        te_all += ev["test_trades"]
    return per_pair, tr_all, te_all


def agg(trades, n_pairs):
    s = stats(trades)
    s["ret_pct_per_pair"] = round(s["net"] / (INITIAL_BALANCE * max(n_pairs, 1)) * 100, 2)
    return s


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["diagnose", "compare"])
    ap.add_argument("--spec")
    ap.add_argument("--base")
    ap.add_argument("--variant")
    ap.add_argument("--title", default="")
    ap.add_argument("--hypothesis", default="")
    ap.add_argument("--pairs", default="all")
    ap.add_argument("--out", default=OUT)
    args = ap.parse_args()

    data = load_prices()
    conv = Converter(data["USDJPY"])
    pairs = PAIRS if args.pairs == "all" else args.pairs.split(",")

    if args.mode == "diagnose":
        spec = parse_spec(args.spec)
        per_pair, tr, te = run_spec(spec, data, conv, pairs)
        print("診断:", describe(spec["strat"], spec["params"], spec["exit"]))
        for p, r in per_pair.items():
            print(f"  {p}: 学習 {r['train']['ret_pct']:+}%（{r['train']['trades']}件） / 検証 {r['test']['ret_pct']:+}%（{r['test']['trades']}件・PF {r['test']['pf']}）")
        res = analyze(tr + te)
        print(f"\n全ペア・全期間 {res['overall']['n']} 件 / 損益 {res['overall']['net']:+,} 円 / 勝率 {res['overall']['win_rate']}% / PF {res['overall']['pf']}")
        for name, rows in res["breakdown"].items():
            if name in ("手法",):
                continue
            print(f"■ {name}: " + " / ".join(f"{r['group']} {r['n']}件 {r['net']:+,}円 PF{r['pf']}" for r in rows))
        print("■ 気づき")
        for x in res["findings"]:
            print("  - " + x)
        return

    base, var = parse_spec(args.base), parse_spec(args.variant)
    if not args.title or not args.hypothesis:
        sys.exit("--title と --hypothesis を指定してください")
    b_pp, b_tr, b_te = run_spec(base, data, conv, pairs)
    v_pp, v_tr, v_te = run_spec(var, data, conv, pairs)
    n = len(b_pp)
    B = {"train": agg(b_tr, n), "test": agg(b_te, n)}
    V = {"train": agg(v_tr, n), "test": agg(v_te, n)}

    d_test = V["test"]["net"] - B["test"]["net"]
    d_train = V["train"]["net"] - B["train"]["net"]
    if V["test"]["n"] < 10:
        verdict = "判定保留"
        reason = "改良版の検証期間の取引が10件未満で、判断材料が足りない"
    elif d_test > 0 and d_train >= 0:
        verdict = "改善"
        reason = "学習期間・検証期間の両方で損益が改善"
    elif d_test < 0 and d_train < 0:
        verdict = "悪化"
        reason = "学習期間・検証期間の両方で損益が悪化"
    else:
        verdict = "判定保留"
        reason = "片方の期間だけ改善（過去への合わせ込みの可能性）"

    path = os.path.join(args.out, "experiments.json")
    exps = json.load(open(path, encoding="utf-8")) if os.path.exists(path) else []
    rec = {
        "id": (exps[-1]["id"] + 1) if exps else 1, "time": int(time.time()),
        "title": args.title, "hypothesis": args.hypothesis,
        "base": base, "variant": var,
        "base_desc": describe(base["strat"], base["params"], base["exit"]),
        "variant_desc": describe(var["strat"], var["params"], var["exit"]),
        "pairs": list(b_pp), "result": {"base": B, "variant": V},
        "per_pair_test": {p: {"base": b_pp[p]["test"]["net"], "variant": v_pp.get(p, {}).get("test", {}).get("net")} for p in b_pp},
        "verdict": verdict, "verdict_reason": reason, "adopted": False, "lesson": "",
    }
    exps.append(rec)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(exps, fh, ensure_ascii=False, indent=1)

    print(f"実験 #{rec['id']}: {args.title}")
    print(f"  今のやり方: {rec['base_desc']}")
    print(f"  改良版    : {rec['variant_desc']}")
    for w, label in (("train", "学習期間"), ("test", "検証期間")):
        b, v = B[w], V[w]
        print(f"  {label}: 損益 {b['net']:+,} → {v['net']:+,} 円 / 件数 {b['n']} → {v['n']} / 勝率 {b['win_rate']} → {v['win_rate']}% / PF {b['pf']} → {v['pf']}")
    print(f"  判定: {verdict}（{reason}）")
    print(f"  学びを記録: python note.py lesson {rec['id']} \"...\"" + (" --adopted" if verdict == "改善" else ""))


if __name__ == "__main__":
    main()
