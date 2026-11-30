"""版(PC 版・タブレット版)ごとの動きの設定を当てる(apply)。表は core/const の EDITION_SETTINGS(2026-11-30)。

- 当てる先は World State の取得元(core/worldstate の configure)・データ更新でロゴを取るか(core/update の configure)
- 何も当てないときは PC 版の動き。タブレット版は tablet/app.py の boot が起動時に1回呼ぶ
- 時計のずれの求め方など JS に触るものは版の入口が clock で渡す(表に入れない)
"""
from __future__ import annotations

from wfp.core import update, worldstate
from wfp.core.const import EDITION_SETTINGS


def settings_of(name: str) -> dict:
    """版の設定。表に無い版は ValueError(呼び出し側の誤り)"""
    if name not in EDITION_SETTINGS:
        raise ValueError(f"unknown edition: {name}")
    return EDITION_SETTINGS[name]


def apply(name: str, clock=None) -> dict:
    """版の設定を当てて、その設定を返す。clock は World State の時計のずれを求める関数(None は応答の Date から)"""
    conf = settings_of(name)
    worldstate.configure(sources=conf["worldstate_sources"], clock=clock)
    update.configure(logos=conf["logos"])
    return conf
