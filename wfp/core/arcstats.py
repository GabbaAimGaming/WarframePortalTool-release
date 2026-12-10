"""MOD/アルケイン検索のアルケインの効果: Export の ExportRelicArcane(en・ja)の levelStats から arcane_stats.json を作る。

- 行の形は MOD(core/modstats の build_mod_stats)とそろえる。読み込み・検索は core/modstats の ModStats が MOD と一緒に行う
- 対象はアルケイン所持一覧と同じ(core/names の _arcane_entries: 図鑑に載る・段階が2つ以上・未実装でない)
- 区分は装備先(core/names の arcane_cat)を ARCANE_STAT_GROUPS で MOD の区分にする
"""
from __future__ import annotations

from wfp.core.const import ARCANE_STAT_GROUPS, ARCANE_UNRELEASED
from wfp.core.modstats import desc_text, rank_texts, same_shape
from wfp.core.names import arcane_cat

ARCANE_EXPORT_KEY = "ExportRelicArcane"
ARCANE_UID_MARK = "/CosmeticEnhancers/"  # レリック(ExportRelicArcane に同居)と分ける印


def is_listed_arcane(it: object) -> bool:
    """検索に載せるアルケインか(所持一覧と同じ条件)"""
    if not isinstance(it, dict) or not isinstance(it.get("name"), str) or not it["name"]:
        return False
    uid = it.get("uniqueName") or ""
    return (ARCANE_UID_MARK in uid and not it["name"].endswith(" Relic") and not it.get("excludeFromCodex")
            and uid not in ARCANE_UNRELEASED and len(it.get("levelStats") or []) >= 2)


def arcane_groups(name: str) -> list[str]:
    """アルケインの区分キー(装備先 -> ARCANE_STAT_GROUPS。表に無い装備先は other)"""
    return list(ARCANE_STAT_GROUPS.get(arcane_cat(name), ("other",)))


def _ja_by_uid(ja_docs: list[dict]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for doc in ja_docs:
        for it in doc.get(ARCANE_EXPORT_KEY) or []:
            if isinstance(it, dict) and it.get("uniqueName"):
                out[it["uniqueName"]] = it
    return out


def _arcane_row(it: dict, ja_it: dict) -> dict:
    """1件のアルケインの行(MOD の行と同じ項目。極性・対象は無いので空)"""
    ranks_en, ranks_ja = rank_texts(it), rank_texts(ja_it)
    name = it["name"]
    return {
        "uid": it["uniqueName"], "en": name, "ja": ja_it.get("name") or name,
        "groups": arcane_groups(name), "cat": arcane_cat(name), "compat": "",
        "rarity": (it.get("rarity") or "COMMON").capitalize(), "polarity": "",
        "max_rank": len(ranks_en) - 1,
        "stats_en": ranks_en, "stats_ja": ranks_ja if same_shape(ranks_en, ranks_ja) else [],
        "desc_en": "", "desc_ja": "",
    }


def build_arcane_stats(en_docs: list[dict], ja_docs: list[dict]) -> list[dict]:
    """Export(en・ja)からアルケインごとの効果テキストを抜き出す。同じ名前は最初の1件。効果の文が無いものは外す"""
    ja_by_uid = _ja_by_uid(ja_docs)
    rows, seen = [], set()
    for doc in en_docs:
        for it in doc.get(ARCANE_EXPORT_KEY) or []:
            if not is_listed_arcane(it) or it["name"].lower() in seen:
                continue
            row = _arcane_row(it, ja_by_uid.get(it["uniqueName"]) or {})
            if not any(row["stats_en"]):
                if not desc_text(it):
                    continue
                row.update(stats_en=[], stats_ja=[], desc_en=desc_text(it),
                           desc_ja=desc_text(ja_by_uid.get(it["uniqueName"]) or {}))
            seen.add(it["name"].lower())
            rows.append(row)
    return sorted(rows, key=lambda r: r["en"].lower())


def make_arcane_stats(en_docs: list[dict], ja_docs: list[dict], source: str, updated: str) -> dict:
    """arcane_stats.json の中身(データ更新で保存する)"""
    return {"source": source, "updated": updated, "arcanes": build_arcane_stats(en_docs, ja_docs)}
