"""把云顶 Unreal 客户端落盘的 `TFTEoGStats.json` 解析成对局模型。

## 为什么是这个文件

2026-12-10 实测确认：国服云顶已换成 **Unreal 独立客户端**
（`TFTTencentClient.exe`），不再提供 Live Client Data API（2999）。
但它会在

    %LOCALAPPDATA%\\TFT\\Saved\\Logs\\TFTEoGStats.json

**对局进行中每隔约 30~70 秒改写一次**，内容是全量快照：八个人的血量、
名次、棋盘（英雄/星级/装备/价格）、强化符文、对局时长。虽然名字叫
"EoG"（End of Game），实际是**局内实时文件**——这是云顶目前唯一可读的
本地数据通道，且纯文件读取，不碰游戏进程。

字段形态（实测）：

    { "gameId": 11555111460, "gameMode": "TFT", "queueType": "RANKED_TFT",
      "isRanked": true, "queueId": 1100,
      "statsBlock": {
        "gameLengthSeconds": 543,
        "setCoreName": "Set 19",
        "customAugmentContainer": "...",
        "players": [
          { "PUUID": "...", "riotIdGameName": "...", "riotIdTagLine": "...",
            "health": 87, "ffaStanding": 5,
            "augments": [...], "boardPieces": [
              { "championName": "DA_Gragas19", "starLevel": 2,
                "itemNames": ["DA_GargoyleStoneplate"], "price": 2 }
            ] }
        ] } }

注意：
* 加载阶段每人 `health=-1, ffaStanding=-1, boardPieces=[]`，用 :attr:`TftState.started` 区分。
* 出局的人 `health` 可能是 0 或负数。
* 英雄/装备是 `DA_<英文ID><赛季号>`，例如 `DA_Swain19`。这里剥掉前缀和
  赛季号，再用 `champion_ids.json`（英文 ID → 中文全称）和
  `champion_aliases.json`（中文全称 → 常用叫法）两级映射成中文。
* 文件里**没有**等级、金币、连胜、回合号 —— 这些一律不播，不猜。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# 云顶默认地图编号（少数版本会在 allgamedata 里给）。仅作辅助判断。
TFT_MAP_NUMBERS: frozenset[int] = frozenset({22, 30, 33, 35})

# 稀有度由棋子价格推：1/2/3/4/5 费。价格字段在实测里存在。
_PRICE_RARITY: dict[int, str] = {
    1: "灰", 2: "绿", 3: "蓝", 4: "紫", 5: "金",
}

_DA_PREFIX = re.compile(r"^DA_", re.IGNORECASE)
_TRAILING_NUM = re.compile(r"\d+$")


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _as_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _as_str(value: Any) -> str:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return ""


def _first_str(*values: Any) -> str:
    for v in values:
        s = _as_str(v)
        if s:
            return s
    return ""


def localize_item(raw: Any, item_names: dict[str, str]) -> str:
    """装备：优先整串查表（表键是 ``DA_xxx``，下划线有意义），没有就只剥 DA_。"""
    text = _as_str(raw)
    if not text:
        return ""
    if text in item_names:
        return item_names[text]
    return _DA_PREFIX.sub("", text) or text


# 赛季号出现在中间：``_19_`` / 开头的 ``19_`` / 结尾的 ``_19``。
_SEASON_TOKEN = re.compile(r"(^1[0-9]_|_1[0-9]_|_1[0-9]$)")


def clean_asset_id(raw: Any) -> str:
    """把资源 ID 还原成 DataDragon 的英文英雄 ID。

    ``DA_Gragas19``          → ``Gragas``
    ``DA_Akali_TrueDamage19``→ ``Akali``   （皮肤变体后缀）
    ``DA_19_Ahri``           → ``Ahri``    （**赛季号在中间**，实测存在）
    """
    text = _as_str(raw)
    if not text:
        return ""
    text = _DA_PREFIX.sub("", text)
    # 赛季号出现在中间（如 19_Ahri）：先把它当成分隔符切掉。
    text = _SEASON_TOKEN.sub("_", text).strip("_")
    # 变体后缀（_TrueDamage / _Indie）：取第一段。
    text = text.split("_", 1)[0]
    text = _TRAILING_NUM.sub("", text)
    return text.strip()


def name_key(name: str) -> str:
    text = _as_str(name)
    if not text:
        return ""
    if "#" in text:
        text = text.split("#", 1)[0]
    text = re.sub(r"（[^）]*）|\([^)]*\)", "", text)
    return text.strip().lower()


@dataclass
class Unit:
    """棋盘上的一个棋子。"""

    champion: str          # 已本地化的中文名；查不到时为空串
    # 查不到中文时的原始 ID（如 ``DA_Alune19``）。用于日志排查，
    # **绝不**进入播报文本 —— 模型看到陌生英文 ID 会自己"猜"成别的棋子。
    raw_id: str = ""
    star: int = 1
    rarity: str = "灰"
    items: list[str] = field(default_factory=list)
    price: int = 0
    # 站点给的角色定位（如"魔法坦克"/"物理射手"），以及是否主 C。
    # 主 C / 主坦一律按这个判断，**不看装备多少**。
    positioning: str = ""
    is_carry: bool = False

    @property
    def unknown(self) -> bool:
        return not self.champion

    @property
    def label(self) -> str:
        suffix = f"★{self.star}" if self.star > 1 else ""
        name = self.champion or "一个未识别的棋子"
        return f"{name}{('（' + suffix + '）') if suffix else ''}"

    @property
    def item_text(self) -> str:
        return "、".join(self.items)


@dataclass
class Player:
    name: str
    puuid: str = ""
    hp: int = -1
    rank: int = -1
    units: list[Unit] = field(default_factory=list)
    augments: list[str] = field(default_factory=list)
    # 双人模式的队友分组（接口的 partnerGroupId）。0 = 未提供/单人模式。
    partner_group: int = 0

    @property
    def is_dead(self) -> bool:
        return self.hp <= 0

    def board_text(self, *, max_units: int = 9) -> str:
        if not any(not u.unknown for u in self.units):
            return ""
        counts: dict[str, int] = {}
        order: list[str] = []
        for u in self.units:
            if u.unknown:
                continue
            if u.label not in counts:
                order.append(u.label)
                counts[u.label] = 0
            counts[u.label] += 1
        shown = order[:max_units]
        pieces = [k if counts[k] == 1 else f"{k}×{counts[k]}" for k in shown]
        if len(order) > len(shown):
            pieces.append(f"等 {len(order)} 种")
        return "、".join(pieces)

    # ── 输出位：主 C / 副 C ────────────────────────────────────
    # 评分按"这一局实际投入的资源"：装备 > 费用 > 星级（★3 权重最低，
    # 因为三星是运气/发牌结果，不代表装备资源倾斜）。
    _CARRY_ITEM_WEIGHT = 100
    _CARRY_PRICE_WEIGHT = 8
    _CARRY_STAR_WEIGHT = 5
    _CARRY_ROLE_BONUS = 10

    def _carry_score(self, u: Unit) -> int:
        return (
            len(u.items) * self._CARRY_ITEM_WEIGHT
            + max(0, u.price) * self._CARRY_PRICE_WEIGHT
            + (u.star - 1) * self._CARRY_STAR_WEIGHT
            + (self._CARRY_ROLE_BONUS if u.is_carry else 0)
        )

    def _carry_candidates(self) -> list[Unit]:
        """能当输出位的棋子：带装备的、或数据里标为主 C 的。

        裸装且没有任何主 C 标记的棋子不参与——三星也一样，除非它本来
        就被标为主 C。
        """
        return [
            u for u in self.units
            if u.items or u.is_carry
        ]

    def carries(self, limit: int = 2) -> list[Unit]:
        """输出位列表，按投入排序：``[主 C, 副 C]``（不足就只给有的）。

        只认"有装备"或"数据里标过主 C"的棋子；一件装备都没有、也没有
        主 C 标记的棋子（哪怕三星）不会被当成主 C —— 宁可不说，也不要
        指着挂件说是核心。
        """
        pool = self._carry_candidates()
        if not pool:
            return []
        ranked = sorted(pool, key=self._carry_score, reverse=True)
        out = [ranked[0]]
        # 副 C：必须有装备，且分数不能太低（避免把没资源的棋子也列出来）。
        if len(ranked) > 1 and ranked[1].items and self._carry_score(ranked[1]) >= 100:
            out.append(ranked[1])
        return out[:max(1, limit)]

    def carry(self) -> Unit | None:
        """主 C（= ``carries()[0]``）。没有足够证据时返回 None。"""
        got = self.carries(limit=1)
        return got[0] if got else None

    def sub_carry(self) -> Unit | None:
        """副 C：主 C 之外、同样有装备投入的棋子。没有就返回 None。"""
        got = self.carries(limit=2)
        return got[1] if len(got) > 1 else None

    # ── 前排：主坦 / 副坦 ──────────────────────────────────────

    def _tank_score(self, u: Unit) -> int:
        return (
            len(u.items) * self._CARRY_ITEM_WEIGHT
            + max(0, u.price) * self._CARRY_PRICE_WEIGHT
            + (u.star - 1) * self._CARRY_STAR_WEIGHT
        )

    def tanks(self, limit: int = 2) -> list[Unit]:
        """前排列表：``[主坦, 副坦]``。定位里必须带"坦克"，并且带装备。

        只按定位判断"能不能当坦"（不看是不是输出位），资源投入按装备/费用。
        """
        pool = [u for u in self.units if "坦克" in u.positioning and u.items]
        if not pool:
            return []
        ranked = sorted(pool, key=self._tank_score, reverse=True)
        return ranked[:max(1, limit)]

    def tank(self) -> Unit | None:
        """主坦。"""
        got = self.tanks(limit=1)
        return got[0] if got else None

    def sub_tank(self) -> Unit | None:
        """副坦。"""
        got = self.tanks(limit=2)
        return got[1] if len(got) > 1 else None

    def one_line(self) -> str:
        # 血量只在"掉过血且还活着"时才列：开局人人 100 血、出局的人 0 血，
        # 说出来都是噪音。出局只用「已出局（第 N 名）」。
        if self.is_dead:
            parts = ["已出局" + (f"（第 {self.rank} 名）" if self.rank > 0 else "")]
        else:
            parts = [] if self.hp >= 100 else [f"{max(0, self.hp)} 血"]
            if self.rank > 0:
                parts.append(f"第 {self.rank} 名")
        board = self.board_text()
        if board:
            parts.append(board)
        return "，".join(parts)


@dataclass
class Team:
    """双人模式的一支队伍（两名玩家）。"""

    key: int
    players: list[Player] = field(default_factory=list)

    @property
    def alive(self) -> bool:
        # 双人模式：**队里有一人血量清零，整队出局**，所以必须全员存活。
        return all(not p.is_dead for p in self.players)

    @property
    def best_rank(self) -> int:
        ranks = [p.rank for p in self.players if p.rank > 0]
        return min(ranks) if ranks else 0

    @property
    def team_rank(self) -> int:
        """队伍名次（1~4）。名次对 1-2=1 队、3-4=2 队、5-6=3 队、7-8=4 队。"""
        return (self.best_rank + 1) // 2 if self.best_rank > 0 else 0

    def label(self) -> str:
        return "、".join(p.name for p in self.players) or "未知队伍"


@dataclass
class TftState:
    """一份云顶对局快照。"""

    game_id: int = 0
    game_time: float = 0.0
    queue_type: str = ""
    set_name: str = ""
    # 开局城邦/传送门（statsBlock.customAugmentContainer）。
    # 未随到城邦时是 "TFT_Portals_Default_NoPortal"。
    portal: str = ""
    players: list[Player] = field(default_factory=list)
    me: Player | None = None
    my_puuid: str = ""
    # teams 缓存：每次访问都新建 Team 对象会让 ``is`` 比较失效。
    _teams_cache: list[Team] | None = field(
        default=None, repr=False, compare=False, init=False
    )

    # ── 构造 ────────────────────────────────────────────────────

    @classmethod
    def from_stats(
        cls,
        data: dict,
        *,
        my_puuid: str = "",
        my_name: str = "",
        champion_ids: dict[str, str] | None = None,
        champion_aliases: dict[str, str] | None = None,
        champion_site: dict[str, str] | None = None,
        unit_roles: dict[str, dict] | None = None,
        item_names: dict[str, str] | None = None,
    ) -> TftState:
        raw = data if isinstance(data, dict) else {}
        block = raw.get("statsBlock")
        block = block if isinstance(block, dict) else {}

        players = [
            _parse_player(p, champion_ids or {}, champion_aliases or {},
                          champion_site or {}, unit_roles or {}, item_names or {})
            for p in (block.get("players") or [])
            if isinstance(p, dict)
        ]
        me = None
        if my_puuid:
            me = next((p for p in players if p.puuid == my_puuid), None)
        # PUUID 拿不到（客户端还没就绪）时退回按名字匹配 —— 比"认不出主人"好。
        if me is None and my_name:
            key = name_key(my_name)
            me = next((p for p in players if name_key(p.name) == key), None)

        return cls(
            game_id=_as_int(raw.get("gameId"), 0),
            game_time=_as_float(block.get("gameLengthSeconds"), 0.0),
            queue_type=_as_str(raw.get("queueType")),
            set_name=_as_str(block.get("setCoreName")),
            portal=_parse_portal(block.get("customAugmentContainer")),
            players=players,
            me=me,
            my_puuid=my_puuid,
        )

    # ── 基本属性 ────────────────────────────────────────────────

    @property
    def started(self) -> bool:
        """是否已经真正开始（加载阶段所有人都是 -1 血）。"""
        return any(p.hp > 0 for p in self.players)

    @property
    def alive_count(self) -> int:
        return sum(1 for p in self.players if not p.is_dead) if self.started else 0

    @property
    def any_eliminated(self) -> bool:
        """是否已经出现过淘汰（双人模式 = 已有队伍出局）。"""
        return any(p.is_dead for p in self.players)

    @property
    def is_double_up(self) -> bool:
        return "DOUBLE_UP" in str(self.queue_type or "").upper()

    @property
    def teams(self) -> list[Team]:
        """双人模式：按名次对分队（1-2 / 3-4 / 5-6 / 7-8）。

        名次缺失（-1/0）时退回 ``partnerGroupId``；都没有就各自单独成队。
        单人模式返回空列表（调用方走玩家逻辑）。
        """
        if not self.is_double_up:
            return []
        if self._teams_cache is not None:
            return self._teams_cache
        groups: dict[int, list[Player]] = {}
        loose: list[Player] = []
        for p in self.players:
            # partnerGroupId 是客户端直接给的队友分组，比"名次对"可靠
            # （名次在开局阶段是临时排序）。有它就用它，没有再退回名次对。
            if p.partner_group:
                key = 10000 + p.partner_group
            elif p.rank > 0:
                key = 20000 + (p.rank - 1) // 2
            else:
                loose.append(p)
                continue
            groups.setdefault(key, []).append(p)
        out = [Team(key=k, players=v) for k, v in groups.items()]
        out.extend(Team(key=-1 - i, players=[p]) for i, p in enumerate(loose))
        self._teams_cache = out
        return out

    @property
    def alive_teams(self) -> list[Team]:
        return [t for t in self.teams if t.alive]

    def team_of(self, player: Player | None) -> Team | None:
        if player is None:
            return None
        for t in self.teams:
            if player in t.players:
                return t
        return None

    def partner_of(self, player: Player | None) -> Player | None:
        """双人模式的队友。

        优先用 ``partnerGroupId``；没有该字段时退回"名次对"分出的队伍。
        队友都识别不出（数据缺失）时返回 None，不猜。
        """
        if player is None or not self.is_double_up:
            return None
        if player.partner_group:
            for p in self.players:
                if p is not player and p.partner_group == player.partner_group:
                    return p
            return None
        team = self.team_of(player)
        if team is not None:
            for p in team.players:
                if p is not player:
                    return p
        return None

    @property
    def partner(self) -> Player | None:
        return self.partner_of(self.me)

    def is_teammate(self, name: str) -> bool:
        """这个名字是不是主人的队友（双人模式）。"""
        if not self.is_double_up or not name:
            return False
        partner = self.partner
        if partner is None:
            return False
        return name_key(partner.name) == name_key(name)

    @property
    def finished(self) -> bool:
        """对本局来说是否已经结束。

        单人：只剩 1 人。
        双人：只剩 2 人且他们是同一队（队友都在场）—— 这时游戏已经结束，
        否则会一直等到文件过期/下一局，赛后总结会晚 5 分钟。
        队友信息拿不到（partnerGroupId=0）时不猜，退回"只剩 1 人"。
        """
        if not self.started:
            return False
        if self.is_double_up:
            return len(self.alive_teams) <= 1
        return self.alive_count <= 1

    def is_me(self, name: str) -> bool:
        return bool(self.me is not None and self.me.name and name_key(name) == name_key(self.me.name))

    def find_player(self, name: str) -> Player | None:
        key = name_key(name)
        if not key:
            return None
        for p in self.players:
            if name_key(p.name) == key:
                return p
        return None

    @property
    def game_time_label(self) -> str:
        total = max(0, int(self.game_time))
        h, rem = divmod(total, 3600)
        m, s = divmod(rem, 60)
        return f"{h:02d}:{m:02d}:{s:02d}"

    # ── 渲染 ────────────────────────────────────────────────────

    def summary_text(self) -> str:
        if self.me is None:
            head = f"对局进行到 {self.game_time_label}"
            return f"{head}，但认不出主人是哪一位（八人名单里没有匹配的 PUUID）。"
        lines = [f"对局进行到 {self.game_time_label}"]
        if self.portal:
            lines.append(f"本局城邦：{self.portal}")
        if self.is_double_up:
            team = self.team_of(self.me)
            team_rank = team.team_rank if team is not None else 0
            board = self.me.board_text()
            master = f"主人：{max(0, self.me.hp)} 血"
            if team_rank > 0 and self.any_eliminated:
                master += f"，队伍第 {team_rank} 名"
            if board:
                master += f"，{board}"
            lines.append(master)
            partner = self.partner
            if partner is not None:
                if partner.is_dead:
                    lines.append(f"队友：{partner.name}，已出局")
                else:
                    pboard = partner.board_text(max_units=3)
                    pline = f"队友：{partner.name}，{max(0, partner.hp)} 血"
                    if pboard:
                        pline += f"，{pboard}"
                    lines.append(pline)
        else:
            if self.any_eliminated:
                lines.append(f"主人：{self.me.one_line()}")
            else:
                board = self.me.board_text()
                lines.append(
                    f"主人：{max(0, self.me.hp)} 血"
                    + (f"，{board}" if board else "")
                )
        lines.extend(_role_lines(self.me))
        # 双人模式按队伍（4 队）；单人模式按玩家。
        if self.is_double_up:
            my_team = self.team_of(self.me)
            alive_teams = sorted(
                (t for t in self.alive_teams if t is not my_team),
                key=(
                    (lambda t: t.team_rank if t.team_rank > 0 else 99)
                    if self.any_eliminated
                    else (lambda t: -sum(p.hp for p in t.players))
                ),
            )
            if alive_teams:
                shown_teams = []
                for t in alive_teams[:3]:
                    members = "、".join(
                        f"{p.name} {max(0, p.hp)} 血" for p in t.players
                    )
                    boarder = next(
                        (p for p in t.players if not p.is_dead and p.board_text()), None
                    )
                    extra = (
                        f"·{boarder.board_text(max_units=3)}" if boarder else ""
                    )
                    prefix = f"队伍 {t.team_rank}：" if self.any_eliminated else ""
                    shown_teams.append(f"{prefix}{members}{extra}")
                lines.append(
                    ("存活队伍前 3：" if self.any_eliminated else "血量前 3 队：")
                    + "；".join(shown_teams)
                )
            dead_teams = [t for t in self.teams if not t.alive]
            if dead_teams:
                lines.append(
                    "已出局队伍：" + "、".join(
                        f"队伍 {t.team_rank}（{t.label()}）" for t in dead_teams
                    )
                )
            return "\n".join(lines)

        # 单人：只列还活着的前 3 名（逐人列全部阵容会变成点名册）。
        # 首个淘汰前按血量排，不带名次。
        alive = sorted(
            (p for p in self.players if p is not self.me and not p.is_dead),
            key=(
                (lambda p: (p.rank if p.rank > 0 else 99, -p.hp))
                if self.any_eliminated
                else (lambda p: -p.hp)
            ),
        )
        if alive:
            shown = []
            for p in alive[:3]:
                board = p.board_text(max_units=3)
                if self.any_eliminated:
                    label = f"{p.name}（{max(0, p.hp)} 血，第 {p.rank} 名）"
                else:
                    label = f"{p.name}（{max(0, p.hp)} 血）"
                shown.append(label + (f"·{board}" if board else ""))
            lines.append(
                ("存活前 3：" if self.any_eliminated else "血量前 3：")
                + "；".join(shown)
            )
        dead = [p for p in self.players if p is not self.me and p.is_dead]
        if dead:
            lines.append(
                "已出局：" + "、".join(
                    f"{p.name}（第 {p.rank} 名）" if p.rank > 0 else p.name
                    for p in dead
                )
            )
        return "\n".join(lines)

    def standings_line(self) -> str:
        if not self.started:
            return "对局还没开始"
        if not self.any_eliminated:
            # 第一个淘汰之前名次没有意义（按血量排的临时顺序），不报。
            return "4 队都在" if self.is_double_up else "8 人都在"
        if self.is_double_up:
            # 双人模式按队伍：4 队，名次对决定队伍名次。
            team = self.team_of(self.me)
            if team is None:
                return f"双人模式，还剩 {len(self.alive_teams)} 队"
            rank = f"主人所在队第 {team.team_rank} 名" if team.team_rank > 0 else "队伍名次未知"
            return f"{rank}，还剩 {len(self.alive_teams)} 队"
        if self.me is None:
            return f"8 人里还剩 {self.alive_count} 个"
        rank = f"主人第 {self.me.rank} 名" if self.me.rank > 0 else "主人名次未知"
        return f"{rank}，8 人里还剩 {self.alive_count} 个"

    def post_game_text(self, rank: int = 0) -> str:
        duration = _human_duration(self.game_time)
        if self.me is None:
            return f"这局云顶结束了，一共打了 {duration}。"
        rank = rank or self.me.rank
        head = f"对局结束：一共打了 {duration}"
        if rank > 0:
            head += f"，主人拿到第 {rank} 名"
        head += "。"
        parts = [head, f"主人最后的阵容：{self.me.board_text() or '空'}"]
        parts.extend(_role_lines(self.me))
        if self.me.augments:
            parts.append("强化符文：" + "、".join(self.me.augments))
        return "\n".join(parts)


def _parse_portal(raw: Any) -> str:
    """``TFT_Portals_XXX`` → ``XXX``；无城邦返回空串。"""
    text = _as_str(raw)
    if not text:
        return ""
    if text.lower() in ("tft_portals_default_noportal", "none"):
        return ""
    for prefix in ("TFT_Portals_", "TFT_Portal_"):
        if text.startswith(prefix):
            text = text[len(prefix):]
            break
    return "" if text.lower() in ("default_noportal", "noportal") else text


def _role_lines(player: Player) -> list[str]:
    """主 C / 副 C / 主坦 / 副坦 四行（有的才显示）。"""
    lines: list[str] = []

    def fmt(label: str, unit: Unit | None) -> None:
        if unit is None:
            return
        items = f"带 {unit.item_text}" if unit.items else ""
        lines.append(f"{label}：{unit.champion}{('，' + items) if items else ''}")

    carries = player.carries(limit=2)
    tanks = player.tanks(limit=2)
    fmt("主 C", carries[0] if carries else None)
    fmt("副 C", carries[1] if len(carries) > 1 else None)
    fmt("主坦", tanks[0] if tanks else None)
    fmt("副坦", tanks[1] if len(tanks) > 1 else None)
    return lines


def _human_duration(total_seconds: float) -> str:
    total = max(0, int(total_seconds))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h} 小时 {m} 分 {s} 秒"
    if m:
        return f"{m} 分 {s} 秒"
    return f"{s} 秒"


def _parse_player(
    raw: dict,
    champion_ids: dict[str, str],
    aliases: dict[str, str],
    champion_site: dict[str, str],
    unit_roles: dict[str, dict],
    item_names: dict[str, str],
) -> Player:
    return Player(
        name=_first_str(raw.get("riotIdGameName"), raw.get("summonerName")),
        puuid=_as_str(raw.get("PUUID")),
        hp=_as_int(raw.get("health"), -1),
        rank=_as_int(raw.get("ffaStanding"), -1),
        units=_parse_units(raw.get("boardPieces"), champion_ids, aliases,
                           champion_site, unit_roles, item_names),
        augments=[_clean_augment(a) for a in (raw.get("augments") or []) if _as_str(a)],
        partner_group=_as_int(raw.get("partnerGroupId"), 0),
    )


def _clean_augment(raw: Any) -> str:
    """强化符文的 ID 可能以 DA_ 开头，**但结尾的数字是有意义的**（如 19），
    所以这里只剥前缀，不剥尾数。"""
    text = _as_str(raw)
    return _DA_PREFIX.sub("", text) if text else ""


# 窃贼手套/光明窃贼手套：装备位里的内容会被随机替换，接口不会给出真实装备。
# 玩家看到的就是"只有这一件"，所以播报也只保留这一件。
_THIEFS_GLOVES_IDS = frozenset({"DA_ThiefsGloves", "DA_ThiefsGlovesRadiant"})


def _normalize_item_ids(raw_items: list) -> list[str]:
    """整理一件棋子的装备列表。

    * 窃贼手套（含光明版）在场时，**只保留它**——戴手套时装备位里的
      其他条目其实是随机生成的，列出来会误导。
    * 其余情况保持原顺序。
    """
    ids = [_as_str(x) for x in raw_items if _as_str(x)]
    for tid in _THIEFS_GLOVES_IDS:
        if tid in ids:
            return [tid]
    return ids


def _parse_units(
    raw: Any, champion_ids, aliases, champion_site, unit_roles, item_names
) -> list[Unit]:
    if not isinstance(raw, list):
        return []
    out: list[Unit] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        cid = clean_asset_id(item.get("championName"))
        if not cid:
            continue
        price = _as_int(item.get("price"), 0)
        raw_items = item.get("itemNames")
        item_ids = _normalize_item_ids(
            raw_items if isinstance(raw_items, list) else []
        )
        items = [localize_item(i, item_names) for i in item_ids]
        name = localize_champion(item.get("championName"), champion_ids, aliases, champion_site)
        role = _resolve_role(item.get("championName"), name, unit_roles)
        out.append(
            Unit(
                champion=name,
                raw_id=_as_str(item.get("championName")),
                star=max(1, _as_int(item.get("starLevel"), 1)),
                rarity=_PRICE_RARITY.get(price, ""),
                items=items,
                price=price,
                positioning=str(role.get("positioning") or ""),
                is_carry=bool(role.get("carry")),
            )
        )
    return out


# 归一化比较用：忽略大小写、下划线、点、空格、连字符、撇号。
# 站点用 ``Akali.TrueDamage`` / ``KaiSa``，游戏里是 ``Akali_TrueDamage`` / ``Kaisa``。
_NORM_STRIP = re.compile(r"[\s_.\-'’]+")


def _norm(text: Any) -> str:
    return _NORM_STRIP.sub("", _as_str(text).lower())


def _resolve_role(
    raw_id: Any, champion: str, roles: dict[str, dict]
) -> dict:
    """按资源 ID / 中文名查角色定位（含归一化匹配）。查不到返回 {}。"""
    if not roles:
        return {}
    candidates = _champion_candidates(raw_id) + [_as_str(champion)]
    for key in candidates:
        if key and key in roles:
            return roles[key]
    wanted = {_norm(k) for k in candidates if k}
    wanted.discard("")
    for key, value in roles.items():
        if _norm(key) in wanted:
            return value
    return {}


def _lookup(table: dict[str, str], *keys: str) -> str:
    """先精确查，再归一化查。命中返回中文，否则空串。"""
    for key in keys:
        if key and key in table:
            return table[key]
    wanted = {_norm(k) for k in keys if k}
    wanted.discard("")
    if wanted:
        for k, v in table.items():
            if _norm(k) in wanted:
                return v
    return ""


def _champion_candidates(raw: Any) -> list[str]:
    """一个原始 ID 可能对应的几种写法（从具体到笼统）。"""
    text = _as_str(raw)
    if not text:
        return []
    text = _DA_PREFIX.sub("", text)
    # 有的资源 ID 带空格和 &（``Nunu & Willump19``）：去掉空白，
    # 让 ``Nunu&Willump`` 能和映射表的键对上。
    # 去掉空白与 "&"：``Nunu & Willump19`` → ``NunuWillump19``。
    text = re.sub(r"[\s&]+", "", text)
    no_season = _SEASON_TOKEN.sub("_", text).strip("_")
    cands = [
        no_season,                                   # Akali_TrueDamage
        no_season.replace("_", "."),                 # Akali.TrueDamage（站点写法）
        no_season.split("_", 1)[0],                  # Akali
        _TRAILING_NUM.sub("", no_season),            # 纯数字赛季
    ]
    out: list[str] = []
    for c in cands:
        c = c.strip()
        if c and c not in out:
            out.append(c)
    return out


def localize_champion(
    asset_id: str,
    champion_ids: dict[str, str],
    aliases: dict[str, str],
    champion_site: dict[str, str] | None = None,
) -> str:
    """游戏资源 ID → 中文常用叫法；**查不到返回空串，绝不回退成英文**。

    处理实测遇到的所有形态：
    ``DA_Gragas19`` / ``DA_19_Ahri`` / ``DA_Akali_TrueDamage19`` /
    ``DA_Seraphine19_Indie`` / ``DA_KaiSa19``（大小写）/ ``DA_NunuAndWillump19``。
    """
    # S19 官方名优先（站点数据），别名只用于查询匹配，不当显示名。
    site = champion_site or {}
    for key in _champion_candidates(asset_id):
        official = _lookup(site, key)
        if official:
            return official
    for key in _champion_candidates(asset_id):
        full = _lookup(champion_ids, key)
        if full:
            alias = _lookup(aliases, full)
            return alias or full
    # 再试一次：整个原始 ID 直接就是表里的键（总览/其他来源可能这样给）
    full = _lookup(champion_ids, _as_str(asset_id))
    if full:
        return _lookup(aliases, full) or full
    return ""


def _localize_asset(asset_id: Any, table: dict[str, str], aliases: dict[str, str]) -> str:
    """通用两级映射（保留给需要"查不到原样返回"的场景）。"""
    raw = _as_str(asset_id)
    if not raw:
        return ""
    full = _lookup(table, raw) or raw
    return _lookup(aliases, full) or full


def load_name_map(path: Path) -> dict[str, str]:
    """读取「ID → 名字」映射表；不存在或畸形都返回空表（可选装饰）。"""
    try:
        if not path.is_file():
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {
        str(k): str(v)
        for k, v in data.items()
        if isinstance(k, str) and isinstance(v, str) and k.strip() and v.strip()
    }


def is_stats_payload(data: dict) -> bool:
    """这份 JSON 是不是云顶统计块。"""
    if not isinstance(data, dict):
        return False
    if _as_str(data.get("gameMode")).upper() == "TFT":
        return True
    block = data.get("statsBlock")
    return isinstance(block, dict) and isinstance(block.get("players"), list)