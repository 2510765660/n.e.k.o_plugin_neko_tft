"""真机自检：读云顶统计文件，确认能读到、认得出主人。

    python smoke_live.py

不需要 N.E.K.O。**在对局进行中运行**最有意义；不在对局时文件里是上一局
的残留数据，也能读，只是 `started/game_time` 不会动。

它会打印：
* 文件路径、mtime、大小
* gameId / 队列 / 对局时长
* 本机 PUUID 是否找到（通过客户端只读查询）
* 八个人的血量、名次、阵容、强化符文

这是排查"插件装了但没反应"最快的一步：如果这里读不到，插件里也读不到。
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
except Exception:
    pass

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

# 说明：这里必须先改写 sys.path 才能 import 插件包，所以下面的 import 放在
# 路径设置之后。ruff 的 E402 会报"import 不在文件顶部"，属于预期行为：
# 市场校验的 --select 里不含 E402，不会因此失败。


def main() -> int:
    from neko_tft.config import default_stats_path
    from neko_tft.game_model import TftState, is_stats_payload, load_name_map
    from neko_tft.lcu import _query_identity

    path = default_stats_path()
    print(f"统计文件：{path}")
    if not path.is_file():
        print("  ✗ 文件不存在。")
        print("    如果此刻没在打云顶，这是正常的；")
        print("    正在对局中仍不存在 → 可能是旧版客户端（2999 接口）或安装路径不同。")
        return 0
    st = path.stat()
    print(f"  mtime {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(st.st_mtime))}  "
          f"{st.st_size} 字节")

    try:
        data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except ValueError as exc:
        print(f"  ✗ 解析失败（可能正在写入）：{exc}")
        return 1
    if not is_stats_payload(data):
        print("  ✗ 这不是云顶统计块。")
        return 1

    puuid, name = _query_identity()
    print(f"本机：{name or '（没查到名字）'}  PUUID {puuid or '（没查到）'}")
    state = TftState.from_stats(
        data, my_puuid=puuid, my_name=name,
        champion_ids=load_name_map(HERE / "champion_ids.json"),
        champion_aliases=load_name_map(HERE / "champion_aliases.json"),
        item_names=load_name_map(HERE / "item_names.json"),
    )
    print(f"gameId {state.game_id}  队列 {state.queue_type}  "
          f"时长 {state.game_time_label}  已开始 {state.started}")
    print(f"名次：{state.standings_line()}")
    if state.me is None:
        print("  ⚠ 没认出主人（PUUID 为空或不在名单里），事件只能播全局的。")
    for p in state.players:
        mark = "  <== 我" if p is state.me else ""
        print(f"  {p.name:<14} {p.hp:>4} 血 第 {p.rank} 名  {p.board_text()}{mark}")
        if p.augments:
            print(f"      符文：{p.augments}")
    return 0


if __name__ == "__main__":
    sys.exit(main())