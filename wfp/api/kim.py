"""画面向け API(PC 版・タブレット版で共用): KIM 会話チェッカー(シミュレーション・β版。2026-12-23)

データはオプションの追加取得(データ更新の KIM の会話)。まだ取っていなければ、一覧は ready = false、ほかは 409
"""
from __future__ import annotations

import json

from wfp.api.store import ApiError, Store, file_stamp
from wfp.core import kimlog, kimpage
from wfp.core.errors import TextError, error_text
from wfp.core.i18n import txt
from wfp.store import gamedata, userdata


def _index(store: Store) -> dict | None:
    """会話の一覧とフラグの索引(取り直したら読み直す)。無ければ None"""
    return store.derived("@kim", file_stamp(gamedata.kim_index_path(store.d)), lambda: gamedata.read_kim_index(store.d))


def _nodes(store: Store, char: str) -> list[dict]:
    """1キャラ分の会話の節(取り直したら読み直す。索引は最後に書かれるので、索引の日時で見る)"""
    doc = store.derived("@kim:" + char, file_stamp(gamedata.kim_index_path(store.d)), lambda: gamedata.read_kim_char(store.d, char))
    if not doc:
        raise ApiError(txt("err.kim.nodata"), 409)
    return doc["nodes"]


def kim_list(store: Store) -> dict:
    """GET /api/kim: 会話の一覧(終えていないクエストの先のキャラは入れない)"""
    index = _index(store)
    if not index:
        return {"ready": False, "packs": []}
    log = userdata.load_kim_log(store.d)
    return {"ready": True, **kimpage.list_view(index, userdata.load_quests_done(store.d), kimpage.record_marks(index, log, _fits_now(store, index)))}


def _outcomes(store: Store, index: dict, nodes: list[dict], convo: dict) -> dict:
    """どの前提もありうるとしたパターン(取り直したら作り直す)"""
    return store.derived("@kimall:" + convo["id"], file_stamp(gamedata.kim_index_path(store.d)), lambda: kimlog.outcomes(nodes, convo, index))


def _fits_now(store: Store, index: dict):
    """記録の結果が今の前提で通れるかを確かめる関数(会話・記録・前提が同じなら前の答えを使う)"""
    def check(convo: dict, row: dict, known: dict) -> bool:
        stamp = (file_stamp(gamedata.kim_index_path(store.d)), json.dumps([row["chem"], row["effects"], known], sort_keys=True))
        return store.derived("@kimfits:" + convo["id"], stamp, 
                             lambda: kimlog.fits(kimlog.outcomes(_nodes(store, convo["char"]), convo, index, known), row))
    return check


def kim_flags(store: Store) -> dict:
    """GET /api/kim/flags: フラグの一覧(どの会話で変わり、どの会話で効くか)"""
    index = _index(store)
    if not index:
        raise ApiError(txt("err.kim.nodata"), 409)
    return kimpage.flags_view(index, userdata.load_quests_done(store.d), userdata.load_kim_log(store.d))


def _open_convo(store: Store, body: dict, view) -> dict:
    """本文の id の会話を開いて view(索引, 節, 会話, 完了したクエスト) を返す。無い・まだ見せない会話は 404、ほかの誤りは 400"""
    index, done = _index(store), userdata.load_quests_done(store.d)
    if not index:
        raise ApiError(txt("err.kim.nodata"), 409)
    try:
        convo = kimpage.find_convo(index, body.get("id"), done)
        return view(index, _nodes(store, convo["char"]), convo, done)
    except TextError as e:
        raise ApiError(error_text(e), 404 if isinstance(e, kimpage.KimLocked) else 400)


def kim_convo(store: Store, body: dict) -> dict:
    """POST /api/kim/convo {id, known}: 前提・パターン・フラグの行き先。known は分かっている前提の値(無ければ記録から)。
    fresh なら、記録の無い会話はまだ終えていないとみなす"""
    return _open_convo(store, body, lambda index, nodes, convo, done:
                       kimpage.convo_view(index, nodes, convo, body.get("known"), done, userdata.load_kim_log(store.d),
                                          _outcomes(store, index, nodes, convo), body.get("fresh") is True))


def kim_step(store: Store, body: dict) -> dict:
    """POST /api/kim/step {id, known, picks}: 選んだところまで会話を進める"""
    return _open_convo(store, body, lambda index, nodes, convo, done:
                       kimpage.step_view(index, nodes, convo, body.get("known"), body.get("picks"), done))


def _save_record(store: Store, body: dict, index: dict, nodes: list[dict], convo: dict) -> dict:
    """記録を1件入れる(前の記録があれば置き換え)。返り値は入れた記録"""
    got = _outcomes(store, index, nodes, convo)
    row = {"id": convo["id"], **kimlog.clean_result(body, kimlog.can_change(index, convo["id"]), kimpage.result_chems(got))}
    row["odd"] = not kimlog.fits(got, row)
    names = kimpage.asked_names(index).get(convo["id"], ())
    with userdata.editing(store.d, "kim_log") as log:
        row["seen"] = kimlog.known_before(index, convo, names, log)
        kimlog.put_record(log, row)
    return row


def kim_record(store: Store, body: dict) -> dict:
    """POST /api/kim/record {id, chem, effects}: 「これで終えた」・記録の編集。odd = データのどのパターンとも合わない(記録はする)"""
    row = _open_convo(store, body, lambda index, nodes, convo, done: _save_record(store, body, index, nodes, convo))
    return {"odd": row["odd"], "list": kim_list(store)}


def kim_unrecord(store: Store, body: dict) -> dict:
    """POST /api/kim/unrecord {id}: 会話1つの記録を消す"""
    convo_id = _open_convo(store, body, lambda index, nodes, convo, done: convo["id"])
    with userdata.editing(store.d, "kim_log") as log:
        kimlog.drop_records(log, {convo_id})
    return {"list": kim_list(store)}


def kim_clear(store: Store, body: dict) -> dict:
    """POST /api/kim/clear {pack}: 区分の会話の記録を全部消す(会話クリア)。n は消した数"""
    index = _index(store)
    if not index:
        raise ApiError(txt("err.kim.nodata"), 409)
    try:
        ids = kimpage.pack_ids(index, body.get("pack"), userdata.load_quests_done(store.d))
    except TextError as e:
        raise ApiError(error_text(e), 404)
    with userdata.editing(store.d, "kim_log") as log:
        count = kimlog.drop_records(log, ids)
    return {"n": count, "list": kim_list(store)}


ROUTES = {
    ("GET", "/api/kim"): lambda c: kim_list(c.store),
    ("GET", "/api/kim/flags"): lambda c: kim_flags(c.store),
    ("POST", "/api/kim/convo"): lambda c: kim_convo(c.store, c.body()),
    ("POST", "/api/kim/step"): lambda c: kim_step(c.store, c.body()),
    ("POST", "/api/kim/record"): lambda c: kim_record(c.store, c.body()),
    ("POST", "/api/kim/unrecord"): lambda c: kim_unrecord(c.store, c.body()),
    ("POST", "/api/kim/clear"): lambda c: kim_clear(c.store, c.body()),
}
