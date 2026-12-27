"""KIM の会話(非公式の Sainan/warframe-kim-dialogues。オプション)の取得。中身の取り出しは core/kimdata"""
from __future__ import annotations

import json

from wfp.core.const import KIM_CHARS, KIM_GITHUB, KIM_LANGS
from wfp.core.i18n import txt
from wfp.core.log import say
from wfp.fetch import net


def _get(path: str):
    """固定したコミットの JSON を1つ取る"""
    say(txt("log.get", file=path), 1)
    return json.loads(net.http_get(f"{KIM_GITHUB}/{path}", timeout=120).decode("utf-8-sig", "replace"))


def fetch_kim() -> dict[str, dict]:
    """{"nodes": {キャラ: 会話の節の一覧}, "meta": {キャラ: 設定}, "texts": {言語: {文字のキー: 文}}} を返す。
    JSON だけを取る(取得元のスクリプトは使わない)。1つでも取れなければ例外(前回分を残す)"""
    nodes, meta = {}, {}
    for char, stem in KIM_CHARS.items():
        name = f"{stem}Dialogue_rom.dialogue.json"
        nodes[char], meta[char] = _get(f"data/{name}"), _get(f"metadata/{name}")
    return {"nodes": nodes, "meta": meta, "texts": {lang: _get(f"dicts/{lang}.json") for lang in KIM_LANGS}}
