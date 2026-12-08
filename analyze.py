"""成績の振り返り: 何が良くて何が悪かったかを切り口ごとに集計する。

  python analyze.py            # docs/data/trades.json を集計 → docs/data/analysis.json と画面に要点を出力
  python analyze.py --out DIR  # 別の出力先のデータを集計

切り口: 通貨ペア / 手法 / 決済理由 / 売り買い / エントリー時間帯 / エントリー時の相場（トレンドとの向き）/
        ボラティリティ / 保有時間。それぞれ件数・勝率・損益・プロフィットファクターを出し、
        目立って良い／悪いグループを「気づき」として列挙します。
"""

import argparse
import json
import os
import time

MIN_N = 5  # これ未満の件数のグループは偶然の可能性が高いので「気づき」にしない


def stats(ts):
    n = len(ts)
    w = [t["pnl"] for t in ts if t["pnl"] > 0]
    l = [t["pnl"] for t in ts if t["pnl"] <= 0]
    gw, gl = sum(w), -sum(l)
    return {
        "n": n, "net": round(sum(t["pnl"] for t in ts)),
        "win_rate": round(len(w) / n * 100, 1) if n else 0,
        "pf": round(gw / gl, 2) if gl > 0 else (99.0 if gw > 0 else 0),
        "avg_win": round(gw / len(w)) if w else 0,
        "avg_loss": round(-gl / len(l)) if l else 0,
        "expectancy": round(sum(t["pnl"] for t in ts) / n) if n else 0,
    }


def direction_vs_trend(t):
    tr = (t.get("ctx") or {}).get("trend", "不明")
    if tr in ("上昇", "下降"):
        aligned = (tr == "上昇") == (t["side"] == 1)
        return "トレンド方向" if aligned else "トレンド逆行"
    return tr


def hold_bucket(t):
    h = (t["exit_t"] - t["entry_t"]) / 3600
    return "〜4時間" if h <= 4 else "4〜12時間" if h <= 12 else "12〜48時間" if h <= 48 else "48時間超"


DIMENSIONS = {
    "通貨ペア": lambda t: t["pair"],
    "手法": lambda t: (t.get("desc") or t["strat"]).split("（")[0],
    "決済理由": lambda t: t["reason"],
    "売り買い": lambda t: "買い" if t["side"] == 1 else "売り",
    "時間帯": lambda t: (t.get("ctx") or {}).get("session", "不明"),
    "トレンドとの向き": direction_vs_trend,
    "ボラティリティ": lambda t: (t.get("ctx") or {}).get("vol", "不明"),
    "保有時間": hold_bucket,
    "世界情勢ウォッチ": lambda t: "注意期間に建てた" if t.get("watch") else "通常",
}


def max_losing_streak(ts):
    best = cur = 0
    for t in ts:
        cur = cur + 1 if t["pnl"] <= 0 else 0
        best = max(best, cur)
    return best


def analyze(trades):
    now = int(time.time())
    recent = [t for t in trades if t["exit_t"] >= now - 7 * 86400]
    out = {"updated": now, "overall": stats(trades), "recent_7d": stats(recent),
           "max_losing_streak": max_losing_streak(trades), "breakdown": {}, "findings": []}
    for name, fn in DIMENSIONS.items():
        groups = {}
        for t in trades:
            groups.setdefault(fn(t), []).append(t)
        rows = [dict(group=k, **stats(v)) for k, v in groups.items()]
        rows.sort(key=lambda r: -r["net"])
        out["breakdown"][name] = rows

    f = out["findings"]
    o = out["overall"]
    if o["n"] < 20:
        f.append(f"決済はまだ {o['n']} 件で、傾向を判断するには少なめ（20件以上で判断するのが目安）。")
    if o["n"]:
        if o["avg_loss"] and abs(o["avg_loss"]) > o["avg_win"]:
            f.append(f"悪い点: 平均損失 {abs(o['avg_loss']):,} 円が平均利益 {o['avg_win']:,} 円より大きい。損切りを浅くするか利確を伸ばす余地。")
        elif o["avg_win"]:
            f.append(f"良い点: 平均利益 {o['avg_win']:,} 円が平均損失 {abs(o['avg_loss']):,} 円を上回っている（損小利大）。")
        sl = next((r for r in out["breakdown"]["決済理由"] if r["group"] == "損切り"), None)
        if sl and sl["n"] / o["n"] > 0.55:
            f.append(f"悪い点: 決済の {sl['n'] / o['n'] * 100:.0f}% が損切り。エントリーの質（だまし）を絞り込む条件が必要かもしれない。")
        if out["max_losing_streak"] >= 6:
            f.append(f"注意: 最大 {out['max_losing_streak']} 連敗。")
    for name, rows in out["breakdown"].items():
        if name in ("決済理由",):
            continue
        big = [r for r in rows if r["n"] >= MIN_N and r["group"] != "不明"]
        if len(big) < 2:
            continue
        best, worst = big[0], big[-1]
        if best["net"] > 0:
            f.append(f"良い点［{name}］: 「{best['group']}」が {best['net']:+,} 円（{best['n']}件・勝率{best['win_rate']}%・PF {best['pf']}）。")
        if worst["net"] < 0:
            f.append(f"悪い点［{name}］: 「{worst['group']}」が {worst['net']:+,} 円（{worst['n']}件・勝率{worst['win_rate']}%・PF {worst['pf']}）。")
    if recent and o["n"] >= 20:
        r = out["recent_7d"]
        if r["n"] >= MIN_N and r["expectancy"] < o["expectancy"] - abs(o["expectancy"]):
            f.append(f"注意: 直近7日の1トレード平均 {r['expectancy']:+,} 円が通算 {o['expectancy']:+,} 円より明らかに悪化。相場の性質が変わった可能性。")
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join("docs", "data"))
    args = ap.parse_args()
    p = os.path.join(args.out, "trades.json")
    trades = json.load(open(p, encoding="utf-8")) if os.path.exists(p) else []
    res = analyze(trades)
    with open(os.path.join(args.out, "analysis.json"), "w", encoding="utf-8") as fh:
        json.dump(res, fh, ensure_ascii=False, indent=1)

    o = res["overall"]
    print(f"通算 {o['n']} 件 / 損益 {o['net']:+,} 円 / 勝率 {o['win_rate']}% / PF {o['pf']} / 1件平均 {o['expectancy']:+,} 円 / 最大連敗 {res['max_losing_streak']}")
    for name, rows in res["breakdown"].items():
        print(f"\n■ {name}")
        for r in rows:
            print(f"  {r['group']:<12} {r['n']:>4}件  勝率{r['win_rate']:>5}%  PF{r['pf']:>6}  損益{r['net']:>+10,} 円")
    print("\n■ 気づき")
    for x in res["findings"]:
        print("  - " + x)


if __name__ == "__main__":
    main()
