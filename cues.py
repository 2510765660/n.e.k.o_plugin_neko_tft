"""把云顶状态变化翻译成"给猫娘的一句话提示"。

设计要点照搬经过整局实测的 ``neko_lol``：

* 提示语是**给模型的上下文**，不是直接对用户说的话。统一用括号包起来，
  并明确要求"用你自己的口吻说"。少了这层包装，模型会把提示语当成用户
  发言，开始自问自答。
* 所有事实写成陈述句，并显式禁止脑补。云顶最忌讳模型自己编"你要上 9 级"
  "这回合打谁"这类接口根本没给的信息 —— 提示语里直接点名禁止。
* 名字映射由插件做（英文资源 ID → 中文），不交给模型自由发挥。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .game_model import Player, TftState

EVENT_KEYS: tuple[str, ...] = (
    "game_start",
    "guest",
    "game_end",
    "my_elimination",
    "elimination",
    "low_hp",
    "star_up",
    "augment",
    "summary",
)

PRIORITIES: dict[str, int] = {
    "game_end": 90,
    "my_elimination": 85,
    "elimination": 70,
    "low_hp": 55,
    "guest": 60,
    "star_up": 50,
    "augment": 50,
    "game_start": 30,
    "summary": 10,
}

# 0 = 关键：永远立刻说（自己出局、对局结束）
# 1 = 常规：立刻说，但和上一条至少隔 normal_gap 秒
# 2 = 环境：进窗口合并，安静下来一起说（升星/强化符文/小结）
TIER_CRITICAL = 0
TIER_NORMAL = 1
TIER_AMBIENT = 2

_KEY_TIERS: dict[str, int] = {
    "game_end": TIER_CRITICAL,
    "my_elimination": TIER_CRITICAL,
    "game_start": TIER_NORMAL,
    "guest": TIER_NORMAL,
    "elimination": TIER_NORMAL,
    "low_hp": TIER_NORMAL,
    "star_up": TIER_AMBIENT,
    "augment": TIER_AMBIENT,
    "summary": TIER_AMBIENT,
}


def tier_for(key: str) -> int:
    return _KEY_TIERS.get(key, TIER_NORMAL)


def speak_instruction(
    lead: str = "对主人说一句话（一到两句），像坐在旁边一起看的朋友那样",
) -> str:
    return (
        f"用你自己的口吻{lead}。"
        "名字只用上面给出的那个，不要换成别的；"
        "只依据上面给出的事实说话，不要编造没写出来的细节，"
        "尤其不要猜这一回合在打谁、不要报等级和金币（接口没有），"
        "也不要预测名次，不要复述括号里的格式。"
    )


SPEAK_INSTRUCTION = speak_instruction()


@dataclass
class Cue:
    key: str
    text: str
    priority: int = 0
    meta: dict[str, Any] = field(default_factory=dict)
    body: str = ""
    tier: int = 1
    mergeable: bool = True


def is_announced(key: str, flags: dict[str, bool]) -> bool:
    return flags.get(key, True)


def _strip_tail(text: str) -> str:
    return str(text or "").strip().rstrip("。，, ！？!?、;；")


def normalize_body(text: str) -> str:
    stripped = _strip_tail(text)
    return f"{stripped}。" if stripped else ""


def _cue(key: str, body: str, meta: dict[str, Any] | None = None) -> Cue:
    body = normalize_body(body)
    return Cue(
        key=key,
        text=f"（主人正在玩云顶之弈。{body}{SPEAK_INSTRUCTION}）",
        priority=PRIORITIES.get(key, 0),
        meta={"kind": key, **(meta or {})},
        body=body,
        tier=tier_for(key),
    )


def build_game_start_cue(state: TftState) -> Cue:
    """开局。**不报血量**：开局人人 100 血，说了等于没信息，还啰嗦。"""
    partner = state.partner
    if partner is not None:
        return _cue("game_start", f"主人刚开了一局云顶之弈，和 {partner.name} 一队。")
    return _cue("game_start", "主人刚开了一局云顶之弈。")


def build_guest_cue(state: TftState, guest: str, effect: str = "") -> Cue:
    """开局嘉宾（Encounter）。只报"是谁"；效果有映射表才说，否则留给游戏内。"""
    body = f"本局的嘉宾是{guest}。"
    if effect:
        body += f"它提供的全局效果：{effect}。"
    else:
        body += "（嘉宾的具体全局效果本插件没有数据，别提，必要时让主人看游戏内说明。）"
    return _cue("guest", body, {"guest": guest, "effect": effect})


def build_my_elimination_cue(state: TftState, player: Player, rank: int) -> Cue:
    if state.is_double_up:
        team = state.team_of(state.me) or state.team_of(player)
        team_rank = team.team_rank if team is not None else 0
        # 双人模式一人倒下即整队出局：如果倒下的不是我，说"队伍出局"更准确。
        if state.me is not None and not state.me.is_dead:
            tail = f"，队伍排名第 {team_rank}" if team_rank > 0 else ""
            partner = state.partner
            who = f"队友 {partner.name} 倒下了" if partner is not None else "队友倒下了"
            body = f"{who}，主人的队伍被淘汰{tail}"
        else:
            rank_text = f"队伍第 {team_rank} 名" if team_rank > 0 else "出局"
            body = f"主人被淘汰了，拿到{rank_text}"
        carry = (state.me or player).carry()
    else:
        rank_text = f"第 {rank} 名" if rank > 0 else "出局"
        body = f"主人被淘汰了，拿到{rank_text}"
        carry = player.carry()
    if carry is not None:
        body += f"，最后的主 C 是 {carry.champion}"
        if carry.items:
            body += f"（{'、'.join(carry.items)}）"
    body += "。"
    if state.is_double_up:
        body += f"场上还剩 {len(state.alive_teams)} 队。"
    else:
        body += f"场上还剩 {state.alive_count} 个人。"
    meta_rank = team_rank if state.is_double_up and team_rank > 0 else rank
    return _cue("my_elimination", body, {"rank": meta_rank, "alive": state.alive_count,
                                         "double_up": state.is_double_up})


# 淘汰播报只在"累计淘汰人数"达到这些节点时说一句话。
# 1 人 = 有人老八出局；4 人 = 主人保底上分；6 人 = 进入决赛。
ELIMINATION_NODES: tuple[int, ...] = (1, 4, 6)
# 双人模式按**队伍**计数：4 队，所以节点是 1 队 / 2 队（2 队 = 决赛）。
DOUBLE_UP_ELIMINATION_NODES: tuple[int, ...] = (1, 2)


def build_elimination_cue(
    state: TftState,
    player: Player,
    rank: int,
    *,
    total_eliminated: int,
    show_player_names: bool = False,
) -> Cue | None:
    """按"累计淘汰人数"决定说什么；不在 1/4/6 节点返回 None（不播）。

    * 淘汰 1 人（非主人）→ 有人老八出局
    * 淘汰 4 人且主人还活着 → 保底上分
    * 淘汰 6 人且主人还活着 → 决赛 1v1

    ``show_player_names``：是否在播报里带上出局者的名字。默认 **关**——
    一局里八个人名反复出现，猫娘念起来又长又没必要；关掉后只说
    名次/剩余人数。1v1 的对手名同样受这个开关控制。
    """
    if state.is_double_up:
        return _build_double_up_elimination(
            state, player, rank, total_eliminated=total_eliminated,
            show_player_names=show_player_names,
        )

    if total_eliminated not in ELIMINATION_NODES:
        return None

    mine_alive = state.me is not None and not state.me.is_dead

    def who_text() -> str:
        if not show_player_names:
            return ""
        return f"{player.name}（第 {rank} 名）" if rank > 0 else player.name

    if total_eliminated == 1:
        if state.is_me(player.name):
            return None      # 主人自己老八由 my_elimination 负责，这里不重复
        who = who_text()
        body = (f"{who}第一个出局，这就是这一局的老八。" if who
                else "第一个出局的人诞生了，这就是这一局的老八。")
    elif total_eliminated == 4:
        if not mine_alive:
            return None      # 主人已经出局，说"分数有了"不合时宜
        who = who_text()
        body = (f"已经淘汰四个人了，{who}倒下，主人稳稳保底上分。" if who
                else "已经淘汰四个人了，主人稳稳保底上分。")
    else:  # 6
        if not mine_alive:
            return None
        if state.is_double_up:
            # 双人模式：2 个存活可能是队友，也可能各属不同队，
            # 不能一律说"1v1"。有队友信息时能确定就说得更准。
            partner = state.partner_of(state.me)
            if partner is not None and not partner.is_dead:
                body = "只剩两个人了，主人和队友会师决赛，这局稳了。"
            else:
                body = "只剩两个人了，进入决赛圈。"
            if not show_player_names:
                body = body.replace("主人和队友", "主人和队友")
        elif show_player_names:
            others = [p for p in state.players if not p.is_dead and not state.is_me(p.name)]
            rival = others[0].name if others else "对手"
            body = f"只剩两个人了，{who_text()}出局，主人进了决赛，1v1 对上 {rival}。"
        else:
            body = "只剩两个人了，主人进了决赛，1v1 决胜。"
    return _cue(
        "elimination", body,
        {"who": player.name, "rank": rank, "alive": state.alive_count,
         "total_eliminated": total_eliminated, "show_names": show_player_names,
         # 4 人淘汰这一条之后补小结（单人模式）。
         "milestone": total_eliminated == 4},
    )


def _build_double_up_elimination(
    state: TftState,
    player: Player,
    rank: int,
    *,
    total_eliminated: int,
    show_player_names: bool,
) -> Cue | None:
    """双人模式：按**队伍**播报（1 队 / 2 队两个节点）。"""
    if total_eliminated not in DOUBLE_UP_ELIMINATION_NODES:
        return None
    team = state.team_of(player)
    if team is None or team.alive:
        return None      # 队伍还有人活着，不算队伍出局

    mine_team = state.team_of(state.me) if state.me is not None else None
    mine_team_alive = mine_team is not None and mine_team.alive
    rank_text = f"队伍第 {team.team_rank} 名" if team.team_rank > 0 else ""
    who = f"{team.label()}（{rank_text}）" if show_player_names and rank_text else (
        f"{team.label()}" if show_player_names else ""
    )

    if total_eliminated == 1:
        if state.is_me(player.name):
            return None      # 主人这队出局由 my_elimination 负责
        body = (f"{who} 被淘汰了，这是第一支出局的队伍。" if who
                else "第一支队伍出局了。")
    else:  # 2 队被淘汰 = 只剩两支队伍
        if not mine_team_alive:
            return None
        body = (f"{who} 被淘汰，只剩两支队伍，主人进决赛，保底前二。" if who
                else "只剩两支队伍了，主人进决赛，保底前二。")
    return _cue(
        "elimination", body,
        {"who": player.name, "rank": team.team_rank, "alive": len(state.alive_teams),
         "total_eliminated": total_eliminated, "show_names": show_player_names,
         "double_up": True,
         # 2 队淘汰（进决赛）之后补小结。
         "milestone": total_eliminated == 2},
    )


# 低血量文案：按**触发阈值**给不同的提醒，而不是按当前血量。
#   40：还有一次容错，抓紧把场面质量提上来。
#   20：没有容错了，金币花光最后一搏。
_LOW_HP_BODIES: dict[int, str] = {
    40: "血量已经跌到 {hp}，只剩最后一次容错，抓紧把场面质量提上来。",
    30: "血量已经跌到 {hp}，只剩最后一次容错，抓紧把场面质量提上来。",
    20: "血量已经跌到 {hp}，容错用完了——金币花光，最后一搏吧。",
    1: "血量已经跌到 {hp}，容错用完了——金币花光，最后一搏吧。",
}


def build_low_hp_cue(state: TftState, player: Player, hp: int, *, threshold: int = 0) -> Cue:
    who = "主人" if state.is_me(player.name) else player.name
    template = _LOW_HP_BODIES.get(threshold)
    if template:
        text = template.format(hp=hp)
        body = text if state.is_me(player.name) else f"{who}{text}"
    else:
        body = f"{who}血量掉到 {hp} 了，已经在危险线以下。"
    return _cue("low_hp", body, {"who": player.name, "hp": hp, "threshold": threshold})


# 4/5 费三星：整局最稀有的事件之一，单独一档文案，并且提到关键档。
_COST_LABEL: dict[int, str] = {4: "四费", 5: "五费"}


def build_star_up_cue(
    state: TftState,
    player: Player,
    champion: str,
    star: int,
    *,
    price: int = 0,
    teammate: bool = False,
) -> Cue:
    """升星。默认只会 ★3 触发；**4/5 费三星走特殊播报**。

    ``teammate``：双人模式的队友。队友和主人同一套播报（同一档位、同样的
    语气），因为那是"我们这边"的高光，不是对手的威胁。
    """
    mine = state.is_me(player.name) or teammate
    cost = _COST_LABEL.get(price, "")

    if cost:
        if mine:
            subject = "队友的" if teammate else "主人的"
            body = (
                f"{subject} {champion} 出{cost}三星了，这局直接起飞。"
                if price >= 5
                else f"{subject} {champion} 出四费三星了，阵容强度拉满。"
            )
        else:
            body = (
                f"对面的 {player.name} 出了{cost}三星 {champion}，这把不好打了。"
                if price >= 5
                else f"对面的 {player.name} 出了四费三星 {champion}，得盯紧了。"
            )
    elif teammate:
        body = f"队友的 {champion} 三星了，咱们这边强度上来了。"
    elif mine:
        body = f"主人的 {champion} 三星了，这把有底气。"
    else:
        body = f"对面的 {player.name} 出了三星 {champion}，得小心点。"

    cue = _cue("star_up", body, {
        "who": player.name, "champion": champion, "star": star, "price": price,
        "special": bool(cost),
    })
    if cost:
        # 4/5 费三星即使关掉立即模式也不该被窗口压住。
        cue.tier = TIER_CRITICAL
    return cue


def build_augment_cue(state: TftState, player: Player, augment: str, index: int) -> Cue:
    who = "主人" if state.is_me(player.name) else player.name
    nth = {1: "第一个", 2: "第二个", 3: "第三个"}.get(index, f"第 {index} 个")
    body = f"{who}选了{nth}强化符文：{augment}。"
    return _cue("augment", body, {"who": player.name, "augment": augment,
                                   "index": index})


def build_summary_cue(state: TftState) -> Cue:
    detail = state.summary_text()
    text = (
        f"（主人正在玩云顶之弈，这是当前战况：\n{detail}\n"
        f"名次：{state.standings_line()}。\n"
        f"{speak_instruction('点评一句当前局势，一到两句')}）"
    )
    return Cue(
        key="summary",
        text=text,
        priority=PRIORITIES["summary"],
        meta={"kind": "summary"},
        body=f"当前战况：{state.standings_line()}。",
        tier=TIER_AMBIENT,
        mergeable=False,   # 是"此刻状态"，不参与"刚才发生了这些事"的合并
    )


def build_post_game_cue(
    state: TftState,
    *,
    rank: int = 0,
    pending_items: list[str] | None = None,
) -> Cue:
    detail = state.post_game_text(rank)
    if rank > 0 or (state.me is not None and state.me.rank > 0):
        verdict = "名次以上面给的为准，可以说。"
    else:
        verdict = "注意：没拿到最终名次，**不要说第几名**，只聊阵容和过程。"

    tail_items = [_strip_tail(x) for x in (pending_items or []) if _strip_tail(x)]
    tail = ""
    if tail_items:
        tail = "结束前最后发生的事：" + chr(10) + "；".join(tail_items) + chr(10)

    text = (
        "（主人刚打完一局云顶之弈，这是最后记录到的战况：" + chr(10)
        + detail + chr(10)
        + verdict + tail
        + speak_instruction("做个简短赛后总结，两到三句")
        + "不要编造上面没写的数据。）"
    )
    summary = f"本局结束，时长 {state.game_time_label}"
    if rank > 0:
        summary += f"，第 {rank} 名"
    return Cue(
        key="game_end",
        text=text,
        priority=PRIORITIES["game_end"],
        meta={"kind": "game_end", "rank": rank},
        tier=TIER_CRITICAL,
        body=f"{summary}。",
    )


def render_plain(cue: Cue) -> str:
    text = cue.text
    if text.startswith("（"):
        text = text[1:]
    if text.endswith("）"):
        text = text[:-1]
    marker = "用你自己的口吻"
    if marker in text:
        text = text.split(marker, 1)[0].rstrip("，。 ")
    return text.strip()