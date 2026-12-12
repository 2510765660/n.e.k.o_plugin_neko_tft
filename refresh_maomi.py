"""从 maomitft.com 同步 S19 的**静态数据**，生成插件用的映射与阵容/出装表。

用途：
1. 补全 `item_names.json` / `trait_names.json` / `augments_s19.json`
   （英文资源 ID → 中文）；
2. 生成 `comps_s19.json`：当前版本主流阵容 + 每个核心单位的**出装数据**
   （play_rate / avg_rank / necessity），供聊天里问"这棋子出什么装""什么阵容强"。

用法（需要联网，手动跑；建议每周一次）：

    python refresh_maomi.py

它只**下载公开静态文件**，不上传任何东西；生成的文件随插件发布，游戏时
**不需要联网**。

数据来源：
* https://api.maomitft.com/live/output/tft_s19_pbe_tier.json   （阵容/出装）
* https://maomitft.com/s19_preview_assets/bundle.js            （英雄/羁绊/符文）
* https://maomitft.com/s19_preview_assets/item_library_s19.js  （装备）
"""

from __future__ import annotations

import json
import re
import ssl
import sys
import time
import urllib.request
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
except Exception:
    pass

HERE = Path(__file__).resolve().parent
UA = "Mozilla/5.0 (neko_tft refresh)"

URLS = {
    "tier": "https://api.maomitft.com/live/output/tft_s19_pbe_tier.json",
    "gen": "https://maomitft.com/data/s19/tft_s19_pbe_preview_generation.json",
    "bundle": "https://maomitft.com/s19_preview_assets/bundle.js",
    "items": "https://maomitft.com/s19_preview_assets/items_s19.js",
    "item_library": "https://maomitft.com/s19_preview_assets/item_library_s19.js",
}


def _load_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def fetch(url: str, timeout: float = 30.0) -> str:
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, context=ctx, timeout=timeout) as resp:
        return resp.read().decode("utf-8", "replace")


def parse_window_assign(src: str, name: str) -> dict:
    m = re.search(rf"window\.{re.escape(name)}\s*=\s*(\{{.*\}})\s*;?\s*$", src, re.S)
    if not m:
        raise ValueError(f"找不到 window.{name}")
    return json.loads(m.group(1))


def parse_item_library(src: str) -> dict:
    start = src.find("window.__TFT_S19_ITEM_LIBRARY__")
    if start < 0:
        raise ValueError("找不到 ITEM_LIBRARY")
    brace = src.find("{", start)
    end = src.find("window.__TFT_S19_ITEM_DETAILS__", brace)
    if end < 0:
        end = len(src)
    return json.loads(src[brace:end].rstrip().rstrip(";"))


def main(dest: Path | None = None, verbose: bool = True) -> int:
    """下载并生成数据到 ``dest``（默认插件目录）。返回 0/1。"""
    dest = Path(dest) if dest is not None else HERE

    def log(msg: str) -> None:
        if verbose:
            print(msg)

    log("下载 maomitft S19 静态数据…")
    raw = {}
    for key, url in URLS.items():
        try:
            raw[key] = fetch(url)
            log(f"  ✓ {key}  {len(raw[key])} 字符")
        except Exception as exc:
            log(f"  ✗ {key}  {type(exc).__name__}: {exc}")
    if "bundle" not in raw or "tier" not in raw:
        log("关键数据缺失，中止。")
        return 1

    bundle = parse_window_assign(raw["bundle"], "__TFT_S19_STATIC__")
    tier = json.loads(raw["tier"])

    # ── 装备：apiName(DA_*) → 中文 ──────────────────────────────
    item_names: dict[str, str] = {}
    if "item_library" in raw:
        try:
            lib = parse_item_library(raw["item_library"])
            for e in lib.get("entries", []):
                api, name = e.get("apiName"), e.get("name")
                if api and name:
                    item_names[api] = name
        except Exception as exc:
            log(f"  ! item_library 解析失败：{exc}")
    if "items" in raw:
        try:
            items = parse_window_assign(raw["items"], "__TFT_S19_ITEMS__")
            for group in (items.get("items") or {}).values():
                for e in group if isinstance(group, list) else []:
                    api, name = e.get("apiName"), e.get("name")
                    if api and name:
                        item_names.setdefault(api, name)
        except Exception as exc:
            log(f"  ! items_s19 解析失败：{exc}")

    # ── 羁绊：api_name(DA_*) → 中文 ────────────────────────────
    trait_names: dict[str, str] = {}
    for group in (bundle.get("traits") or {}).values():
        for e in group if isinstance(group, list) else []:
            api = e.get("api_name")
            name = e.get("name")
            if api and name:
                trait_names[api] = name

    # ── 强化符文：id → {name, desc, rarity} ────────────────────
    augments: dict[str, dict] = {}
    for rarity, group in (bundle.get("augments") or {}).items():
        for e in group if isinstance(group, list) else []:
            aid = e.get("id")
            if aid:
                augments[aid] = {
                    "name": e.get("name") or "",
                    "desc": e.get("desc") or e.get("descEn") or "",
                    "rarity": rarity,
                }

    # ── 阵容 + 出装 ─────────────────────────────────────────────
    # 优先用 pbe_preview_generation：32 套阵容、覆盖 91/94 个单位、带出装统计。
    gen = None
    if "gen" in raw:
        try:
            gen = json.loads(raw["gen"])
        except ValueError:
            gen = None

    from collections import Counter, defaultdict

    # 每个单位在阵容数据里出现过的**完整资源 ID**（用于补齐变体，如
    # DA_Seraphine19_Indie）。必须在下面生成棋子映射之前收集好。
    _api_names: dict[str, set[str]] = defaultdict(set)
    for row in (gen.get("rows") if gen else []) or []:
        for u in row.get("units") or []:
            api = str(u.get("api_name") or "").strip()
            if not api:
                continue
            for key in (u.get("id") or "", u.get("name") or ""):
                if key:
                    _api_names[key].add(api)

    # ── 棋子：pbe_id(英文ID) → 中文；别名并进 aliases ──────────
    champion_ids: dict[str, str] = {}
    champion_aliases: dict[str, str] = {}
    champion_site: dict[str, str] = {}
    for u in bundle.get("units") or []:
        if not isinstance(u, dict):
            continue
        cid = u.get("pbe_id") or u.get("name_en") or ""
        name = u.get("name") or ""
        if not cid or not name:
            continue
        name = name.replace(" (", "（").replace(")", "）")
        champion_ids[cid] = name
        champion_site[cid] = name          # S19 官方名，显示优先用它
        # 阵容里的 api_name 是**完整资源 ID**（带赛季号/变体后缀），例如
        # ``DA_Seraphine19_Indie``。清洗后的 pbe_id 只是 ``Seraphine``，
        # 单独存清洗前的写法，避免变体棋子查不到名字。
        raw_ids = set(_api_names.get(cid) or ()) | set(_api_names.get(name) or ())
        # bundle 里的 name_en 是游戏资源名的另一种写法（``Nunu & Willump``），
        # 加上赛季号就是游戏实际写出的 ID，直接登记。
        for extra in (u.get("name_en"), u.get("pbe_id")):
            extra = str(extra or "").strip()
            if extra:
                raw_ids.add(f"DA_{extra}19")
        for raw_id in sorted(raw_ids):
            rid = str(raw_id or "").strip()
            if rid:
                champion_site[rid] = name
                champion_ids.setdefault(rid, name)
        aliases = [a for a in (u.get("aliases") or []) if a]
        if aliases:
            champion_aliases.setdefault(name, aliases[0])
    # 与插件里已有的 DataDragon 表合并（旧的优先保留，站点补缺）
    old_ids = _load_json(dest / "champion_ids.json")
    old_aliases = _load_json(dest / "champion_aliases.json")
    # 站点是 S19 的权威来源：同名 ID 以站点为准，旧表只补站点没有的。
    # 补齐容易出差异的写法：去掉 "&" 与空白后再存一份
    # （``Nunu & Willump`` → ``NunuWillump``，和一个去标点的写法）。
    _extra: dict[str, str] = {}
    for k, v in list(champion_ids.items()) + list(old_ids.items()):
        squashed = re.sub(r"[\s&]+", "", k)
        if squashed and squashed != k:
            _extra[squashed] = v
    champion_ids.update(_extra)

    merged_ids = {**old_ids, **champion_ids}
    merged_aliases = {**old_aliases, **champion_aliases}

    # ── 棋子定位：主 C / 主坦 只看这个，不靠"装备最多"猜 ────────
    _pos_counter: dict[str, Counter] = defaultdict(Counter)
    _carry_any: dict[str, bool] = defaultdict(bool)

    def _clean_id(raw) -> str:
        text = str(raw or "")
        text = re.sub(r"^(DA_|TFT\d+_|TFT_)", "", text, flags=re.I)
        text = re.sub(r"(^1[0-9]_|_1[0-9]_|_1[0-9]$)", "_", text).strip("_")
        return re.sub(r"\d+$", "", text.split("_", 1)[0])

    for row in (gen.get("rows") if gen else []) or []:
        for u in row.get("units") or []:
            pos = (u.get("positioning") or "").strip()
            if not pos:
                continue
            for key in (_clean_id(u.get("api_name") or u.get("id")), u.get("name") or ""):
                if not key:
                    continue
                _pos_counter[key][pos] += 1
                _carry_any[key] = _carry_any[key] or bool(u.get("is_mc"))
    unit_roles = {
        key: {
            "positioning": counter.most_common(1)[0][0],
            "carry": bool(_carry_any.get(key)),
        }
        for key, counter in _pos_counter.items()
    }


    comps = []
    if gen and gen.get("rows"):
        # gen 里出装按【中文名】给，先建中文→ID 反查表
        name_to_id = {
            name: iid for iid, name in (gen.get("manifest", {}).get("itemNamesById") or {}).items()
        }
        for c in gen["rows"]:
            units = []
            for u in c.get("units") or []:
                items = u.get("items") or {}
                item_rows = []
                for iname, st in items.items():
                    if not isinstance(st, dict):
                        continue
                    iid = name_to_id.get(iname, "")
                    item_rows.append({
                        "id": iid,
                        "name": iname,
                        "play_rate": st.get("play_rate"),
                        "avg_rank": st.get("avg_rank"),
                        "delta": st.get("delta"),
                        "necessity": st.get("necessity"),
                    })
                item_rows.sort(key=lambda x: (
                    -(x.get("necessity") or 0),
                    x.get("avg_rank") if x.get("avg_rank") is not None else 99,
                ))
                units.append({
                    "id": u.get("api_name") or u.get("id"),
                    "name": u.get("name"),
                    "cost": u.get("cost"),
                    "is_carry": bool(u.get("is_mc")),
                    "needs_3star": bool(u.get("needs_3star")),
                    "traits": list(u.get("traits") or u.get("classes") or []),
                    "positioning": u.get("positioning") or "",
                    "items": item_rows,
                })
            comps.append({
                "name": c.get("display_name") or c.get("name"),
                "tier": c.get("tier") or c.get("scoreTier"),
                "score": c.get("score") or c.get("metaScore"),
                "avg_rank": c.get("avgRank"),
                "top4_rate": c.get("top4Rate"),
                "top1_rate": c.get("top1Rate"),
                "play_rate": c.get("playRate"),
                "units": units,
            })
        log(f"  使用 preview_generation：{len(comps)} 套阵容")

    for c in ([] if comps else tier):
        units = []
        for u in c.get("units") or []:
            items = u.get("items") or {}
            item_rows = []
            for iid, st in items.items():
                if not isinstance(st, dict):
                    continue
                item_rows.append({
                    "id": iid,
                    "name": item_names.get(iid, iid),
                    "play_rate": st.get("play_rate"),
                    "avg_rank": st.get("avg_rank"),
                    "delta": st.get("delta"),
                    "necessity": st.get("necessity"),
                })
            item_rows.sort(
                key=lambda x: (
                    -(x.get("necessity") or 0),
                    x.get("avg_rank") if x.get("avg_rank") is not None else 99,
                )
            )
            units.append({
                "id": u.get("id"),
                "name": u.get("name"),
                "cost": u.get("cost"),
                "is_carry": bool(u.get("is_mc")),
                "needs_3star": bool(u.get("needs_3star")),
                "traits": [trait_names.get(t, t) for t in (u.get("traits") or [])],
                "items": item_rows,
            })
        comps.append({
            "name": c.get("name"),
            "tier": c.get("tier"),
            "score": c.get("score"),
            "avg_rank": c.get("avgRank"),
            "top4_rate": c.get("top4Rate"),
            "top1_rate": c.get("top1Rate"),
            "play_rate": c.get("playRate"),
            "units": units,
        })
    comps.sort(key=lambda x: -(x.get("score") or 0))

    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    payloads = {
        "champion_s19.json": champion_site,
        "champion_ids.json": merged_ids,
        "champion_aliases.json": merged_aliases,
        "item_names.json": item_names,
        "trait_names.json": trait_names,
        "augments_s19.json": augments,
        "unit_roles.json": unit_roles,
        "comps_s19.json": {
            "generated_at": stamp,
            "source": "maomitft.com (S19)",
            "set": "TFTSet19",
            "comps": comps,
        },
    }
    for name, data in payloads.items():
        (dest / name).write_text(
            json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8"
        )
        log(f"  写入 {name}: {len(data) if isinstance(data, (dict, list)) else '?'} 项")

    log(f"完成（{stamp}）。定位 {len(unit_roles)} 条 / 棋子 {len(merged_ids)}（站点 {len(champion_ids)}）/ "
          f"别名 {len(merged_aliases)} / 装备 {len(item_names)} / "
          f"羁绊 {len(trait_names)} / 符文 {len(augments)} / 阵容 {len(comps)}")
    return 0




def refresh_into(dest: Path, verbose: bool = False) -> bool:
    """给插件用：静默刷新到指定目录。成功返回 True。"""
    try:
        return main(dest, verbose=verbose) == 0
    except Exception:
        return False
if __name__ == "__main__":
    sys.exit(main())