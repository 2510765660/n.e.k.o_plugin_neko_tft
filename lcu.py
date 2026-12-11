"""只读地问 LeagueClient 要"我是谁"（PUUID）。

云顶统计文件里每条玩家记录只有 PUUID + 名字，没有"哪个是本机玩家"的标记。
本机的 PUUID 只能从客户端拿：

1. 从 `LeagueClientUx.exe` 的命令行里读 `--app-port` / `--remoting-auth-token`；
2. `GET /lol-summoner/v1/current-summoner` → `puuid`。

这两步都是**只读** GET，不改客户端状态。拿不到就返回空串，插件退化成
"只播全局事件"（仍能报别人出局、阶段小结、对局结束），不会崩。

命令行每次都要跑 PowerShell，代价不低，所以结果会缓存；只有 puuid 为空
或显式刷新时才重查，且两次查询至少隔 `retry_seconds`。
"""

from __future__ import annotations

import base64
import json
import re
import ssl
import subprocess
import threading
import time
import urllib.request


class LcuIdentity:
    def __init__(self, *, retry_seconds: float = 20.0, log=None) -> None:
        self._puuid = ""
        self._name = ""
        self._last_try = 0.0
        self._retry = max(2.0, float(retry_seconds))
        self._lock = threading.Lock()
        self._log = log or (lambda _m: None)

    @property
    def puuid(self) -> str:
        return self._puuid

    @property
    def name(self) -> str:
        return self._name

    def refresh(self, force: bool = False) -> str:
        with self._lock:
            now = time.monotonic()
            if not force and self._puuid:
                return self._puuid
            if not force and now - self._last_try < self._retry:
                return self._puuid
            self._last_try = now
            puuid, name = _query_identity()
            if puuid and puuid != self._puuid:
                self._puuid = puuid
                self._name = name
                self._log(f"[身份] 已取得本机 PUUID：{puuid[:8]}…")
            elif not puuid:
                self._log("[身份] 暂时拿不到本机 PUUID（客户端未就绪？）")
            return self._puuid


def _run(args: list[str]) -> str:
    try:
        return subprocess.run(
            args, capture_output=True, text=True, timeout=8,
            encoding="utf-8", errors="replace",
        ).stdout
    except Exception:
        return ""


def _creds() -> tuple[str, str] | None:
    out = _run([
        "powershell", "-NoProfile", "-Command",
        "(Get-CimInstance Win32_Process -Filter \"name='LeagueClientUx.exe'\").CommandLine",
    ])
    port = re.search(r"--app-port=(\d+)", out)
    token = re.search(r"--remoting-auth-token=([\w-]+)", out)
    if port and token:
        return port.group(1), token.group(1)
    return None


def _query_identity() -> tuple[str, str]:
    creds = _creds()
    if not creds:
        return "", ""
    port, token = creds
    auth = base64.b64encode(f"riot:{token}".encode()).decode()
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    req = urllib.request.Request(
        f"https://127.0.0.1:{port}/lol-summoner/v1/current-summoner",
        headers={"Authorization": "Basic " + auth},
    )
    try:
        with urllib.request.urlopen(req, context=ctx, timeout=5) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
        name = str(data.get("gameName") or data.get("displayName") or "")
        return str(data.get("puuid") or ""), name
    except Exception:
        return "", ""