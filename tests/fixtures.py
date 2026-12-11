"""测试夹具：伪造云顶 `TFTEoGStats.json` 的结构。

形态按 2026-12-10 实测（第二局全程快照）：
* 顶层 `gameId / gameMode / queueType / isRanked / queueId / statsBlock`
* `statsBlock.gameLengthSeconds / setCoreName / players`
* players[]: `PUUID / riotIdGameName / riotIdTagLine / health / ffaStanding /
  augments / boardPieces`
* boardPieces[]: `championName(DA_<英文ID><赛季>) / starLevel / itemNames / price`

加载阶段每人 `health=-1, ffaStanding=-1, boardPieces=[]`。
"""

from __future__ import annotations

import copy

ME_PUUID = "11111111-1111-1111-1111-111111111111"
OTHER_PUUIDS = [f"2222222{i}-2222-2222-2222-22222222222{i}" for i in range(1, 8)]


def make_unit(cid: str = "DA_Gragas19", *, star: int = 1, items: list | None = None,
              price: int = 2) -> dict:
    return {
        "championName": cid,
        "endOfGameAlias": "",
        "starLevel": star,
        "price": price,
        "itemNames": list(items or []),
    }


def make_player(
    name: str,
    *,
    puuid: str = "",
    hp: int = 100,
    standing: int = -1,
    board: list | None = None,
    augments: list | None = None,
    partner_group: int = 0,
) -> dict:
    return {
        "PUUID": puuid or name,
        "riotIdGameName": name,
        "riotIdTagLine": "1234",
        "summonerName": name,
        "health": hp,
        "ffaStanding": standing,
        "boardPieces": copy.deepcopy(list(board or [])),
        "augments": list(augments or []),
        "partnerGroupId": partner_group,
    }


DEFAULT_BOARD = [
    make_unit("DA_Gragas19", star=1, price=2),
    make_unit("DA_Swain19", star=1, price=3),
]


def make_table(
    *,
    my_hp: int = 80,
    my_standing: int = 3,
    my_board: list | None = None,
    my_augments: list | None = None,
    dead_others: tuple[int, ...] = (),
) -> list[dict]:
    rows = [
        make_player(
            "我", puuid=ME_PUUID, hp=my_hp, standing=my_standing,
            board=my_board if my_board is not None else DEFAULT_BOARD,
            augments=my_augments,
        )
    ]
    for i, name in enumerate(["对手A", "对手B", "对手C", "对手D", "对手E", "对手F", "对手G"]):
        hp = -99 if i in dead_others else max(1, 100 - i * 9)
        rows.append(make_player(name, puuid=OTHER_PUUIDS[i], hp=hp,
                                standing=i + 2 if i not in dead_others else 8 - i,
                                board=[make_unit("DA_Ahri19", star=1)]))
    return rows


def make_stats(
    *,
    game_id: int = 1001,
    game_time: float = 300.0,
    players: list | None = None,
    queue: str = "RANKED_TFT",
    set_name: str = "Set 19",
    portal: str = "TFT_Portals_Default_NoPortal",
) -> dict:
    return {
        "gameId": game_id,
        "gameMode": "TFT",
        "isRanked": True,
        "queueId": 1100,
        "queueType": queue,
        "statsBlock": {
            "customAugmentContainer": portal,
            "gameLengthSeconds": game_time,
            "setCoreName": set_name,
            "players": players if players is not None else make_table(),
        },
    }


def make_loading(game_id: int = 1001) -> dict:
    """加载阶段：所有人 -1 血、-1 名次、空棋盘。"""
    players = [make_player(n, puuid=(ME_PUUID if n == "我" else OTHER_PUUIDS[i - 1]),
                           hp=-1, standing=-1, board=[])
               for i, n in enumerate(["我"] + [f"对手{x}" for x in "ABCDEFG"])]
    return make_stats(game_id=game_id, game_time=0.0, players=players)