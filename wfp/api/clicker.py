"""画面向け API(PC 版だけ): 隠しページのクリッカーの商品と実績の表(お遊び機能。2026-11-30)

遊んだ記録は画面の localStorage だけ(ここでは扱わない)。タブレット版には出さない(core/const の UI_FEATURES の clicker)
"""
from __future__ import annotations

from wfp.api.store import Store, file_stamp
from wfp.core.clicker import load_clicker
from wfp.core.const import CLICKER_FILE
from wfp.store import appdata


def clicker_table(store: Store) -> dict:
    """data/clicker/clicker.json の商品と実績(ファイルが変わったときだけ読み直す)"""
    path = appdata.clicker_dir() / CLICKER_FILE
    return store.derived("@clicker", file_stamp(path), lambda: load_clicker(appdata.read_clicker()))


ROUTES = {
    ("GET", "/api/clicker"): lambda c: clicker_table(c.store),
}
