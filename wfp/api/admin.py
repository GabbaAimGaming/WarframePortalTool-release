"""画面向け API: 管理(データの状態・データ更新・入手先に出す商人・利用者データの書き出しと取り込み)。PC・タブレットで共用。ツールの手動の更新は PC 版だけなので wfp/api/app"""
from __future__ import annotations

import sqlite3

from wfp.api.store import ApiError, Store, file_stamp, mtime_jst
from wfp.core import offers, update
from wfp.core.common import app_version
from wfp.core.errors import TextError, error_text
from wfp.core.i18n import txt
from wfp.core.log import collect_log, say
from wfp.core.const import DROPS_FILE, ITEM_PATHS_FILE, RIVENS_FILE, WFCD_DIR, WFCD_EXTRA
from wfp.core.quests import quest_pages
from wfp.core.riven import update_rivens
from wfp.fetch import logos
from wfp.store import gamedata, userdata, userdb


def _quest_pages(store: Store) -> dict[str, bool]:
    """クエストを終えるまで出さないページ -> 出してよいか(利用者データが読めなければ、どれも出さない)"""
    try:
        return quest_pages(userdata.load_quests_done(store.d))
    except (userdb.UserDbError, sqlite3.Error):
        return quest_pages(set())


def status(store: Store) -> dict:
    """データの状態(ヘッダーとデータ更新のページ)。names.json・ドロップ表が壊れていても落とさず、broken にファイル名を入れて
    「無い」ときと同じ値を返す(画面は壊れていることとデータ更新での直し方を案内する。更新のあとの状態もこれで返せる)"""
    broken: list[str] = []

    def read(get, empty):
        try:
            return get()
        except gamedata.DataBroken as e:
            broken.append(e.file)
            return empty
    drops, info = read(store.drops, None), read(store.names_info, {})
    src, rivens = store.sources(), store.rivens()
    f = store.d / DROPS_FILE
    wfcd = sorted((store.d / WFCD_DIR).glob("*.json")) if (store.d / WFCD_DIR).exists() else []
    return {
        "has_drops": drops is not None,
        "broken": broken,
        "has_names": bool(info),
        "drops_updated": mtime_jst(f) if drops else None,
        "names_updated": info.get("updated"),
        "names_source": info.get("source"),
        "counts": {"items": len(store.all_items()), "nodes": len(drops.node_order),
                   "sources": len(src.rows) if src else 0, "mods": info.get("mods", 0)} if drops else None,
        "extra_updated": max((mtime_jst(x) for x in wfcd), default=None),
        "extra_files": len(wfcd), "extra_total": len(WFCD_EXTRA),
        "rivens_updated": mtime_jst(store.d / RIVENS_FILE) if rivens else None,
        "rivens_count": len(rivens) if rivens else 0,
        "offers_updated": mtime_jst(gamedata.offers_path(store.d)) if gamedata.offers_path(store.d).exists() else None,
        "offers_count": src.offer_count if src else 0,
        "offers_plus": update.offers_plus(store.d),  # データ更新で Export Plus も取るか(画面のチェックの初期値)
        "kim_updated": mtime_jst(gamedata.kim_index_path(store.d)) if gamedata.kim_index_path(store.d).exists() else None,
        "kim_on": update.kim_on(store.d),  # データ更新で KIM の会話も取るか(画面のチェックの初期値)
        "quest_pages": _quest_pages(store),  # web/menu.html の pageVisible が見る
        "has_logo": logos.find_logos_dir(store.d) is not None,
        "version": app_version(),
    }


def run_update_rivens(store: Store) -> dict:
    """Riven 相場だけ取り直す。lines は進み具合の行のテキスト指定(collect_log。画面が表示中の言語で出す)"""
    with collect_log() as lines:
        ok = update_rivens(store.d)
    return {"ok": ok, "lines": lines, "status": status(store)}


def update_langs(body) -> tuple[str, ...]:
    """データ更新の本文 {"lang": "ko"}(任意)から、日英のほかに名前辞書を取りたい言語を取り出す。

    言語の絞り込み(ja・en・Export に無い言語を外す)は update.lang_targets がする。文字列でなければ 400
    """
    lang = body.get("lang")
    if lang is None:
        return ()
    if not isinstance(lang, str):
        raise ApiError(txt("err.update.lang"))
    return (lang,)


def _want(body, name: str, error: str) -> bool | None:
    """データ更新の本文の、追加で取るかの指定(任意)。無ければ None(前に覚えた値を使う)。真偽値でなければ 400(文のキー error)"""
    want = body.get(name)
    if want is not None and not isinstance(want, bool):
        raise ApiError(txt(error))
    return want


def update_plus(body) -> bool | None:
    """データ更新の本文 {"plus": true}(任意)から、Export Plus(シンジケート・クエスト報酬・商人)も取るかを取り出す(update.resolve_plus)"""
    return _want(body, "plus", "err.update.plus")


def update_kim(body) -> bool | None:
    """データ更新の本文 {"kim": true}(任意)から、KIM の会話も取るかを取り出す(update.resolve_kim)"""
    return _want(body, "kim", "err.update.kim")


def run_update(store: Store, langs: tuple[str, ...] = (), plus: bool | None = None, want_kim: bool | None = None) -> dict:
    """データ更新。langs は画面で選んでいる言語(update_langs)、plus は Export Plus も取るか(update_plus)、
    want_kim は KIM の会話も取るか(update_kim)。返り値は run_update_rivens と同じ形"""
    ok = True
    with collect_log() as lines:
        try:
            update.update_all(store.d, langs, plus, want_kim)
        except update.UpdateFailed as e:
            ok = False
            say(error_text(e))
    return {"ok": ok, "lines": lines, "status": status(store)}


def _vendor_counts(store: Store) -> dict[str, int]:
    """商人ごとの品物の数(offers.json が無ければ空)。offers.json・item_paths.json が変わったときだけ数え直す"""
    f = gamedata.offers_path(store.d)
    return store.derived("@vendor_counts", file_stamp(f, store.d / ITEM_PATHS_FILE),
                         lambda: offers.vendor_counts(gamedata.read_offers(store.d), gamedata.read_item_paths(store.d)))


def offer_vendors(store: Store) -> dict:
    """GET /api/offers/vendors: 入手先に出す商人の候補と選択。name は名前のテキスト指定、named は名前を手で付けた商人か、
    n は品物の数、on は今オンか、default は初期値。並びは名前のある商人(VENDOR_NAMES の順)→ 名前の無い一覧。offers.json が無ければ空"""
    counts = _vendor_counts(store)
    on = offers.vendors_on(store.offer_choices(), counts)
    return {"vendors": [{"key": k, "name": offers.vendor_place(k), "named": offers.vendor_named(k), "n": n,
                         "on": k in on, "default": offers.vendor_default(k)} for k, n in counts.items()]}


def set_offer_vendor(store: Store, body: dict) -> dict:
    """POST /api/offers/vendors: 本文 {key, on} で商人を入手先に出すかを変える。key が候補に無い・on が真偽値でなければ 400"""
    key, on = body.get("key"), body.get("on")
    if not isinstance(key, str) or key not in _vendor_counts(store):
        raise ApiError(txt("err.offers.vendor"))
    if not isinstance(on, bool):
        raise ApiError(txt("err.offers.on"))
    try:
        with userdata.editing(store.d, "offer_vendors") as chosen:
            chosen[key] = on
    finally:
        store.forget_offer_choices()  # 保存できなかったときも読み直させる(覚えた値と食い違わないように)
    return {"ok": True}


def _run_update(store: Store, body: dict) -> dict:
    """POST /api/update: 本文を先に検査してからデータ更新する"""
    return run_update(store, update_langs(body), update_plus(body), update_kim(body))


# (メソッド, パス) -> 処理。c はリクエスト(wfp/api/server.py の Request)
def export_userdata(store: Store) -> dict:
    """GET /api/userdata/export: 利用者データを1つの JSON の中身にする(store/userdb の export_doc。画面がファイルに保存する)"""
    return userdb.export_doc(store.d, app_version())


def import_userdata(store: Store, doc: dict) -> dict:
    """POST /api/userdata/import: 書き出した JSON を取り込む(入っている種類だけ置き換え。前に控えを作る)。形が違えば 400"""
    try:
        result = userdb.import_doc(store.d, doc)
    except TextError as e:
        raise ApiError(error_text(e), 400) from e
    store.forget_offer_choices()  # 入手先に出す商人の選択を覚えているので読み直させる
    return result


ROUTES = {
    ("GET", "/api/status"): lambda c: status(c.store),
    ("POST", "/api/update"): lambda c: _run_update(c.store, c.body()),
    ("POST", "/api/update-rivens"): lambda c: c.empty_body() or run_update_rivens(c.store),
    ("GET", "/api/offers/vendors"): lambda c: offer_vendors(c.store),
    ("POST", "/api/offers/vendors"): lambda c: set_offer_vendor(c.store, c.body()),
    ("GET", "/api/userdata/export"): lambda c: export_userdata(c.store),
    ("POST", "/api/userdata/import"): lambda c: import_userdata(c.store, c.body()),
}
