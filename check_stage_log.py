"""检查"打开详细日志后，阶段/回合会不会被写进 TFT.log"。

用法：打完一局云顶后运行

    python check_stage_log.py

它会：
1. 确认 Engine.ini 里的 [Core.Log] 还在（客户端可能把它覆盖掉）；
2. 统计 TFT.log 里 `TFT:` 日志行的数量（详细度是否真的提高了）；
3. 搜 Stage / Round / 阶段 / 回合 等字样，打印带时间的原文；
4. 打印轮播音乐切换时间线（作为阶段边界的备用线索）。

只读，不改任何东西。
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
except Exception:
    pass

LOG = Path.home() / "AppData/Local/TFT/Saved/Logs/TFT.log"
INI = Path.home() / "AppData/Local/TFT/Saved/Config/WindowsClient/Engine.ini"
TS = re.compile(r"^\[(\d{4})\.(\d\d)\.(\d\d)-(\d\d)\.(\d\d)\.(\d\d)")

# 命中这些就说明可能有阶段/回合信息
INTEREST = re.compile(
    r"(?i)(StageNumber|RoundNumber|StageIndex|RoundIndex|OnStageChanged|OnRoundChanged|"
    r"StageStarted|StageEnded|RoundStarted|RoundEnded|AdvanceRoundPhase|"
    r"stage\s*[=:]|round\s*[=:]|阶段|回合)"
)
# 明显的引擎噪音，排除
NOISE = re.compile(
    r"(?i)(LogPackage|Shader|Mount|Widget|Tooltip|ViewModel|Animation|Material|"
    r"Sound|Audio|Localization|Loading|Asset|Particle|CVar|Streaming|DOF|Lumen)"
)


def main() -> int:
    print(f"日志：{LOG}")
    print(f"配置：{INI}\n")

    if INI.is_file():
        text = INI.read_text(encoding="utf-8", errors="replace")
        print("=== Engine.ini [Core.Log] ===")
        print(text[text.find("[Core.Log]") :] if "[Core.Log]" in text else "（没有 [Core.Log] 段 —— 可能被客户端覆盖了）")
        print()
    else:
        print("!! 找不到 Engine.ini")

    if not LOG.is_file():
        print("!! 找不到 TFT.log，先开一次云顶客户端。")
        return 1

    lines = LOG.read_text(encoding="utf-8", errors="replace").splitlines()
    # 行首是两个方括号（日期时间 + 帧号），然后是 TFT:
    tft_lines = [line for line in lines
                 if re.match(r"^\[[^\]]+\]\[[^\]]+\]TFT:", line)]
    print(f"=== 日志规模 ===\n总行数 {len(lines)}，其中 `TFT:` 行 {len(tft_lines)}")

    hits = []
    for line in lines:
        if INTEREST.search(line) and not NOISE.search(line):
            m = TS.match(line)
            t = f"{m.group(4)}:{m.group(5)}:{m.group(6)}" if m else "?"
            hits.append((t, line.strip()[:180]))
    print(f"\n=== 阶段/回合字样：{len(hits)} 条 ===")
    for t, text in hits[-40:]:
        print(f"  {t}  {text}")
    if not hits:
        print("  （没有找到 —— 详细日志可能没生效，或被 Shipping 编译掉了）")

    print("\n=== 轮播音乐时间线（阶段边界备用线索）===")
    for line in lines:
        if "Switched to music" not in line:
            continue
        m = TS.match(line)
        t = f"{m.group(4)}:{m.group(5)}:{m.group(6)}" if m else "?"
        mm = re.search(r"Switched to music \[([A-Za-z0-9_]+)\]", line)
        if mm:
            print(f"  {t}  {mm.group(1)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())