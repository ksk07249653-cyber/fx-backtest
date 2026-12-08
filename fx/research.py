"""1つの手法を「学習期間（前半70%）」と「検証期間（後半30%）」に分けてバックテストする共通処理と、
総当たり検証 → 採用する手法の選び方。

学習期間で良くても検証期間で崩れる手法は、過去に合わせ込みすぎ（過剰最適化）の疑いがあるため、
両方の期間で成績を見る。さらに PBO で「たまたま良く見えただけ」の手法を外す（fx/overfit.py）。
  - PBO: そのペアで総当たりの1位を選ぶやり方が当てにならない（0.5以上）なら、そのペアからは採用しない
参考として記録・表示するもの（採用の判定には使わない）:
  - DSR: たくさん試したことを割り引いても偶然ではない確率
  - 長期: 取得できる全期間（約2年半〜3年）で通したときの成績
    （価格は Yahoo Finance の1時間足。Dukascopy の無料データも検討したが、2026年11月時点で
      配信サーバーがすべての要求を拒否していたため使っていない）

この選び方は、過去78週を毎週選び直して翌週を売買するウォークフォワード検証（2026年12月）で決めた:
  今までの選び方 +4,495円 → PBO除外を追加 +55,942円（最大の落ち込み 100,147円 → 81,286円）。
  「長期で負けている手法を外す」も足すと、かえって成績が悪化したため、判定には使わない。

"trial": True の手法（試験中）は総当たり検証に入れない（採用されない）。experiment.py では使える。
本採用するかは walkforward.py で「入れた場合」と「入れない場合」を比べて決める。
"""

from fx import overfit as of
from fx.engine import Account, prepare_slot, run_slots, close_all, metrics, describe
from fx.strategies import STRATEGIES, EXIT_GRID

TRAIN_RATIO = 0.7
INITIAL_BALANCE = 200_000
LEVERAGE = 10
USE_PBO = True       # PBO が高いペアからは採用しない
USE_LONG = False     # True にすると全期間で負けている手法を採用しない（検証で悪化したため使わない）
PBO_MAX = 0.5        # これ以上のペアからは採用しない
LONG_MIN_PF = 1.0    # 全期間で通したときのプロフィットファクターの下限（損益もプラスが必要）


def evaluate(pair, bars, strat, params, exit_rule, conv, keep_trades=False):
    slot = prepare_slot(pair, bars, strat, params, exit_rule)
    split_t = bars[int(len(bars) * TRAIN_RATIO)]["t"]
    out = {"key": slot["key"]}
    for name, a_t, b_t in (("train", 0, split_t), ("test", split_t, bars[-1]["t"])):
        acc = Account(INITIAL_BALANCE, LEVERAGE)
        run_slots(acc, [slot], conv, a_t, b_t)
        close_all(acc, [slot], conv, b_t)
        out[name] = metrics(acc.closed, INITIAL_BALANCE)
        if keep_trades:
            out[name + "_trades"] = acc.closed
    return out


def evaluate_whole(pair, bars, strat, params, exit_rule, conv):
    """期間を分けずに通しでバックテストした成績（長期の裏付け用）。"""
    slot = prepare_slot(pair, bars, strat, params, exit_rule)
    acc = Account(INITIAL_BALANCE, LEVERAGE)
    run_slots(acc, [slot], conv, 0)
    close_all(acc, [slot], conv, bars[-1]["t"])
    m = metrics(acc.closed, INITIAL_BALANCE)
    m["days"] = round((bars[-1]["t"] - bars[0]["t"]) / 86400)
    return m


def passes(row):
    tr, te = row["train"], row["test"]
    return (tr["trades"] >= 10 and te["trades"] >= 4 and tr["ret_pct"] > 0
            and te["ret_pct"] > 0 and te["pf"] >= 1.1)


def score(row):
    """期間の長さで割って比べ、悪い方を点数にする（片方の期間だけ良い手法を避ける）。"""
    if not passes(row):
        return None
    tr, te = row["train"], row["test"]
    return round(min(tr["ret_pct"] / TRAIN_RATIO, te["ret_pct"] / (1 - TRAIN_RATIO)), 2)


def research_all(data, conv, include_trial=(), exclude=()):
    """全ペア × 全手法 × 全パラメータ × 全決済方法を検証し、過剰最適化の指標も付ける。
    試験中の手法は include_trial に名前を入れたときだけ検証する。exclude の手法は検証しない。"""
    rows, series = [], []
    for pair, bars in data.items():
        if len(bars) < 300:
            continue
        days = sorted({b["t"] // 86400 for b in bars})
        for strat, spec in STRATEGIES.items():
            if strat in exclude or (spec.get("trial") and strat not in include_trial):
                continue
            for params in spec["grid"]:
                for ex in spec.get("exits", EXIT_GRID):
                    ev = evaluate(pair, bars, strat, params, ex, conv, keep_trades=True)
                    r = of.daily_returns(ev["train_trades"] + ev["test_trades"], days, INITIAL_BALANCE)
                    row = {"pair": pair, "strat": strat, "label": spec["label"], "params": params,
                           "exit": ex, "key": ev["key"], "desc": describe(strat, params, ex),
                           "train": ev["train"], "test": ev["test"]}
                    row["score"] = score(row)
                    row["sr"] = of.sharpe(r)
                    rows.append(row)
                    series.append(r)
    n = len(rows)
    srs = [r["sr"] for r in rows]
    mean = sum(srs) / n if n else 0
    var = sum((s - mean) ** 2 for s in srs) / (n - 1) if n > 1 else 0
    pbo = {}
    for pair in data:
        idx = [i for i, r in enumerate(rows) if r["pair"] == pair]
        if idx:
            pbo[pair] = of.pbo([series[i] for i in idx])
    for i, row in enumerate(rows):
        row["pbo"] = pbo.get(row["pair"])
        row["dsr"] = round(of.deflated_sharpe(series[i], n, var), 3) if row["score"] is not None else None
        row["sr"] = round(row["sr"], 4)
    info = {"trials": n, "sr_var": round(var, 6), "sr_expected_max": round(of.expected_max_sharpe(n, var), 4),
            "pbo": pbo, "pbo_max": PBO_MAX, "long_min_pf": LONG_MIN_PF}
    return rows, info


def select(rows, max_active, long_data=None, long_conv=None, use_pbo=True, use_long=True):
    """点数の高い順に、1ペア1手法・最大 max_active 件まで採用する。
    PBO が高いペア（use_long なら長期で負けている手法も）は飛ばす（飛ばした理由は row["reject"] に残す）。"""
    ranked = sorted([r for r in rows if r["score"] is not None], key=lambda r: -r["score"])
    active, used = [], set()
    for r in ranked:
        if len(active) >= max_active:
            break
        if r["pair"] in used:
            continue
        if use_pbo and r.get("pbo") is not None and r["pbo"] >= PBO_MAX:
            r["reject"] = f"PBO {r['pbo']}（このペアは総当たりの1位が当てにならない）"
            continue
        if long_data and r["pair"] in long_data:
            m = evaluate_whole(r["pair"], long_data[r["pair"]], r["strat"], r["params"], r["exit"], long_conv)
            r["long"] = m
            if use_long and (m["net"] <= 0 or m["pf"] < LONG_MIN_PF):
                r["reject"] = f"長期（{m['days']}日）で損益 {m['net']:+,} 円・PF {m['pf']}"
                continue
        active.append({k: r.get(k) for k in ("pair", "strat", "label", "params", "exit", "key", "desc",
                                              "score", "dsr", "pbo", "long")})
        used.add(r["pair"])
    return ranked, active
