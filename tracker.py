"""两份云顶快照之间的差异检测器。

数据源是 `TFTEoGStats.json`：客户端每隔约 30~70 秒落盘一份**全量**快照，
所以"发生了什么"= 前后两份快照比出来的差异。

这个模块不碰文件、不碰宿主、不碰配置：阈值由调用方传进来，它只负责
"发生了什么"。文件里**没有**等级、金币、连胜、回合号，所以这里也不产出
这些变化 —— 绝不猜。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .game_model import TftState, name_key

CHANGE_GAME_START = "game_start"
CHANGE_MY_ELIMINATION = "my_elimination"
CHANGE_ELIMINATION = "elimination"
CHANGE_LOW_HP = "low_hp"
CHANGE_STAR_UP = "star_up"
CHANGE_AUGMENT = "augment"


@dataclass
class Change:
    kind: str
    player: Any = None
    payload: dict[str, Any] = field(default_factory=dict)


@dataclass
class Thresholds:
    low_hp_thresholds: tuple[int, ...] = (40, 20)
    # 双人模式用另一套阈值（默认 30 / 1）。
    low_hp_thresholds_double_up: tuple[int, ...] = (30, 1)
    low_hp_others: bool = False
    # 高阈值播报后这么久（对局秒）内再触发更低阈值就不播（避免两条挨太近）。
    low_hp_suppress: float = 120.0
    streak_milestones: tuple[int, ...] = ()   # 文件无连胜数据，保留字段不启用
    announce_star_up: bool = True
    # 只播 ★3：★2 每局几十次，播出来纯噪音（仍记入最近事件，聊天可问）。
    # 3 = 只报三星；2 = 恢复"我 ★2 也报"，别人仍只报 ★3。
    star_min_star: int = 3
    only_star_3_for_others: bool = True
    announce_eliminations: bool = True
    announce_my_elimination: bool = True
    announce_augments: bool = True


class _Memory:
    __slots__ = (
        "hp", "rank", "stars", "augments", "eliminated", "crossed_thresholds",
        "low_cost_star_said", "last_low_hp_at", "last_low_hp_threshold",
    )

    def __init__(self) -> None:
        self.hp = -1
        self.rank = -1
        self.stars: dict[str, int] = {}
        self.augments: int = 0
        self.eliminated = False
        self.crossed_thresholds: set[int] = set()
        # 别人（非主人）的 1/2 费三星：每个玩家一局只播一次。
        self.low_cost_star_said = False
        # 上次低血阈值播报的时刻与阈值（低一档在 2 分钟内不播）。
        self.last_low_hp_at = float("-inf")
        self.last_low_hp_threshold = 10**9


class DiffTracker:
    def __init__(self, thresholds: Thresholds | None = None) -> None:
        self.thresholds = thresholds or Thresholds()
        self._mem: dict[str, _Memory] = {}
        self._game_id = 0
        self._started = False
        # 双人模式已播过"整队出局"的队伍 key（名次对），防止两人各播一次。
        self._reported_teams: set[int] = set()

    def update_thresholds(self, thresholds: Thresholds) -> None:
        self.thresholds = thresholds

    def reset(self) -> None:
        self._mem.clear()
        self._game_id = 0
        self._started = False
        self._reported_teams.clear()
        # 双人模式已播过"整队出局"的队伍 key（名次对），防止两人各播一次。
        self._reported_teams: set[int] = set()

    def is_new_game(self, prev: TftState | None, cur: TftState) -> bool:
        if prev is None:
            return False
        if cur.game_id and prev.game_id and cur.game_id != prev.game_id:
            return True
        # 同一局内 gameLengthSeconds 只增不减。
        if prev.game_time > 0 and cur.game_time + 3 < prev.game_time:
            return True
        return False

    def diff(
        self,
        prev: TftState | None,
        cur: TftState,
        *,
        emit_game_start: bool = False,
    ) -> list[Change]:
        """比较两份快照。``prev is None`` 时只记账，不产生变化。"""
        changes: list[Change] = []
        if cur.game_id and cur.game_id != self._game_id:
            self._mem.clear()
            self._game_id = cur.game_id
            self._started = False

        # 加载阶段（所有人 -1 血）不产生任何变化，也不记账。
        if not cur.started:
            return changes

        if not self._started:
            self._started = True
            if emit_game_start or prev is not None:
                changes.append(Change(CHANGE_GAME_START))

        if prev is None or not prev.started:
            self._snapshot(cur)
            return changes

        self._diff_players(cur, changes)
        return changes

    def _diff_players(self, cur: TftState, out: list[Change]) -> None:
        th = self.thresholds
        for player in cur.players:
            key = name_key(player.name) or player.puuid
            if not key:
                continue
            mem = self._mem.get(key)
            if mem is None:
                # 新出现的人：记账不报。
                self._remember(self._mem.setdefault(key, _Memory()), player)
                continue
            mine = cur.me is not None and player is cur.me

            # 出局（只报一次；死人的棋盘仍保留，继续检测会误报升星）
            if player.is_dead:
                if cur.is_double_up:
                    # 双人：一人倒下 = 整队出局。按**队伍**报一次，
                    # 两个人先后倒下也只报一次。
                    team = cur.team_of(player)
                    if team is not None and team.key not in self._reported_teams:
                        self._reported_teams.add(team.key)
                        my_team = cur.team_of(cur.me)
                        if my_team is not None and my_team.key == team.key:
                            if th.announce_my_elimination:
                                out.append(Change(
                                    CHANGE_MY_ELIMINATION, cur.me,
                                    {"rank": team.team_rank,
                                     "alive": len(cur.alive_teams),
                                     "team": team.label()},
                                ))
                        elif th.announce_eliminations:
                            out.append(Change(
                                CHANGE_ELIMINATION, player,
                                {"rank": team.team_rank,
                                 "alive": len(cur.alive_teams),
                                 "team": team.label()},
                            ))
                    mem.eliminated = True
                    self._remember(mem, player)
                    continue

                if not mem.eliminated:
                    mem.eliminated = True
                    if mine and th.announce_my_elimination:
                        out.append(Change(CHANGE_MY_ELIMINATION, player,
                                          {"rank": player.rank, "alive": cur.alive_count}))
                    elif not mine and th.announce_eliminations:
                        out.append(Change(CHANGE_ELIMINATION, player,
                                          {"rank": player.rank, "alive": cur.alive_count}))
                self._remember(mem, player)
                continue

            # 血量阈值：只在"这次跌破"时报一次，每阈值每局一次。
            if mine or th.low_hp_others:
                hp = player.hp
                thresholds = (
                    th.low_hp_thresholds_double_up
                    if cur.is_double_up
                    else th.low_hp_thresholds
                )
                for threshold in sorted(thresholds, reverse=True):
                    if threshold in mem.crossed_thresholds:
                        continue
                    if mem.hp > threshold >= hp > 0:
                        mem.crossed_thresholds.add(threshold)
                        # 高阈值刚播过、2 分钟内又触发更低阈值：不播
                        # （仍标记为已触发，避免下一次轮询再冒出来）。
                        if (
                            cur.game_time - mem.last_low_hp_at <= th.low_hp_suppress
                            and threshold < mem.last_low_hp_threshold
                        ):
                            break
                        mem.last_low_hp_at = cur.game_time
                        mem.last_low_hp_threshold = threshold
                        out.append(Change(CHANGE_LOW_HP, player,
                                          {"hp": hp, "threshold": threshold}))
                        break

            # 升星：同名英雄的最高星级上升。
            # champion -> (最高星级, 费用)。费用要一起带出去：4/5 费三星是特殊播报。
            best: dict[str, tuple[int, int]] = {}
            for u in player.units:
                prev_star, prev_price = best.get(u.champion, (0, 0))
                best[u.champion] = (max(prev_star, u.star), max(prev_price, u.price))
            for champion, (star, price) in best.items():
                before = mem.stars.get(champion, 1)
                if star <= before:
                    continue
                payload = {
                    "champion": champion, "star": star, "price": price,
                    "teammate": bool(cur.is_teammate(player.name)),
                }
                if mine or payload["teammate"]:
                    # 主人和队友一样：每次三星都说（门槛由 star_min_star 控制），
                    # 1/2 费也不限量。
                    if star >= th.star_min_star:
                        out.append(Change(CHANGE_STAR_UP, player, payload))
                    continue

                # 别人：3 费及以上每次都说；1/2 费三星**每人一局只播一次**，
                # 之后同一个人再升低费三星就不再报（仍记入最近事件）。
                if star < 3:
                    if th.only_star_3_for_others:
                        continue
                    if star < 2:
                        continue
                # 只对"低费三星"限一次；★2（若允许）不占这个名额。
                if star >= 3 and price <= 2:
                    if mem.low_cost_star_said:
                        continue
                    mem.low_cost_star_said = True
                out.append(Change(CHANGE_STAR_UP, player, payload))

            # 强化符文：只报主人新拿到的。
            if mine and th.announce_augments and len(player.augments) > mem.augments:
                for idx in range(mem.augments, len(player.augments)):
                    out.append(Change(CHANGE_AUGMENT, player,
                                      {"augment": player.augments[idx],
                                       "index": idx + 1}))

            self._remember(mem, player)

        present = {name_key(p.name) or p.puuid for p in cur.players}
        for k in list(self._mem):
            if k not in present:
                del self._mem[k]

    @staticmethod
    def _remember(mem: _Memory, player) -> None:
        mem.hp = player.hp
        mem.rank = player.rank
        mem.stars = {
            u.champion: max(mem.stars.get(u.champion, 0), u.star) for u in player.units
        }
        mem.augments = len(player.augments)
        mem.eliminated = player.is_dead

    def _snapshot(self, cur: TftState) -> None:
        for p in cur.players:
            key = name_key(p.name) or p.puuid
            if key:
                self._remember(self._mem.setdefault(key, _Memory()), p)