"""画面向け API(PC 版だけ): ゲーム画面・ビルドの画像の読み取り(文字認識)。

- MOD 一覧(POST /api/mods/scan)・マスター一覧(POST /api/mastery/scan)・ビルドの画像(POST /api/build-analyze)・
  シミュレータの Riven(POST /api/builder/riven/scan)
- 文字認識は PC の2画面運用が前提なのでタブレット版から外す(Project の claude/tablet_plan.md §6)。2026-11-29 に personal・sim から移した
"""
from __future__ import annotations

import threading

import wfportal_builder as wb
import wfportal_msscan as msscan
import wfportal_ocr as ocr
import wfportal_rivenscan as rscan
from wfp.api.ocr import need_ocr, run_ocr
from wfp.api.sim import sim_dispo_rows
from wfp.api.store import ApiError, Store, file_stamp
from wfp.core.const import OCR_CACHE_DIR, OCR_DEFAULT_LANGS, RIVEN_WORDS_FILE
from wfp.core.errors import error_text
from wfp.core.i18n import txt
from wfp.core.mastery import mastery_items
from wfp.store import appdata, build_images, userdata


def analyze_build_image(store: Store, image_name: str, data: bytes | None) -> dict:
    """保存済みの画像(image_name)か、送られてきた画像(data)を解析する。
    保存済みの画像のファイルが無いときはエラーにせず {"missing": True} を返す(画面はその画像を飛ばす)"""
    need_ocr(store)
    names = store.names()
    if not names.mods:
        raise ApiError(txt("err.mods.nodata"), 409)
    if image_name:
        p = build_images.build_image_path(store.d, image_name)
        if p is None:
            return {"missing": True}
        data = p.read_bytes()
    if not data or not build_images.image_ext(data):
        raise ApiError(txt("err.image.format"), 415)
    raw = run_ocr(store, data, cache_dir=store.d / OCR_CACHE_DIR)
    matcher = store.derived("@matcher", (names,), lambda: ocr.build_matcher(names))
    result = ocr.analyze(raw, names, matcher)
    result["has_items"] = bool(names.items)
    return result


def _start_png(data: bytes) -> tuple[threading.Thread | None, dict]:
    """PNG なら展開を別のスレッドで始める(文字認識を待つあいだに並べて行う)。展開できなければ holder は空のまま"""
    holder: dict = {}
    if build_images.image_ext(data) != "png":
        return None, holder

    def decode() -> None:
        try:
            holder["png"] = msscan.read_png(data)
        except ValueError:
            pass  # 読めない PNG(16 ビット・インターレース等)は明るさを判定しない
    worker = threading.Thread(target=decode, daemon=True)
    worker.start()
    return worker, holder


def scan_mods(store: Store, data: bytes) -> dict:
    """ゲームの MOD 一覧画面(の画像)から MOD 名を読み取る。所持チェックを付けるかは画面側で決める。
    lit = 名前の文字が明るい(取得済み)か(PNG でなければ None)・confirmed = 利用者が所持と確定済み(読み取りで飛ばす)"""
    need_ocr(store)
    names = store.names()
    if not names.mods:
        raise ApiError(txt("err.mods.nodata"), 409)
    if not data or not build_images.image_ext(data):
        raise ApiError(txt("err.image.format"), 415)
    worker, decoded = _start_png(data)
    try:
        # 何度も読むので、英語だけ・拡大は控えめにして速さを優先する。結果は保存しない
        raw = run_ocr(store, data, cache_dir=None, langs="en-US", scale=1.5, speed="fast")
    finally:
        if worker:
            worker.join()
    matcher = store.derived("@modmatcher", (names,), lambda: ocr.NameMatcher([("mod", m["en"], m) for m in names.mods]))
    result = ocr.analyze(raw, names, matcher)
    marks = ocr.scan_marks(result["mods"], decoded.get("png"))
    owned, confirmed = userdata.load_owned(store.d), userdata.load_confirmed(store.d)
    conclave = {m["en"].lower() for m in names.mods if m.get("conclave")}
    found, seen = [], set()
    for m in marks:
        k = m["en"].lower()
        if m["kind"] == "mod" and k not in seen:
            seen.add(k)
            found.append({"en": m["en"], "ja": m["ja"], "score": m["score"], "read": m["read"], "lit": m["lit"],
                          "owned": k in owned, "confirmed": k in owned and k in confirmed, "conclave": k in conclave})
    return {"found": found, "lines": len(result["lines"])}


def scan_mastery(store: Store, data: bytes) -> dict:
    """ゲームの「プロフィール → エクストラ」の装備一覧(の画像)からマスター済みを読み取る。印を付けるかは画面側で決める
    (付けるときは POST /api/mastery)。ここは何も書き込まない"""
    need_ocr(store)
    names = store.names()
    if not names.mastery:
        raise ApiError(txt("err.mastery.nodata"), 409)
    if not data or build_images.image_ext(data) != "png":
        raise ApiError(txt("err.msscan.png"), 415)
    # PNG の展開(大きい画像で1〜2秒)は、文字認識(別のプロセス)を待つあいだに並べて行う
    decoded: dict = {}

    def decode() -> None:
        try:
            decoded["png"] = msscan.read_png(data)
        except ValueError as err:
            decoded["error"] = err
    worker = threading.Thread(target=decode, daemon=True)
    worker.start()
    try:
        # 日本語の小さい文字(ランク表記)を読むので、拡大は既定のまま。結果は保存しない
        raw = run_ocr(store, data, cache_dir=None, langs=OCR_DEFAULT_LANGS)
    finally:
        worker.join()
    if "error" in decoded:
        raise ApiError(error_text(decoded["error"]), 415)
    index = store.derived("@msindex", (names,), lambda: msscan.build_index(mastery_items(names)))
    return msscan.analyze_mastery(raw, decoded["png"], index, userdata.load_mastered(store.d))


def riven_words(store: Store) -> rscan.WordTable:
    """効果名の辞書(同梱の data/riven/stat_words.json。直せば読み直す)。読めなければ 500(覚えない)"""
    def build() -> rscan.WordTable:
        table = rscan.WordTable(appdata.read_riven_words(), wb.RIVEN_STAT_INDEX)
        if not table.words:
            raise ApiError(txt("err.sim.scan.words"), 500)
        return table
    return store.derived("@rivenwords", file_stamp(appdata.riven_dir() / RIVEN_WORDS_FILE), build)


def scan_riven(store: Store, data: bytes) -> dict:
    """Riven の画像から武器・ランク(推定)・効果の値を読む。グレードは画面が直したあとに /api/builder/riven/grade で出す"""
    need_ocr(store)
    if not data or build_images.image_ext(data) not in ("png", "jpg"):
        raise ApiError(txt("err.sim.scan.image"), 415)
    table = riven_words(store)
    raw = run_ocr(store, data, cache_dir=None, langs=OCR_DEFAULT_LANGS)
    builder = store.builder()
    res = rscan.parse_riven(raw, table, builder["weapons"] if builder else [])
    group = None
    if res["weapon"] and builder:
        w = next((x for x in builder["weapons"] if x["en"] == res["weapon"]["en"] and x.get("cat") == res["weapon"]["cat"]), None)
        group = wb.riven_group(wb.weapon_riven_type(w, sim_dispo_rows(store))) if w else None
    return {**res, "group": group}


# (メソッド, パス) -> 処理。c はリクエスト(wfp/api/router.py の Request)
ROUTES = {
    ("POST", "/api/mods/scan"): lambda c: scan_mods(c.store, c.image()),
    ("POST", "/api/mastery/scan"): lambda c: scan_mastery(c.store, c.image()),
    ("POST", "/api/build-analyze"): lambda c: analyze_build_image(
        c.store, c.q.get("image", ""), None if c.q.get("image", "") else c.image()),
    ("POST", "/api/builder/riven/scan"): lambda c: scan_riven(c.store, c.image()),
}
