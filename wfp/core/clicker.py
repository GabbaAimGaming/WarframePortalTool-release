"""隠しページのクリッカー(ページ clicker。お遊び機能・PC 版だけ。2026-11-30)

同梱データ(data/clicker/clicker.json)の商品と実績の表を読む。遊んだ記録は画面の localStorage だけに置く(利用者データには入れない)。
表示名は付けない(名前は画面の I18N の clicker.item.<id> / clicker.ach.<id>)。

- 商品 shop: {id, kind, cost, gain, grow, mod}。kind は CLICKER_KINDS(click = 1 回押したときに増える数 / auto = 毎秒の数)。
  値段は cost × grow ^ 持っている数(画面で計算)。mod(任意・既定 false)はフォーマで半額になる MOD の印
- フォーマ forma: {need, power, bonus, mod_cost}(CLICKER_FORMA_KEYS。どれも正の数・mod_cost は 1 未満)。
  無い・崩れていれば None(画面はフォーマの欄を出さない)
- Prime prime: {at, mult}(CLICKER_PRIME_KEYS。at は 1 以上の整数・mult は 1 より大きい数)。フレーム(auto)を at 体持つと Prime になり、
  毎秒の数が mult 倍・名前に「Prime」が付く(商品の keep_name(任意・既定 false)が true なら名前は変えない。例: Stalker)。無い・崩れていれば None
- 実績 achievements: {id, stat, goal(, item), hidden}。stat は CLICKER_STATS。owned だけは item(商品の id)を持つ。
  hidden(任意・既定 false)は取るまで画面の一覧に出さない実績(画面の表記はホノリア)
形の崩れた行・重なった id・無い商品を指す実績は飛ばす(check_clicker がその理由を返す。テストで同梱の表に崩れが無いかを見る)。
"""
from __future__ import annotations

import re

from wfp.core.const import CLICKER_FORMA_KEYS, CLICKER_KINDS, CLICKER_PRIME_KEYS, CLICKER_STATS

_ID_RE = r"^[a-z][a-z0-9_]*$"  # I18N のキーに入れるので英小文字・数字・_ だけ


def _pos_int(x: object) -> bool:
    return isinstance(x, int) and not isinstance(x, bool) and x > 0


def _pos_num(x: object) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and x > 0


def _good_id(row: dict, seen: set) -> bool:
    rid = row.get("id")
    return isinstance(rid, str) and re.match(_ID_RE, rid) is not None and rid not in seen


def _shop_row(row: object, seen: set) -> dict | None:
    """商品の1行。崩れていれば None"""
    if not isinstance(row, dict) or not _good_id(row, seen):
        return None
    grow = row.get("grow")
    if row.get("kind") not in CLICKER_KINDS or not _pos_int(row.get("cost")) or not _pos_int(row.get("gain")):
        return None
    if not _pos_num(grow) or grow <= 1 or not all(isinstance(row.get(k, False), bool) for k in ("mod", "keep_name")):
        return None
    return {"id": row["id"], "kind": row["kind"], "cost": row["cost"], "gain": row["gain"], "grow": float(grow),
            "mod": row.get("mod", False), "keep_name": row.get("keep_name", False)}


def _forma(raw: object) -> dict | None:
    """フォーマの設定。無い・項目が足りない・正の数でない・mod_cost が 1 以上なら None"""
    got = raw.get("forma") if isinstance(raw, dict) else None
    if not isinstance(got, dict) or not all(_pos_num(got.get(k)) for k in CLICKER_FORMA_KEYS) or got["mod_cost"] >= 1:
        return None
    return {k: float(got[k]) for k in CLICKER_FORMA_KEYS}


def _prime(raw: object) -> dict | None:
    """Prime 化の設定。無い・at が 1 以上の整数でない・mult が 1 以下なら None"""
    got = raw.get("prime") if isinstance(raw, dict) else None
    if not isinstance(got, dict) or not _pos_int(got.get("at")) or not _pos_num(got.get("mult")) or got["mult"] <= 1:
        return None
    return {"at": got["at"], "mult": float(got["mult"])}


def _ach_row(row: object, seen: set, items: set) -> dict | None:
    """実績の1行。崩れていれば None(owned は持っている商品の id が要る・ほかの条件は item を持たない・hidden は真偽値)"""
    if not isinstance(row, dict) or not _good_id(row, seen):
        return None
    stat, item = row.get("stat"), row.get("item")
    if stat not in CLICKER_STATS or not _pos_int(row.get("goal")):
        return None
    if (stat == "owned") != (item is not None) or (item is not None and item not in items):
        return None
    if not isinstance(row.get("hidden", False), bool):
        return None
    out = {"id": row["id"], "stat": stat, "goal": row["goal"], "hidden": row.get("hidden", False)}
    if item is not None:
        out["item"] = item
    return out


def _rows(raw: object, key: str) -> list:
    rows = raw.get(key) if isinstance(raw, dict) else None
    return rows if isinstance(rows, list) else []


def _load(raw: object) -> tuple[dict, list[str]]:
    """(表, 飛ばした行の理由)。理由は「shop[3]」のような場所"""
    shop, achs, bad = [], [], []
    seen: set = set()
    for i, row in enumerate(_rows(raw, "shop")):
        got = _shop_row(row, seen)
        if got is None:
            bad.append(f"shop[{i}]")
            continue
        seen.add(got["id"])
        shop.append(got)
    items, seen = set(seen), set()
    for i, row in enumerate(_rows(raw, "achievements")):
        got = _ach_row(row, seen, items)
        if got is None:
            bad.append(f"achievements[{i}]")
            continue
        seen.add(got["id"])
        achs.append(got)
    forma, prime = _forma(raw), _prime(raw)
    bad += [name for name, got in (("forma", forma), ("prime", prime)) if got is None]
    return {"shop": shop, "achievements": achs, "forma": forma, "prime": prime}, bad


def load_clicker(raw: object) -> dict:
    """clicker.json の中身 → {"shop": [...], "achievements": [...], "forma": {...} か None, "prime": {...} か None}(並びはそのまま。崩れた行は飛ばす)。
    無い・形が違えば一覧は空・forma は None"""
    return _load(raw)[0]


def check_clicker(raw: object) -> list[str]:
    """飛ばされる行の場所の一覧(空なら全部読める)。商品か実績が1つも無いとき・フォーマ・Prime の設定が使えないとき(forma・prime)も知らせる"""
    table, bad = _load(raw)
    for key in ("shop", "achievements"):
        if not table[key]:
            bad.append(f"{key}: empty")
    return bad
