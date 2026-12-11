"""盯 `TFTEoGStats.json`，每次改写就存一份快照 —— 验证它是不是局内实时数据。

背景：2026-12-10 实测发现这个文件在**对局进行中**每隔约 30~90 秒被改写
（07:58:56、07:59:19、08:00:38 … 直到 08:10:24），不像"只在赛后写一次"。
如果中途快照里的 `health` / `boardPieces` / `ffaStanding` 是**当时**的值，
它就是云顶局内唯一可用的本地数据通道。

用法（对局前启动，Ctrl+C 或跑满时长结束）：

    python watch_eog.py --interval 1 --hours 2

输出：
    eog_snap/eog_<时间>.json   每次内容变化保存的原始快照
    eog_poll.jsonl             结构化记录（每次变化的时间、关键字段摘要）

只读文件，不碰游戏/客户端。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
except Exception:
    pass

HERE = Path(__file__).resolve().parent
SRC = Path.home() / "AppData/Local/TFT/Saved/Logs/TFTEoGStats.json"
SNAP_DIR = HERE / "eog_snap"


def summarize(data: dict) -> dict:
    sb = data.get("statsBlock") or {}
    players = sb.get("players") or []
    rows = []
    for p in players:
        if not isinstance(p, dict):
            continue
        board = p.get("boardPieces") or []
        rows.append({
            "name": p.get("riotIdGameName") or p.get("summonerName"),
            "standing": p.get("ffaStanding"),
            "health": p.get("health"),
            "board": len(board),
            "stars": sorted({b.get("starLevel") for b in board if isinstance(b, dict)}),
        })
    return {
        "gameId": data.get("gameId"),
        "queue": data.get("queueType"),
        "length": sb.get("gameLengthSeconds"),
        "players": rows,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--interval", type=float, default=1.0)
    ap.add_argument("--hours", type=float, default=2.0)
    args = ap.parse_args()

    SNAP_DIR.mkdir(exist_ok=True)
    out = (HERE / "eog_poll.jsonl").open("a", encoding="utf-8")
    last_sig = None
    end = time.time() + args.hours * 3600
    print(f"盯 {SRC}")
    print(f"快照目录 {SNAP_DIR}，每 {args.interval}s 检查")
    try:
        while time.time() < end:
            if SRC.is_file():
                try:
                    raw = SRC.read_bytes()
                    sig = (len(raw), hashlib.md5(raw).hexdigest())
                except OSError:
                    sig = None
                if sig and sig != last_sig:
                    last_sig = sig
                    stamp = time.strftime("%H%M%S")
                    try:
                        data = json.loads(raw.decode("utf-8", "replace"))
                        (SNAP_DIR / f"eog_{stamp}.json").write_bytes(raw)
                        summary = summarize(data)
                        rec = {"t": time.strftime("%H:%M:%S"), "size": len(raw), **summary}
                        out.write(json.dumps(rec, ensure_ascii=False) + "\n")
                        out.flush()
                        ps = summary["players"]
                        line = " ".join(
                            f'{(p["name"] or "")[:6]}#{p["standing"]}:{p["health"]}/{p["board"]}'
                            for p in ps
                        )
                        print(f'[{rec["t"]}] len={summary["length"]}  {line}')
                    except Exception as exc:
                        print(f"[{stamp}] 解析失败（可能正在写）：{type(exc).__name__}")
            time.sleep(max(0.3, args.interval))
    except KeyboardInterrupt:
        pass
    finally:
        out.close()
        print("已停止。")
    return 0


if __name__ == "__main__":
    sys.exit(main())