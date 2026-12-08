"""ダッシュボードにメモを書き込む。

  python note.py run "今回の相場の見立てや、結果についてのコメント"
      → 最新の実行記録（実行ごとタブ）にメモを付ける
  python note.py journal "タイトル" "本文" [--adopted]
      → 調査メモ（手法・検証タブ）に追加。手法として strategies.py に取り入れた場合は --adopted
  python note.py lesson <実験ID> "何が分かったか・次に何を試すか" [--adopted]
      → 改善実験（experiment.py compare）に学びを記録。strategies.py に取り入れた場合は --adopted
  python note.py watch <開始> <終了> <通貨> <high|mid> "理由"
      → 世界情勢ウォッチの注意期間を追加（fx/watch.py）。時刻はタイムゾーン付きで書く
        例: python note.py watch 2026-12-10T18:00Z 2026-12-10T21:00Z USD high "FOMC 声明（19:00 UTC）の前後"
        通貨は USD,EUR,GBP,AUD,JPY をカンマ区切り。開始は今より後（過去にはさかのぼれない）、長さは72時間まで。
"""

import json
import os
import sys
import time
from datetime import datetime

from fx import watch as watchfx

OUT = os.environ.get("FX_OUT", os.path.join("docs", "data"))


def load(name, default):
    p = os.path.join(OUT, name)
    if os.path.exists(p):
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    return default


def save(name, obj):
    with open(os.path.join(OUT, name), "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)


def main(argv):
    if len(argv) >= 2 and argv[0] == "run":
        runs = load("runs.json", [])
        if not runs:
            sys.exit("実行記録がまだありません")
        runs[-1]["note"] = argv[1]
        save("runs.json", runs)
    elif len(argv) >= 3 and argv[0] == "lesson":
        exps = load("experiments.json", [])
        rec = next((e for e in exps if str(e["id"]) == argv[1]), None)
        if rec is None:
            sys.exit(f"実験 #{argv[1]} が見つかりません")
        if "--adopted" in argv and rec["verdict"] != "改善":
            sys.exit("「改善」と判定された実験だけ採用できます")
        rec["lesson"] = argv[2]
        rec["adopted"] = "--adopted" in argv
        save("experiments.json", exps)
    elif len(argv) >= 6 and argv[0] == "watch":
        def ts(s):
            d = datetime.fromisoformat(s.strip().replace("Z", "+00:00"))
            if d.tzinfo is None:
                sys.exit(f"時刻 {s!r} にタイムゾーンがありません（例: 2026-12-10T18:00Z / 2026-12-11T03:00+09:00）")
            return int(d.timestamp())
        now = int(time.time())
        a, b = ts(argv[1]), ts(argv[2])
        cur = [c.strip().upper() for c in argv[3].split(",") if c.strip()]
        if a < now:
            sys.exit("開始が今より前です。注意期間はこれから先の時間だけ書けます")
        if not a < b <= a + watchfx.MAX_HOURS * 3600:
            sys.exit(f"終了は開始より後、長さは {watchfx.MAX_HOURS} 時間以内にしてください")
        if not cur or any(c not in watchfx.CURRENCIES for c in cur):
            sys.exit(f"通貨は {', '.join(watchfx.CURRENCIES)} から選んでください")
        if argv[4] not in ("high", "mid"):
            sys.exit("強さは high（大きく荒れそう）か mid（やや注意）")
        w = watchfx.load(OUT, now)
        nid = max([x["id"] for x in w["windows"]] + [0]) + 1
        w["windows"].append({"id": nid, "made": now, "from": a, "until": b, "cur": cur,
                             "level": argv[4], "reason": argv[5]})
        w["windows"] = w["windows"][-500:]
        watchfx.save(OUT, w)
    elif len(argv) >= 3 and argv[0] == "journal":
        j = load("journal.json", [])
        j.append({"time": int(time.time()), "title": argv[1], "body": argv[2], "adopted": "--adopted" in argv})
        save("journal.json", j[-200:])
    else:
        sys.exit(__doc__)
    print("書き込みました")


if __name__ == "__main__":
    main(sys.argv[1:])
