"""ダッシュボードにメモを書き込む。

  python note.py run "今回の相場の見立てや、結果についてのコメント"
      → 最新の実行記録（実行ごとタブ）にメモを付ける
  python note.py journal "タイトル" "本文" [--adopted]
      → 調査メモ（手法・検証タブ）に追加。手法として strategies.py に取り入れた場合は --adopted
  python note.py lesson <実験ID> "何が分かったか・次に何を試すか" [--adopted]
      → 改善実験（experiment.py compare）に学びを記録。strategies.py に取り入れた場合は --adopted
"""

import json
import os
import sys
import time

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
    elif len(argv) >= 3 and argv[0] == "journal":
        j = load("journal.json", [])
        j.append({"time": int(time.time()), "title": argv[1], "body": argv[2], "adopted": "--adopted" in argv})
        save("journal.json", j[-200:])
    else:
        sys.exit(__doc__)
    print("書き込みました")


if __name__ == "__main__":
    main(sys.argv[1:])
