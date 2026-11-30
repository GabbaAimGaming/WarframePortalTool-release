"""画面向け API: シミュレータ(計算は wfportal_builder)。PC・タブレットで共用。Riven の画像の読み取りは PC 版だけなので wfp/api/scan"""
from __future__ import annotations

import wfportal_builder as wb
from wfp.api.store import Store
from wfp.core.log import collect_log
from wfp.core import simdata
from wfp.core.riven import dispo_table


def sim_dispo_rows(store: Store) -> list[dict]:
    """シミュレータで武器の Riven の種類(ライフル / ショットガン等)を決めるのに使う(`dispo_table` の判定。相場の武器種を優先)"""
    names = store.names()
    return dispo_table(names, store.rivens()) if names.dispo else []


def preset_mod_rows(store: Store) -> dict[str, dict] | None:
    """シミュレータの MOD のプリセットの値に使う mod_stats.json の行(内部パス -> 行)。無ければ None(予備の値になる)"""
    mods = store.mod_stats()
    return mods.by_uids(wb.preset_uids()) if mods else None


def run_update_sim(store: Store) -> dict:
    """シミュレータ用データだけ取り直す。lines は進み具合の行のテキスト指定(collect_log。画面が表示中の言語で出す)"""
    with collect_log() as lines:
        ok = simdata.update_builder_data(store.d)
    return {"ok": ok, "lines": lines}


# (メソッド, パス) -> 処理。c はリクエスト(wfp/api/router.py の Request)
ROUTES = {
    ("GET", "/api/builder/data"): lambda c: wb.api_data(c.store.d, sim_dispo_rows(c.store), preset_mod_rows(c.store)),
    ("POST", "/api/builder/frame"): lambda c: wb.api_frame(c.store.d, c.body()),
    ("POST", "/api/builder/weapon"): lambda c: wb.api_weapon(c.store.d, c.body(), sim_dispo_rows(c.store)),
    ("POST", "/api/builder/riven"): lambda c: wb.api_riven(c.store.d, c.body(), sim_dispo_rows(c.store)),
    ("POST", "/api/builder/riven/grade"): lambda c: wb.api_riven_grade(c.store.d, c.body(), sim_dispo_rows(c.store)),
    ("POST", "/api/builder/update"): lambda c: c.empty_body() or run_update_sim(c.store),
}
