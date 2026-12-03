"""1つの手法を「学習期間（前半70%）」と「検証期間（後半30%）」に分けてバックテストする共通処理。

学習期間で良くても検証期間で崩れる手法は、過去に合わせ込みすぎ（過剰最適化）の疑いがあるため、
両方の期間で成績を見る。
"""

from fx.engine import Account, prepare_slot, run_slots, close_all, metrics

TRAIN_RATIO = 0.7
INITIAL_BALANCE = 200_000
LEVERAGE = 10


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
