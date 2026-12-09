"""シグナルの絞り込み条件（フィルター）。

どの手法のパラメータにも次のキーを足すだけで使えます（改善の実験用）。
  f_session : 取引する時間帯（日本時間）
      "tokyo"     9〜15時       "london"   16〜24時     "ny" 21〜翌6時
      "london_ny" 16〜翌6時     "no_tokyo" 東京時間(9〜15時)以外   "no_london" ロンドン時間(16〜24時)以外
  f_trend   : 整数N（2以上）。EMA(N) が24本前より上なら買いだけ、下なら売りだけ
  f_vol     : "high" = ATRが過去100本平均より大きい時だけ / "low" = 小さい時だけ
  f_dir     : "short" = 売りだけ / "long" = 買いだけ
  f_sma     : 整数N（2以上）。終値が SMA(N) より上なら買いだけ、下なら売りだけ（長めのトレンドの方向にだけ入る）

決められた値以外を書くとエラーで止まります（書き間違いが黙って別の意味になるのを防ぐため）。
新しいフィルターを足すときは FILTERS と VALID の両方に登録し、キー名は必ず "f_" で始めること。
"""

from fx.indicators import ema, atr, sma

SESSIONS = {
    "tokyo": lambda h: 9 <= h < 15,
    "london": lambda h: 16 <= h < 24,
    "ny": lambda h: h >= 21 or h < 6,
    "london_ny": lambda h: h >= 16 or h < 6,
    "no_tokyo": lambda h: not (9 <= h < 15),
    "no_london": lambda h: not (16 <= h < 24),
}


def jst_hour(t):
    """足が確定した時刻（＝次の足の始値で約定する時刻）の日本時間の「時」。"""
    return ((t + 3600) // 3600 + 9) % 24


def f_session(bars, sig, value):
    ok = SESSIONS[value]
    return [s if ok(jst_hour(b["t"])) else 0 for b, s in zip(bars, sig)]


def f_trend(bars, sig, n):
    e = ema([b["c"] for b in bars], int(n))
    out = []
    for i, s in enumerate(sig):
        if not s or i < 24 or e[i] is None or e[i - 24] is None:
            out.append(0)
            continue
        up = e[i] > e[i - 24]
        out.append(s if (s == 1 and up) or (s == -1 and not up) else 0)
    return out


def f_vol(bars, sig, value):
    a = atr(bars, 14)
    avg = sma([x or 0 for x in a], 100)
    out = []
    for i, s in enumerate(sig):
        if not s or a[i] is None or avg[i] is None:
            out.append(0)
            continue
        high = a[i] > avg[i]
        out.append(s if (value == "high") == high else 0)
    return out


def f_dir(bars, sig, value):
    """"short" = 売りだけ / "long" = 買いだけ。"""
    want = -1 if value == "short" else 1
    return [s if s == want else 0 for s in sig]


def f_sma(bars, sig, n):
    """終値が SMA(n) より上なら買いだけ、下なら売りだけ（i 本目までの終値だけを使う）。"""
    c = [b["c"] for b in bars]
    m = sma(c, int(n))
    out = []
    for i, s in enumerate(sig):
        if not s or m[i] is None:
            out.append(0)
            continue
        out.append(s if (s == 1 and c[i] > m[i]) or (s == -1 and c[i] < m[i]) else 0)
    return out


FILTERS = {"f_session": f_session, "f_trend": f_trend, "f_vol": f_vol, "f_dir": f_dir, "f_sma": f_sma}


def _int2(v):
    return isinstance(v, int) and not isinstance(v, bool) and v >= 2


# 各フィルターに書いてよい値。ここに無い値はエラーにする。
VALID = {
    "f_session": lambda v: v in SESSIONS,
    "f_trend": _int2,
    "f_vol": lambda v: v in ("high", "low"),
    "f_dir": lambda v: v in ("long", "short"),
    "f_sma": _int2,
}
HINT = {
    "f_session": " / ".join(SESSIONS),
    "f_trend": "2以上の整数（例: 100）",
    "f_vol": "high / low",
    "f_dir": "long / short",
    "f_sma": "2以上の整数（例: 200）",
}


def split_params(params):
    core = {k: v for k, v in params.items() if not k.startswith("f_")}
    flt = {k: v for k, v in params.items() if k.startswith("f_")}
    return core, flt


def validate(flt):
    for k, v in flt.items():
        if k not in FILTERS:
            raise ValueError(f"未知のフィルター {k!r}。使えるのは {', '.join(FILTERS)}")
        if not VALID[k](v):
            raise ValueError(f"{k} に {v!r} は使えません。使える値: {HINT[k]}")


def apply_filters(bars, sig, flt):
    validate(flt)
    for k, v in flt.items():
        sig = FILTERS[k](bars, sig, v)
    return sig
