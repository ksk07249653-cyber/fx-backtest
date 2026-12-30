"""売買手法（ストラテジー）の定義。

各手法は「足ごとのシグナル配列」を返す関数です。
  +1 = 買い, -1 = 売り, 0 = 何もしない
シグナルは i 本目の足の終値時点で確定し、エンジンは i+1 本目の始値で約定させます。
（i 本目より未来のデータは使わないこと＝先読み禁止）

新しい手法を追加するとき:
  1. シグナル関数を書く（引数: bars, **params / 戻り値: len(bars) の list）
  2. STRATEGIES に {"label": 日本語名, "func": 関数, "grid": [パラメータの候補...]} を追加
  3. python run.py --selftest で動作確認

改善を取り入れるとき（experiment.py で「改善」と判定されたものだけ）:
  - 絞り込み条件: grid の候補に f_session / f_trend / f_vol を足す（fx/filters.py 参照）
  - 決済方法: その手法に "exits": [...] を足す（無ければ EXIT_GRID を使う）。
      使えるキー: sl_atr, tp_atr（必須）, trail_atr（トレーリングストップ）, max_bars（最長保有本数）
  - 1手法あたり grid × exits は 24 通り以内に保つ。増えすぎたら成績の悪い候補から外す。

"trial": True の手法は「試験中」: 総当たり検証（採用の候補）には入らず、experiment.py でだけ使える。
本採用は walkforward.py の判定が「改善」だった場合だけ（"trial" を消す）。
"""

import calendar
import time

from fx.indicators import sma, ema, rsi, stdev, highest, lowest


def ma_cross(bars, fast, slow):
    """移動平均クロス: 短期EMAが長期EMAを上抜けで買い、下抜けで売り。"""
    c = [b["c"] for b in bars]
    f, s = ema(c, fast), ema(c, slow)
    sig = [0] * len(c)
    for i in range(1, len(c)):
        if None in (f[i], s[i], f[i - 1], s[i - 1]):
            continue
        if f[i - 1] <= s[i - 1] and f[i] > s[i]:
            sig[i] = 1
        elif f[i - 1] >= s[i - 1] and f[i] < s[i]:
            sig[i] = -1
    return sig


def rsi_reversion(bars, period, low, high, trend):
    """RSI逆張り: 売られすぎで買い、買われすぎで売り。
    trend>0 のときは、その期間のSMAの方向にだけ入る（順張りフィルター）。"""
    c = [b["c"] for b in bars]
    r = rsi(c, period)
    t = sma(c, trend) if trend else None
    sig = [0] * len(c)
    for i in range(1, len(c)):
        if r[i] is None or r[i - 1] is None:
            continue
        up_ok = dn_ok = True
        if t is not None:
            if t[i] is None:
                continue
            up_ok, dn_ok = c[i] > t[i], c[i] < t[i]
        if r[i - 1] < low <= r[i] and up_ok:
            sig[i] = 1
        elif r[i - 1] > high >= r[i] and dn_ok:
            sig[i] = -1
    return sig


def breakout(bars, lookback):
    """ドンチャン・ブレイクアウト: 過去N本の高値を終値で抜けたら買い、安値を割ったら売り。"""
    h = [b["h"] for b in bars]
    l = [b["l"] for b in bars]
    c = [b["c"] for b in bars]
    hh, ll = highest(h, lookback), lowest(l, lookback)
    sig = [0] * len(c)
    for i in range(1, len(c)):
        if hh[i - 1] is None:
            continue
        if c[i] > hh[i - 1]:
            sig[i] = 1
        elif c[i] < ll[i - 1]:
            sig[i] = -1
    return sig


def bollinger_reversion(bars, period, k):
    """ボリンジャーバンド逆張り: -kσの外から内に戻ったら買い、+kσの外から戻ったら売り。"""
    c = [b["c"] for b in bars]
    m, sd = sma(c, period), stdev(c, period)
    sig = [0] * len(c)
    for i in range(1, len(c)):
        if m[i] is None or m[i - 1] is None:
            continue
        lo0, hi0 = m[i - 1] - k * sd[i - 1], m[i - 1] + k * sd[i - 1]
        lo1, hi1 = m[i] - k * sd[i], m[i] + k * sd[i]
        if c[i - 1] < lo0 and c[i] >= lo1:
            sig[i] = 1
        elif c[i - 1] > hi0 and c[i] <= hi1:
            sig[i] = -1
    return sig


def rsi2_pullback(bars, trend, low, high):
    """RSI(2)押し目買い（コナーズ流）: 長期SMAの方向に沿い、RSI(2)が極端に振れたら逆張りで入る。
    終値がSMA(trend)より上でRSI(2)<low → 買い、下でRSI(2)>high → 売り。"""
    c = [b["c"] for b in bars]
    r, m = rsi(c, 2), sma(c, trend)
    sig = [0] * len(c)
    for i in range(1, len(c)):
        if r[i] is None or r[i - 1] is None or m[i] is None:
            continue
        if c[i] > m[i] and r[i] < low <= r[i - 1]:
            sig[i] = 1
        elif c[i] < m[i] and r[i] > high >= r[i - 1]:
            sig[i] = -1
    return sig


def bb_squeeze(bars, period, look):
    """ボリンジャー・スクイーズ（ボラ収縮後の拡大）: 直前のバンド幅が過去look本で最小級
    （最小の1.1倍以内）のとき、終値が前足の+2σを上抜けで買い、-2σを下抜けで売り。"""
    c = [b["c"] for b in bars]
    m, sd = sma(c, period), stdev(c, period)
    w = [None if (m[i] is None or sd[i] is None or m[i] == 0) else 4 * sd[i] / m[i] for i in range(len(c))]
    sig = [0] * len(c)
    for i in range(period + look, len(c)):
        win = w[i - 1 - look:i]
        if w[i - 1] is None or any(x is None for x in win):
            continue
        if w[i - 1] > min(win) * 1.1:
            continue
        if c[i] > m[i - 1] + 2 * sd[i - 1]:
            sig[i] = 1
        elif c[i] < m[i - 1] - 2 * sd[i - 1]:
            sig[i] = -1
    return sig


_UK_DST = {}


def uk_offset(t):
    """英国の UTC からの時差（夏時間 = 3月最終日曜 01:00 UTC 〜 10月最終日曜 01:00 UTC は 1、それ以外は 0）。"""
    y = time.gmtime(t).tm_year
    if y not in _UK_DST:
        def last_sunday(month):
            d = calendar.monthrange(y, month)[1]
            while calendar.weekday(y, month, d) != 6:
                d -= 1
            return calendar.timegm((y, month, d, 1, 0, 0))
        _UK_DST[y] = (last_sunday(3), last_sunday(10))
    a, b = _UK_DST[y]
    return 1 if a <= t < b else 0


def london_breakout(bars, range_hours, window):
    """ロンドン・ブレイクアウト（出典: je-suis-tm/quant-trading の London Breakout）。
    ロンドン市場が開く直前（英国時間 8時までの range_hours 時間）の高値・安値を記録し、
    8時から window 時間のうちに、終値でその高値を上抜けたら買い・安値を割ったら売り。1日1回まで。
    使うのは i 本目までの確定足だけ（先読みなし）。夏時間は英国の規則で切り替える。"""
    sig = [0] * len(bars)
    day, hi, lo, n_rng, done = None, None, None, 0, False
    for i, b in enumerate(bars):
        lt = b["t"] + uk_offset(b["t"]) * 3600
        d, h = lt // 86400, (lt // 3600) % 24
        if d != day:
            day, hi, lo, n_rng, done = d, None, None, 0, False
        if 8 - range_hours <= h < 8:
            hi = b["h"] if hi is None else max(hi, b["h"])
            lo = b["l"] if lo is None else min(lo, b["l"])
            n_rng += 1
        elif 8 <= h < 8 + window and not done and n_rng == range_hours:
            if b["c"] > hi:
                sig[i], done = 1, True
            elif b["c"] < lo:
                sig[i], done = -1, True
    return sig


def dual_thrust(bars, n, k):
    """デュアル・スラスト（Michael Chalek 考案。出典: je-suis-tm/quant-trading、QuantConnect の解説）。
    1日（22時 UTC 区切り＝NYの引け）の始値から、直近 n 日の値幅 Range = max(最高値−最安終値, 最高終値−最安値) の
    k 倍だけ上を終値で上抜けたら買い、k 倍だけ下を割ったら売り。使うのは前日までの日足と当日の始値だけ。"""
    sig = [0] * len(bars)
    days = []          # 確定した日足 [高値, 安値, 終値]
    cur = None         # 当日 [日番号, 始値, 高値, 安値, 終値]
    for i, b in enumerate(bars):
        d = (b["t"] + 2 * 3600) // 86400
        if cur is None or d != cur[0]:
            if cur is not None:
                days.append((cur[2], cur[3], cur[4]))
            cur = [d, b["o"], b["h"], b["l"], b["c"]]
            prev_c = b["o"]
        else:
            prev_c = bars[i - 1]["c"]
            cur[2], cur[3], cur[4] = max(cur[2], b["h"]), min(cur[3], b["l"]), b["c"]
        if len(days) < n:
            continue
        w = days[-n:]
        hh, ll = max(x[0] for x in w), min(x[1] for x in w)
        hc, lc = max(x[2] for x in w), min(x[2] for x in w)
        rng = max(hh - lc, hc - ll)
        up, dn = cur[1] + k * rng, cur[1] - k * rng
        if b["c"] > up >= prev_c:
            sig[i] = 1
        elif b["c"] < dn <= prev_c:
            sig[i] = -1
    return sig


def nr_breakout(bars, n):
    """NRn ブレイクアウト（Crabel）: 直前の足の値幅が過去n本で最小（狭い足）なら、
    次の足の終値がその狭い足の高値を上抜けで買い、安値を下抜けで売り。"""
    sig = [0] * len(bars)
    for i in range(n + 1, len(bars)):
        rng = [bars[j]["h"] - bars[j]["l"] for j in range(i - n, i)]
        if rng[-1] > min(rng):
            continue
        nb = bars[i - 1]
        if bars[i]["c"] > nb["h"]:
            sig[i] = 1
        elif bars[i]["c"] < nb["l"]:
            sig[i] = -1
    return sig


def inside_bar_breakout(bars, n):
    """インサイドバー・ブレイクアウト: 直前の足が、その前の足の高値安値の内側に収まる（値幅が縮小）状態で、
    かつ直前の足が過去n本の平均値幅より小さいとき、今の足の終値が直前の足の高値を上抜けで買い、安値を下抜けで売り。"""
    sig = [0] * len(bars)
    for i in range(n + 2, len(bars)):
        pb, ppb = bars[i - 1], bars[i - 2]
        if not (pb["h"] <= ppb["h"] and pb["l"] >= ppb["l"]):
            continue
        avg = sum(bars[j]["h"] - bars[j]["l"] for j in range(i - 1 - n, i - 1)) / n
        if pb["h"] - pb["l"] > avg:
            continue
        if bars[i]["c"] > pb["h"]:
            sig[i] = 1
        elif bars[i]["c"] < pb["l"]:
            sig[i] = -1
    return sig


def _grid(**axes):
    keys = list(axes)
    out = [{}]
    for k in keys:
        out = [dict(d, **{k: v}) for d in out for v in axes[k]]
    return out


STRATEGIES = {
    "ma_cross": {
        "label": "移動平均クロス",
        "func": ma_cross,
        "grid": [dict(fast=f, slow=sl, **d) for f, sl in [(5, 30), (5, 50), (10, 30), (10, 50)] for d in ({}, {"f_dir": "short"})],
        "exits": [
            {"sl_atr": 1.5, "tp_atr": 2.0},
            {"sl_atr": 1.5, "tp_atr": 3.0, "trail_atr": 1.5},
            {"sl_atr": 1.5, "tp_atr": 3.0, "trail_atr": 2.0},
        ],
    },
    "rsi_reversion": {
        "label": "RSI逆張り",
        "func": rsi_reversion,
        "grid": _grid(period=[14], low=[25, 30], high=[70, 75], trend=[0])
        + _grid(period=[14], low=[25], high=[70, 75], trend=[200])
        + [{"period": 14, "low": 25, "high": 70, "trend": 0, "f_vol": "high", "f_session": "no_london"}],
        "exits": [
            {"sl_atr": 1.5, "tp_atr": 2.0},
            {"sl_atr": 2.0, "tp_atr": 3.0},
            {"sl_atr": 1.5, "tp_atr": 3.0, "trail_atr": 1.5},
        ],
    },
    "breakout": {
        "label": "ブレイクアウト",
        "func": breakout,
        "grid": [dict(lookback=lb, **d) for lb in [20, 60] for d in ({}, {"f_dir": "short"}, {"f_dir": "short", "f_vol": "high"})],
        "exits": [
            {"sl_atr": 1.5, "tp_atr": 2.0},
            {"sl_atr": 2.0, "tp_atr": 3.0},
            {"sl_atr": 1.5, "tp_atr": 3.0, "trail_atr": 1.5},
        ],
    },
    "rsi2_pullback": {
        "label": "RSI(2)押し目",
        "func": rsi2_pullback,
        "grid": _grid(trend=[100, 200], low=[10, 20], high=[80, 90]) + [{"trend": 200, "low": 20, "high": 80, "f_session": "no_tokyo"}],
    },
    "bb_squeeze": {
        "label": "ボリンジャー・スクイーズ",
        "func": bb_squeeze,
        "grid": _grid(period=[20, 40], look=[60, 120, 240]) + [{"period": 20, "look": 120, "f_dir": "short"}],
    },
    "bollinger_reversion": {
        "label": "ボリンジャー逆張り",
        "func": bollinger_reversion,
        "grid": _grid(period=[20, 40], k=[2.0, 2.5]) + [{"period": 20, "k": 2.0, "f_vol": "high"}, {"period": 20, "k": 2.5, "f_vol": "high"}],
        "exits": [
            {"sl_atr": 1.5, "tp_atr": 2.0},
            {"sl_atr": 2.0, "tp_atr": 3.0},
            {"sl_atr": 1.5, "tp_atr": 3.0},
        ],
    },
    "london_breakout": {
        "label": "ロンドン・ブレイクアウト",
        "func": london_breakout,
        "grid": _grid(range_hours=[1, 3, 6], window=[4, 8]),
        "exits": [
            {"sl_atr": 1.5, "tp_atr": 2.0},
            {"sl_atr": 2.0, "tp_atr": 3.0},
            {"sl_atr": 1.5, "tp_atr": 2.0, "max_bars": 10},
        ],
    },
    "dual_thrust": {
        "label": "デュアル・スラスト",
        "func": dual_thrust,
        "grid": _grid(n=[2, 4], k=[0.3, 0.5, 0.7]) + [{"n": 4, "k": 0.5, "f_dir": "short"}, {"n": 4, "k": 0.5, "f_dir": "short", "f_vol": "high"}],
    },
    "nr_breakout": {
        "label": "NRブレイクアウト",
        "func": nr_breakout,
        "trial": True,  # 2026-12 追加。ウォークフォワード検証で勝ったら本採用
        "grid": [dict(n=n, **d) for n in [4, 7] for d in ({}, {"f_dir": "short"}, {"f_vol": "high"}, {"f_trend": 100})],
    },
    "inside_bar": {
        "label": "インサイドバー・ブレイクアウト",
        "func": inside_bar_breakout,
        "trial": True,  # 2026-12-16 追加。ウォークフォワード検証で勝ったら本採用
        "grid": [dict(n=n, **d) for n in [5, 10] for d in ({}, {"f_dir": "short"}, {"f_vol": "high"}, {"f_trend": 100}, {"f_dir": "short", "f_vol": "high"})],
    },
}

# 決済ルールの候補（ATRの何倍で損切り・利確するか）。全手法に掛け合わせて検証します。
EXIT_GRID = [
    {"sl_atr": 1.5, "tp_atr": 2.0},
    {"sl_atr": 2.0, "tp_atr": 3.0},
]
