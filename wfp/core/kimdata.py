"""KIM の会話: 取得したデータ(fetch/kim)から、要る項目だけの会話の節・会話の一覧・フラグの索引を作る。

1つの会話は「始まりの節」から next などの番号をたどる図。節の形(kind ごとに要る項目だけ):
  say 相手の文 / pick 自分の選択肢     text {"ja", "en"}・who(グループの発言者)・next
  chem 好感度                          add・next
  set・reset フラグを立てる・下ろす     flag・next
  count カウンターを足す               counter・add・next
  check フラグを調べる                 flag・yes・no(ゲームのスクリプトで決まる条件は印 script)
  cases 上から順に調べる               cases [{all: [フラグ] | rule: 式, next}]・counter(カウンターのとき)。最後は条件なし = それ以外
  link ほかの会話が始まる / gift ほかのキャラの好感度    chars・convo / add・next
  step 何もしない / end 終わり          next / then(次に始まる会話)
"""
from __future__ import annotations

import re
from typing import Callable

from wfp.core import kimroute
from wfp.core.const import KIM_CHARS, KIM_COMMIT, KIM_FORMAT, KIM_GAME_VERSION, KIM_LANGS
from wfp.core.errors import TextFailure
from wfp.core.i18n import txt

_STEMS = {stem: char for char, stem in KIM_CHARS.items()}
_RANK = re.compile(r"Rank(\d+)Convo(\d+)$")
_NUMBER = re.compile(r"\d+")


def _bad(what: str) -> TextFailure:
    """データの形が違うときのエラー"""
    return TextFailure(txt("err.kim.shape", what=what))


def _text(key: str, texts: dict) -> dict[str, str]:
    """文字のキー -> {言語: 文}。無い言語は英語、それも無ければキーの最後"""
    spare = texts["en"].get(key) or key.rsplit("/", 1)[-1]
    return {lang: texts[lang].get(key) or spare for lang in KIM_LANGS}


def _char_of(path: str) -> str | None:
    """会話のファイルの内部パス -> キャラのキー(使わないファイルは None)"""
    return _STEMS.get(path.rsplit("/", 1)[-1].split("Dialogue_rom")[0])


def _say_node(raw: dict, kind: str, texts: dict) -> dict:
    """文のある節(相手の文・選択肢)"""
    node = {"kind": kind, "text": _text(raw.get("LocTag") or "", texts)}
    if raw.get("Speaker"):
        node["who"] = _text(raw["Speaker"], texts)["en"]  # KIM のユーザー名。どの言語も同じ
    return node


def _count_node(raw: dict) -> dict:
    """カウンターを足す節。Content は「名前 数」(例: Thermostat -1)"""
    name, _, add = raw["Content"].partition(" ")
    return {"kind": "count", "counter": name, "add": int(add)}


def _script_flag(raw: dict) -> str:
    """ゲームのスクリプトで決まる条件の名前。Content があればそれ、無ければ関数と引数から作る(値は利用者に聞く)"""
    if raw.get("Content"):
        return raw["Content"]
    script = raw["Script"]
    args = [str(val).rsplit("/", 1)[-1].replace("Dialogue_rom.dialogue", "") for key, val in script.items() if key in _SCRIPT_ARGS and val]
    return f"{script['Function']}({', '.join(args)})"


_SCRIPT_ARGS = ("_syndicate", "_syndicateRank", "_dialogueType", "_rank", "_count", "_storyCount", "_nodeIntro")


def _check_node(raw: dict, script: bool) -> dict:
    """フラグ1つを調べる節。Content の無い CheckBoolean(取得元に1つある)は名前の分からない条件にする"""
    flag = _script_flag(raw) if script else raw.get("Content") or f"?{raw['Id']}"
    node = {"kind": "check", "flag": flag, "yes": raw.get("TrueNodes") or [], "no": raw.get("FalseNodes") or []}
    if script or not raw.get("Content"):
        node["script"] = True
    return node


def _cases_node(raw: dict, counter: bool) -> dict:
    """上から順に調べる節。フラグは「A, B」= 両方。最後の false は「それ以外」"""
    cases = []
    for out in raw["Outputs"]:
        rule, case = out["Expression"].strip(), {"next": out.get("Outgoing") or []}
        if rule != "false":
            case["rule" if counter else "all"] = rule if counter else [flag.strip() for flag in rule.split(",")]
        cases.append(case)
    node = {"kind": "cases", "cases": cases}
    if counter:
        node["counter"] = raw["CounterName"]
    return node


def _special_node(raw: dict) -> dict:
    """会話の外に効く節: ほかの会話が始まる(link)・ほかのキャラの好感度(gift)。どちらでもなければ step"""
    infos = raw.get("OtherDialogueInfos") or []
    gifts = [info for info in infos if info.get("Value")]
    if gifts:
        return {"kind": "gift", "chars": [_char_of(info["Dialogue"]) for info in gifts], "add": gifts[0]["Value"]}
    if infos and infos[0].get("Tag"):
        return {"kind": "link", "chars": [_char_of(infos[0]["Dialogue"])], "convo": infos[0]["Tag"]}
    return {"kind": "step"}


# 取得元の節の種類 -> 節を作る処理(raw, texts)
_MAKERS: dict[str, Callable[[dict, dict], dict]] = {
    "Start": lambda raw, texts: {"kind": "step"},
    "": lambda raw, texts: _say_node(raw, "say", texts),
    "PlayerChoice": lambda raw, texts: _say_node(raw, "pick", texts),
    "End": lambda raw, texts: {"kind": "end", **({"then": raw["Content"]} if raw.get("Content") else {})},
    "Chemistry": lambda raw, texts: {"kind": "chem", "add": raw.get("ChemistryDelta", 0)},
    "SetBoolean": lambda raw, texts: {"kind": "set", "flag": raw["Content"]},
    "ResetBoolean": lambda raw, texts: {"kind": "reset", "flag": raw["Content"]},
    "IncCounter": lambda raw, texts: _count_node(raw),
    "CheckBoolean": lambda raw, texts: _check_node(raw, False),
    "CheckBooleanScript": lambda raw, texts: _check_node(raw, True),
    "CheckMultiBoolean": lambda raw, texts: _cases_node(raw, False),
    "CheckCounter": lambda raw, texts: _cases_node(raw, True),
    "SpecialCompletion": lambda raw, texts: _special_node(raw),
    "Script": lambda raw, texts: {"kind": "step"},
}


def _node(raw: dict, texts: dict) -> dict:
    """取得元の節1つを使う形にする。知らない種類は止める(黙って飛ばすと道がずれるため)"""
    name = raw["type"].rsplit("/", 1)[-1].replace("DialogueNode", "")
    if name not in _MAKERS:
        raise _bad(name)
    node = _MAKERS[name](raw, texts)
    if node["kind"] not in ("check", "cases"):
        node["next"] = raw.get("Outgoing") or []
    return node


def _nodes(char: str, raws, texts: dict) -> list[dict]:
    """1キャラ分の節。番号 = 並び順で、行き先が全部あることを確かめる"""
    try:
        nodes = [_node(raw, texts) for raw in raws]
        fine = all(raw["Id"] == pos for pos, raw in enumerate(raws))
    except (KeyError, TypeError, ValueError, AttributeError) as e:
        raise _bad(f"{char}: {e!r}") from e
    if not fine or any(not 0 <= to < len(nodes) for node in nodes for to in kimroute.next_ids(node)):
        raise _bad(char)
    return nodes


def _group(name: str) -> tuple[str, int | None]:
    """会話の名前 -> (分類, ランク)。分類は rank / birthday / story / other。グループチャットの RankUpToN もランクにする"""
    hit = _RANK.search(name) or re.search(r"RankUpTo(\d+)$", name)
    if hit:
        return "rank", int(hit.group(1))
    for word in ("Birthday", "Story"):
        if word in name:
            return word.lower(), None
    return "other", None


def _order(name: str) -> list:
    """会話の名前の並べ替え(数字は数として)"""
    return [int(part) if part.isdigit() else part for part in re.split(r"(\d+)", name)]


def _convos(char: str, raws: list[dict]) -> list[dict]:
    """1キャラ分の会話の一覧(好感度とパターンの数は、フラグの索引ができてから _count_patterns が入れる)"""
    rows = []
    for raw in sorted((raw for raw in raws if raw["type"].endswith("/StartDialogueNode")), key=lambda raw: _order(raw["Content"])):
        group, rank = _group(raw["Content"])
        rows.append({
            "id": raw["Content"], "char": char, "start": raw["Id"], "group": group, "rank": rank, "optional": bool(raw.get("IsOptional")),
        })
    return rows


def own_flags(convo_id: str, flags: dict) -> dict[str, bool]:
    """その会話の中でしか立たないフラグ -> False(会話の始まりでは必ず立っていないので、分かっている値としてたどる)"""
    return {name: False for name, row in flags.items() if row.get("set") == [convo_id] and convo_id in row.get("check", ())}


def _count_patterns(convos: list[dict], docs: dict[str, dict], flags: dict) -> None:
    """会話ごとに max・min(ほかの会話の条件はどれも通れるとしたときの好感度)と patterns(パターンの数。capped なら打ち切り)を入れる"""
    for convo in convos:
        found = kimroute.find_patterns(docs[convo["char"]]["nodes"], convo["start"], own_flags(convo["id"], flags))
        convo.update(max=found["max"], min=found["min"], patterns=len(found["patterns"]), capped=found["capped"])


def _ranks(meta: dict) -> list[dict]:
    """ランクごとの条件(必要な好感度と、終えた会話の数)"""
    return [{"chem": rank.get("RequiredChemistry", 0), "convos": rank.get("RequiredMinimumDialogues", 0)} for rank in meta.get("Ranks") or []]


def flag_index(convos: list[dict], docs: dict[str, dict]) -> tuple[dict, dict]:
    """(フラグ, カウンター) の索引: 名前 -> {set・reset・check(カウンターは add・check): [会話の id]}。
    outside は、調べるのに立てる会話が無い(ゲームのスクリプトなど会話の外で決まる・取得元の綴り違い)フラグの印"""
    flags: dict[str, dict] = {}
    counters: dict[str, dict] = {}
    for convo in convos:
        nodes = docs[convo["char"]]["nodes"]
        for num in kimroute.reachable(nodes, convo["start"]):
            for table, name, use in _uses(nodes[num]):
                row = (flags if table == "flag" else counters).setdefault(name, {})
                ids = row.setdefault(use, [])
                if convo["id"] not in ids:
                    ids.append(convo["id"])
    for row in flags.values():
        if "check" in row and "set" not in row:
            row["outside"] = True
    return dict(sorted(flags.items())), dict(sorted(counters.items()))


def _uses(node: dict) -> list[tuple[str, str, str]]:
    """節が触るフラグ・カウンター: (flag / counter, 名前, 使い方)"""
    kind = node["kind"]
    if kind in ("set", "reset", "check"):
        return [("flag", node["flag"], kind)]
    if kind == "count":
        return [("counter", node["counter"], "add")]
    if kind == "cases" and "counter" in node:
        return [("counter", node["counter"], "check")]
    if kind == "cases":
        return [("flag", flag, "check") for case in node["cases"] for flag in case.get("all", ())]
    return []


def build(raw: dict, updated: str) -> tuple[dict, dict[str, dict]]:
    """取得したデータ(fetch/kim の fetch_kim)から (索引, {キャラ: 会話の節}) を作る。形が違えば TextFailure"""
    docs, chars, convos = {}, {}, []
    if not all(isinstance(raw["texts"].get(lang), dict) for lang in KIM_LANGS):
        raise _bad("dicts")
    for char in KIM_CHARS:
        raws, meta = raw["nodes"][char], raw["meta"][char]
        if not isinstance(raws, list) or not isinstance(meta, dict):
            raise _bad(char)
        nodes = _nodes(char, raws, raw["texts"])
        docs[char] = {"commit": KIM_COMMIT, "format": KIM_FORMAT, "nodes": nodes}
        chars[char] = {"pack": meta.get("Pack") or "", "date_rank": meta.get("DateRank"), "ranks": _ranks(meta)}
        convos += _convos(char, raws)
    if len({convo["id"] for convo in convos}) != len(convos):
        raise _bad("id")
    flags, counters = flag_index(convos, docs)
    _count_patterns(convos, docs, flags)
    index = {
        "commit": KIM_COMMIT, "format": KIM_FORMAT, "game": KIM_GAME_VERSION, "updated": updated,
        "chars": chars, "convos": convos, "flags": flags, "counters": counters,
    }
    return index, docs


def is_current(index: dict | None, read_char: Callable[[str], dict | None]) -> bool:
    """手元の KIM の会話が、今のコミット・形の版で全キャラそろっているか(そろっていれば取りに行かない)"""
    def same(doc: dict | None) -> bool:
        return bool(doc) and doc.get("commit") == KIM_COMMIT and doc.get("format") == KIM_FORMAT

    return same(index) and all(same(read_char(char)) for char in KIM_CHARS)
