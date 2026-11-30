"""公式の World State: 取得して保存し、サイクルの基準時刻と PC の時計のずれを更新する(sync)・バロが来る中継地の名前(relay_txt)。

- 取得は利用者が操作したときだけ(サイクルの時刻合わせ・バロ情報の更新・侵略の更新)。常に問い合わせることはしない
- 公式の CDN は 60 秒ほどキャッシュするため、前回の取得から WORLDSTATE_COOLDOWN 秒以内は前回の結果を使う
- 取得と取り出しは wfp/fetch/worldstate、保存は wfp/store/gamedata(read_worldstate / save_worldstate)
- 2026-11-10 に wfportal_worldstate から移した(D4)
- WFCD の形で取れたときは、侵略のノード(「名前 (惑星)」)を regions.json で内部名に戻してから保存する(resolve_nodes)。
  戻せなければ名前のまま(画面は英語の名前を出す。2026-11-29 利用者の判断)
"""
from __future__ import annotations

import time
from pathlib import Path

from wfp.core.const import BARO_RELAYS, WORLDSTATE_COOLDOWN
from wfp.core.cycle import apply_worldstate_cycles, clock_offset
from wfp.core.i18n import name_txt, txt
from wfp.core.log import say
from wfp.core.text import norm
from wfp.fetch import worldstate as wsfetch
from wfp.store import gamedata, userdata


# 版ごとの取得の決め方(configure で変える。既定は PC 版 = 取得元は WORLDSTATE_SOURCES・時計のずれは応答の Date)
_config = {"sources": None, "clock": None}


def configure(sources=None, clock=None) -> None:
    """sync が使う取得元の並びと時計のずれの求め方を決める(タブレット版の起動時に1回。None は既定 = PC 版)"""
    _config.update(sources=sources, clock=clock)


def sync(d: Path, force: bool = False, verbose: bool = False, fetcher=None, now: float | None = None, sources=None,
         clock=None) -> dict:
    """World State を取得して保存し、サイクルの基準時刻と時計のずれを更新する。

    前回の取得から WORLDSTATE_COOLDOWN 秒以内なら取得せず前回の結果を返す(cached=True)。force=True で必ず取得する。
    取得に失敗したら fetch/worldstate の WorldStateError(保存済みのデータは変えない)。
    sources は取得元の並び(fetch/worldstate の fetch。既定は PC 版の WORLDSTATE_SOURCES)。
    clock は時計のずれを求める関数(fetch/worldstate の fetch。既定は応答の Date ヘッダーから。タブレット版は自分の Pages の Date)。
    sources・clock を省けば configure で決めた値(何も決めていなければ PC 版の既定)。
    """
    now = time.time() if now is None else now
    prev = gamedata.read_worldstate(d)
    if prev and not force and 0 <= now - prev["fetched_at"] < WORLDSTATE_COOLDOWN:
        return {**prev, "cached": True}
    if verbose:
        say(txt("log.ws.fetching"))
    snap, offset = wsfetch.fetch(fetcher, sources or _config["sources"], clock or _config["clock"])
    if snap.get("format") == "wfcd":
        resolve_nodes(snap, gamedata.read_regions(d))
    if offset is None:  # ずれが分からないときは前回の値を使う
        offset = clock_offset(userdata.load_cycles(d))
    snap.update(fetched_at=now, offset=offset)
    gamedata.save_worldstate(d, snap)
    if snap["cetus"]:
        apply_worldstate_cycles(d, snap["cetus"]["expiry"], offset, now)
    elif verbose:
        say(txt("log.ws.nocycle"), 1)
    if verbose:
        say(txt("log.ws.source", url=snap["source"]), 1)
    return {**snap, "cached": False}


def node_index(regions: dict) -> dict:
    """regions.json から {正規化した「名前 (惑星)」: ノードの内部名}(WFCD の名前を内部名に戻す用)"""
    out = {}
    for uid, r in regions.items():
        if isinstance(r, dict) and isinstance(r.get("node"), str):
            out.setdefault(norm(f"{r['node']} ({r.get('planet') or ''})"), uid)
    return out


def resolve_nodes(snap: dict, regions: dict) -> None:
    """WFCD の侵略のノード(「名前 (惑星)」)を内部名(SolNode…)に置き換える。内部名のまま来たもの・戻せないものはそのまま"""
    index = node_index(regions)
    for inv in snap.get("invasions") or []:
        node = inv.get("node")
        if isinstance(node, str) and node not in regions:
            inv["node"] = index.get(norm(node), node)


def relay_txt(node: str):
    """バロが来るリレーのテキスト指定(「Orcus Relay(冥王星)」。惑星の無いリレー・知らないノードは名前だけ)"""
    name, planet = BARO_RELAYS.get(node, (node, ""))
    return txt("baro.relay", name=name, planet=name_txt("planet.", planet)) if planet else name
