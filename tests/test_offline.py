"""云顶陪玩的纯逻辑测试：数据文件解析、差异检测、提示语、配置。

不需要 N.E.K.O、不需要游戏。
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import fixtures
from neko_tft import cues
from neko_tft.config import PluginConfig
from neko_tft.encounter import EncounterWatcher
from neko_tft.game_model import TftState, is_stats_payload, load_name_map, name_key
from neko_tft.maomi import MetaLibrary
from neko_tft.tracker import DiffTracker, Thresholds

PLUGIN = Path(__file__).resolve().parent.parent
CHAMPION_IDS = load_name_map(PLUGIN / "champion_ids.json")
ALIASES = load_name_map(PLUGIN / "champion_aliases.json")
CHAMPION_SITE = load_name_map(PLUGIN / "champion_s19.json")
ITEM_MAP = load_name_map(PLUGIN / "item_names.json")
UNIT_ROLES = json.loads((PLUGIN / "unit_roles.json").read_text(encoding="utf-8"))


def _state(data=None, *, my_puuid=fixtures.ME_PUUID) -> TftState:
    return TftState.from_stats(
        data if data is not None else fixtures.make_stats(),
        my_puuid=my_puuid,
        champion_ids=CHAMPION_IDS,
        champion_aliases=ALIASES,
        champion_site=CHAMPION_SITE,
        unit_roles=UNIT_ROLES,
        item_names=ITEM_MAP,
    )


class TestGameModel(unittest.TestCase):
    def test_parses_game_metadata(self):
        st = _state(fixtures.make_stats(game_id=42, game_time=615, queue="RANKED_TFT"))
        self.assertEqual(st.game_id, 42)
        self.assertEqual(st.game_time_label, "00:10:15")
        self.assertEqual(st.queue_type, "RANKED_TFT")
        self.assertEqual(st.set_name, "Set 19")
        self.assertEqual(len(st.players), 8)

    def test_portal(self):
        no_portal = _state(fixtures.make_stats())
        self.assertEqual(no_portal.portal, "")
        with_portal = _state(fixtures.make_stats(portal="TFT_Portals_Golden"))
        self.assertEqual(with_portal.portal, "Golden")
        self.assertIn("本局城邦：Golden", with_portal.summary_text())

    def test_me_identified_by_puuid(self):
        st = _state()
        self.assertIsNotNone(st.me)
        self.assertEqual(st.me.name, "我")

    def test_me_missing_when_puuid_unknown(self):
        st = _state(my_puuid="nobody")
        self.assertIsNone(st.me)
        self.assertIn("认不出主人", st.summary_text())

    def test_loading_not_started(self):
        st = _state(fixtures.make_loading())
        self.assertFalse(st.started)
        self.assertEqual(st.alive_count, 0)
        self.assertFalse(st.finished)

    def test_started_and_alive_count(self):
        rows = fixtures.make_table(dead_others=(1, 2))
        st = _state(fixtures.make_stats(players=rows))
        self.assertTrue(st.started)
        self.assertEqual(st.alive_count, 6)

    def test_champion_localized(self):
        st = _state()
        champ = st.me.units[0].champion
        # 站点（S19）官方名优先
        expected = CHAMPION_SITE.get("Gragas") or CHAMPION_IDS.get("Gragas")
        self.assertEqual(champ, expected)
        self.assertNotIn("DA_", champ)
        self.assertNotIn("19", champ)

    def test_variant_and_season_position_ids(self):
        """实测遇到过的怪 ID 都要能还原：皮肤变体后缀、赛季号在中间。"""
        from neko_tft.game_model import clean_asset_id, localize_champion
        cases = {
            "DA_19_Ahri": "Ahri",
            "DA_Akali_TrueDamage19": "Akali",
            "DA_Seraphine19_Indie": "Seraphine",
            "DA_KSante19": "KSante",
            "DA_DrMundo19": "DrMundo",
        }
        for raw, expected in cases.items():
            self.assertEqual(clean_asset_id(raw), expected, raw)
            self.assertNotEqual(localize_champion(raw, CHAMPION_IDS, ALIASES), expected,
                                f"{raw} 应该被翻成中文，而不是留英文 ID")

    def test_covered_variant_and_spaced_ids(self):
        """数据里出现过的变体/带空格 ID 都要能翻成中文。"""
        from neko_tft.game_model import localize_champion
        # 变体棋子可能带自己的显示名（萨勒芬妮的变体显示为"芬妮"），
        # 只要求"能翻成中文且不含英文 ID"。
        for raw in ("DA_Seraphine19_Indie", "DA_Nunu & Willump19",
                    "DA_NunuAndWillump19"):
            got = localize_champion(raw, CHAMPION_IDS, ALIASES, CHAMPION_SITE)
            self.assertTrue(got, raw)
            self.assertFalse(any(ch.isascii() and ch.isalpha() for ch in got), got)

    def test_site_coverage_complete(self):
        """站点里每个棋子的 pbe_id 都能翻译，没有漏映射。"""
        from neko_tft.game_model import localize_champion
        self.assertTrue(CHAMPION_SITE)
        for cid in CHAMPION_SITE:
            if not cid.startswith("DA_"):
                got = localize_champion(cid, CHAMPION_IDS, ALIASES, CHAMPION_SITE)
                self.assertTrue(got, f"{cid} 没有中文名")

    def test_site_id_variants_resolve(self):
        """站点与游戏的 ID 写法差异都要能对上（点号/下划线、大小写）。"""
        from neko_tft.game_model import localize_champion
        pairs = {
            "DA_KaiSa19": "卡莎",
            "DA_KSante19": "奎桑提",
            "DA_NunuAndWillump19": "努努和威朗普",
            "DA_19_Ahri": "阿狸",
            "DA_MissFortune19": "厄运小姐",
            "DA_TwistedFate19": "崔斯特",
            "DA_Sona19": "娑娜",
            "DA_Alune19": "拉露恩",
            "DA_Gragas19": "古拉加斯",
        }
        for raw, expected in pairs.items():
            self.assertEqual(
                localize_champion(raw, CHAMPION_IDS, ALIASES, CHAMPION_SITE), expected, raw
            )
        # 阿卡丽的皮肤变体：官方名带后缀，但要包含"阿卡丽"
        for raw in ("DA_Akali_TrueDamage19", "DA_Akali_KDA19"):
            got = localize_champion(raw, CHAMPION_IDS, ALIASES, CHAMPION_SITE)
            self.assertIn("阿卡丽", got, raw)

    def test_unknown_champion_never_leaks_english(self):
        """没映射的棋子不能把英文 ID 带进播报（模型会乱猜成别的棋子）。"""
        board = [fixtures.make_unit("DA_NoSuchChamp19", star=2)]
        st = _state(fixtures.make_stats(players=fixtures.make_table(my_board=board)))
        self.assertEqual(st.me.units[0].champion, "")
        self.assertEqual(st.me.units[0].raw_id, "DA_NoSuchChamp19")
        self.assertEqual(st.me.board_text(), "")
        self.assertNotIn("NoSuchChamp", st.summary_text())

    def test_item_cleaned(self):
        unit = fixtures.make_unit("DA_Jinx19", items=["DA_HandOfJustice"])
        st = _state(fixtures.make_stats(players=fixtures.make_table(my_board=[unit])))
        # 有映射的装备要翻成中文
        self.assertEqual(st.me.units[0].items, [ITEM_MAP.get("DA_HandOfJustice", "正义之手")])

    def test_thiefs_gloves_only_item(self):
        """戴窃贼手套时只保留这一件（装备位内容是随机的，不能列）。"""
        board = [fixtures.make_unit(
            "DA_Ekko19", star=2,
            items=["DA_ThiefsGloves", "DA_Deathblade", "DA_InfinityEdge"],
        )]
        st = _state(fixtures.make_stats(players=fixtures.make_table(my_board=board)))
        self.assertEqual(st.me.units[0].items, ["窃贼手套"])

    def test_radiant_thiefs_gloves_only_item(self):
        board = [fixtures.make_unit(
            "DA_Ekko19", star=2,
            items=["DA_GuinsoosRageblade", "DA_ThiefsGlovesRadiant"],
        )]
        st = _state(fixtures.make_stats(players=fixtures.make_table(my_board=board)))
        self.assertEqual(st.me.units[0].items, ["光明版窃贼手套"])

    def test_normal_items_unchanged(self):
        board = [fixtures.make_unit(
            "DA_Ekko19", star=2, items=["DA_Deathblade", "DA_InfinityEdge"],
        )]
        st = _state(fixtures.make_stats(players=fixtures.make_table(my_board=board)))
        self.assertEqual(st.me.units[0].items, ["死亡之刃", "无尽之刃"])

    def test_dead_player(self):
        rows = fixtures.make_table(my_hp=0)
        st = _state(fixtures.make_stats(players=rows))
        self.assertTrue(st.me.is_dead)

    def test_carry_by_investment_not_positioning(self):
        """主 C 看实际投入（装备/星级），不是"这个英雄能不能当主 C"。"""
        board = [
            # 亚索带两件输出装 → 真主 C
            fixtures.make_unit("DA_Yasuo19", star=2,
                               items=["DA_Deathblade", "DA_InfinityEdge"]),
            # 德莱文是挂件：既是 is_carry 标记、又什么都没给
            fixtures.make_unit("DA_Draven19", star=1),
        ]
        st = _state(fixtures.make_stats(players=fixtures.make_table(my_board=board)))
        carry = st.me.carry()
        self.assertIsNotNone(carry)
        self.assertEqual(carry.champion, "亚索", "挂件德莱文不该被当主 C")

    def test_draven_sidepiece_not_carry(self):
        """德莱文裸装（哪怕数据里标过 is_carry）不能被认成主 C。"""
        board = [
            fixtures.make_unit("DA_Draven19", star=2),
            fixtures.make_unit("DA_Ahri19", star=2, items=["DA_RabadonsDeathcap"]),
        ]
        st = _state(fixtures.make_stats(players=fixtures.make_table(my_board=board)))
        self.assertEqual(st.me.carry().champion, "阿狸")

    def test_three_star_without_items_is_carry(self):
        """三星即使没装备也算主 C。"""
        board = [fixtures.make_unit("DA_Draven19", star=3)]
        st = _state(fixtures.make_stats(players=fixtures.make_table(my_board=board)))
        self.assertEqual(st.me.carry().champion, "德莱文")

    def test_three_star_weight_is_lowest(self):
        """三星权重最低：带装备的棋子优先于裸装三星。"""
        board = [
            fixtures.make_unit("DA_Draven19", star=3, price=3),          # 裸装三星
            fixtures.make_unit("DA_Yasuo19", star=1, price=4,
                               items=["DA_Deathblade"]),                 # 一装
        ]
        st = _state(fixtures.make_stats(players=fixtures.make_table(my_board=board)))
        self.assertEqual(st.me.carry().champion, "亚索")

    def test_sub_carry_and_sub_tank(self):
        board = [
            fixtures.make_unit("DA_Yasuo19", star=2, price=4,
                               items=["DA_Deathblade", "DA_InfinityEdge"]),
            fixtures.make_unit("DA_Ahri19", star=2, price=4,
                               items=["DA_RabadonsDeathcap"]),
            fixtures.make_unit("DA_Leona19", star=2, price=4,
                               items=["DA_WarmogsArmor"]),
            fixtures.make_unit("DA_Swain19", star=2, price=3,
                               items=["DA_GargoyleStoneplate"]),
        ]
        st = _state(fixtures.make_stats(players=fixtures.make_table(my_board=board)))
        self.assertEqual(st.me.carry().champion, "亚索")
        self.assertEqual(st.me.sub_carry().champion, "阿狸")
        self.assertEqual(st.me.tank().champion, "蕾欧娜")
        self.assertEqual(st.me.sub_tank().champion, "斯维因")
        text = st.summary_text()
        for line in ("主 C：亚索", "副 C：阿狸", "主坦：蕾欧娜", "副坦：斯维因"):
            self.assertIn(line, text)

    def test_no_sub_roles_when_single(self):
        board = [fixtures.make_unit("DA_Yasuo19", star=2, price=4,
                                    items=["DA_Deathblade"])]
        st = _state(fixtures.make_stats(players=fixtures.make_table(my_board=board)))
        self.assertIsNone(st.me.sub_carry())
        self.assertIsNone(st.me.sub_tank())
        self.assertNotIn("副 C", st.summary_text())

    def test_tank_by_positioning(self):
        board = [
            fixtures.make_unit("DA_Swain19", star=2, items=["DA_HandOfJustice"]),
            fixtures.make_unit("DA_Yasuo19", star=2, items=["DA_Deathblade"]),
        ]
        st = _state(fixtures.make_stats(players=fixtures.make_table(my_board=board)))
        self.assertEqual(st.me.tank().champion, "斯维因")
        self.assertIn("主坦：斯维因", st.summary_text())

    def test_no_carry_returns_none(self):
        """全场都没装备、没三星时不说主 C（宁缺毋滥）。"""
        board = [fixtures.make_unit("DA_Swain19", star=2)]
        st = _state(fixtures.make_stats(players=fixtures.make_table(my_board=board)))
        self.assertIsNone(st.me.carry())
        self.assertNotIn("主 C", st.summary_text())

    def test_standings_and_post_game(self):
        # 出现过淘汰之后才报名次
        st = _state(fixtures.make_stats(
            game_time=600,
            players=fixtures.make_table(my_standing=3, dead_others=(1,)),
        ))
        self.assertIn("第 3 名", st.standings_line())
        self.assertIn("10 分 0 秒", st.post_game_text())

    def test_no_rank_before_first_elimination(self):
        """第一个淘汰出现前，名次没有意义，播报里不能出现。"""
        st = _state(fixtures.make_stats(game_time=300))
        self.assertFalse(st.any_eliminated)
        self.assertEqual(st.standings_line(), "8 人都在")
        summary = st.summary_text()
        self.assertNotIn("第 1 名", summary)
        self.assertNotIn("第 2 名", summary)
        self.assertNotIn("第 ", summary)
        self.assertIn("血量前 3", summary)

    def test_double_up_no_rank_before_elimination(self):
        # 八人全活（还没有任何队伍出局）
        rows = [
            fixtures.make_player(
                "A" if r == 1 else f"P{r}", puuid="A" if r == 1 else f"p{r}",
                hp=50, standing=r,
            )
            for r in range(1, 9)
        ]
        st = _state(fixtures.make_stats(queue="RANKED_TFT_DOUBLE_UP", players=rows),
                    my_puuid="A")
        self.assertEqual(st.standings_line(), "4 队都在")
        summary = st.summary_text()
        self.assertNotIn("队伍第", summary)
        self.assertIn("血量前 3 队", summary)

    def _du_rows(self, alive_pairs):
        """构造双人局：alive_pairs 是 [(rank, name), ...]，其余人排在后面的名次。"""
        rows = []
        used = set()
        for rank, name in alive_pairs:
            rows.append(fixtures.make_player(name, puuid=name, hp=50, standing=rank))
            used.add(rank)
        n = 1
        while len(rows) < 8:
            if n in used:
                n += 1
                continue
            rows.append(fixtures.make_player(f"死人{n}", puuid=f"p{n}", hp=-99, standing=n))
            used.add(n)
            n += 1
        return rows

    def test_double_up_partner_by_group_id(self):
        """partnerGroupId 是权威队友分组，优先于名次对。"""
        rows = [
            fixtures.make_player("我", puuid="me", hp=50, standing=1, partner_group=7),
            fixtures.make_player("队友", puuid="mate", hp=50, standing=2, partner_group=7),
            fixtures.make_player("敌A", puuid="a", hp=50, standing=3, partner_group=8),
            fixtures.make_player("敌B", puuid="b", hp=50, standing=4, partner_group=8),
        ]
        st = _state(fixtures.make_stats(queue="RANKED_TFT_DOUBLE_UP", players=rows),
                    my_puuid="me")
        self.assertIsNotNone(st.partner)
        self.assertEqual(st.partner.name, "队友")
        self.assertTrue(st.is_teammate("队友"))
        self.assertFalse(st.is_teammate("敌A"))
        # 队友要出现在开局播报和小结里
        self.assertIn("队友", cues.build_game_start_cue(st).body)
        self.assertIn("队友：", st.summary_text())

    def test_teammate_star_up_like_owner(self):
        """队友三星按主人同款播报（含 1/2 费不限次数）。"""
        rows = fixtures.make_table()
        rows[1]["partnerGroupId"] = 3   # 让 对手A 成为队友
        rows[0]["partnerGroupId"] = 3
        rows[1]["boardPieces"] = [fixtures.make_unit("DA_Ahri19", star=1, price=1)]
        st = _state(fixtures.make_stats(queue="RANKED_TFT_DOUBLE_UP", players=rows),
                    my_puuid=fixtures.ME_PUUID)
        mate = st.partner
        self.assertIsNotNone(mate)

        t = DiffTracker(Thresholds())

        def snap() -> TftState:
            return _state(fixtures.make_stats(
                queue="RANKED_TFT_DOUBLE_UP", players=rows), my_puuid=fixtures.ME_PUUID)

        t.diff(None, snap())
        rows[1]["boardPieces"][0]["starLevel"] = 2
        c = [x for x in t.diff(snap(), snap()) if x.kind == "star_up"]
        self.assertEqual(c, [], "队友 ★2 不播（与主人门槛一致）")

        rows[1]["boardPieces"][0]["starLevel"] = 3
        c = [x for x in t.diff(snap(), snap()) if x.kind == "star_up"]
        # 队友走"自己人"分支，不再受"别人低费只一次"限制
        self.assertTrue(c)
        self.assertTrue(c[0].payload.get("teammate"))

    def test_teammate_star_text(self):
        rows = fixtures.make_table()
        rows[0]["partnerGroupId"] = 5
        rows[1]["partnerGroupId"] = 5
        st = _state(fixtures.make_stats(queue="RANKED_TFT_DOUBLE_UP", players=rows),
                    my_puuid=fixtures.ME_PUUID)
        cue = cues.build_star_up_cue(st, st.partner, "亚索", 3, price=3, teammate=True)
        self.assertIn("队友的", cue.body)
        self.assertIn("三星", cue.body)
        cue5 = cues.build_star_up_cue(st, st.partner, "亚索", 3, price=5, teammate=True)
        self.assertIn("队友的", cue5.body)
        self.assertEqual(cue5.tier, cues.TIER_CRITICAL)

    def test_double_up_teams_by_rank_pairs(self):
        # 1-2 一队、3-4 一队、5-6 一队、7-8 一队
        rows = self._du_rows([(1, "A"), (2, "B"), (3, "C"), (4, "D"),
                              (5, "E"), (6, "F"), (7, "G"), (8, "H")])
        st = _state(fixtures.make_stats(queue="RANKED_TFT_DOUBLE_UP", players=rows))
        self.assertEqual(len(st.teams), 4)
        for t in st.teams:
            self.assertEqual(len(t.players), 2)
        self.assertEqual(st.team_of(st.players[0]).team_rank, 1)   # 第 1 名 → 1 队
        self.assertEqual(st.team_of(st.players[2]).team_rank, 2)   # 第 3 名 → 2 队

    def test_double_up_finished_when_one_team_alive(self):
        # 只剩 1、2 名活着（同一队）→ 结束
        rows = self._du_rows([(1, "A"), (2, "B")])
        st = _state(fixtures.make_stats(queue="RANKED_TFT_DOUBLE_UP", players=rows))
        self.assertEqual(len(st.alive_teams), 1)
        self.assertTrue(st.finished, "双人模式只剩一队时应判结束")

    def test_double_up_not_finished_two_teams(self):
        # 1、2 一队、3、4 一队，两队都全员存活 → 没结束
        rows = self._du_rows([(1, "A"), (2, "A队友"), (3, "B"), (4, "B队友")])
        st = _state(fixtures.make_stats(queue="RANKED_TFT_DOUBLE_UP", players=rows))
        self.assertEqual(len(st.alive_teams), 2)
        self.assertFalse(st.finished)

    def test_double_up_one_member_dead_means_team_out(self):
        """一人血量清零，整队出局。"""
        rows = self._du_rows([(1, "A"), (2, "A队友"), (3, "B"), (4, "B队友")])
        # A 队友倒下 → 1 队出局
        rows[1]["health"] = -99
        st = _state(fixtures.make_stats(queue="RANKED_TFT_DOUBLE_UP", players=rows))
        team = st.team_of(st.players[0])
        self.assertFalse(team.alive)
        self.assertEqual(len(st.alive_teams), 1)
        self.assertTrue(st.finished)

    def test_double_up_elimination_team_nodes(self):
        # 1、2 队存活；7、8 那队都死 → 第 1 支出局队伍
        rows = self._du_rows([(1, "A"), (2, "A队友"), (3, "B"), (4, "B队友"),
                              (5, "C"), (6, "C队友")])
        st = _state(fixtures.make_stats(queue="RANKED_TFT_DOUBLE_UP", players=rows),
                    my_puuid="A")
        cue = cues.build_elimination_cue(st, st.players[-1], 8, total_eliminated=1)
        self.assertIsNotNone(cue)
        self.assertIn("第一支队伍出局", cue.body)
        self.assertEqual(cue.meta["milestone"], False)
        # 2 队出局 → 只剩两队，进决赛
        rows2 = self._du_rows([(1, "A"), (2, "A队友"), (3, "B"), (4, "B队友")])
        st2 = _state(fixtures.make_stats(queue="RANKED_TFT_DOUBLE_UP", players=rows2),
                     my_puuid="A")
        cue2 = cues.build_elimination_cue(st2, st2.players[-1], 6, total_eliminated=2)
        self.assertIsNotNone(cue2)
        self.assertIn("只剩两支队伍", cue2.body)
        self.assertNotIn("1v1", cue2.body)
        self.assertTrue(cue2.meta["milestone"])

    def test_double_up_my_elimination_team_out(self):
        # 队友先倒下 → 整队出局；主语应是"主人的队伍"
        rows = self._du_rows([(1, "A"), (2, "A队友"), (3, "B"), (4, "B队友")])
        rows[1]["health"] = -99
        st = _state(fixtures.make_stats(queue="RANKED_TFT_DOUBLE_UP", players=rows),
                    my_puuid="A")
        cue = cues.build_my_elimination_cue(st, st.me, 2)
        self.assertIn("队伍", cue.body)
        self.assertIn("队友", cue.body)
        self.assertIn("倒下", cue.body)
        self.assertIn("还剩 1 队", cue.body)

    def test_finished_when_one_alive(self):
        rows = fixtures.make_table(dead_others=tuple(range(7)))
        st = _state(fixtures.make_stats(players=rows))
        self.assertEqual(st.alive_count, 1)
        self.assertTrue(st.finished)

    def test_garbage_survives(self):
        for raw in ({}, {"statsBlock": None}, {"statsBlock": {"players": "x"}}, {"players": [None]}):
            st = _state(raw)
            self.assertEqual(st.players if isinstance(st.players, list) else [], st.players)

    def test_is_stats_payload(self):
        self.assertTrue(is_stats_payload(fixtures.make_stats()))
        self.assertFalse(is_stats_payload({"gameMode": "CLASSIC"}))
        self.assertFalse(is_stats_payload({}))

    def test_name_key(self):
        self.assertEqual(name_key("我#1234"), "我")
        self.assertEqual(name_key(" ABC "), "abc")


class TestDiffTracker(unittest.TestCase):
    def setUp(self):
        self.t = DiffTracker(Thresholds())

    def test_first_snapshot_silent(self):
        self.assertEqual(self.t.diff(None, _state()), [])

    def test_loading_produces_nothing(self):
        self.assertEqual(self.t.diff(None, _state(fixtures.make_loading())), [])

    def test_game_start_on_first_started(self):
        self.t.diff(None, _state(fixtures.make_loading()))
        changes = self.t.diff(None, _state(), emit_game_start=True)
        self.assertIn("game_start", [c.kind for c in changes])

    def test_elimination_once(self):
        self.t.diff(None, _state())
        rows = fixtures.make_table(dead_others=(1,))
        changes = self.t.diff(_state(), _state(fixtures.make_stats(players=rows, game_time=310)))
        self.assertIn("elimination", [c.kind for c in changes])
        again = self.t.diff(_state(fixtures.make_stats(players=rows, game_time=320)),
                            _state(fixtures.make_stats(players=rows, game_time=330)))
        self.assertNotIn("elimination", [c.kind for c in again])

    def test_my_elimination_rank(self):
        self.t.diff(None, _state(fixtures.make_stats(players=fixtures.make_table(my_hp=40, my_standing=4))))
        rows = fixtures.make_table(my_hp=-99, my_standing=7)
        changes = self.t.diff(
            _state(fixtures.make_stats(players=fixtures.make_table(my_hp=40, my_standing=4))),
            _state(fixtures.make_stats(players=rows)),
        )
        mine = [c for c in changes if c.kind == "my_elimination"]
        self.assertEqual(len(mine), 1)
        self.assertEqual(mine[0].payload["rank"], 7)

    def test_low_hp_once_per_threshold(self):
        self.t.diff(None, _state(fixtures.make_stats(players=fixtures.make_table(my_hp=60))))
        # 60 → 25：跨过 40 阈值
        c1 = self.t.diff(
            _state(fixtures.make_stats(players=fixtures.make_table(my_hp=60), game_time=300)),
            _state(fixtures.make_stats(players=fixtures.make_table(my_hp=25), game_time=320)),
        )
        self.assertEqual([c.payload["hp"] for c in c1 if c.kind == "low_hp"], [25])
        self.assertEqual([c.payload["threshold"] for c in c1 if c.kind == "low_hp"], [40])
        # 2 分钟**内**触发 20：压制，不播
        c2 = self.t.diff(
            _state(fixtures.make_stats(players=fixtures.make_table(my_hp=25), game_time=320)),
            _state(fixtures.make_stats(players=fixtures.make_table(my_hp=8), game_time=400)),
        )
        self.assertNotIn("low_hp", [c.kind for c in c2])
        # 再之后不会再触发（已标记）
        c3 = self.t.diff(
            _state(fixtures.make_stats(players=fixtures.make_table(my_hp=8), game_time=400)),
            _state(fixtures.make_stats(players=fixtures.make_table(my_hp=5), game_time=500)),
        )
        self.assertNotIn("low_hp", [c.kind for c in c3])

    def test_low_hp_20_after_2min_is_broadcast(self):
        self.t.diff(None, _state(fixtures.make_stats(players=fixtures.make_table(my_hp=60))))
        self.t.diff(
            _state(fixtures.make_stats(players=fixtures.make_table(my_hp=60), game_time=300)),
            _state(fixtures.make_stats(players=fixtures.make_table(my_hp=35), game_time=320)),
        )
        # 3 分钟后跨过 20 → 正常播
        c = self.t.diff(
            _state(fixtures.make_stats(players=fixtures.make_table(my_hp=35), game_time=320)),
            _state(fixtures.make_stats(players=fixtures.make_table(my_hp=18), game_time=520)),
        )
        self.assertEqual([x.payload["threshold"] for x in c if x.kind == "low_hp"], [20])

    def test_double_up_low_hp_thresholds(self):
        """双人模式用 30/1；30 播报后 2 分钟内触发 1 不播。"""
        def rows(hp):
            out = []
            for r in range(1, 9):
                out.append(fixtures.make_player(
                    "我" if r == 1 else f"P{r}",
                    puuid=fixtures.ME_PUUID if r == 1 else f"p{r}",
                    hp=hp if r == 1 else 100, standing=r,
                ))
            return out

        self.t.diff(None, _state(fixtures.make_stats(
            queue="RANKED_TFT_DOUBLE_UP", players=rows(50), game_time=300)))
        c1 = self.t.diff(
            _state(fixtures.make_stats(queue="RANKED_TFT_DOUBLE_UP",
                                       players=rows(50), game_time=300)),
            _state(fixtures.make_stats(queue="RANKED_TFT_DOUBLE_UP",
                                       players=rows(25), game_time=320)),
        )
        self.assertEqual([c.payload["threshold"] for c in c1 if c.kind == "low_hp"], [30])
        c2 = self.t.diff(
            _state(fixtures.make_stats(queue="RANKED_TFT_DOUBLE_UP",
                                       players=rows(25), game_time=320)),
            _state(fixtures.make_stats(queue="RANKED_TFT_DOUBLE_UP",
                                       players=rows(1), game_time=400)),
        )
        self.assertNotIn("low_hp", [c.kind for c in c2], "2 分钟内的 1 阈值应压制")

    def test_star_up_without_champion_name_is_skipped(self):
        """认不出中文名的棋子不参与升星播报（避免"三星 ，"）。"""
        rows = fixtures.make_table()
        rows[1]["boardPieces"] = [fixtures.make_unit("DA_NoSuchChamp19", star=1, price=1)]
        self.t.diff(None, _state(fixtures.make_stats(players=rows)))
        rows[1]["boardPieces"][0]["starLevel"] = 3
        changes = self.t.diff(_state(fixtures.make_stats(players=rows)),
                              _state(fixtures.make_stats(players=rows)))
        self.assertNotIn("star_up", [c.kind for c in changes])

    def test_others_low_hp_silent(self):
        self.t.diff(None, _state())
        rows = fixtures.make_table()
        rows[1]["health"] = 5
        changes = self.t.diff(_state(), _state(fixtures.make_stats(players=rows)))
        self.assertNotIn("low_hp", [c.kind for c in changes])

    def test_my_star_up_only_3(self):
        """默认只报三星：我 1→2 不说，1→3 才说。"""
        self.t.diff(None, _state())
        rows = fixtures.make_table()
        rows[0]["boardPieces"][1]["starLevel"] = 2
        self.assertNotIn("star_up", [c.kind for c in self.t.diff(
            _state(), _state(fixtures.make_stats(players=rows)))])
        rows[0]["boardPieces"][1]["starLevel"] = 3
        changes = self.t.diff(_state(fixtures.make_stats(players=rows)),
                              _state(fixtures.make_stats(players=rows)))
        stars = [(c.payload["champion"], c.payload["star"]) for c in changes if c.kind == "star_up"]
        self.assertTrue(stars)
        self.assertEqual(stars[0][1], 3)

    def test_other_low_cost_star_once(self):
        """别人 1/2 费三星每人只播一次；3 费以上每次都播。"""
        rows = fixtures.make_table()
        rows[1]["boardPieces"][0] = fixtures.make_unit("DA_Ahri19", star=1, price=2)
        self.t.diff(None, _state(fixtures.make_stats(players=rows)))
        # 第一次低费三星 → 播
        rows[1]["boardPieces"][0]["starLevel"] = 3
        first = [c for c in self.t.diff(_state(fixtures.make_stats(players=rows)),
                                        _state(fixtures.make_stats(players=rows)))
                 if c.kind == "star_up"]
        self.assertEqual(len(first), 1)
        # 同一人另一个低费三星 → 不再播
        rows[1]["boardPieces"].append(fixtures.make_unit("DA_Neeko19", star=3, price=1))
        second = [c for c in self.t.diff(_state(fixtures.make_stats(players=rows)),
                                         _state(fixtures.make_stats(players=rows)))
                  if c.kind == "star_up"]
        self.assertEqual(second, [])
        # 同一人 3 费三星 → 仍然播
        rows[1]["boardPieces"].append(fixtures.make_unit("DA_Swain19", star=3, price=3))
        third = [c for c in self.t.diff(_state(fixtures.make_stats(players=rows)),
                                        _state(fixtures.make_stats(players=rows)))
                 if c.kind == "star_up"]
        self.assertEqual(len(third), 1)
        self.assertEqual(third[0].payload["price"], 3)

    def test_my_low_cost_star_always(self):
        """主人自己的低费三星每次都播（不受"每人一次"限制）。"""
        rows = fixtures.make_table()
        rows[0]["boardPieces"][0] = fixtures.make_unit("DA_Ahri19", star=1, price=1)
        self.t.diff(None, _state(fixtures.make_stats(players=rows)))
        rows[0]["boardPieces"][0]["starLevel"] = 3
        a = [c for c in self.t.diff(_state(fixtures.make_stats(players=rows)),
                                    _state(fixtures.make_stats(players=rows)))
             if c.kind == "star_up"]
        self.assertEqual(len(a), 1)
        rows[0]["boardPieces"].append(fixtures.make_unit("DA_Neeko19", star=3, price=1))
        b = [c for c in self.t.diff(_state(fixtures.make_stats(players=rows)),
                                    _state(fixtures.make_stats(players=rows)))
             if c.kind == "star_up"]
        self.assertEqual(len(b), 1)

    def test_high_cost_star_up_carries_price(self):
        """三星事件要带上费用，4/5 费才能走特殊播报。"""
        rows = fixtures.make_table()
        rows[0]["boardPieces"][1] = fixtures.make_unit("DA_Yasuo19", star=1, price=5)
        self.t.diff(None, _state(fixtures.make_stats(players=rows)))
        rows[0]["boardPieces"][1]["starLevel"] = 3
        changes = self.t.diff(_state(fixtures.make_stats(players=rows)),
                              _state(fixtures.make_stats(players=rows)))
        star = [c for c in changes if c.kind == "star_up"][0]
        self.assertEqual(star.payload["price"], 5)

    def test_others_star2_silent_star3_announced(self):
        rows = fixtures.make_table()
        self.t.diff(None, _state(fixtures.make_stats(players=rows)))
        rows[1]["boardPieces"][0]["starLevel"] = 2
        self.assertNotIn("star_up", [c.kind for c in self.t.diff(
            _state(fixtures.make_stats(players=rows)), _state(fixtures.make_stats(players=rows)))])
        # 新的对比：上一份是 ★2，这一份是 ★3
        rows2 = fixtures.make_table()
        rows2[1]["boardPieces"][0]["starLevel"] = 2
        self.t.diff(None, _state(fixtures.make_stats(players=rows2)))
        rows2[1]["boardPieces"][0]["starLevel"] = 3
        self.assertIn("star_up", [c.kind for c in self.t.diff(
            _state(fixtures.make_stats(players=rows2)),
            _state(fixtures.make_stats(players=rows2)))])

    def test_new_game_by_game_id(self):
        self.t.diff(None, _state())
        self.assertTrue(self.t.is_new_game(_state(fixtures.make_stats(game_id=1)),
                                           _state(fixtures.make_stats(game_id=2))))

    def test_new_game_by_time_rewind(self):
        self.assertTrue(self.t.is_new_game(
            _state(fixtures.make_stats(game_time=900)),
            _state(fixtures.make_stats(game_time=10))))

    def test_same_game_not_new(self):
        self.assertFalse(self.t.is_new_game(
            _state(fixtures.make_stats(game_time=600)),
            _state(fixtures.make_stats(game_time=620))))

    def test_dead_players_no_further_changes(self):
        rows = fixtures.make_table(dead_others=(1,))
        self.t.diff(None, _state(fixtures.make_stats(players=rows)))
        rows[2]["boardPieces"][0]["starLevel"] = 3   # rows[2] 是 dead_others=(1,) 里的那位
        self.assertEqual(self.t.diff(_state(fixtures.make_stats(players=rows)),
                                     _state(fixtures.make_stats(players=rows))), [])


class TestEncounter(unittest.TestCase):
    def test_parses_vo_line(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "TFT.log"
            p.write_text("old\n", encoding="utf-8")
            w = EncounterWatcher(p)
            self.assertEqual(w.poll(), "")          # 首次只定位到末尾
            with p.open("a", encoding="utf-8") as f:
                f.write("[x]TFTAudioEventSubsystem: Event[MS_VO_Ekko19_Encounter] "
                        "Plays on Actor[TFTCharacter_123 {DA_Ekko19}]\n")
            self.assertEqual(w.poll(), "Ekko")
            self.assertEqual(w.poll(), "")          # 已消费

    def test_actor_fallback(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "TFT.log"
            p.write_text("", encoding="utf-8")
            w = EncounterWatcher(p)
            w.poll()
            with p.open("a", encoding="utf-8") as f:
                f.write("Encounter intro {DA_Qiyana19}\n")
            self.assertEqual(w.poll(), "Qiyana")

    def test_missing_file(self):
        w = EncounterWatcher(Path("definitely-not-here.log"))
        self.assertEqual(w.poll(), "")


class TestCues(unittest.TestCase):
    def _all(self):
        st = _state()
        me = st.me
        other = st.players[1]
        return [
            cues.build_game_start_cue(st),
            cues.build_my_elimination_cue(st, me, 3),
            cues.build_elimination_cue(st, other, 8, total_eliminated=1),
            cues.build_low_hp_cue(st, me, 12),
            cues.build_star_up_cue(st, me, me.units[0].champion, 3),
            cues.build_summary_cue(st),
            cues.build_post_game_cue(st, rank=3),
        ]

    def test_wrappers_and_no_fabrication(self):
        for cue in self._all():
            self.assertTrue(cue.text.startswith("（"))
            self.assertTrue(cue.text.endswith("）"))
            self.assertIn("不要编造", cue.text)
            self.assertIn("不要猜这一回合在打谁", cue.text)
            self.assertIn("不要报等级和金币", cue.text)
            self.assertTrue(cue.body.endswith("。"))

    def test_low_hp_threshold_texts(self):
        st = _state()
        me = st.me
        c40 = cues.build_low_hp_cue(st, me, 35, threshold=40)
        self.assertIn("最后一次容错", c40.body)
        self.assertIn("场面质量", c40.body)
        c20 = cues.build_low_hp_cue(st, me, 15, threshold=20)
        self.assertIn("最后一搏", c20.body)
        self.assertIn("金币花光", c20.body)
        generic = cues.build_low_hp_cue(st, me, 12, threshold=0)
        self.assertIn("危险线", generic.body)

    def test_guest_cue(self):
        st = _state()
        cue = cues.build_guest_cue(st, "艾克")
        self.assertIn("嘉宾是艾克", cue.text)
        self.assertIn("没有数据", cue.text)
        with_effect = cues.build_guest_cue(st, "艾克", "所有玩家开局多一件装备")
        self.assertIn("所有玩家开局多一件装备", with_effect.text)

    def test_elimination_nodes(self):
        """只在累计淘汰 1/4/6 人说；主人已出局时 4/6 不说。"""
        st = _state()
        other = st.players[1]
        first = cues.build_elimination_cue(st, other, 8, total_eliminated=1)
        self.assertIsNotNone(first)
        self.assertIn("老八", first.body)
        self.assertNotIn(other.name, first.body, "默认不应带玩家名字")
        # 非节点不播
        for n in (2, 3, 5, 7):
            self.assertIsNone(cues.build_elimination_cue(st, other, n, total_eliminated=n))
        # 4 人：主人活着 → 保底
        four = cues.build_elimination_cue(st, other, 5, total_eliminated=4)
        self.assertIn("保底", four.body)
        # 6 人：决赛 1v1，带上对手名字
        rows = fixtures.make_table(dead_others=tuple(range(6)))
        st6 = _state(fixtures.make_stats(players=rows))
        six = cues.build_elimination_cue(st6, other, 3, total_eliminated=6)
        self.assertIn("1v1", six.body)
        self.assertIn("决赛", six.body)
        self.assertNotIn(other.name, six.body)

    def test_elimination_names_toggle(self):
        """开关打开时才带名字，且 1v1 会点名对手。"""
        rows = fixtures.make_table(dead_others=tuple(range(6)))
        st = _state(fixtures.make_stats(players=rows))
        other = st.players[7]
        cue = cues.build_elimination_cue(
            st, other, 3, total_eliminated=6, show_player_names=True
        )
        self.assertIn(other.name, cue.body)
        self.assertIn("1v1", cue.body)
        # 主人已死：4/6 都不说
        dead_rows = fixtures.make_table(my_hp=-99, dead_others=(1, 2, 3))
        dead = _state(fixtures.make_stats(players=dead_rows))
        self.assertIsNone(cues.build_elimination_cue(dead, other, 5, total_eliminated=4))
        # 主人自己老八：不在这里说
        mine_dead = _state(fixtures.make_stats(players=fixtures.make_table(my_hp=-99, my_standing=8)))
        self.assertIsNone(cues.build_elimination_cue(mine_dead, mine_dead.me, 8, total_eliminated=1))

    def test_game_start_does_not_mention_hp(self):
        """开局人人 100 血，播报里不该出现血量。"""
        st = _state(fixtures.make_stats(players=fixtures.make_table(my_hp=100)))
        cue = cues.build_game_start_cue(st)
        self.assertNotIn("血", cue.body)
        self.assertNotIn("100", cue.body)

    def test_one_line_omits_full_hp_and_dead_hp(self):
        from neko_tft.game_model import Player
        full = Player(name="a", hp=100, rank=3)
        self.assertNotIn("血", full.one_line())
        hurt = Player(name="a", hp=42, rank=3)
        self.assertIn("42 血", hurt.one_line())
        dead = Player(name="a", hp=0, rank=5)
        self.assertIn("已出局", dead.one_line())
        self.assertNotIn("0 血", dead.one_line())
        self.assertIn("第 5 名", dead.one_line())

    def test_post_game_without_rank(self):
        cue = cues.build_post_game_cue(_state(fixtures.make_stats(players=fixtures.make_table(my_standing=-1))), rank=0)
        self.assertIn("不要说第几名", cue.text)

    def test_high_cost_star_up_special_text(self):
        st = _state()
        me, other = st.me, st.players[1]
        mine4 = cues.build_star_up_cue(st, me, "亚索", 3, price=4)
        self.assertIn("四费三星", mine4.body)
        self.assertEqual(mine4.tier, cues.TIER_CRITICAL)
        mine5 = cues.build_star_up_cue(st, me, "亚索", 3, price=5)
        self.assertIn("五费三星", mine5.body)
        other5 = cues.build_star_up_cue(st, other, "亚索", 3, price=5)
        self.assertIn("不好打", other5.body)
        normal = cues.build_star_up_cue(st, me, "亚索", 3, price=3)
        self.assertNotIn("费", normal.body)
        self.assertNotEqual(normal.tier, cues.TIER_CRITICAL)

    def test_tiers(self):
        self.assertEqual(cues.tier_for("game_end"), cues.TIER_CRITICAL)
        self.assertEqual(cues.tier_for("star_up"), cues.TIER_AMBIENT)
        for k in cues.EVENT_KEYS:
            self.assertIn(k, cues._KEY_TIERS)

    def test_recent_duplicate(self):
        from neko_tft.narrator import Narrator, NarratorConfig

        pushed = []
        n = Narrator(lambda text, meta: pushed.append(text) or {"submitted": True},
                     config=NarratorConfig(instant_mode=True))
        st = _state()
        cue = cues.build_summary_cue(st)
        self.assertFalse(n.recent_duplicate(cue, 1000.0))
        n.submit(cue, 1000.0, force=True)
        # 同样的正文，2 分钟内 → 判为重复
        same = cues.build_summary_cue(st)
        self.assertTrue(n.recent_duplicate(same, 1005.0))
        # 超过窗口 → 不算重复
        self.assertFalse(n.recent_duplicate(same, 1000.0 + 200))

    def test_render_plain(self):
        st = _state()
        plain = cues.render_plain(cues.build_low_hp_cue(st, st.me, 12))
        self.assertIn("12", plain)
        self.assertNotIn("用你自己的口吻", plain)


class TestMetaLibrary(unittest.TestCase):
    def _lib(self, d: Path) -> MetaLibrary:
        comps = {
            "generated_at": "2026-01-01",
            "comps": [{
                "name": "测试阵容", "tier": "T1", "avg_rank": 3.2,
                "top4_rate": 0.6, "top1_rate": 0.2, "play_rate": 0.5,
                "units": [{
                    "id": "DA_Ekko19", "name": "艾克", "cost": 4, "is_carry": True,
                    "needs_3star": False, "traits": ["DA_Frontman19", "法师"],
                    "items": [
                        {"id": "DA_BlueBuff", "name": "蓝霸符", "play_rate": 0.4,
                         "avg_rank": 2.7, "delta": -0.3, "necessity": 0.5},
                        {"id": "DA_JeweledGauntlet", "name": "珠光护手",
                         "play_rate": 0.3, "avg_rank": 3.0, "delta": 0.1, "necessity": -0.1},
                    ],
                }],
            }, {
                "name": "另一阵容", "tier": "T2", "avg_rank": 4.0,
                "top4_rate": 0.5, "top1_rate": 0.1, "play_rate": 0.3,
                "units": [{
                    "id": "DA_Jinx19", "name": "金克丝", "cost": 4, "is_carry": True,
                    "needs_3star": False, "traits": ["物理射手"],
                    "items": [{"id": "DA_InfinityEdge", "name": "无尽之刃",
                               "play_rate": 0.4, "avg_rank": 2.8, "delta": -0.2,
                               "necessity": 0.4}],
                }],
            }],
        }
        (d / "comps_s19.json").write_text(json.dumps(comps, ensure_ascii=False), encoding="utf-8")
        (d / "item_names.json").write_text(json.dumps({"DA_BlueBuff": "蓝霸符"}), encoding="utf-8")
        (d / "augments_s19.json").write_text(json.dumps(
            {"a1": {"name": "假人化", "desc": "获得训练假人", "rarity": "silver"}},
            ensure_ascii=False), encoding="utf-8")
        return MetaLibrary(d)

    def test_meta_and_build(self):
        with tempfile.TemporaryDirectory() as d:
            lib = self._lib(Path(d))
            self.assertTrue(lib.available)
            comps = lib.meta_comps(3)
            self.assertEqual(comps[0]["name"], "测试阵容")
            self.assertEqual(comps[0]["units"][0]["traits"][0], "Frontman")
            build = lib.item_build("艾克")
            self.assertTrue(build["found"])
            self.assertEqual(build["items"][0]["name"], "蓝霸符")
            self.assertEqual(build["items"][0]["necessity"], 0.5)

    def test_missing_champion(self):
        with tempfile.TemporaryDirectory() as d:
            lib = self._lib(Path(d))
            self.assertFalse(lib.item_build("不存在")["found"])

    def test_recommend_comps(self):
        with tempfile.TemporaryDirectory() as d:
            lib = self._lib(Path(d))
            rec = lib.recommend_comps({"艾克"}, 3)
            self.assertTrue(rec)
            self.assertEqual(rec[0]["name"], "测试阵容")
            self.assertIn("艾克", rec[0]["matched"])
            self.assertTrue(rec[0]["carry"]["owned"])
            # 没有匹配棋子时仍然给出版本阵容
            rec2 = lib.recommend_comps({"不存在"}, 3)
            self.assertTrue(rec2)
            self.assertEqual(rec2[0]["matched"], [])
            # 每套阵容的 carry.owned 必须各自判断，不能沿用上一套的值
            by_name = {r["name"]: r for r in lib.recommend_comps({"艾克"}, 3)}
            self.assertTrue(by_name["测试阵容"]["carry"]["owned"])
            self.assertFalse(by_name["另一阵容"]["carry"]["owned"])

    def test_augment_info(self):
        with tempfile.TemporaryDirectory() as d:
            lib = self._lib(Path(d))
            rows = lib.augment_info("假人")
            self.assertEqual(rows[0]["name"], "假人化")

    def test_missing_files(self):
        with tempfile.TemporaryDirectory() as d:
            lib = MetaLibrary(Path(d))
            self.assertFalse(lib.available)


class TestConfig(unittest.TestCase):
    def test_defaults(self):
        cfg = PluginConfig.from_raw(None)
        self.assertEqual(cfg.window_seconds, 8.0)
        self.assertEqual(cfg.low_hp_thresholds, [40, 20])
        self.assertNotIn("augment", cfg.announce)

    def test_default_stats_path(self):
        cfg = PluginConfig.from_raw(None)
        self.assertIn("TFTEoGStats.json", str(cfg.resolved_stats_path()))

    def test_overrides(self):
        cfg = PluginConfig.from_raw({"stats_path": r"C:\x\stats.json", "my_puuid": "abc",
                                     "low_hp_thresholds": "50, 20", "dry_run": "true"})
        self.assertTrue(cfg.dry_run)
        self.assertEqual(cfg.low_hp_thresholds, [50, 20])
        self.assertEqual(cfg.my_puuid, "abc")
        self.assertEqual(str(cfg.resolved_stats_path()), r"C:\x\stats.json")

    def test_unknown_keys(self):
        self.assertEqual(
            PluginConfig.unknown_keys({"window_second": 3, "announce": {}, "dry_run": True}),
            {"window_second"},
        )

    def test_plugin_toml_ids(self):
        text = (PLUGIN / "plugin.toml").read_text(encoding="utf-8")
        self.assertIn('id = "neko_tft"', text)
        self.assertIn('entry = "plugin.plugins.neko_tft:NekoTftPlugin"', text)
        self.assertEqual(PLUGIN.name, "neko_tft")


if __name__ == "__main__":
    unittest.main()