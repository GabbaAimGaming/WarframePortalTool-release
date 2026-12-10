"""画面向け API: 情報(サイクル・侵略サイクル・仲裁・バロ吉・Riven 相場・デュヴィリ・MOD 効果検索・Prime の入手時期)"""
from __future__ import annotations

import time
from datetime import datetime

import wfportal_baro as wbaro
from wfp.api.store import ApiError, Store, file_stamp, mtime_jst
from wfp.core.arbitration import arbitration_view, update_arbys
from wfp.core.common import parse_remaining
from wfp.core.errors import error_text
from wfp.core.i18n import txt
from wfp.core.const import (ARBYS_FILE, ARCANE_STATS_FILE, CYCLES, JST, MOD_STATS_FILE, PHASE_ALIASES, PRIMES_ORDER_FILE, PRIMES_RELEASE_FILE,
                            RIVENS_FILE)
from wfp.core.cycle import cycle_rows, next_daily_reset, next_weekly_reset, set_manual_cycle
from wfp.core.duviri import clear_duviri_adjust, duviri_view, set_duviri_adjust
from wfp.core.invasion import invasion_view, set_invasion_part
from wfp.core.modstats import parse_groups, parse_kinds
from wfp.core.primes import primes_view, relic_index
from wfp.core.riven import riven_table
from wfp.core.spexchange import spex_view
from wfp.core import worldstate
from wfp.fetch import worldstate as wsfetch
from wfp.store import appdata, gamedata


def cycles(store: Store) -> dict:
    view = cycle_rows(store.d)
    nowdt = datetime.fromtimestamp(view["now"], JST)  # PC の時計のずれは補正済み
    dr, wr = next_daily_reset(nowdt), next_weekly_reset(nowdt)
    return {**view,
            "sp_exchange": spex_view(view["now"]),
            "daily": {"left": (dr - nowdt).total_seconds(), "at": dr.astimezone(JST).strftime("%m/%d %H:%M")},
            "weekly": {"left": (wr - nowdt).total_seconds(), "at": wr.astimezone(JST).strftime("%m/%d %H:%M")}}


def set_cycle(store: Store, body: dict) -> dict:
    key = str(body.get("key", ""))
    if key not in CYCLES or not CYCLES[key]["manual"]:
        raise ApiError(txt("err.cycle.manual"))
    phase = PHASE_ALIASES.get(str(body.get("phase", "")).lower())
    if phase not in [p[0] for p in CYCLES[key]["phases"]]:
        raise ApiError(txt("err.cycle.phase"))
    try:
        remaining = parse_remaining(str(body.get("remaining", "")))
    except ValueError:
        raise ApiError(txt("err.cycle.remaining"))
    try:
        set_manual_cycle(store.d, key, phase, remaining)
    except ValueError as e:
        raise ApiError(error_text(e))
    return cycles(store)


def sync_worldstate(store: Store) -> dict:
    """公式データ(World State)で時刻合わせ。前回から 60 秒以内なら前回の結果を使う"""
    try:
        snap = worldstate.sync(store.d)
    except wsfetch.WorldStateError as e:
        raise ApiError(txt("err.cycle.fetch", e=str(e)), 502)
    return {**cycles(store), "synced": {"cached": snap["cached"], "offset": snap["offset"], "fetched_at": snap["fetched_at"]}}


def baro_list(store: Store) -> dict:
    return wbaro.baro_view(store.d, store.names())


def run_update_baro(store: Store) -> dict:
    """今回の品物を公式データから取得し、来ていれば来訪を記録する"""
    r = wbaro.update_all(store.d)
    if r["errors"]:
        raise ApiError(r["errors"][0] if len(r["errors"]) == 1 else r["errors"], 502)
    return {**baro_list(store), "update": r}


def set_baro_owned(store: Store, body: dict) -> dict:
    try:
        wbaro.set_manual_owned(store.d, str(body.get("name", "")), bool(body.get("owned")), store.names())
    except ValueError as e:
        raise ApiError(error_text(e))
    return {"ok": True}


def rivens_list(store: Store) -> dict:
    raw = store.rivens()
    if raw is None:
        raise ApiError(txt("err.riven.nodata"), 409)
    return {"rows": riven_table(raw, store.names()), "updated": mtime_jst(store.d / RIVENS_FILE)}


def primes(store: Store) -> dict:
    """Prime 入手可能品の時系列(ゲージ・Prime Resurgence・実装順)。同梱データが無くても空の一覧で返す(エラーにしない)"""
    folder = appdata.primes_dir()
    raws = store.derived("@primes_data", file_stamp(folder / PRIMES_RELEASE_FILE, folder / PRIMES_ORDER_FILE),
                         lambda: (appdata.read_primes(PRIMES_RELEASE_FILE), appdata.read_primes(PRIMES_ORDER_FILE)))
    src = store.sources()
    relics = store.derived("@prime_relics", (src,), lambda: relic_index(src))
    now = time.time()
    return primes_view(raws[0], raws[1], relics=relics, vault=store.vault_plain(), resurgence=store.resurgence(),
                       names=store.names(), names_loaded=bool(store.names_info()),
                       today=datetime.fromtimestamp(now, JST).date(), now=now)


# (メソッド, パス) -> 処理。c はリクエスト(wfp/api/server.py の Request)
def duviri(store: Store) -> dict:
    """デュヴィリサーキットのローテーション(読めないモードは ok: False。エラーにしない)"""
    return duviri_view(store.d)


def set_duviri(store: Store, body: dict) -> dict:
    """今週の ID を手で合わせる(本文 {"mode": "normal", "id": 2})"""
    try:
        set_duviri_adjust(store.d, str(body.get("mode", "")), body.get("id"))
    except ValueError as e:
        raise ApiError(error_text(e))
    return duviri(store)


def reset_duviri(store: Store, body: dict) -> dict:
    """手動調整を消して同梱の設定に戻す(本文 {"mode": "normal"})"""
    try:
        clear_duviri_adjust(store.d, str(body.get("mode", "")))
    except ValueError as e:
        raise ApiError(error_text(e))
    return duviri(store)


def invasions(store: Store) -> dict:
    """侵略サイクル: 保存済みの World State から侵略の一覧と収集表を作る(通信しない)"""
    return invasion_view(store.d, gamedata.read_worldstate(store.d), gamedata.read_item_paths(store.d), store.names())


def sync_invasions(store: Store) -> dict:
    """公式データ(World State)を取り直して侵略の一覧を更新する。前回から 60 秒以内なら前回の結果を使う"""
    try:
        snap = worldstate.sync(store.d)
    except wsfetch.WorldStateError as e:
        raise ApiError(txt("err.invasion.fetch", e=str(e)), 502)
    return {**invasions(store), "synced": {"cached": snap["cached"], "fetched_at": snap["fetched_at"]}}


def set_invasion_parts(store: Store, body: dict) -> dict:
    """パーツの取得済みを付け外しする(本文 {"path": "/Lotus/…", "owned": true})"""
    try:
        set_invasion_part(store.d, str(body.get("path", "")), bool(body.get("owned")))
    except ValueError as e:
        raise ApiError(error_text(e))
    return invasions(store)


def arbitration(store: Store) -> dict:
    """仲裁: 保存済みのスケジュールから今の枠と次の枠を作る(通信しない)。fetched_at はスケジュールを保存した時刻(UNIX 秒)"""
    f = store.d / ARBYS_FILE
    return {**arbitration_view(store.d, store.arbys()), "fetched_at": f.stat().st_mtime if f.exists() else None}


def sync_arbitration(store: Store) -> dict:
    """仲裁のスケジュールを取り直す。取れなければ 502(保存済みの分はそのまま)"""
    try:
        update_arbys(store.d)
    except Exception as e:  # noqa: BLE001
        raise ApiError(txt("err.arbys.fetch", e=error_text(e)), 502)
    return arbitration(store)


def _stats_filters(kinds: str, groups: str) -> tuple:
    """種類・区分のカンマ区切りを集合にする(空は None = 全部)。知らないキーは 400"""
    try:
        return parse_kinds(kinds), parse_groups(groups)
    except ValueError as e:
        raise ApiError(error_text(e))


def _stats_updated(store: Store) -> str | None:
    """MOD/アルケイン検索のデータの日時(MOD のファイル。無ければアルケインのファイル)"""
    return mtime_jst(store.d / MOD_STATS_FILE) or mtime_jst(store.d / ARCANE_STATS_FILE)


def mod_suggest(store: Store, query: str, kinds: str = "", groups: str = "") -> dict:
    """MOD/アルケイン検索: 影響先の候補(items。表示名に部分一致)と、名前に当たる MOD・アルケイン(names。種類・区分で絞る)。
    データが無ければ空で has_data が false(画面は案内を出す)"""
    data = store.mod_stats()
    if data is None:
        return {"items": [], "names": [], "has_data": False}
    kind_set, group_set = _stats_filters(kinds, groups)
    return {"items": data.suggest(query), "names": data.suggest_names(query, kind_set, group_set), "has_data": True}


def mod_effects(store: Store, target: str, query: str, groups: str, kinds: str = "", name: str = "", kind: str = "") -> dict:
    """MOD/アルケイン検索: 名前(name・kind)で1件か、影響先キー(target)か全文(q)で探す。
    kinds は種類・groups は区分のカンマ区切り(空は全部。名前で引くときは使わない)"""
    data = store.mod_stats()
    if data is None:
        raise ApiError(txt("err.nodata"), 409)
    if name:
        return {**data.find_name(name, kind), "updated": _stats_updated(store)}
    kind_set, group_set = _stats_filters(kinds, groups)
    try:
        res = data.find(target, query, group_set, kinds=kind_set)
    except ValueError as e:
        raise ApiError(error_text(e))
    return {**res, "updated": _stats_updated(store)}

ROUTES = {
    ("GET", "/api/cycles"): lambda c: cycles(c.store),
    ("POST", "/api/cycles"): lambda c: set_cycle(c.store, c.body()),
    ("POST", "/api/cycles/sync"): lambda c: c.empty_body() or sync_worldstate(c.store),
    ("GET", "/api/baro"): lambda c: baro_list(c.store),
    ("POST", "/api/baro/update"): lambda c: c.empty_body() or run_update_baro(c.store),
    ("POST", "/api/baro/owned"): lambda c: set_baro_owned(c.store, c.body()),
    ("GET", "/api/rivens"): lambda c: rivens_list(c.store),
    ("GET", "/api/invasions"): lambda c: invasions(c.store),
    ("POST", "/api/invasions/update"): lambda c: c.empty_body() or sync_invasions(c.store),
    ("POST", "/api/invasions/parts"): lambda c: set_invasion_parts(c.store, c.body()),
    ("GET", "/api/arbitration"): lambda c: arbitration(c.store),
    ("POST", "/api/arbitration/update"): lambda c: c.empty_body() or sync_arbitration(c.store),
    ("GET", "/api/duviri"): lambda c: duviri(c.store),
    ("GET", "/api/primes"): lambda c: primes(c.store),
    ("POST", "/api/duviri/adjust"): lambda c: set_duviri(c.store, c.body()),
    ("POST", "/api/duviri/reset"): lambda c: reset_duviri(c.store, c.body()),
    ("GET", "/api/modstats/suggest"): lambda c: mod_suggest(c.store, c.q.get("q", ""), c.q.get("kinds", ""), c.q.get("groups", "")),
    ("GET", "/api/modstats"): lambda c: mod_effects(c.store, c.q.get("target", ""), c.q.get("q", ""), c.q.get("groups", ""),
                                                    c.q.get("kinds", ""), c.q.get("name", ""), c.q.get("kind", "")),
}
