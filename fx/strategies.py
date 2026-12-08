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
"""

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
            {"sl_atr": 2.0, "tp_atr": 3.0},
            {"sl_atr": 1.5, "tp_atr": 3.0, "trail_atr": 1.5},
        ],
    },
    "rsi_reversion": {
        "label": "RSI逆張り",
        "func": rsi_reversion,
        "grid": _grid(period=[14], low=[25, 30], high=[70, 75], trend=[0, 200]),
    },
    "breakout": {
        "label": "ブレイクアウト",
        "func": breakout,
        "grid": [dict(lookback=lb, **d) for lb in [20, 40, 60, 120] for d in ({}, {"f_dir": "short"})],
    },
    "rsi2_pullback": {
        "label": "RSI(2)押し目",
        "func": rsi2_pullback,
        "grid": _grid(trend=[100, 200], low=[10, 20], high=[80, 90]) + _grid(trend=[200], low=[10, 20], high=[80, 90], f_dir=["short"]),
    },
    "bb_squeeze": {
        "label": "ボリンジャー・スクイーズ",
        "func": bb_squeeze,
        "grid": _grid(period=[20, 40], look=[60, 120, 240]),
    },
    "bollinger_reversion": {
        "label": "ボリンジャー逆張り",
        "func": bollinger_reversion,
        "grid": _grid(period=[20, 40], k=[2.0, 2.5]) + [{"period": 20, "k": 2.0, "f_vol": "high"}, {"period": 20, "k": 2.5, "f_vol": "high"}],
    },
}

# 決済ルールの候補（ATRの何倍で損切り・利確するか）。全手法に掛け合わせて検証します。
EXIT_GRID = [
    {"sl_atr": 1.5, "tp_atr": 2.0},
    {"sl_atr": 2.0, "tp_atr": 3.0},
]
