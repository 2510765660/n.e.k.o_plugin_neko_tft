"""插件配置：把 plugin.toml 的 ``[neko_tft]`` 段变成有类型、有默认值的对象。

数据源是云顶 Unreal 客户端落盘的 `TFTEoGStats.json`（局内每约 30~70 秒
改写一次），所以这里的参数围绕"轮询文件"而不是"HTTP 接口"。

每个字段都有默认值，缺项/写错类型/整段缺失都不会让插件起不来。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .narrator import NarratorConfig

# 默认全开。
DEFAULT_ANNOUNCE: dict[str, bool] = {
    "game_start": True,
    "guest": True,
    "game_end": True,
    "my_elimination": True,
    "elimination": True,
    "low_hp": True,
    "star_up": True,
    "augment": True,
    "summary": True,
}

# 云顶统计文件的默认位置。
DEFAULT_STATS_PATH = r"%LOCALAPPDATA%\TFT\Saved\Logs\TFTEoGStats.json"
# 客户端日志：用来识别"开局嘉宾"（Encounter）。
DEFAULT_LOG_PATH = r"%LOCALAPPDATA%\TFT\Saved\Logs\TFT.log"


def _bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        low = value.strip().lower()
        if low in ("true", "yes", "on", "1"):
            return True
        if low in ("false", "no", "off", "0"):
            return False
    if isinstance(value, (int, float)):
        return bool(value)
    return default


def _float(value: Any, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _str(value: Any, default: str) -> str:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return default


def _bool_map(value: Any, defaults: dict[str, bool]) -> dict[str, bool]:
    merged = dict(defaults)
    if isinstance(value, dict):
        for key, raw in value.items():
            if isinstance(key, str):
                merged[key] = _bool(raw, merged.get(key, True))
    return merged


def _int_list(value: Any, default: tuple[int, ...]) -> list[int]:
    if isinstance(value, (list, tuple)):
        return [n for n in (_int(x, -1) for x in value) if n >= 0]
    if isinstance(value, str):
        out: list[int] = []
        for piece in value.replace("，", ",").split(","):
            n = _int(piece.strip(), -1)
            if n >= 0:
                out.append(n)
        return out
    return list(default)


SCALAR_KEYS: frozenset[str] = frozenset(
    {
        "enabled",
        "dry_run",
        "stats_path",
        "tft_log_path",
        "my_puuid",
        "my_name",
        "poll_interval_seconds",
        "summary_after_seconds",
        "summary_interval_seconds",
        "window_seconds",
        "merge_max_items",
        "instant_mode",
        "attach_ambient_to_events",
        "ambient_max_wait_seconds",
        "normal_gap_seconds",
        "show_prompt_in_chat",
        "user_chat_quiet_window_seconds",
        "game_over_grace_seconds",
        "stats_max_age_seconds",
        "min_broadcast_game_seconds",
        "post_game_summary",
        "low_hp_thresholds",
        "low_hp_thresholds_double_up",
        "low_hp_others",
        "low_hp_suppress_seconds",
        "announce_star_up",
        "only_star_3_for_others",
        "announce_augments",
        "enable_meta_tools",
        "auto_refresh_meta",
        "meta_refresh_hours",
        "announce_player_names",
        "star_min_star",
        "summary_on_four_eliminated",
        "summary_min_gap_seconds",
    }
)

SUB_TABLE_KEYS: frozenset[str] = frozenset({"announce"})


def default_stats_path() -> Path:
    """展开环境变量的默认统计文件路径。"""
    import os

    raw = os.path.expandvars(DEFAULT_STATS_PATH)
    return Path(raw)


@dataclass
class PluginConfig:
    enabled: bool = True
    dry_run: bool = False

    # 云顶统计文件。留空 = 用 %LOCALAPPDATA%\TFT\Saved\Logs\TFTEoGStats.json
    stats_path: str = ""
    # 客户端日志。留空 = %LOCALAPPDATA%\TFT\Saved\Logs\TFT.log
    tft_log_path: str = ""
    # 主人自己的 PUUID。留空 = 自动通过 LCU（LeagueClientUx 命令行）读取。
    my_puuid: str = ""
    # 名字兜底：拿不到 PUUID 时按 riotIdGameName 找主人。
    my_name: str = ""

    # 轮询统计文件的间隔。文件本身每 30~70 秒才变一次，2 秒足够灵敏。
    poll_interval: float = 2.0

    # 定期小结：开局后第一次落在 summary_after 秒（默认 15 分钟），之后每 interval 秒。
    summary_after: float = 900.0
    summary_interval: float = 300.0

    # ── 投递方式 ────────────────────────────────────────────────
    # 立即播报：每条事件一到就出声，不进合并窗口、不等常规间隔。
    # 打开后 window_seconds / normal_gap 只在"立即"被关掉时才起作用。
    # 注意：云顶一回合里可能同时掉血+升星+出局，立即模式会连出几条。
    instant_mode: bool = True

    # 播报窗口（和 neko_lol 同义）。
    window_seconds: float = 8.0
    merge_max_items: int = 6
    attach_ambient_to_events: bool = True
    ambient_max_wait: float = 45.0
    normal_gap: float = 3.0
    show_prompt_in_chat: bool = False
    user_chat_quiet_window: float = 0.0

    # **仅在日志里**：文件多久没更新就先提示一句"在等待"（不判结束）。
    game_over_grace: float = 90.0
    # 统计文件的新鲜度上限（秒），同时用于两处：
    #   1. 启动/空闲时：文件比这还旧，就当是上一局的残留，完全不播；
    #   2. 对局中：这么久没写才判定本局结束（选秀/备战/结算界面会有
    #      1~2 分钟的长空档，所以默认给到 5 分钟）。
    stats_max_age: float = 300.0
    # 对局短于这个秒数且没发生任何事件，不播结算。
    min_broadcast_game_seconds: float = 180.0
    # 淘汰满 4 人时，在淘汰播报之后补一条小结（避免和定时小结撞车）。
    summary_on_four_eliminated: bool = True
    # 距离上一条小结不足这么久（对局秒）就跳过"淘汰满 4 人"的补播，
    # 免得两条小结只隔几十秒。
    summary_min_gap: float = 120.0
    post_game_summary: bool = True

    # 血量低于这些值各播一次（每阈值一局一次）。留空 = 关闭。
    low_hp_thresholds: list[int] = field(default_factory=lambda: [40, 20])
    # 双人模式专用阈值。
    low_hp_thresholds_double_up: list[int] = field(default_factory=lambda: [30, 1])
    low_hp_others: bool = False
    # 40 阈值播报后多久内触发 20 不再播（对局秒）。
    low_hp_suppress: float = 120.0
    # 升星播报：默认只报 ★3（★2 每局几十次，纯噪音）。
    # 改成 2 就恢复"我 ★2 也报"；别人始终只报 ★3。
    announce_star_up: bool = True
    star_min_star: int = 3
    only_star_3_for_others: bool = True
    # 主人拿到强化符文时播报。
    announce_augments: bool = True
    # 允许聊天工具查"出装/阵容/符文说明"（数据随插件发布，不联网）。
    enable_meta_tools: bool = True
    # 启动时自动从 maomitft 更新阵容/装备/定位数据。只在缓存超过
    # meta_refresh_hours 小时才真正下载；失败自动回退到本地快照。
    auto_refresh_meta: bool = True
    meta_refresh_hours: float = 24.0
    # 播报里是否带出局者/对手的玩家名字。默认关：八个人名反复念又长又没用。
    announce_player_names: bool = False

    announce: dict[str, bool] = field(default_factory=lambda: dict(DEFAULT_ANNOUNCE))

    # ── 工具方法 ────────────────────────────────────────────────

    @classmethod
    def unknown_keys(cls, section: Any) -> set[str]:
        if not isinstance(section, dict):
            return set()
        return {
            k for k, v in section.items()
            if k not in SCALAR_KEYS and k not in SUB_TABLE_KEYS and not isinstance(v, dict)
        }

    @classmethod
    def from_raw(cls, section: Any) -> PluginConfig:
        raw = section if isinstance(section, dict) else {}
        return cls(
            enabled=_bool(raw.get("enabled"), True),
            dry_run=_bool(raw.get("dry_run"), False),
            stats_path=_str(raw.get("stats_path"), ""),
            tft_log_path=_str(raw.get("tft_log_path"), ""),
            my_puuid=_str(raw.get("my_puuid"), ""),
            my_name=_str(raw.get("my_name"), ""),
            poll_interval=max(1.0, _float(raw.get("poll_interval_seconds"), 2.0)),
            summary_after=max(0.0, _float(raw.get("summary_after_seconds"), 900.0)),
            summary_interval=max(0.0, _float(raw.get("summary_interval_seconds"), 300.0)),
            instant_mode=_bool(raw.get("instant_mode"), True),
            window_seconds=max(0.0, _float(raw.get("window_seconds"), 8.0)),
            merge_max_items=max(1, _int(raw.get("merge_max_items"), 6)),
            attach_ambient_to_events=_bool(raw.get("attach_ambient_to_events"), True),
            ambient_max_wait=max(5.0, _float(raw.get("ambient_max_wait_seconds"), 45.0)),
            normal_gap=max(0.0, _float(raw.get("normal_gap_seconds"), 3.0)),
            show_prompt_in_chat=_bool(raw.get("show_prompt_in_chat"), False),
            user_chat_quiet_window=max(
                0.0, _float(raw.get("user_chat_quiet_window_seconds"), 0.0)
            ),
            game_over_grace=max(0.0, _float(raw.get("game_over_grace_seconds"), 90.0)),
            stats_max_age=max(30.0, _float(raw.get("stats_max_age_seconds"), 300.0)),
            min_broadcast_game_seconds=max(
                0.0, _float(raw.get("min_broadcast_game_seconds"), 180.0)
            ),
            post_game_summary=_bool(raw.get("post_game_summary"), True),
            low_hp_thresholds=_int_list(raw.get("low_hp_thresholds"), (40, 20)),
            low_hp_thresholds_double_up=_int_list(
                raw.get("low_hp_thresholds_double_up"), (30, 1)
            ),
            low_hp_others=_bool(raw.get("low_hp_others"), False),
            low_hp_suppress=max(
                0.0, _float(raw.get("low_hp_suppress_seconds"), 120.0)
            ),
            announce_star_up=_bool(raw.get("announce_star_up"), True),
            star_min_star=min(3, max(2, _int(raw.get("star_min_star"), 3))),
            summary_on_four_eliminated=_bool(
                raw.get("summary_on_four_eliminated"), True
            ),
            summary_min_gap=max(
                0.0, _float(raw.get("summary_min_gap_seconds"), 120.0)
            ),
            only_star_3_for_others=_bool(raw.get("only_star_3_for_others"), True),
            announce_augments=_bool(raw.get("announce_augments"), True),
            enable_meta_tools=_bool(raw.get("enable_meta_tools"), True),
            auto_refresh_meta=_bool(raw.get("auto_refresh_meta"), True),
            meta_refresh_hours=max(
                1.0, _float(raw.get("meta_refresh_hours"), 24.0)
            ),
            announce_player_names=_bool(raw.get("announce_player_names"), False),
            announce=_bool_map(raw.get("announce"), DEFAULT_ANNOUNCE),
        )

    def resolved_tft_log_path(self) -> Path:
        if self.tft_log_path:
            import os

            return Path(os.path.expandvars(self.tft_log_path))
        import os

        return Path(os.path.expandvars(DEFAULT_LOG_PATH))

    def resolved_stats_path(self) -> Path:
        if self.stats_path:
            import os

            return Path(os.path.expandvars(self.stats_path))
        return default_stats_path()

    def invariant_warnings(self) -> list[str]:
        out: list[str] = []
        if self.window_seconds <= 0:
            out.append("window_seconds <= 0：一回合里会连出好几条播报。")
        if self.window_seconds > 60:
            out.append(f"window_seconds({self.window_seconds:.0f}) 过大：战况会滞后。")
        return out

    def to_narrator(self) -> NarratorConfig:
        return NarratorConfig(
            instant_mode=self.instant_mode,
            enabled=self.enabled,
            dry_run=self.dry_run,
            window_seconds=self.window_seconds,
            merge_max_items=self.merge_max_items,
            normal_gap=self.normal_gap,
            user_chat_quiet_window=self.user_chat_quiet_window,
            attach_ambient_to_events=self.attach_ambient_to_events,
            ambient_max_wait=self.ambient_max_wait,
            announce=dict(self.announce),
        )