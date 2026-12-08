"""価格データの取得（Yahoo Finance の1時間足・APIキー不要）。"""

import json
import math
import random
import time
import urllib.request

PAIRS = ["USDJPY", "EURJPY", "GBPJPY", "AUDJPY", "EURUSD", "GBPUSD", "AUDUSD"]

# 想定スプレッド（pips）。国内FX業者の標準的な水準を少し保守的にした値。
SPREAD_PIPS = {
    "USDJPY": 0.3, "EURJPY": 0.5, "GBPJPY": 1.0, "AUDJPY": 0.7,
    "EURUSD": 0.3, "GBPUSD": 0.8, "AUDUSD": 0.5,
}


def pip_size(pair):
    return 0.01 if pair.endswith("JPY") else 0.0001


def fetch_hourly(pair, days=200, retries=3):
    url = (
        f"https://query1.finance.yahoo.com/v8/finance/chart/{pair}=X"
        f"?interval=1h&range={days}d"
    )
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    last_err = None
    for attempt in range(retries):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                js = json.load(r)
            res = js["chart"]["result"][0]
            q = res["indicators"]["quote"][0]
            bars = []
            for t, o, h, l, c in zip(res["timestamp"], q["open"], q["high"], q["low"], q["close"]):
                if None in (o, h, l, c) or min(o, h, l, c) <= 0:
                    continue
                bars.append({"t": int(t), "o": o, "h": max(h, o, c), "l": min(l, o, c), "c": c})
            # 形成中の最新足は除外（確定足だけで判断する）
            now = time.time()
            bars = [b for b in bars if b["t"] + 3600 <= now]
            return bars
        except Exception as e:  # noqa: BLE001
            last_err = e
            time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"{pair} の価格取得に失敗: {last_err}")


def synthetic_hourly(pair, days=200, seed=0):
    """オフライン動作確認用のダミー価格（ランダムウォーク）。"""
    rnd = random.Random(f"{pair}-{seed}")
    base = {"USDJPY": 150, "EURJPY": 162, "GBPJPY": 190, "AUDJPY": 98,
            "EURUSD": 1.08, "GBPUSD": 1.27, "AUDUSD": 0.66}[pair]
    vol = base * 0.0012
    t0 = int(time.time() // 3600 * 3600) - days * 24 * 3600
    bars, p = [], base
    for k in range(days * 24):
        t = t0 + k * 3600
        if time.gmtime(t).tm_wday >= 5:
            continue
        o = p
        drift = math.sin(k / 150.0) * vol * 0.15
        c = o + rnd.gauss(drift, vol)
        h = max(o, c) + abs(rnd.gauss(0, vol * 0.5))
        l = min(o, c) - abs(rnd.gauss(0, vol * 0.5))
        bars.append({"t": t, "o": o, "h": h, "l": l, "c": c})
        p = c
    return bars
