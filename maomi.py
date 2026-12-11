"""读取 maomitft 生成的 S19 数据：出装统计与主流阵容。

数据文件（由 ``refresh_maomi.py`` 生成，随插件发布，游戏时不联网）：
* ``comps_s19.json``    主流阵容；每个单位带 ``items``（play_rate / avg_rank / necessity）
* ``item_names.json``   ``DA_*`` 装备 ID → 中文
* ``trait_names.json``  羁绊 ID → 中文
* ``augments_s19.json`` 强化符文 ID → {name, desc, rarity}

这里只做**查询与聚合**，不发任何网络请求。
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from .game_model import clean_asset_id


def _load(path: Path) -> dict:
    try:
        if not path.is_file():
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _key(text: str) -> str:
    return str(text or "").strip().lower()


def _trait_label(trait: str, names: dict[str, str]) -> str:
    """羁绊中文名；表里没有就剥成 ``Frontman`` 这种可读 ID。"""
    text = str(trait or "")
    if text in names:
        return names[text]
    return re.sub(r"\d+$", "", re.sub(r"^DA_", "", text)) or text


class MetaLibrary:
    def __init__(self, base: Path) -> None:
        self.base = Path(base)
        self._comps: list[dict] | None = None
        self._items: dict[str, str] | None = None
        self._augments: dict[str, dict] | None = None
        self._traits: dict[str, str] | None = None
        self._champion_ids: dict[str, str] = {}
        self._champion_aliases: dict[str, str] = {}
        self._generated_at = ""

    # ── 加载 ────────────────────────────────────────────────────

    def _ensure(self) -> None:
        if self._comps is not None:
            return
        raw = _load(self.base / "comps_s19.json")
        self._comps = [c for c in (raw.get("comps") or []) if isinstance(c, dict)]
        self._generated_at = str(raw.get("generated_at") or "")
        self._items = _load(self.base / "item_names.json")
        self._traits = _load(self.base / "trait_names.json")
        self._champion_ids = _load(self.base / "champion_ids.json")
        self._champion_aliases = _load(self.base / "champion_aliases.json")
        self._augments = {
            k: v for k, v in _load(self.base / "augments_s19.json").items()
            if isinstance(v, dict)
        }

    @property
    def available(self) -> bool:
        self._ensure()
        return bool(self._comps)

    @property
    def generated_at(self) -> str:
        self._ensure()
        return self._generated_at

    @property
    def comp_count(self) -> int:
        self._ensure()
        return len(self._comps or [])

    # ── 阵容 ────────────────────────────────────────────────────

    def meta_comps(self, limit: int = 5) -> list[dict]:
        self._ensure()
        out = []
        for c in (self._comps or [])[: max(1, limit)]:
            units = []
            for u in c.get("units") or []:
                if not isinstance(u, dict):
                    continue
                units.append({
                    "name": u.get("name"),
                    "cost": u.get("cost"),
                    "is_carry": u.get("is_carry"),
                    "needs_3star": u.get("needs_3star"),
                    "traits": [_trait_label(t, self._traits or {}) for t in (u.get("traits") or [])],
                    "positioning": u.get("positioning") or "",
                })
            out.append({
                "name": c.get("name"),
                "tier": c.get("tier"),
                "avg_rank": c.get("avg_rank"),
                "top4_rate": c.get("top4_rate"),
                "top1_rate": c.get("top1_rate"),
                "play_rate": c.get("play_rate"),
                "units": units,
            })
        return out

    # ── 阵容推荐（结合当前场上棋子）────────────────────────────

    def recommend_comps(self, my_champions: set[str], limit: int = 3) -> list[dict]:
        """按“当前场上棋子与阵容的重合度 + 版本强度”给阵容排序。

        ``my_champions`` 用棋子官方中文名（和我们显示的一致）。
        """
        self._ensure()
        mine = {_key(c) for c in (my_champions or set()) if c}
        scored = []
        for comp in self._comps or []:
            units = [u for u in (comp.get("units") or []) if isinstance(u, dict)]
            if not units:
                continue
            names = {_key(u.get("name")): u for u in units}
            matched = [u for k, u in names.items() if k in mine]
            missing = [u for k, u in names.items() if k not in mine]
            carry = next((u for u in units if u.get("is_carry")), None)
            carry_matched = bool(carry and _key(carry.get("name")) in mine)
            score = (
                len(matched) * 10
                + (8 if carry_matched else 0)
                + float(comp.get("score") or 0) / 20.0
            )
            scored.append((score, comp, matched, missing, carry, carry_matched))
        scored.sort(key=lambda x: -x[0])

        out = []
        for score, comp, matched, missing, carry, carry_matched in scored[: max(1, limit)]:
            out.append({
                "name": comp.get("name"),
                "tier": comp.get("tier"),
                "top4_rate": comp.get("top4_rate"),
                "top1_rate": comp.get("top1_rate"),
                "play_rate": comp.get("play_rate"),
                "fit": round(score, 1),
                "matched": [u.get("name") for u in matched],
                "missing": [
                    {
                        "name": u.get("name"),
                        "cost": u.get("cost"),
                        "is_carry": bool(u.get("is_carry")),
                        "needs_3star": bool(u.get("needs_3star")),
                    }
                    for u in sorted(
                        missing,
                        key=lambda u: (
                            not bool(u.get("is_carry")),
                            -(u.get("cost") or 0),
                        ),
                    )
                ],
                "carry": (
                    {
                        "name": carry.get("name"),
                        "owned": carry_matched,
                        "items": [i.get("name") for i in (carry.get("items") or [])][:3],
                    }
                    if carry else None
                ),
            })
        return out

    # ── 出装 ────────────────────────────────────────────────────

    def _unit_names(self, unit: dict) -> list[str]:
        """一个单位可能被叫的所有名字：站点名 / 英文 ID / 中文全称 / 常用叫法。"""
        names = [_key(unit.get("name")), _key(unit.get("id"))]
        cid = clean_asset_id(unit.get("id"))
        if cid:
            names.append(_key(cid))
            full = self._champion_ids.get(cid)
            if full:
                names.append(_key(full))
                alias = self._champion_aliases.get(full)
                if alias:
                    names.append(_key(alias))
        return [n for n in names if n]

    def _units_matching(self, champion: str) -> list[tuple[dict, dict]]:
        self._ensure()
        q = _key(champion)
        if not q:
            return []
        hits: list[tuple[dict, dict]] = []
        for comp in self._comps or []:
            for u in comp.get("units") or []:
                if not isinstance(u, dict):
                    continue
                names = self._unit_names(u)
                if any(q == n or q in n or n in q for n in names):
                    hits.append((comp, u))
        return hits

    def item_build(self, champion: str, limit: int = 3) -> dict:
        """某棋子的推荐出装（跨阵容聚合，按 necessity / avg_rank 排序）。"""
        hits = self._units_matching(champion)
        if not hits:
            return {"found": False, "champion": champion}

        tally: dict[str, dict] = {}
        comps: list[str] = []
        for comp, unit in hits:
            cname = comp.get("name") or ""
            if cname and cname not in comps:
                comps.append(cname)
            for it in unit.get("items") or []:
                iid = it.get("id") or ""
                if not iid:
                    continue
                row = tally.setdefault(iid, {
                    "name": self._items.get(iid, it.get("name") or iid),
                    "play_rate": 0.0, "avg_rank": [], "necessity": 0.0, "count": 0,
                })
                row["count"] += 1
                row["play_rate"] = max(row["play_rate"], float(it.get("play_rate") or 0))
                row["necessity"] += float(it.get("necessity") or 0)
                if it.get("avg_rank") is not None:
                    row["avg_rank"].append(float(it["avg_rank"]))

        rows = []
        for row in tally.values():
            ranks = row["avg_rank"]
            row["avg_rank"] = round(sum(ranks) / len(ranks), 2) if ranks else None
            row["necessity"] = round(row["necessity"], 2)
            rows.append(row)
        rows.sort(
            key=lambda r: (
                -(r["necessity"]),
                r["avg_rank"] if r["avg_rank"] is not None else 99,
                -(r["play_rate"]),
            )
        )
        unit = hits[0][1]
        return {
            "found": True,
            "champion": unit.get("name") or champion,
            "cost": unit.get("cost"),
            "is_carry": unit.get("is_carry"),
            "traits": [_trait_label(t, self._traits or {}) for t in (unit.get("traits") or [])],
            "positioning": unit.get("positioning") or "",
            "items": rows[: max(1, limit)],
            "comps": comps,
            "sample_note": f"来自 maomitft S19 统计（{self._generated_at}），是版本主流样本，不是每局必出",
        }

    # ── 强化符文 ────────────────────────────────────────────────

    def augment_info(self, query: str, limit: int = 5) -> list[dict]:
        self._ensure()
        q = _key(query)
        if not q:
            return []
        out = []
        for aid, info in (self._augments or {}).items():
            name = str(info.get("name") or "")
            desc = str(info.get("desc") or "")
            if q in _key(name) or q in _key(desc) or q == _key(aid):
                out.append({
                    "name": name,
                    "rarity": info.get("rarity"),
                    "desc": desc[:200],
                })
                if len(out) >= limit:
                    break
        return out