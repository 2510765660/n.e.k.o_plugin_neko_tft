"""对局状态机的集成测试：用临时统计文件驱动完整的一局云顶。

覆盖：开局、逐项变化、窗口合并、新局（gameId 变）、文件停止更新、
只剩一人（结束）、开关/干跑、LLM 工具、面板 context。
"""

from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from pathlib import Path

import fixtures
import neko_tft
import neko_tft.narrator as narrator_mod


class FakeClock:
    def __init__(self, start: float = 1000.0) -> None:
        self.now = start
        # 文件新鲜度用的是墙钟（time.time()），和 monotonic 分开。
        self.wall = time.time()

    def monotonic(self) -> float:
        return self.now

    def time(self) -> float:
        return self.wall

    def advance(self, seconds: float) -> None:
        self.now += seconds
        self.wall += seconds


class SilentLogger:
    def info(self, *_a, **_k):
        pass

    warning = error = debug = info


class Harness:
    def __init__(self, clock: FakeClock, raw_config: dict | None = None) -> None:
        self.clock = clock
        self.pushed: list[dict] = []
        self.dir = Path(tempfile.mkdtemp(prefix="neko_tft_"))
        self.stats = self.dir / "TFTEoGStats.json"
        self.logpath = self.dir / "TFT.log"
        self.logpath.write_text("", encoding="utf-8")
        self.plugin = neko_tft.NekoTftPlugin(ctx=None)
        self.plugin.logger = SilentLogger()
        self.plugin.push_message = self._push
        cfg = dict(raw_config or {})
        cfg.setdefault("stats_path", str(self.stats))
        cfg.setdefault("tft_log_path", str(self.logpath))
        cfg.setdefault("my_puuid", fixtures.ME_PUUID)
        cfg.setdefault("window_seconds", 8.0)
        cfg.setdefault("attach_ambient_to_events", False)
        cfg.setdefault("min_broadcast_game_seconds", 0.0)
        cfg.setdefault("summary_interval_seconds", 0.0)
        cfg.setdefault("poll_interval_seconds", 1.0)
        # 测试里文件"刚写下"，新鲜度检查不应拦它。
        cfg.setdefault("stats_max_age_seconds", 3600.0)
        # 默认关掉立即模式：多数测试要验证"合并成一句"的窗口行为。
        cfg.setdefault("instant_mode", False)
        # 测试不联网：关掉版本数据自动更新。
        cfg.setdefault("auto_refresh_meta", False)
        self.raw_config = cfg

    def _push(self, **kwargs) -> dict:
        self.pushed.append(kwargs)
        return {"submitted": True}

    async def start(self) -> None:
        # 市场校验会检查"测试是否往真实数据目录写东西"，所以把 data_path
        # 指到本次测试的临时目录；自动更新也关掉，避免联网。
        self.plugin.data_path = lambda name: str(self.dir / name)  # type: ignore[attr-defined]
        await self.plugin._load_config({"neko_tft": self.raw_config})

    def write(self, data: dict) -> None:
        self.stats.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def append_log(self, line: str) -> None:
        with self.logpath.open("a", encoding="utf-8") as f:
            f.write(line + "\n")

    def remove(self) -> None:
        try:
            self.stats.unlink()
        except OSError:
            pass

    async def poll(self, times: int = 1, dt: float = 2.0) -> None:
        for _ in range(times):
            await self.plugin.poll_match()
            self.clock.advance(dt)

    async def settle(self, extra: float = 2.0) -> None:
        window = float(self.raw_config.get("window_seconds", 8.0))
        await self.poll(times=int((window + extra) / 2) + 1)

    @property
    def texts(self) -> list[str]:
        return [p.get("parts", [{}])[0].get("text", "") for p in self.pushed]

    def count(self, needle: str) -> int:
        return " | ".join(self.texts).count(needle)

    def containing(self, needle: str) -> list[str]:
        return [t for t in self.texts if needle in t]


class _ClockMixin(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.clock = FakeClock()
        self._real = neko_tft.time
        self._real_narr = narrator_mod.time
        neko_tft.time = self.clock  # type: ignore[assignment]
        narrator_mod.time = self.clock  # type: ignore[assignment]

    def tearDown(self) -> None:
        neko_tft.time = self._real  # type: ignore[assignment]
        narrator_mod.time = self._real_narr  # type: ignore[assignment]

    async def harness(self, raw_config: dict | None = None) -> Harness:
        h = Harness(self.clock, raw_config)
        await h.start()
        return h


class TestSession(_ClockMixin):
    async def test_missing_file_is_quiet(self):
        h = await self.harness()
        await h.poll(times=3)
        self.assertEqual(h.pushed, [])
        self.assertFalse(h.plugin._in_game)

    async def test_loading_does_not_start(self):
        h = await self.harness()
        h.write(fixtures.make_loading())
        await h.poll()
        await h.settle()
        self.assertEqual(h.count("开了一局云顶"), 0)

    async def test_game_start_announced_once(self):
        h = await self.harness()
        h.write(fixtures.make_stats(game_time=10))
        await h.poll()
        await h.settle()
        self.assertEqual(h.count("开了一局云顶"), 1)
        await h.poll(times=3)
        await h.settle()
        self.assertEqual(h.count("开了一局云顶"), 1)

    async def test_elimination_and_my_elimination(self):
        h = await self.harness()
        h.write(fixtures.make_stats(players=fixtures.make_table()))
        await h.poll()
        await h.settle()
        rows = fixtures.make_table(dead_others=(1,), my_hp=20)
        h.write(fixtures.make_stats(players=rows, game_time=400))
        await h.poll()
        await h.poll()
        await h.settle()
        self.assertIn("老八", " ".join(h.texts))

        rows = fixtures.make_table(dead_others=(1,), my_hp=-99, my_standing=7)
        h.write(fixtures.make_stats(players=rows, game_time=420))
        await h.poll()
        self.assertIn("主人被淘汰了", " ".join(h.texts))
        self.assertEqual(h.plugin._my_rank, 7)

    async def test_low_hp_and_star_up(self):
        h = await self.harness()
        h.write(fixtures.make_stats(players=fixtures.make_table(my_hp=60)))
        await h.poll()
        await h.settle()
        rows = fixtures.make_table(my_hp=25)
        rows[0]["boardPieces"][0]["starLevel"] = 3
        h.write(fixtures.make_stats(players=rows, game_time=310))
        await h.poll()
        await h.poll()
        await h.settle()
        joined = " ".join(h.texts)
        self.assertIn("25", joined)
        self.assertIn("三星", joined)

    async def test_high_cost_star_up_is_announced(self):
        """4 费棋子升三星 → 特殊播报（带"四费三星"）。"""
        h = await self.harness({"instant_mode": True})
        rows = fixtures.make_table()
        rows[0]["boardPieces"][1] = fixtures.make_unit("DA_Yasuo19", star=1, price=4)
        h.write(fixtures.make_stats(players=rows))
        await h.poll()
        await h.settle()
        rows[0]["boardPieces"][1]["starLevel"] = 3
        h.write(fixtures.make_stats(players=rows, game_time=320))
        await h.poll()
        self.assertIn("四费三星", " ".join(h.texts))

    async def test_instant_mode_does_not_merge(self):
        """立即模式：同一份快照里的多条事件各说各的，不合并。"""
        h = await self.harness({"instant_mode": True})
        h.write(fixtures.make_stats(players=fixtures.make_table(my_hp=60)))
        await h.poll()
        await h.settle()
        before = len(h.pushed)
        rows = fixtures.make_table(my_hp=12)
        rows[0]["boardPieces"][1]["starLevel"] = 3
        h.write(fixtures.make_stats(players=rows, game_time=320))
        await h.poll()
        new = h.texts[before:]
        self.assertGreaterEqual(len(new), 2, new)     # 血量、升星各一条
        self.assertFalse(any(t.startswith("（主人正在玩云顶之弈，刚才") for t in new))
        for needle in ("12", "三星"):
            self.assertTrue(any(needle in t for t in new), needle)

    async def test_burst_merges(self):
        h = await self.harness()
        h.write(fixtures.make_stats(players=fixtures.make_table(my_hp=60)))
        await h.poll()
        await h.settle()
        before = len(h.pushed)
        rows = fixtures.make_table(my_hp=12)
        rows[0]["boardPieces"][1]["starLevel"] = 3
        h.write(fixtures.make_stats(players=rows, game_time=320))
        await h.poll()
        await h.poll()
        await h.settle()
        new = h.texts[before:]
        self.assertLessEqual(len(new), 3, new)
        joined = " ".join(new)
        self.assertIn("12", joined)

    async def test_new_game_by_game_id(self):
        h = await self.harness()
        h.write(fixtures.make_stats(game_id=1, game_time=900,
                                    players=fixtures.make_table(my_standing=2)))
        await h.poll()
        await h.settle()
        h.write(fixtures.make_stats(game_id=2, game_time=5))
        await h.poll()
        await h.settle()
        joined = " ".join(h.texts)
        self.assertIn("刚打完一局云顶", joined)   # 上一局赛后总结
        self.assertEqual(h.count("开了一局云顶"), 2)

    async def test_finished_when_one_left(self):
        h = await self.harness()
        h.write(fixtures.make_stats(players=fixtures.make_table(dead_others=tuple(range(7)))))
        await h.poll()
        self.assertIn("刚打完一局云顶", " ".join(h.texts))

    async def test_stale_file_ends_game(self):
        """很久没写（超过 stats_max_age）才判结束。"""
        h = await self.harness({"stats_max_age_seconds": 300})
        h.write(fixtures.make_stats())
        await h.poll()
        await h.settle()
        await h.poll(times=160)   # 推进 320 秒，文件不再更新
        self.assertIn("刚打完一局云顶", " ".join(h.texts))
        self.assertFalse(h.plugin._in_game)

    async def test_long_gap_does_not_end_game(self):
        """选秀/备战/结算界面的长空档（>game_over_grace）不能判结束。"""
        h = await self.harness({"game_over_grace_seconds": 90, "stats_max_age_seconds": 300})
        h.write(fixtures.make_stats(game_time=300))
        await h.poll()
        await h.settle()
        await h.poll(times=80)   # 160 秒空档
        self.assertEqual(h.count("刚打完一局云顶"), 0, "长空档被误判成了结束")
        self.assertTrue(h.plugin._in_game)

        # 空档后文件继续写：同一局继续播，不重开
        h.write(fixtures.make_stats(game_time=470, players=fixtures.make_table(dead_others=(1,))))
        await h.poll()
        await h.settle()
        self.assertEqual(h.count("开了一局云顶"), 1, "同一局不应重开")
        self.assertEqual(h.count("老八"), 1, "第 1 个出局应该在老八节点播一次")

    async def test_double_up_team_out_continues(self):
        """双人：我血量清零 = 我这队出局，但比赛还有 3 队，不应判结束。"""
        h = await self.harness({"stats_max_age_seconds": 300})
        h.write(fixtures.make_stats(
            queue="RANKED_TFT_DOUBLE_UP",
            players=fixtures.make_table(my_hp=100, my_standing=1),
        ))
        await h.poll()
        await h.settle()

        # 我出局（第 1 名那队），其余 3 队都活着
        h.write(fixtures.make_stats(
            queue="RANKED_TFT_DOUBLE_UP", game_time=600,
            players=fixtures.make_table(my_hp=-99, my_standing=1),
        ))
        await h.poll()
        await h.settle()
        self.assertIn("主人被淘汰了", " ".join(h.texts))
        self.assertIn("队伍第 1 名", " ".join(h.texts))
        self.assertEqual(h.count("刚打完一局云顶"), 0, "还有 3 队，不算结束")
        self.assertEqual(h.count("开了一局云顶"), 1)

    async def test_post_game_once(self):
        h = await self.harness()
        h.write(fixtures.make_stats(players=fixtures.make_table(dead_others=tuple(range(7)))))
        await h.poll()
        await h.poll(times=5)
        self.assertEqual(h.count("刚打完一局云顶"), 1)

    async def test_toggles_respected(self):
        h = await self.harness({"announce": {"star_up": False}})
        h.write(fixtures.make_stats())
        await h.poll()
        await h.settle()
        rows = fixtures.make_table()
        rows[0]["boardPieces"][1]["starLevel"] = 3
        h.write(fixtures.make_stats(players=rows, game_time=310))
        await h.poll()
        await h.settle()
        self.assertNotIn("三星", " ".join(h.texts))

    async def test_guest_from_log(self):
        h = await self.harness()
        h.write(fixtures.make_stats())
        await h.poll()
        await h.settle()
        h.append_log("[x]TFTAudioEventSubsystem: Event[MS_VO_Ekko19_Encounter] "
                     "Plays on Actor[TFTCharacter_1 {DA_Ekko19}]")
        await h.poll(times=2)
        await h.settle()
        self.assertEqual(h.count("嘉宾是艾克"), 1)
        await h.poll(times=3)
        await h.settle()
        self.assertEqual(h.count("嘉宾是艾克"), 1)

    async def test_guest_toggle(self):
        h = await self.harness({"announce": {"guest": False}})
        h.write(fixtures.make_stats())
        await h.poll()
        h.append_log("Event[MS_VO_Ekko19_Encounter] {DA_Ekko19}")
        await h.poll(times=3)
        await h.settle()
        self.assertEqual(h.count("嘉宾"), 0)

    async def test_stale_file_is_ignored(self):
        """上一局残留的文件（很久没更新）不能被当成实时对局。"""
        h = await self.harness({"stats_max_age_seconds": 60.0})
        h.write(fixtures.make_stats(game_time=663))
        old = time.time() - 600
        os.utime(h.stats, (old, old))
        await h.poll(times=3)
        await h.settle()
        self.assertEqual(h.pushed, [], "旧文件不应产生任何播报")
        self.assertFalse(h.plugin._in_game)

    async def test_fresh_file_still_works(self):
        h = await self.harness({"stats_max_age_seconds": 60.0})
        h.write(fixtures.make_stats(game_time=30))
        await h.poll()
        await h.settle()
        self.assertEqual(h.count("开了一局云顶"), 1)

    async def test_dry_run_silent(self):
        h = await self.harness({"dry_run": True})
        h.write(fixtures.make_stats())
        await h.poll()
        await h.settle()
        self.assertEqual(h.pushed, [])

    async def test_disabled(self):
        h = await self.harness({"enabled": False})
        h.write(fixtures.make_stats())
        await h.poll(times=2)
        self.assertEqual(h.pushed, [])

    async def test_user_chat_quiet_window(self):
        h = await self.harness({"user_chat_quiet_window_seconds": 30.0})
        h.write(fixtures.make_stats())
        await h.plugin.note_user_chat()
        await h.poll()
        await h.settle()
        self.assertEqual(h.count("开了一局云顶"), 0)
        await h.poll(times=20)
        await h.settle()
        self.assertEqual(h.count("开了一局云顶"), 1)


class TestSummary(_ClockMixin):
    async def test_summary_fires(self):
        h = await self.harness({"summary_after_seconds": 240.0, "summary_interval_seconds": 300.0})
        h.write(fixtures.make_stats(game_time=100))
        await h.poll()
        await h.settle()
        self.assertEqual(h.count("当前战况"), 0)
        h.write(fixtures.make_stats(game_time=245))
        await h.poll()
        await h.settle()
        self.assertEqual(h.count("当前战况"), 1)
        h.write(fixtures.make_stats(game_time=550))
        await h.poll()
        await h.settle()
        self.assertEqual(h.count("当前战况"), 2)

    async def test_summary_after_four_eliminated(self):
        """淘汰满 4 人：先播淘汰，再补一条小结。"""
        h = await self.harness({"instant_mode": False, "summary_interval_seconds": 0})
        h.write(fixtures.make_stats(players=fixtures.make_table(dead_others=(1, 2, 3))))
        await h.poll()
        await h.settle()
        rows = fixtures.make_table(dead_others=(1, 2, 3, 4))
        h.write(fixtures.make_stats(players=rows, game_time=700))
        await h.poll()
        await h.settle()
        joined = " ".join(h.texts)
        self.assertIn("保底", joined)          # 淘汰 4 人播报
        self.assertIn("当前战况", joined)      # 紧接的小结

    async def test_summary_after_four_skips_if_recent(self):
        """距上条小结不足最小间隔时，不补播。"""
        h = await self.harness({
            "instant_mode": False, "summary_interval_seconds": 300,
            "summary_after_seconds": 300, "summary_min_gap_seconds": 120,
        })
        # 定时小结在 600 秒时触发（首播门槛 300 秒已过）
        h.write(fixtures.make_stats(players=fixtures.make_table(dead_others=(1, 2, 3)),
                                     game_time=600))
        await h.poll()
        await h.settle()
        self.assertEqual(h.count("当前战况"), 1)
        # 60 秒后淘汰第 4 人：应跳过补播
        rows = fixtures.make_table(dead_others=(1, 2, 3, 4))
        h.write(fixtures.make_stats(players=rows, game_time=660))
        await h.poll()
        await h.settle()
        self.assertIn("保底", " ".join(h.texts))
        self.assertEqual(h.count("当前战况"), 1, "间隔太近不应补播")

    async def test_summary_now_not_duplicated_after_scheduled(self):
        """定时小结刚发过，紧接着手动触发不应再说一遍。"""
        h = await self.harness({"summary_after_seconds": 300.0,
                                "summary_interval_seconds": 300.0})
        h.write(fixtures.make_stats(game_time=320))
        await h.poll()
        await h.settle()
        self.assertEqual(h.count("当前战况"), 1)
        result = await h.plugin.tft_summary_now()
        value = getattr(result, "value", {})
        self.assertEqual(value.get("status"), "duplicate")
        self.assertEqual(h.count("当前战况"), 1)

    async def test_summary_now_entry(self):
        h = await self.harness()
        h.write(fixtures.make_stats(game_time=300))
        await h.poll()
        result = await h.plugin.tft_summary_now()
        self.assertIsNotNone(getattr(result, "value", None))
        self.assertEqual(h.count("当前战况"), 1)


class TestLlmTools(_ClockMixin):
    async def test_status_out_of_game(self):
        h = await self.harness()
        data = await h.plugin.tft_match_status()
        self.assertFalse(data["in_game"])

    async def test_status_in_game(self):
        h = await self.harness()
        h.write(fixtures.make_stats(game_time=300))
        await h.poll()
        data = await h.plugin.tft_match_status()
        self.assertTrue(data["in_game"])
        self.assertEqual(data["me"]["name"], "我")
        self.assertEqual(len(data["players"]), 8)

    async def test_player_status(self):
        h = await self.harness()
        h.write(fixtures.make_stats(game_time=300))
        await h.poll()
        found = await h.plugin.tft_player_status(who="对手a")
        self.assertTrue(found["found"])
        missing = await h.plugin.tft_player_status(who="不存在")
        self.assertFalse(missing["found"])

    async def test_comp_recommend_tool(self):
        h = await self.harness()
        h.write(fixtures.make_stats())
        await h.poll()
        result = await h.plugin.tft_comp_recommend(limit=3)
        value = result if isinstance(result, dict) else getattr(result, "value", {})
        self.assertTrue(value.get("in_game"))
        self.assertTrue(value.get("recommendations"))
        self.assertIn("my_units", value)

    async def test_recent_events(self):
        h = await self.harness()
        h.write(fixtures.make_stats())
        await h.poll()
        await h.settle()
        data = await h.plugin.tft_recent_events()
        self.assertTrue(data["events"])


class TestMetaRefresh(_ClockMixin):
    async def test_auto_refresh_downloads_and_reloads(self):
        import neko_tft
        h = await self.harness({"auto_refresh_meta": True})
        tmp = Path(h.dir)
        h.plugin.data_path = lambda name: str(tmp / name)  # type: ignore[attr-defined]
        called = {}

        def fake_refresh(dest, verbose=False):
            Path(dest).mkdir(parents=True, exist_ok=True)
            (Path(dest) / "comps_s19.json").write_text(
                json.dumps({"generated_at": "2026-01-01 00:00:00", "comps": []}),
                encoding="utf-8",
            )
            called["ok"] = True
            return True

        old = neko_tft.refresh_into
        neko_tft.refresh_into = fake_refresh
        try:
            h.plugin._auto_refresh_meta(force=True)
        finally:
            neko_tft.refresh_into = old
        self.assertTrue(called.get("ok"))

    async def test_auto_refresh_skips_when_fresh(self):
        import neko_tft
        h = await self.harness({"auto_refresh_meta": True})
        tmp = Path(h.dir)
        h.plugin.data_path = lambda name: str(tmp / name)  # type: ignore[attr-defined]
        cache = Path(tmp) / "meta"
        cache.mkdir(parents=True, exist_ok=True)
        (cache / "comps_s19.json").write_text(
            json.dumps({"generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                        "comps": []}), encoding="utf-8")
        called = {}

        def fake_refresh(dest, verbose=False):
            called["ok"] = True
            return True

        old = neko_tft.refresh_into
        neko_tft.refresh_into = fake_refresh
        try:
            h.plugin._auto_refresh_meta(force=False)
        finally:
            neko_tft.refresh_into = old
        self.assertFalse(called.get("ok"), "缓存未过期时不应下载")


class TestPanel(_ClockMixin):
    async def test_context_shape(self):
        h = await self.harness()
        h.write(fixtures.make_stats(game_time=300))
        await h.poll()
        ctx = await h.plugin.tft_settings()
        keys = {e["key"] for e in ctx["events"]}
        grouped = {k for g in ctx["event_groups"] for k in g["keys"]}
        self.assertEqual(keys, grouped)
        self.assertTrue(ctx["in_game"])
        self.assertTrue(ctx["me_found"])
        self.assertTrue(ctx["started"])
        self.assertIn("TFTEoGStats.json", ctx["stats_path"])

    async def test_set_announce(self):
        h = await self.harness()
        await h.plugin.set_announce(event="star_up", enabled=False)
        self.assertFalse(h.plugin._cfg.announce["star_up"])
        bad = await h.plugin.set_announce(event="nope", enabled=False)
        self.assertIsNotNone(getattr(bad, "error", None))

    async def test_diagnose(self):
        h = await self.harness()
        h.write(fixtures.make_stats())
        data = await h.plugin.tft_diagnose()
        value = getattr(data, "value", {})
        self.assertTrue(value.get("ok"))
        self.assertTrue(value.get("me_found"))
        self.assertEqual(value.get("players"), 8)


if __name__ == "__main__":
    unittest.main()