"""云顶之弈陪玩插件 —— N.E.K.O 侧入口。

数据源是云顶 Unreal 客户端落盘的 `TFTEoGStats.json`（局内每约 30~70 秒
改写一次的全量快照），不是 HTTP 接口 —— 详见 ``game_model.py`` 的说明。

职责边界（这个文件只做"接线"和状态机，不做判断）：

* ``game_model.py``   解析统计文件
* ``tracker.py``      两份快照之间发生了什么
* ``cues.py``         变化 → 给猫娘的中文提示
* ``config.py``       配置
* ``lcu.py``          只读拿本机 PUUID（判断"哪个是我"）
* ``narrator.py``     决定说不说、什么时候说
* 本文件              定时器、对局状态机、入口与 LLM 工具

安全边界：只**读一个本地 JSON 文件** + 只读地查一次客户端 PUUID。
不读游戏内存、不注入进程、不发送任何操作指令、不碰反作弊。
"""

from __future__ import annotations

import datetime
import json
import os
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Deque

from .config import PluginConfig
from .cues import (
    Cue,
    build_elimination_cue,
    build_game_start_cue,
    build_guest_cue,
    build_low_hp_cue,
    build_my_elimination_cue,
    build_post_game_cue,
    build_star_up_cue,
    build_summary_cue,
    is_announced,
    render_plain,
)
from .encounter import EncounterWatcher
from .game_model import (
    Player,
    TftState,
    is_stats_payload,
    load_name_map,
    localize_champion,
)
from .lcu import LcuIdentity
from .maomi import MetaLibrary
from .narrator import Narrator
from .refresh_maomi import refresh_into
from .tracker import Change, DiffTracker, Thresholds

try:  # 正常运行时走真实 SDK
    from plugin.sdk.plugin import (
        Err,
        NekoPluginBase,
        Ok,
        SdkError,
        lifecycle,
        llm_tool,
        neko_plugin,
        plugin_entry,
        timer_interval,
        tr,
        ui,
    )

    try:
        from plugin.sdk.plugin import message  # type: ignore[attr-defined]
    except ImportError:

        def message(**_kwargs):  # type: ignore[misc]
            def deco(fn):
                return fn
            return deco

except ModuleNotFoundError:  # 离线跑单元测试时的等价兜底
    def neko_plugin(cls):  # type: ignore[misc]
        return cls

    def _pass_deco(**_kwargs):  # type: ignore[misc]
        def deco(fn):
            return fn
        return deco

    plugin_entry = _pass_deco  # type: ignore[assignment]
    lifecycle = _pass_deco  # type: ignore[assignment]
    timer_interval = _pass_deco  # type: ignore[assignment]
    message = _pass_deco  # type: ignore[assignment]
    llm_tool = _pass_deco  # type: ignore[assignment]

    class _UiStub:  # type: ignore[no-redef]
        action = staticmethod(_pass_deco)
        context = staticmethod(_pass_deco)

    ui = _UiStub()  # type: ignore[assignment]

    def tr(key, default=None, **_kwargs):  # type: ignore[misc]
        return default

    class Err:  # type: ignore[no-redef]
        def __init__(self, error=None):
            self.error = error

    class Ok:  # type: ignore[no-redef]
        def __init__(self, value=None):
            self.value = value

    class SdkError(Exception):  # type: ignore[no-redef]
        pass

    class NekoPluginBase:  # type: ignore[no-redef]
        def __init__(self, ctx=None):
            self.ctx = ctx
            self.logger = None


_RECENT_MAX = 500
_CHAMPION_IDS_FILE = "champion_ids.json"
_CHAMPION_SITE_FILE = "champion_s19.json"
_UNIT_ROLES_FILE = "unit_roles.json"
_CHAMPION_ALIASES_FILE = "champion_aliases.json"
_ITEM_NAMES_FILE = "item_names.json"
_ENCOUNTER_EFFECTS_FILE = "encounter_effects.json"

_TOGGLE_EVENTS: tuple[str, ...] = (
    "game_start",
    "guest",
    "game_end",
    "my_elimination",
    "elimination",
    "low_hp",
    "star_up",
    "summary",
)

_EVENT_LABELS: dict[str, str] = {
    "game_start": "对局开始",
    "guest": "开局嘉宾（全局效果）",
    "game_end": "对局结束",
    "my_elimination": "我出局",
    "elimination": "别人出局 / 队伍出局",
    "low_hp": "血量危险（单人 40/20，双人 30/1）",
    "star_up": "升星（★3；4/5 费特殊）",
    "summary": "定期小结",
}


@neko_plugin
class NekoTftPlugin(NekoPluginBase):
    """云顶之弈陪玩。"""

    def __init__(self, ctx=None):
        super().__init__(ctx)
        self._cfg = PluginConfig()
        self._narrator = Narrator(self._push, config=self._cfg.to_narrator(), log=self._log)
        self._tracker = DiffTracker(self._thresholds())
        self._identity = LcuIdentity(log=self._log)
        self._meta = MetaLibrary(Path(__file__).resolve().parent)
        self._encounter = EncounterWatcher(Path(""), log=self._log)
        self._guest_announced = False
        self._guest = ""

        self._in_game = False
        self._polling = False
        self._stale_noted = False
        # 本局累计被淘汰的人数（用于 1/4/6 节点播报）。
        self._eliminated_count = 0
        self._elim_nodes_said: set[int] = set()
        self._last_poll_at = 0.0
        self._last_file_sig: tuple[int, float] | None = None
        self._last_update_at = 0.0
        self._game_started = False
        self._game_id = 0
        self._post_game_sent = False
        self._my_rank = 0
        self._last_state: TftState | None = None
        self._last_summary_game_time = 0.0
        self._recent: Deque[tuple[str, str]] = deque(maxlen=_RECENT_MAX)

        self._champion_ids: dict[str, str] = {}
        self._champion_site: dict[str, str] = {}
        self._unit_roles: dict[str, dict] = {}
        self._meta_lock = threading.Lock()
        self._champion_aliases: dict[str, str] = {}
        self._item_names: dict[str, str] = {}
        self._encounter_effects: dict[str, str] = {}
        self._puuid = ""

    # ── 生命周期 ────────────────────────────────────────────────

    @lifecycle(id="startup")
    async def startup(self, **_):
        self._setup_logging()
        await self._load_config()
        self._log(
            f"[启动] 已就绪：轮询 {self._cfg.poll_interval:.0f}s，"
            f"数据文件 {self._cfg.resolved_stats_path()}，"
            f"干跑={'开' if self._cfg.dry_run else '关'}"
        )
        if self._cfg.auto_refresh_meta:
            threading.Thread(
                target=self._auto_refresh_meta, kwargs={"force": False},
                name="neko_tft_meta_refresh", daemon=True,
            ).start()
        return Ok({"status": "ready"})

    @lifecycle(id="shutdown")
    async def shutdown(self, **_):
        self._in_game = False
        return Ok({"status": "stopped"})

    @lifecycle(id="config_change")
    async def on_config_change(self, old_config=None, new_config=None, mode="", **_):
        await self._load_config()
        return Ok({"status": "config_reloaded"})

    @message(id="note_user_chat", source="chat")
    async def note_user_chat(self, text: str = "", sender: str = "", **_):
        """用户说话了 → 推迟主动播报。刻意不记录 text（隐私文本只 print）。"""
        self._narrator.note_user_chat()
        return Ok({"ok": True})

    # ── 主轮询 ──────────────────────────────────────────────────

    # seconds 必须是字面量（neko-plugin 静态检查会读这个关键字）。
    @timer_interval(id="poll_match", seconds=2, auto_start=True)
    async def poll_match(self, **_):
        if not self._cfg.enabled:
            return Ok({"status": "disabled"})
        if self._polling:
            return Ok({"status": "busy"})

        now = time.monotonic()
        if now - self._last_poll_at < self._cfg.poll_interval:
            self._narrator.flush(now)
            return Ok({"status": "idle"})
        self._last_poll_at = now

        self._polling = True
        try:
            return await self._poll_body(now)
        finally:
            self._polling = False

    async def _poll_body(self, now: float) -> Ok:
        path = self._cfg.resolved_stats_path()
        try:
            stat = path.stat()
            sig = (stat.st_size, stat.st_mtime)
        except OSError:
            self._on_data_missing(now, reason="统计文件不存在")
            self._narrator.flush(now)
            return Ok({"status": "no_file"})

        # 文件是否"新鲜"：客户端每约 30~70 秒改写一次。超过 max_age 没动，
        # 就是上一局的残留（客户端没开 / 已退出），**绝不能**当成实时对局，
        # 否则一启动就把上一局重播一遍、还会误判"本局结束"。
        age = time.time() - stat.st_mtime
        fresh = age <= self._cfg.stats_max_age
        if not fresh:
            if self._in_game or self._game_started:
                self._log(
                    f"[对局] 统计文件 {age:.0f} 秒未更新，视为旧数据，停止跟踪"
                )
                self._in_game = False
                self._game_started = False
                self._tracker.reset()
                self._last_file_sig = None
                self._last_state = None
            elif self._last_file_sig is None:
                # 第一次看到就是个旧文件：记一笔，别每 2 秒刷一次日志。
                self._log(
                    f"[对局] 统计文件是旧数据（{age:.0f} 秒前），"
                    f"还不能确定是否在局内，先忽略"
                )
            self._last_file_sig = sig
            self._narrator.flush(now)
            return Ok({"status": "stale_file"})

        if sig == self._last_file_sig:
            # 文件没变：仍要盯日志里的嘉宾；结束判定只看"很久没写"，
            # 不因为一两分钟的空档就判结束（见 _check_finished）。
            age_now = time.time() - stat.st_mtime
            if age_now >= self._cfg.stats_max_age and self._game_started:
                self._log(f"[对局] 统计文件已 {age_now:.0f} 秒未更新，判定本局结束")
                self._emit_post_game(now, self._last_state)
                self._in_game = False
                self._game_started = False
                self._tracker.reset()
                self._narrator.flush(now)
                return Ok({"status": "stale_file"})
            if self._last_state is not None:
                self._maybe_guest(self._last_state, now)
            self._check_finished(now)
            self._narrator.flush(now)
            return Ok({"status": "unchanged"})
        self._last_file_sig = sig

        try:
            raw = path.read_text(encoding="utf-8", errors="replace")
            data = json.loads(raw)
        except (OSError, ValueError):
            # 正在被写入时可能读到半截 JSON —— 当这一拍没数据，不判结束。
            self._narrator.flush(now)
            return Ok({"status": "parse_error"})

        if not is_stats_payload(data):
            self._on_data_missing(now, reason="不是云顶统计块")
            self._narrator.flush(now)
            return Ok({"status": "not_tft"})

        self._last_update_at = now
        self._puuid = self._resolve_puuid()
        state = TftState.from_stats(
            data,
            my_puuid=self._puuid,
            my_name=self._cfg.my_name or self._identity.name,
            champion_ids=self._champion_ids,
            champion_aliases=self._champion_aliases,
            champion_site=self._champion_site,
            unit_roles=self._unit_roles,
            item_names=self._item_names,
        )

        if not self._in_game:
            self._in_game = True
            self._log("[对局] 检测到云顶统计文件开始更新")

        prev = self._last_state
        self._last_state = state

        if self._game_id and state.game_id and state.game_id != self._game_id:
            self._finish_previous_game(now, prev)
            self._tracker.reset()
            self._game_started = False
            self._post_game_sent = False
            self._my_rank = 0
            self._guest_announced = False
            self._guest = ""
            self._eliminated_count = 0
            self._elim_nodes_said = set()
            self._last_summary_game_time = 0.0
            prev = None

        self._game_id = state.game_id or self._game_id

        emit_start = False
        if state.started and not self._game_started:
            self._game_started = True
            emit_start = True
            self._log(f"[对局] 本局开始（gameId={state.game_id}，{state.queue_type}）")

        for change in self._tracker.diff(prev, state, emit_game_start=emit_start):
            self._emit_change(change, state, now)

        self._maybe_guest(state, now)

        if state.finished:
            # 只剩一队/一人活着 —— 本局确实结束了。双人模式下由模型自己判断
            # （文件里的 ffaStanding 是八人总名次，不区分队伍）。
            self._log(
                f"[对局] 存活 {state.alive_count}，判定本局结束"
                f"（{state.queue_type}）"
            )
            self._emit_post_game(now, state)
        else:
            self._maybe_summary(state, now)

        self._narrator.flush(now)
        return Ok({"status": "in_game", "game_time": state.game_time_label})

    def _maybe_guest(self, state: TftState, now: float) -> None:
        """从客户端日志里识别开局嘉宾（Encounter），一局只报一次。"""
        if not is_announced("guest", self._cfg.announce):
            return
        guest_id = self._encounter.poll()
        if not guest_id:
            return
        if self._guest_announced or not state.started:
            return
        self._guest_announced = True
        guest_cn = localize_champion(
            guest_id, self._champion_ids, self._champion_aliases, self._champion_site
        )
        effect = (
            self._encounter_effects.get(guest_cn)
            or self._encounter_effects.get(guest_id)
            or ""
        )
        self._guest = guest_cn
        cue = build_guest_cue(state, guest_cn, effect)
        self._record_recent(state, cue)
        self._narrator.submit(cue, now)

    def _check_finished(self, now: float) -> None:
        """文件没变时调用。**不能**用"多久没写"判结束。

        实测（2026-12-11 双人模式）：客户端在选秀/备战/结算界面会长时间
        不写统计文件，常见 90 秒以上的空档。早先按"90 秒没写 = 本局结束"
        判定，结果同一局里反复出现"本局结束 → 重开一局"。

        现在只在**很久很久**没写（``stats_max_age``，默认 5 分钟）才认为
        对局确实结束了；否则只做"等数据"的状态，等文件下次改写再继续。
        """
        if not self._in_game or not self._game_started:
            return
        stale = now - self._last_update_at
        if stale < self._cfg.stats_max_age:
            if stale >= self._cfg.game_over_grace and not self._stale_noted:
                self._log(f"[对局] 统计文件已 {stale:.0f} 秒未更新，等待下一次写入")
                self._stale_noted = True
            return
        self._stale_noted = False
        self._log(f"[对局] 统计文件已 {stale:.0f} 秒未更新，判定本局结束")
        self._emit_post_game(now, self._last_state)
        self._in_game = False
        self._game_started = False
        self._tracker.reset()

    def _finish_previous_game(self, now: float, prev: TftState | None) -> None:
        """检测到 gameId 变了 —— 上一局肯定结束了，补一条赛后总结。"""
        if self._game_started and not self._post_game_sent:
            self._emit_post_game(now, prev)

    # ── 变化 → 播报 ────────────────────────────────────────────

    def _count_elimination(self, state: TftState, player: Player) -> int:
        """累计淘汰数量。

        * 单人：已出局**玩家**数（1/4/6 节点）。
        * 双人：已出局**队伍**数（4 队，1/2 节点）。
        """
        if state.is_double_up:
            dead = sum(1 for t in state.teams if not t.alive)
        else:
            dead = sum(1 for p in state.players if p.is_dead)
        self._eliminated_count = max(self._eliminated_count, dead)
        return self._eliminated_count

    def _emit_change(self, change: Change, state: TftState, now: float) -> None:
        cue = self._cue_for(change, state)
        if cue is None:
            return
        if cue.key == "my_elimination":
            self._my_rank = int(change.payload.get("rank") or 0) or self._my_rank
        self._record_recent(state, cue)
        self._narrator.submit(cue, now)

        # 淘汰满 4 人：淘汰播报之后再补一条小结，并顺延下一次定时小结，
        # 免得两条隔几十秒连着说。
        if (
            change.kind == "elimination"
            and cue.meta.get("milestone")
            and self._cfg.summary_on_four_eliminated
            and is_announced("summary", self._cfg.announce)
        ):
            self._emit_summary_after_elimination(state, now)

    def _cue_for(self, change: Change, state: TftState) -> Cue | None:
        kind = change.kind
        if not is_announced(kind, self._cfg.announce):
            return None
        player = change.player
        payload = change.payload
        if kind == "game_start":
            return build_game_start_cue(state)
        if kind == "my_elimination":
            return build_my_elimination_cue(state, player, int(payload.get("rank") or 0))
        if kind == "elimination":
            rank = int(payload.get("rank") or 0)
            count = self._count_elimination(state, player)
            if count in self._elim_nodes_said:
                return None
            cue = build_elimination_cue(
                state, player, rank, total_eliminated=count,
                show_player_names=self._cfg.announce_player_names,
            )
            if cue is not None:
                self._elim_nodes_said.add(count)
            return cue
        if kind == "low_hp":
            return build_low_hp_cue(
                state, player, int(payload.get("hp") or 0),
                threshold=int(payload.get("threshold") or 0),
            )
        if kind == "star_up":
            return build_star_up_cue(
                state, player, str(payload.get("champion") or ""),
                int(payload.get("star") or 1),
                price=int(payload.get("price") or 0),
                teammate=bool(payload.get("teammate")),
            )
        return None

    def _emit_post_game(self, now: float, state: TftState | None = None) -> None:
        if self._post_game_sent:
            return
        state = state or self._last_state
        if not self._cfg.post_game_summary or state is None:
            return
        if state.game_time < self._cfg.min_broadcast_game_seconds and not self._recent:
            self._log(f"[播报] 跳过结算：对局只有 {state.game_time:.0f} 秒且没有事件")
            self._post_game_sent = True
            return
        if not is_announced("game_end", self._cfg.announce):
            self._log("[播报] 对局结束播报已在面板上关闭，跳过")
            return
        rank = self._my_rank
        if state.is_double_up:
            team = state.team_of(state.me)
            rank = team.team_rank if team is not None and team.team_rank > 0 else rank
        elif not rank and state.me is not None and state.me.rank > 0:
            rank = state.me.rank
        pending = self._narrator.take_pending_bodies()
        cue = build_post_game_cue(state, rank=rank, pending_items=pending)
        self._record_recent(state, cue)
        self._narrator.submit(cue, now, force=True)
        self._post_game_sent = True

    def _on_data_missing(self, now: float, *, reason: str) -> None:
        if not self._in_game:
            return
        if self._game_started and not self._post_game_sent:
            # 文件消失：多半是对局刚结束、客户端在收尾。交给 stale 逻辑前
            # 先看看是否已经"只剩一个"。
            self._check_finished(now)
            return
        self._in_game = False
        self._reset_session()

    # ── 小结 ────────────────────────────────────────────────────

    def _emit_summary_after_elimination(self, state: TftState, now: float) -> None:
        """淘汰满 4 人后补一条小结，并把定时小结的进度推到"现在+间隔"。"""
        if (
            self._last_summary_game_time > 0
            and state.game_time - self._last_summary_game_time < self._cfg.summary_min_gap
        ):
            self._log(
                f"[小结] 距上条小结只有 "
                f"{state.game_time - self._last_summary_game_time:.0f} 秒，跳过补播"
            )
            return

        cue = build_summary_cue(state)
        self._record_recent(state, cue)
        # 顺延：下一次定时小结从"现在"重新计一个间隔。
        self._last_summary_game_time = state.game_time
        self._log(f"[小结] 淘汰满 4 人，对局 {state.game_time_label} 补一条战况")
        self._narrator.submit(cue, now)

    def _maybe_summary(self, state: TftState, now: float) -> None:
        if not is_announced("summary", self._cfg.announce):
            return
        interval = self._cfg.summary_interval
        if interval <= 0:
            return
        if self._last_summary_game_time <= 0:
            due = self._cfg.summary_after
        else:
            due = self._last_summary_game_time + interval
        if due <= 0 or state.game_time < due:
            return
        self._last_summary_game_time = state.game_time
        cue = build_summary_cue(state)
        self._record_recent(state, cue)
        self._log(f"[小结] 对局 {state.game_time_label} 播报")
        self._narrator.submit(cue, now)

    # ── 状态/身份 ───────────────────────────────────────────────

    def _resolve_puuid(self) -> str:
        if self._cfg.my_puuid:
            return self._cfg.my_puuid
        return self._identity.refresh()

    def _reset_session(self) -> None:
        self._stale_noted = False
        self._game_started = False
        self._game_id = 0
        self._post_game_sent = False
        self._my_rank = 0
        self._guest_announced = False
        self._guest = ""
        self._eliminated_count = 0
        self._elim_nodes_said = set()
        self._last_summary_game_time = 0.0
        self._recent.clear()
        self._tracker.reset()

    def _push(self, text: str, meta: dict[str, Any]) -> dict[str, Any]:
        result = self.push_message(
            source="neko_tft",
            visibility=["chat"] if self._cfg.show_prompt_in_chat else [],
            ai_behavior="respond",
            parts=[{"type": "text", "text": text}],
            metadata=meta,
        )
        return result if isinstance(result, dict) else {"submitted": True}

    def _record_recent(self, state: TftState, cue: Cue) -> None:
        self._recent.append((state.game_time_label, render_plain(cue)))

    def _log(self, message: str) -> None:
        logger = getattr(self, "logger", None)
        if logger is not None:
            try:
                logger.info(message)
                return
            except Exception:
                pass
        print(f"[neko_tft] {message}")

    # ── 配置 ────────────────────────────────────────────────────

    def _setup_logging(self) -> None:
        level = (os.environ.get("NEKO_LOG_LEVEL") or "INFO").strip().upper()
        try:
            self.logger = self.enable_file_logging(log_level=level)
        except Exception:
            pass

    def _thresholds(self) -> Thresholds:
        cfg = self._cfg
        return Thresholds(
            low_hp_thresholds=tuple(cfg.low_hp_thresholds),
            low_hp_thresholds_double_up=tuple(cfg.low_hp_thresholds_double_up),
            low_hp_others=cfg.low_hp_others,
            low_hp_suppress=cfg.low_hp_suppress,
            announce_star_up=cfg.announce_star_up,
            star_min_star=cfg.star_min_star,
            only_star_3_for_others=cfg.only_star_3_for_others,
            announce_eliminations=cfg.announce.get("elimination", True),
            announce_my_elimination=cfg.announce.get("my_elimination", True),
        )

    async def _load_config(self, raw: dict[str, Any] | None = None) -> None:
        if raw is None:
            raw = {}
            try:
                dumped = await self.config.dump()
                if isinstance(dumped, dict):
                    raw = dumped
            except Exception as exc:
                self._log(f"[配置] 读取失败，全部使用默认值：{type(exc).__name__}: {exc}")
        section = raw.get("neko_tft")
        self._cfg = PluginConfig.from_raw(section)
        for warning in self._cfg.invariant_warnings():
            self._log(f"[配置] {warning}")
        unknown = PluginConfig.unknown_keys(section)
        if unknown:
            self._log(f"[配置] 有 {len(unknown)} 个键不认识，已忽略：{'、'.join(sorted(unknown))}")
        self._narrator.update_config(self._cfg.to_narrator())
        self._tracker.update_thresholds(self._thresholds())

        self._load_meta_tables()
        self._encounter = EncounterWatcher(
            self._cfg.resolved_tft_log_path(), log=self._log
        )
        self._log(
            f"[名字] 英雄映射 {len(self._champion_ids)} 条 / 别名 {len(self._champion_aliases)} 条 / "
            f"装备 {len(self._item_names)} 条"
        )

    def _meta_cache_dir(self) -> Path:
        """可写的版本数据目录（自动更新的落盘位置）。"""
        try:
            path = Path(self.data_path("meta"))
            path.mkdir(parents=True, exist_ok=True)
            return path
        except Exception:
            fallback = Path(__file__).resolve().parent / "meta_cache"
            try:
                fallback.mkdir(parents=True, exist_ok=True)
            except Exception:
                return Path(__file__).resolve().parent
            return fallback

    def _load_meta_tables(self) -> None:
        """加载名字/定位/版本阵容表。

        优先级：自动更新目录（data/meta） > 插件自带文件 > 用户覆盖表。
        这样自动更新成功后立刻生效，失败时仍有打包时的快照可用。
        """
        base = Path(__file__).resolve().parent
        cache = self._meta_cache_dir()

        def merged(filename: str) -> dict:
            out: dict = {}
            for d in (base, cache):
                p = d / filename
                if p.is_file():
                    out.update(load_name_map(p))
            out.update(load_name_map(self._overlay_path(filename)))
            return out

        self._champion_ids = merged(_CHAMPION_IDS_FILE)
        self._champion_site = merged(_CHAMPION_SITE_FILE)
        self._champion_aliases = merged(_CHAMPION_ALIASES_FILE)
        self._item_names = merged(_ITEM_NAMES_FILE)
        self._encounter_effects = merged(_ENCOUNTER_EFFECTS_FILE)

        roles: dict[str, dict] = {}
        for d in (base, cache):
            roles.update(_load_roles(d / _UNIT_ROLES_FILE))
        self._unit_roles = roles

        # MetaLibrary 从"有 comps_s19.json 的目录"读；优先自动更新目录。
        self._meta = MetaLibrary(
            cache if (cache / "comps_s19.json").is_file() else base
        )
        self._log(
            f"[版本数据] 已加载：阵容 {self._meta.comp_count} 套，"
            f"更新时间 {self._meta.generated_at or '未知'}"
        )

    def _auto_refresh_meta(self, *, force: bool) -> None:
        """后台检查/更新 maomitft 数据；失败保持本地快照。"""
        if not self._meta_lock.acquire(blocking=False):
            return
        try:
            cache = self._meta_cache_dir()
            comps = cache / "comps_s19.json"
            if not force and comps.is_file():
                try:
                    import json as _json

                    stamp = _json.loads(comps.read_text(encoding="utf-8")).get(
                        "generated_at"
                    )
                    # 用 datetime 而不是 time.strptime：测试会把 time 换成
                    # 假时钟（没有 strptime），用 datetime 不受影响。
                    age_h = (
                        datetime.datetime.now()
                        - datetime.datetime.strptime(stamp, "%Y-%m-%d %H:%M:%S")
                    ).total_seconds() / 3600.0
                    if age_h < self._cfg.meta_refresh_hours:
                        self._log(
                            f"[版本数据] 缓存 {age_h:.1f} 小时，未到 "
                            f"{self._cfg.meta_refresh_hours:.0f} 小时，跳过更新"
                        )
                        return
                except Exception:
                    pass
            self._log("[版本数据] 开始更新（maomitft S19）…")
            if refresh_into(cache, verbose=False):
                self._load_meta_tables()
                self._log("[版本数据] 更新完成")
            else:
                self._log("[版本数据] 更新失败，继续使用本地快照")
        finally:
            self._meta_lock.release()

    def _overlay_path(self, filename: str) -> Path:
        try:
            return Path(self.data_path(filename))
        except Exception:
            base = getattr(self, "storage_dir", None) or getattr(self, "plugin_dir", None)
            if isinstance(base, Path):
                return base / filename
            return Path(filename)

    # ── 给 LLM 的工具 ───────────────────────────────────────────

    @llm_tool(
        name="tft_match_status",
        description=(
            "查询主人当前云顶之弈对局的实时状态：是否在局内、对局时长、名次、"
            "血量、阵容和装备，主 C / 副 C / 主坦 / 副坦，以及其余七人的情况。"
            "当主人问'我这局打得怎么样''现在什么局势''我还有多少血'时调用。"
            "返回的英雄名已经换成玩家常用叫法，原样使用。"
        ),
        parameters={"type": "object", "properties": {}, "required": []},
    )
    async def tft_match_status(self) -> dict:
        state = self._last_state
        if not self._in_game or state is None or not state.started:
            return {
                "in_game": False,
                "hint": "主人当前不在云顶对局中（或刚进对局、数据还没就绪）。"
                        "直接如实回答即可，不要编造战况。",
            }
        return {
            "in_game": True,
            "game_time": state.game_time_label,
            "queue": state.queue_type,
            "portal": state.portal,
            "guest": self._guest,
            "me": _player_dict(state.me),
            # 双人模式的队友（没识别出来就是 None）
            "partner": _player_dict(state.partner),
            "standings": state.standings_line(),
            "alive": state.alive_count,
            "players": [_player_dict(p) for p in state.players],
            "recent_events": [text for _clock, text in self._recent],
        }

    @llm_tool(
        name="tft_player_status",
        description=(
            "查询云顶对局里某一名玩家或某个英雄的实时状态（血量、名次、阵容）。"
            "参数填玩家名或英雄名（常用叫法），不区分大小写。留空则列出所有人。"
        ),
        parameters={
            "type": "object",
            "properties": {"who": {"type": "string", "description": "玩家名或英雄名。"}},
            "required": [],
        },
    )
    async def tft_player_status(self, *, who: str = "") -> dict:
        state = self._last_state
        if not self._in_game or state is None:
            return {"found": False, "hint": "主人当前不在对局中。"}
        needle = str(who or "").strip().lower()
        if not needle:
            return {"found": True, "players": [_player_dict(p) for p in state.players]}
        match = next(
            (p for p in state.players
             if needle in p.name.lower()
             or any(needle in u.champion.lower() for u in p.units)),
            None,
        )
        if match is None:
            names = "、".join(p.name for p in state.players)
            return {"found": False, "hint": f"这一局里没有叫 {who} 的人。场上玩家：{names}"}
        return {
            "found": True,
            "player": _player_dict(match),
            "is_me": match is state.me,
            "is_teammate": state.is_teammate(match.name),
        }

    @llm_tool(
        name="tft_recent_events",
        description=(
            "查询这局云顶里最近发生过的事（出局、升星、血量告急、开局嘉宾）。"
            "回答'谁是主 C / 副 C / 主坦 / 副坦'时以这些字段为准，"
            "不要自己按名气或费用猜。"
            "当主人问'刚才发生了什么''谁出局了'时调用。"
        ),
        parameters={"type": "object", "properties": {}, "required": []},
    )
    async def tft_recent_events(self) -> dict:
        if not self._recent:
            return {"events": [], "hint": "这局还没有记录到事件。" if self._in_game
                    else "主人当前不在对局中。"}
        return {"events": [{"at": c, "what": t} for c, t in list(self._recent)[-10:]]}

    @llm_tool(
        name="tft_item_build",
        description=(
            "查询某个云顶棋子的推荐出装（来自版本主流数据统计：每件装备的出场率、"
            "平均名次、必要性）。当主人问'这个棋子出什么装备''X 怎么出装'时调用。"
            "参数填棋子常用中文名。回答时说明这是版本主流样本，不是每局必出。"
        ),
        parameters={
            "type": "object",
            "properties": {"champion": {"type": "string", "description": "棋子名字，如「艾克」。"}},
            "required": ["champion"],
        },
    )
    async def tft_item_build(self, *, champion: str = "") -> dict:
        if not self._cfg.enable_meta_tools:
            return {"found": False, "hint": "版本出装数据已在配置里关闭。"}
        if not self._meta.available:
            return {"found": False, "hint": "还没有版本数据，请先运行 refresh_maomi.py。"}
        return self._meta.item_build(champion)

    @llm_tool(
        name="tft_meta_comps",
        description=(
            "查询当前版本的主流云顶阵容（名次、前四率、吃鸡率、出场率、核心棋子）。"
            "当主人问'现在什么阵容强''这版本玩什么'时调用。"
            "说明这是版本统计，不是每局必赢。"
        ),
        parameters={
            "type": "object",
            "properties": {"limit": {"type": "integer", "description": "返回几套，默认 5。"}},
            "required": [],
        },
    )
    async def tft_meta_comps(self, *, limit: int = 5) -> dict:
        if not self._cfg.enable_meta_tools:
            return {"hint": "版本阵容数据已在配置里关闭。"}
        if not self._meta.available:
            return {"hint": "还没有版本数据，请先运行 refresh_maomi.py。"}
        return {
            "generated_at": self._meta.generated_at,
            "comps": self._meta.meta_comps(limit),
            "note": "来自 maomitft S19 统计，是版本主流样本，不是每局必赢",
        }

    @llm_tool(
        name="tft_comp_recommend",
        description=(
            "根据版本统计（maomitft S19，33 套阵容）并结合主人**当前场上的棋子**，"
            "推荐最合适的阵容：给出版本梯队、前四/吃鸡率、已凑到的棋子、"
            "还缺的关键棋子与主 C 出装。"
            "当主人问'我这阵容该往哪个方向走''推荐个阵容''我现在能转什么'时调用。"
            "要说明这是版本统计推荐，不是每局必赢。"
        ),
        parameters={
            "type": "object",
            "properties": {"limit": {"type": "integer", "description": "返回几套，默认 3。"}},
            "required": [],
        },
    )
    async def tft_comp_recommend(self, *, limit: int = 3) -> dict:
        if not self._cfg.enable_meta_tools:
            return {"hint": "版本阵容数据已在配置里关闭。"}
        if not self._meta.available:
            return {"hint": "还没有版本数据，请先运行 refresh_maomi.py。"}
        state = self._last_state
        if not self._in_game or state is None or not state.started or state.me is None:
            return {
                "in_game": False,
                "top_comps": self._meta.meta_comps(limit),
                "hint": "不在对局中，先给版本强势阵容；进对局后会结合场上棋子推荐。",
            }
        mine = {u.champion for u in state.me.units if u.champion}
        return {
            "in_game": True,
            "my_units": sorted(mine),
            # 判断主 C / 副 C / 主坦 / 副坦用这里的字段，不要凭棋子名气猜。
            "my_roles": _roles_dict(state.me),
            "recommendations": self._meta.recommend_comps(mine, limit),
            "note": "按当前场上棋子与版本阵容的重合度排序；版本统计，不是每局必赢。",
        }

    @llm_tool(
        name="tft_augment_info",
        description=(
            "查询强化符文（海克斯）的说明。参数填符文名或关键词。"
            "当主人问'XX 符文是什么意思''有什么强力符文'时调用。"
        ),
        parameters={
            "type": "object",
            "properties": {"query": {"type": "string", "description": "符文名或关键词。"}},
            "required": ["query"],
        },
    )
    async def tft_augment_info(self, *, query: str = "") -> dict:
        if not self._cfg.enable_meta_tools:
            return {"found": False, "hint": "符文数据已在配置里关闭。"}
        rows = self._meta.augment_info(query)
        return {"found": bool(rows), "items": rows} if rows else {
            "found": False, "hint": f"没找到和「{query}」相关的符文。"
        }

    # ── 面板 ────────────────────────────────────────────────────

    @ui.context(id="tft_settings")
    async def tft_settings(self):
        state = self._last_state
        return {
            "events": [
                {"key": k, "label": _EVENT_LABELS.get(k, k),
                 "enabled": bool(self._cfg.announce.get(k, True))}
                for k in _TOGGLE_EVENTS
            ],
            "event_groups": [
                {"id": "progress", "title": "对局进程",
                 "keys": ["game_start", "guest", "summary", "game_end"]},
                {"id": "danger", "title": "血量与出局",
                 "keys": ["my_elimination", "elimination", "low_hp"]},
                {"id": "build", "title": "阵容成长",
                 "keys": ["star_up"]},
            ],
            "dry_run": bool(self._cfg.dry_run),
            "show_prompt_in_chat": bool(self._cfg.show_prompt_in_chat),
            "enabled": bool(self._cfg.enabled),
            "in_game": bool(self._in_game),
            "started": bool(state.started) if state else False,
            "me_found": bool(state is not None and state.me is not None),
            "game_time": state.game_time_label if state is not None else "",
            "queue": state.queue_type if state is not None else "",
            "portal": state.portal if state is not None else "",
            "guest": self._guest,
            "partner": state.partner.name if state is not None and state.partner else "",
            "queued": self._narrator.queue_depth,
            "stats_path": str(self._cfg.resolved_stats_path()),
            "meta_available": bool(self._meta.available),
            "meta_generated_at": self._meta.generated_at,
            "meta_auto_refresh": bool(self._cfg.auto_refresh_meta),
            "score": state.standings_line() if state is not None else "",
            "instant_mode": bool(self._cfg.instant_mode),
            "window_seconds": self._cfg.window_seconds,
            "normal_gap": self._cfg.normal_gap,
        }

    @ui.action(id="set_announce", label=tr("actions.set_announce.label", default="切换事件播报"),
               refresh_context=True)
    @plugin_entry(
        id="set_announce",
        name=tr("entries.set_announce.name", default="切换事件播报"),
        description=tr("entries.set_announce.description",
                       default="打开或关闭某一类云顶事件的播报。由插件面板调用。"),
        input_schema={
            "type": "object",
            "properties": {
                "event": {"type": "string", "description": "事件 key。"},
                "enabled": {"type": "boolean"},
            },
            "required": ["event"],
            "additionalProperties": False,
        },
    )
    async def set_announce(self, event: str = "", enabled: bool = True, **_):
        key = str(event or "").strip()
        if key not in _TOGGLE_EVENTS:
            return Err(SdkError(f"未知的播报事件：{key!r}"))
        want = bool(enabled)
        self._cfg.announce[key] = want
        self._narrator.update_config(self._cfg.to_narrator())
        self._tracker.update_thresholds(self._thresholds())
        persisted = await self._persist_config({"neko_tft": {"announce": {key: want}}})
        self._log(f"[设置] 播报 {key} → {'开' if want else '关'}（持久化{'成功' if persisted else '失败'}）")
        return Ok({"message": f"{key} {'已开启' if want else '已关闭'}", "event": key,
                   "enabled": want, "persisted": persisted})

    @ui.action(id="set_show_prompt_in_chat",
               label=tr("actions.set_show_prompt_in_chat.label", default="切换提示文本显示"),
               refresh_context=True)
    @plugin_entry(
        id="set_show_prompt_in_chat",
        name=tr("entries.set_show_prompt_in_chat.name", default="切换提示文本显示"),
        description=tr("entries.set_show_prompt_in_chat.description",
                       default="控制播报的提示文本要不要显示在聊天窗口。由插件面板调用。"),
        input_schema={"type": "object",
                      "properties": {"enabled": {"type": "boolean"}},
                      "required": ["enabled"], "additionalProperties": False},
    )
    async def set_show_prompt_in_chat(self, enabled: bool = False, **_):
        want = bool(enabled)
        self._cfg.show_prompt_in_chat = want
        persisted = await self._persist_config({"neko_tft": {"show_prompt_in_chat": want}})
        return Ok({"enabled": want, "persisted": persisted})

    @ui.action(id="set_dry_run", label=tr("actions.set_dry_run.label", default="切换干跑"),
               refresh_context=True)
    @plugin_entry(
        id="set_dry_run",
        name=tr("entries.set_dry_run.name", default="切换干跑"),
        description=tr("entries.set_dry_run.description",
                       default="干跑模式下完整识别和仲裁，但只写日志、不让猫娘说话。由插件面板调用。"),
        input_schema={"type": "object",
                      "properties": {"enabled": {"type": "boolean"}},
                      "required": ["enabled"], "additionalProperties": False},
    )
    async def set_dry_run(self, enabled: bool = True, **_):
        want = bool(enabled)
        self._cfg.dry_run = want
        self._narrator.update_config(self._cfg.to_narrator())
        persisted = await self._persist_config({"neko_tft": {"dry_run": want}})
        return Ok({"enabled": want, "persisted": persisted})

    async def _persist_config(self, patch: dict[str, Any]) -> bool:
        ctx = getattr(self, "ctx", None)
        update_own = getattr(ctx, "update_own_config", None)
        if callable(update_own):
            try:
                await update_own(patch)
                return True
            except Exception as exc:
                self._log(f"[设置] ctx.update_own_config 失败：{type(exc).__name__}: {exc}")
        config = getattr(self, "config", None)
        update = getattr(config, "update", None)
        if callable(update):
            try:
                await update(patch)
                return True
            except Exception as exc:
                self._log(f"[设置] config.update 失败：{type(exc).__name__}: {exc}")
        return False

    # ── 入口 ────────────────────────────────────────────────────

    @plugin_entry(
        id="tft_status",
        name=tr("entries.tft_status.name", default="陪玩状态"),
        description=tr("entries.tft_status.description",
                       default="查看云顶陪玩状态：是否在局内、数据文件读没读到、最近播报了什么。"),
        input_schema={"type": "object", "properties": {}, "additionalProperties": False},
    )
    async def tft_status(self, **_):
        state = self._last_state
        return Ok({
            "enabled": self._cfg.enabled,
            "dry_run": self._cfg.dry_run,
            "in_game": self._in_game,
            "stats_path": str(self._cfg.resolved_stats_path()),
            "stats_exists": self._cfg.resolved_stats_path().is_file(),
            "puuid_found": bool(self._puuid),
            "game_time": state.game_time_label if state else None,
            "queue": state.queue_type if state else None,
            "standings": state.standings_line() if state else None,
            "queued": self._narrator.queue_depth,
            "meta_available": bool(self._cfg.enable_meta_tools and self._meta.available),
            "meta_generated_at": self._meta.generated_at,
            "meta_auto_refresh": self._cfg.auto_refresh_meta,
            "meta_refresh_hours": self._cfg.meta_refresh_hours,
            "recent": [t for _c, t in list(self._recent)[-5:]],
        })

    @ui.action(id="tft_summary_now", label=tr("entries.tft_summary_now.name", default="立刻说战况"),
               icon="gamepad")
    @plugin_entry(
        id="tft_summary_now",
        name=tr("entries.tft_summary_now.name", default="立刻说战况"),
        description=tr("entries.tft_summary_now.description",
                       default="不等定期小结，立刻让猫娘点评一次当前战况。仅在局内有效。"),
        input_schema={"type": "object", "properties": {}, "additionalProperties": False},
    )
    async def tft_summary_now(self, **_):
        state = self._last_state
        if not self._in_game or state is None or not state.started:
            return Err(SdkError("当前不在云顶对局中"))
        # 手动小结也算一次小结：把定时小结的进度推到现在，免得紧接着
        # 定时小结又来一条一模一样的话（实测 05:21:09 定时 + 05:21:13 手动）。
        self._last_summary_game_time = state.game_time
        cue = build_summary_cue(state)
        if self._narrator.recent_duplicate(cue):
            self._log("[小结] 手动触发：刚才已说过同样的战况，跳过")
            return Ok({"status": "duplicate", "game_time": state.game_time_label})
        self._record_recent(state, cue)
        status = self._narrator.submit(cue, force=True)
        return Ok({"status": status, "game_time": state.game_time_label})

    @plugin_entry(
        id="tft_refresh_meta",
        name=tr("entries.tft_refresh_meta.name", default="更新版本数据"),
        description=tr(
            "entries.tft_refresh_meta.description",
            default="立即从 maomitft 更新阵容/出装/定位数据（需要联网）。"
                    "不阻塞，完成后写日志。",
        ),
        input_schema={"type": "object", "properties": {}, "additionalProperties": False},
    )
    async def tft_refresh_meta(self, **_):
        threading.Thread(
            target=self._auto_refresh_meta, kwargs={"force": True},
            name="neko_tft_meta_refresh", daemon=True,
        ).start()
        return Ok({"started": True, "cache_dir": str(self._meta_cache_dir())})

    @plugin_entry(
        id="tft_diagnose",
        name=tr("entries.tft_diagnose.name", default="连接自检"),
        description=tr("entries.tft_diagnose.description",
                       default="检查云顶统计文件能不能读到、认不认得主人。装完插件第一次用这个确认环境。"),
        input_schema={"type": "object", "properties": {}, "additionalProperties": False},
    )
    async def tft_diagnose(self, **_):
        path = self._cfg.resolved_stats_path()
        result: dict[str, Any] = {"stats_path": str(path), "exists": path.is_file()}
        if not path.is_file():
            result["hint"] = (
                "文件不存在。如果此刻没在打云顶，这是正常的；"
                "正在对局中仍不存在，说明客户端是旧版（2999 接口）或安装路径不同。"
            )
            return Ok(result)
        try:
            data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        except ValueError as exc:
            result.update(ok=False, hint=f"文件读取/解析失败（可能正在写入）：{exc}")
            return Ok(result)
        puuid = self._resolve_puuid()
        state = TftState.from_stats(
            data, my_puuid=puuid, my_name=self._cfg.my_name or self._identity.name,
            champion_ids=self._champion_ids,
            champion_aliases=self._champion_aliases,
            champion_site=self._champion_site, unit_roles=self._unit_roles,
            item_names=self._item_names,
        )
        result.update(
            ok=is_stats_payload(data),
            game_id=state.game_id,
            queue=state.queue_type,
            portal=state.portal,
            guest=self._guest,
            game_time=state.game_time_label,
            started=state.started,
            players=len(state.players),
            puuid_found=bool(puuid),
            me_found=state.me is not None,
            me=state.me.name if state.me else None,
            standings=state.standings_line(),
            hint="" if state.me is not None else
            "读得到文件但认不出主人：PUUID 为空或与名单不符，可在配置里写死 my_puuid。",
        )
        return Ok(result)


def _unit_dict(unit) -> dict | None:
    if unit is None:
        return None
    return {
        "champion": unit.champion,
        "star": unit.star,
        "items": list(unit.items),
        "positioning": unit.positioning,
    }


def _roles_dict(player) -> dict:
    """主 C / 副 C / 主坦 / 副坦。主 C 按装备 > 费用 > 星级评分。"""
    if player is None:
        return {"carry": None, "sub_carry": None, "tank": None, "sub_tank": None}
    carries = player.carries(limit=2)
    tanks = player.tanks(limit=2)
    return {
        "carry": _unit_dict(carries[0] if carries else None),
        "sub_carry": _unit_dict(carries[1] if len(carries) > 1 else None),
        "tank": _unit_dict(tanks[0] if tanks else None),
        "sub_tank": _unit_dict(tanks[1] if len(tanks) > 1 else None),
    }


def _load_roles(path: Path) -> dict[str, dict]:
    import json

    try:
        if not path.is_file():
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {
        str(k): v for k, v in data.items()
        if isinstance(k, str) and isinstance(v, dict)
    }


def _player_dict(player) -> dict | None:
    if player is None:
        return None
    return {
        "name": player.name,
        "hp": player.hp,
        "rank": player.rank,
        "is_dead": player.is_dead,
        "board": player.board_text(),
        "units": [
            {"champion": u.champion, "star": u.star, "items": list(u.items)}
            for u in player.units
        ],
        **_roles_dict(player),
        "augments": list(player.augments),
    }