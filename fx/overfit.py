"""過剰最適化（たまたま過去に合っただけ）のチェック。標準ライブラリのみ。

たくさんの組み合わせを総当たりで試すと、実力が無くても「偶然いちばん良く見える」組み合わせが必ず出てくる。
それを見抜くために、次の2つを計算する。

PBO（Probability of Backtest Overfitting / Bailey, Borwein, López de Prado, Zhu 2015）
    期間を S 個のブロックに分け、半分のブロックで1位だった組み合わせが、残り半分でも上位に入るかを
    すべての分け方（S=10 なら 252 通り）で調べる。下位半分に落ちた割合が PBO。
    0.5 以上なら「総当たりで1位を選んでも、平均以下と変わらない」＝選び方が当てにならない。

DSR（Deflated Sharpe Ratio / Bailey, López de Prado 2014）
    試した組み合わせの数とばらつきから「偶然でも出てしまうシャープレシオ」を計算し、
    それを上回る確率を出す。試行回数が多いほど、また収益の分布が歪んでいるほど厳しくなる。
    0.95 以上なら、たくさん試したことを割り引いても偶然とは言いにくい。

収益は「日ごとの損益 ÷ 初期資金」（取引の無い日は 0、土日は除く）で計算する。
"""

import math
from itertools import combinations
from statistics import NormalDist

_N = NormalDist()
EULER = 0.5772156649015329
PBO_BLOCKS = 10


def daily_returns(trades, days, base):
    """days: 価格データがある日（UTC の通し日番号）の昇順リスト。"""
    pos = {d: i for i, d in enumerate(days)}
    r = [0.0] * len(days)
    for t in trades:
        i = pos.get(t["exit_t"] // 86400)
        if i is not None:
            r[i] += t["pnl"] / base
    return r


def sharpe(r):
    n = len(r)
    if n < 2:
        return 0.0
    m = sum(r) / n
    v = sum((x - m) ** 2 for x in r) / (n - 1)
    return m / math.sqrt(v) if v > 0 else 0.0


def moments(r):
    """歪度と尖度（正規分布で 0 と 3）。"""
    n = len(r)
    if n < 3:
        return 0.0, 3.0
    m = sum(r) / n
    v = sum((x - m) ** 2 for x in r) / n
    if v <= 0:
        return 0.0, 3.0
    s = math.sqrt(v)
    return (sum((x - m) ** 3 for x in r) / n / s ** 3,
            sum((x - m) ** 4 for x in r) / n / v ** 2)


def expected_max_sharpe(n_trials, var_sr):
    """実力ゼロの組み合わせを n_trials 個試したとき、偶然出る最大シャープレシオの期待値。"""
    if n_trials < 2 or var_sr <= 0:
        return 0.0
    a = _N.inv_cdf(1 - 1 / n_trials)
    b = _N.inv_cdf(1 - 1 / (n_trials * math.e))
    return math.sqrt(var_sr) * ((1 - EULER) * a + EULER * b)


def deflated_sharpe(r, n_trials, var_sr):
    """DSR（0〜1）。r: その組み合わせの日次リターン。"""
    T = len(r)
    sr = sharpe(r)
    if T < 3 or sr == 0:
        return 0.0
    sk, ku = moments(r)
    sr0 = expected_max_sharpe(n_trials, var_sr)
    den = 1 - sk * sr + (ku - 1) / 4 * sr * sr
    if den <= 0:
        den = 1e-12
    return _N.cdf((sr - sr0) * math.sqrt(T - 1) / math.sqrt(den))


def pbo(series_list, blocks=PBO_BLOCKS):
    """series_list: 組み合わせごとの日次リターン（同じ長さ）。PBO（0〜1）を返す。組み合わせが2未満なら None。"""
    N = len(series_list)
    if N < 2 or not series_list[0]:
        return None
    T = len(series_list[0])
    if T < blocks * 5:
        return None
    edges = [round(T * k / blocks) for k in range(blocks + 1)]
    # 組み合わせ×ブロックごとの 件数・合計・二乗和（連結したシャープレシオを素早く計算するため）
    agg = []
    for r in series_list:
        row = []
        for k in range(blocks):
            w = r[edges[k]:edges[k + 1]]
            row.append((len(w), sum(w), sum(x * x for x in w)))
        agg.append(row)

    def sr_of(row, idx):
        n = sum(row[k][0] for k in idx)
        s = sum(row[k][1] for k in idx)
        q = sum(row[k][2] for k in idx)
        if n < 2:
            return 0.0
        m = s / n
        v = (q - n * m * m) / (n - 1)
        return m / math.sqrt(v) if v > 1e-18 else 0.0

    allk = set(range(blocks))
    below = total = 0
    for is_idx in combinations(range(blocks), blocks // 2):
        oos_idx = tuple(allk - set(is_idx))
        is_sr = [sr_of(row, is_idx) for row in agg]
        best = max(range(N), key=lambda j: is_sr[j])
        oos = [sr_of(row, oos_idx) for row in agg]
        x = oos[best]
        rank = sum(1 for v in oos if v < x) + 0.5 * (sum(1 for v in oos if v == x) - 1) + 1
        w = rank / (N + 1)
        if math.log(w / (1 - w)) <= 0:
            below += 1
        total += 1
    return round(below / total, 3)
