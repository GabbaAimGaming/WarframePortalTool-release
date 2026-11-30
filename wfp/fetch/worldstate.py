"""公式の World State の取得と、使う項目だけの取り出し(標準ライブラリのみ)。

World State は、ゲームの「いまの状態」(サイクル・バロ・侵略など)を公式が JSON で公開しているもの。
ドキュメントは公開されておらず、予告なく変わることがあるため、使う項目だけを取り出し、
取れなかった項目は無いものとして扱う(ツール全体は止めない)。

- 本文の Time はキャッシュされた時点の時刻なので、PC の時計のずれは HTTP の Date ヘッダーから求める
- 取得元は core/const の WORLDSTATE_SOURCES((形式, URL) の並び)。形式ごとの取り出しは _EXTRACTORS。
  WFCD(api.warframestat.us)の形も extract_wfcd で公式と同じ形に読み替える(2026-11-29。タブレット版・PC 版の予備)。
  侵略のノードは WFCD では「名前 (惑星)」で来るので、内部名に戻すのは core/worldstate の resolve_nodes(regions.json が要る)
- 保存・取り直しの間隔・サイクルへの反映は wfp/core/worldstate の sync、保存は wfp/store/gamedata の save_worldstate
- 2026-11-10 に wfportal_worldstate から移した(D4)

非公式のファンツールです。Digital Extremes Ltd. とは関係ありません。
"""
from __future__ import annotations

import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

from wfp.core.const import BARO_RELAYS, WFCD_FACTIONS, WFCD_OSTRONS, WORLDSTATE_CLOCK_TOLERANCE, WORLDSTATE_SOURCES
from wfp.fetch import decode, net


class WorldStateError(RuntimeError):
    pass


def http_get_with_headers(url: str, timeout: int = 30) -> tuple[bytes, dict]:
    """本文と、小文字にしたヘッダーを返す(取得の出口は fetch/net の request。タブレット版は差し替えた取得になる)"""
    return net.request(url, timeout)


def ms_date(v) -> float | None:
    """World State の日時 {"$date": {"$numberLong": "ミリ秒"}} を秒にする。読めなければ None"""
    try:
        if isinstance(v, dict):
            v = v["$date"]
            if isinstance(v, dict):
                v = v["$numberLong"]
        return int(v) / 1000.0
    except (KeyError, TypeError, ValueError):
        return None


def clock_offset_from_date(date, local_mid: float) -> float | None:
    """HTTP の Date ヘッダーの値の時刻 - PC の時刻(秒)。local_mid は往復の真ん中の PC の時刻。読めなければ None。

    差が WORLDSTATE_CLOCK_TOLERANCE 秒より小さければ 0(ずれていない)。タブレット版が自分の Pages の Date から求めるときも使う
    """
    try:
        server = parsedate_to_datetime(date).timestamp() + 0.5  # 1 秒未満は切り捨てられているので半分足す
    except (TypeError, ValueError, IndexError):
        return None
    off = server - local_mid
    return 0.0 if abs(off) < WORLDSTATE_CLOCK_TOLERANCE else round(off, 1)


def clock_offset_from_headers(headers: dict, local_mid: float) -> float | None:
    """公式サーバーの時刻 - PC の時刻(秒)。Date ヘッダーが無ければ None(ずれは分からない)"""
    return clock_offset_from_date(headers.get("date"), local_mid)


def _clock_offset(clock, headers: dict, local_mid: float) -> float | None:
    """時計のずれ。clock が無ければ World State の応答の Date から、あれば clock() の値(失敗・数でなければ None)"""
    if clock is None:
        return clock_offset_from_headers(headers, local_mid)
    try:
        off = clock()
    except Exception:  # noqa: BLE001  ずれが分からないだけで、取得は失敗にしない
        return None
    return float(off) if isinstance(off, (int, float)) and not isinstance(off, bool) else None


def extract(ws: dict) -> dict:
    """World State から使う項目だけを取り出す(取れない項目は None / 空)"""
    if not isinstance(ws, dict):
        raise WorldStateError("World State の形式が想定と違います。")
    cetus = None
    for s in ws.get("SyndicateMissions") or []:
        if isinstance(s, dict) and s.get("Tag") == "CetusSyndicate":
            act, exp = ms_date(s.get("Activation")), ms_date(s.get("Expiry"))
            if exp is not None:
                cetus = {"activation": act, "expiry": exp}
            break
    traders = []
    for v in ws.get("VoidTraders") or []:
        if not isinstance(v, dict):
            continue
        act, exp = ms_date(v.get("Activation")), ms_date(v.get("Expiry"))
        if act is None or exp is None:
            continue
        items = []
        for m in v.get("Manifest") or []:
            if isinstance(m, dict) and isinstance(m.get("ItemType"), str):
                items.append({"path": m["ItemType"], "ducats": m.get("PrimePrice"), "credits": m.get("RegularPrice"),
                              "limit": m.get("Limit")})
        traders.append({"character": v.get("Character") or "", "node": v.get("Node") or "", "activation": act,
                        "expiry": exp, "items": items})
    return {"server_time": ws.get("Time"), "build": ws.get("BuildLabel"), "cetus": cetus, "traders": traders,
            "invasions": extract_invasions(ws.get("Invasions")), "resurgence": extract_resurgence(ws.get("PrimeVaultTraders"))}


def extract_resurgence(raw) -> dict | None:
    """World State の PrimeVaultTraders(Varzia の Prime Resurgence)から、いまの期間と在庫の内部パスだけを取り出す。

    {activation, expiry, items: [内部パス]}。期間の無いもの・在庫の無いものは飛ばし、最初に読めた1件を返す(無ければ None)。
    在庫はパック・アクセサリー・レリックが混ざったまま(レリックの見分けは drops/tables の resurgence_from)
    """
    for v in raw if isinstance(raw, list) else []:
        if not isinstance(v, dict):
            continue
        act, exp = ms_date(v.get("Activation")), ms_date(v.get("Expiry"))
        items = [m["ItemType"] for m in v.get("Manifest") or [] if isinstance(m, dict) and isinstance(m.get("ItemType"), str)]
        if exp is not None and items:
            return {"activation": act, "expiry": exp, "items": items}
    return None


def _number(v) -> float | None:
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _oid(v) -> str:
    """{"$oid": "…"} の中身(文字列ならそのまま)。読めなければ空文字"""
    v = v.get("$oid") if isinstance(v, dict) else v
    return v if isinstance(v, str) else ""


def _rewards(v) -> list[dict]:
    """侵略の報酬 {"countedItems": [{"ItemType", "ItemCount"}]} を [{path, count}] にする。

    感染体が攻め側のときは辞書ではなく空の配列 [] で来る。読めない項目(クレジット等の別キー)は無視する。
    """
    items = v.get("countedItems") if isinstance(v, dict) else None
    out = []
    for it in items if isinstance(items, list) else []:
        if isinstance(it, dict) and isinstance(it.get("ItemType"), str):
            n = it.get("ItemCount")
            out.append({"path": it["ItemType"], "count": n if isinstance(n, int) and not isinstance(n, bool) and n > 0 else 1})
    return out


def extract_invasions(raw) -> list[dict]:
    """World State の Invasions から使う項目だけを取り出す(完了済みも残す。除くのは表示側)。ノードが無いものは飛ばす"""
    out = []
    for v in raw if isinstance(raw, list) else []:
        if not isinstance(v, dict) or not isinstance(v.get("Node"), str):
            continue
        out.append({"id": _oid(v.get("_id")), "node": v["Node"],
                    "attacker": v.get("Faction") if isinstance(v.get("Faction"), str) else "",
                    "defender": v.get("DefenderFaction") if isinstance(v.get("DefenderFaction"), str) else "",
                    "count": _number(v.get("Count")), "goal": _number(v.get("Goal")),
                    "completed": v.get("Completed") is True, "activation": ms_date(v.get("Activation")),
                    "loc_tag": v.get("LocTag") if isinstance(v.get("LocTag"), str) else "",
                    "attacker_reward": _rewards(v.get("AttackerReward")),
                    "defender_reward": _rewards(v.get("DefenderReward"))})
    return out


def iso_date(v) -> float | None:
    """WFCD の日時(ISO 8601 の文字列。末尾の Z も可。時差が無ければ UTC)を秒にする。読めなければ None"""
    if not isinstance(v, str) or not v:
        return None
    try:
        t = datetime.fromisoformat(v[:-1] + "+00:00" if v.endswith("Z") else v)  # 3.9 の fromisoformat は Z を読めない
    except ValueError:
        return None
    return (t if t.tzinfo else t.replace(tzinfo=timezone.utc)).timestamp()


def relay_node(location) -> str:
    """WFCD のバロの場所(「Orcus Relay (Pluto)」)を World State のノード(PlutoHUB)に戻す。知らない名前はそのまま"""
    if not isinstance(location, str):
        return ""
    if location in BARO_RELAYS:  # WFCD が名前を知らないノードは内部名のまま来る(TennoConHUB2 など)
        return location
    for node, (name, planet) in BARO_RELAYS.items():
        if location in (name, f"{name} ({planet})"):
            return node
    return location


def _wfcd_faction(side) -> str:
    """WFCD の侵略の陣営 {faction, factionKey(英語名)} を公式の勢力のキー(FC_GRINEER など)にする。表に無い名前はそのまま"""
    key = side.get("factionKey") if isinstance(side, dict) else None
    return WFCD_FACTIONS.get(key, key) if isinstance(key, str) else ""


def _wfcd_rewards(side) -> list[dict]:
    """WFCD の侵略の陣営の報酬 reward.countedItems [{uniqueName, count}] を [{path, count}] にする(公式の _rewards と同じ形)"""
    reward = side.get("reward") if isinstance(side, dict) else None
    items = reward.get("countedItems") if isinstance(reward, dict) else None
    return _rewards({"countedItems": [{"ItemType": it.get("uniqueName"), "ItemCount": it.get("count")}
                                      for it in items if isinstance(it, dict)] if isinstance(items, list) else []})


def _wfcd_cetus(missions) -> dict | None:
    """WFCD の syndicateMissions の Ostrons の期間(公式の CetusSyndicate と同じ)。cetusCycle は昼夜で区切り直した値なので使わない"""
    for s in missions if isinstance(missions, list) else []:
        if isinstance(s, dict) and s.get("syndicateKey") == WFCD_OSTRONS:
            exp = iso_date(s.get("expiry"))
            return {"activation": iso_date(s.get("activation")), "expiry": exp} if exp is not None else None
    return None


def _wfcd_trader(v) -> list[dict]:
    """WFCD の voidTrader(1件)を公式の traders の形の並びにする。在庫の Limit は WFCD に無いので None"""
    if not isinstance(v, dict):
        return []
    act, exp = iso_date(v.get("activation")), iso_date(v.get("expiry"))
    if act is None or exp is None:
        return []
    items = [{"path": m["uniqueName"], "ducats": _number(m.get("ducats")), "credits": _number(m.get("credits")), "limit": None}
             for m in v.get("inventory") or [] if isinstance(m, dict) and isinstance(m.get("uniqueName"), str)]
    return [{"character": v.get("character") if isinstance(v.get("character"), str) else "",
             "node": relay_node(v.get("location")), "activation": act, "expiry": exp, "items": items}]


def _wfcd_resurgence(v) -> dict | None:
    """WFCD の vaultTrader(Prime Resurgence)を公式の extract_resurgence と同じ形にする"""
    if not isinstance(v, dict):
        return None
    exp = iso_date(v.get("expiry"))
    items = [m["uniqueName"] for m in v.get("inventory") or [] if isinstance(m, dict) and isinstance(m.get("uniqueName"), str)]
    return {"activation": iso_date(v.get("activation")), "expiry": exp, "items": items} if exp is not None and items else None


def extract_wfcd_invasions(raw) -> list[dict]:
    """WFCD の invasions を公式の extract_invasions と同じ形にする。node は「名前 (惑星)」のまま(内部名へは core/worldstate)"""
    out = []
    for v in raw if isinstance(raw, list) else []:
        if not isinstance(v, dict) or not isinstance(v.get("node"), str):
            continue
        attacker, defender = v.get("attacker"), v.get("defender")
        out.append({"id": v.get("id") if isinstance(v.get("id"), str) else "", "node": v["node"],
                    "attacker": _wfcd_faction(attacker), "defender": _wfcd_faction(defender),
                    "count": _number(v.get("count")), "goal": _number(v.get("requiredRuns")),
                    "completed": v.get("completed") is True, "activation": iso_date(v.get("activation")),
                    "loc_tag": "",  # WFCD は訳した説明(desc)だけで LocTag が無い
                    "attacker_reward": _wfcd_rewards(attacker), "defender_reward": _wfcd_rewards(defender)})
    return out


def extract_wfcd(ws: dict) -> dict:
    """WFCD(api.warframestat.us/pc)の応答から、公式の extract と同じ形で使う項目だけを取り出す"""
    if not isinstance(ws, dict):
        raise WorldStateError("World State の形式が想定と違います。")
    return {"server_time": iso_date(ws.get("timestamp")), "build": ws.get("buildLabel"),
            "cetus": _wfcd_cetus(ws.get("syndicateMissions")), "traders": _wfcd_trader(ws.get("voidTrader")),
            "invasions": extract_wfcd_invasions(ws.get("invasions")), "resurgence": _wfcd_resurgence(ws.get("vaultTrader"))}


_EXTRACTORS = {"official": extract, "wfcd": extract_wfcd}  # 取得元の形式 -> 取り出し(core/const の WORLDSTATE_SOURCES の形式)


def fetch(fetcher=None, sources=None, clock=None) -> tuple[dict, float | None]:
    """World State を取得して (取り出した結果, 時計のずれ) を返す。

    sources は (形式, URL) の並び(既定は WORLDSTATE_SOURCES。タブレット版は WORLDSTATE_SOURCES_TABLET)。上から試す。
    結果の format に形式を入れる(WFCD なら侵略のノードを core/worldstate が内部名に戻す)。fetcher はテスト用(url -> (本文, ヘッダー))
    clock は時計のずれ(秒)を返す関数(取れた後に1回呼ぶ。既定は無し = 応答の Date ヘッダーから求める。
    タブレット版は別オリジンの Date が読めないので、自分の Pages の Date から求める関数を渡す。失敗・None ならずれは分からない)
    """
    fetcher = fetcher or http_get_with_headers
    errors = []
    for kind, url in sources or WORLDSTATE_SOURCES:
        t0 = time.time()
        try:
            raw, headers = fetcher(url)
            local_mid = (t0 + time.time()) / 2
            snap = _EXTRACTORS[kind](decode.parse_json_bytes(raw))
        except Exception as e:  # noqa: BLE001
            errors.append(f"{url} ({e})")
            continue
        snap.update(source=url, format=kind)
        return snap, _clock_offset(clock, headers, local_mid)
    raise WorldStateError(" / ".join(errors))
