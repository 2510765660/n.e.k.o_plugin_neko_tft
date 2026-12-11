"""从 TFT.log 里识别"开局嘉宾"（Encounter / 提供全局效果的那位）。

云顶 Unreal 客户端在对局开始、嘉宾登场时会播一条语音，并写成日志：

    TFT: [Client] TFTAudioEventSubsystem: Event[MS_VO_Ekko19_Encounter]
         Plays on Actor[TFTCharacter_... {DA_Ekko19}] ...

所以**嘉宾是谁**可以从这行稳定认出来（英雄 ID + 赛季号）。但它只给"是谁"，
**不给全局效果的文字说明** —— 效果需要另建映射表（``encounter_effects.json``）。

这里只做一件事：增量读 `TFT.log`，返回新出现的嘉宾英雄 ID。
不碰网络、不碰游戏进程、只读文件。

注意：
* 首次 poll 从文件**当前末尾**开始，不回放历史（避免一启动就播上一局的嘉宾）。
* 日志轮转（文件变小）时把偏移归零并从当前末尾继续。
* 同一位嘉宾一局只该报一次，去重由调用方负责。
"""

from __future__ import annotations

import re
from pathlib import Path

# MS_VO_<英雄ID><赛季>_Encounter，例如 MS_VO_Ekko19_Encounter / MS_VO_Qiyana19_Encounter
_VO_RE = re.compile(r"MS_VO_([A-Za-z0-9]+?)(\d+)_Encounter")
# 兜底：同一行的角色资产 {DA_<英雄ID><赛季>}
_ACTOR_RE = re.compile(r"\{DA_([A-Za-z0-9]+?)(\d+)\}")
_DA_PREFIX = re.compile(r"^DA_", re.IGNORECASE)
_TRAILING_NUM = re.compile(r"\d+$")


def _clean(cid: str) -> str:
    return _TRAILING_NUM.sub("", _DA_PREFIX.sub("", cid)).strip()


class EncounterWatcher:
    def __init__(self, path: Path, *, log=None) -> None:
        self.path = Path(path)
        self._offset: int | None = None
        self._log = log or (lambda _m: None)

    def reset(self) -> None:
        """重新从当前末尾开始（换会话时用）。"""
        self._offset = None

    def poll(self) -> str:
        """读新增日志，返回这一批里出现的第一个嘉宾英雄 ID（没有则空串）。"""
        try:
            size = self.path.stat().st_size
        except OSError:
            return ""
        if self._offset is None:
            self._offset = size
            return ""
        if size < self._offset:
            self._offset = size
            return ""
        if size == self._offset:
            return ""
        try:
            with self.path.open("r", encoding="utf-8", errors="replace") as f:
                f.seek(self._offset)
                chunk = f.read(size - self._offset)
        except OSError:
            return ""
        self._offset = size

        for line in chunk.splitlines():
            if "Encounter" not in line:
                continue
            m = _VO_RE.search(line)
            if m is None:
                m = _ACTOR_RE.search(line)
            if m is not None:
                cid = _clean(m.group(1))
                if cid:
                    self._log(f"[嘉宾] 从日志识别到 Encounter：{cid}")
                    return cid
        return ""