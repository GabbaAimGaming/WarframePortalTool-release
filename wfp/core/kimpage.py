"""KIM 会話チェッカーの画面に渡す形を作る(索引と会話の節は core/kimdata、道をたどるのは core/kimroute)。

- 終えていないクエストの先のキャラ・会話は渡さない(区分 KIM_PACKS の要るクエスト)。フラグの行き先に混ざるときは数だけ渡す
- 「効く」フラグ = ほかの会話が調べるもの。同じ好感度で、効くものの変わり方が同じパターンは same を同じ番号にする(画面でまとめる)
"""
from __future__ import annotations

import re

from wfp.core import kimlog, kimroute
from wfp.core.const import (
    KIM_CHAR_PACKS, KIM_CONVO_PACKS, KIM_COUNTER_RANGE, KIM_KNOWN_MAX, KIM_NAME_WORDS, KIM_PACKS, KIM_PICK_MAX, KIM_SIGNED_COUNTERS,
)
from wfp.core.errors import TextError
from wfp.core.i18n import txt
from wfp.core.kimdata import own_flags

_CONVO_NUM = re.compile(r"Convo(\d+)$")
_BIRTHDAY = re.compile(r"^(.+)Birthday")
_CHANGES = ("set", "reset", "add")  # 索引のうち、値を変える使い方


class KimLocked(TextError):
    """クエストを終えていないので見せない会話・無い会話(どちらかは区別しない)"""


def pack_open(pack: str, done: set[str]) -> bool:
    """その区分を見せてよいか(done は完了にしたクエスト)"""
    quest = KIM_PACKS[pack]
    return quest is None or quest in done


def char_open(char: str, done: set[str]) -> bool:
    """そのキャラを見せてよいか"""
    return pack_open(KIM_CHAR_PACKS.get(char, "Hex"), done)


def convo_pack(convo: dict) -> str:
    """会話の区分(会話ごとの指定が無ければキャラの区分)"""
    return KIM_CONVO_PACKS.get(convo["id"]) or KIM_CHAR_PACKS.get(convo["char"], "Hex")


def convo_open(convo: dict, done: set[str]) -> bool:
    """その会話を見せてよいか"""
    return pack_open(convo_pack(convo), done)


def _outside(row: dict) -> bool:
    """会話の外で決まるか(変える会話がどこにも無いカウンターも)"""
    return bool(row.get("outside")) or not any(row.get(use) for use in _CHANGES)


def _links(index: dict) -> dict[str, tuple[int, int]]:
    """会話の id -> (前提のフラグの数, あとの会話に効くフラグの数)"""
    before: dict[str, set] = {}
    after: dict[str, set] = {}
    for name, row in _table(index).items():
        for convo_id in row.get("check", ()):
            if _makers(row, convo_id) or _outside(row):
                before.setdefault(convo_id, set()).add(name)
        for convo_id in {cid for use in _CHANGES for cid in row.get(use, ())}:
            if _later(row, convo_id):
                after.setdefault(convo_id, set()).add(name)
    return {convo["id"]: (len(before.get(convo["id"], ())), len(after.get(convo["id"], ()))) for convo in index["convos"]}


def _table(index: dict) -> dict[str, dict]:
    """フラグとカウンターの索引を1つに(名前は重ならない)"""
    return {**index["flags"], **index["counters"]}


def _makers(row: dict, convo_id: str) -> list[str]:
    """そのフラグ・カウンターを変える、ほかの会話"""
    return [cid for cid in dict.fromkeys(cid for use in _CHANGES for cid in row.get(use, ())) if cid != convo_id]


def _later(row: dict, convo_id: str) -> list[str]:
    """そのフラグ・カウンターを調べる、ほかの会話"""
    return [cid for cid in row.get("check", ()) if cid != convo_id]


def _name_parts(convo: dict) -> dict:
    """会話の呼び名の材料。num は「会話 N」の番号、who は1つのチャットに2人いるときの誕生日の人、name は番号の無い会話の名前"""
    num, birthday = _CONVO_NUM.search(convo["id"]), _BIRTHDAY.match(convo["id"])
    who = birthday.group(1) if birthday and birthday.group(1) != convo["char"] else None
    name = convo["id"][len(convo["char"]):] if convo["id"].startswith(convo["char"]) else convo["id"]
    return {"num": int(num.group(1)) if num else None, "who": who, "name": name or convo["id"]}


def _pack_chars(index: dict, pack: str, links: dict, marks: dict[str, dict]) -> list[dict]:
    """区分のキャラごとの会話: [{key, ranks, chem: 会話でもらった好感度の合計, convos}]。ranks[N-1] がランク N の会話が開く条件"""
    chars = []
    for char, meta in index["chars"].items():
        rows = [convo for convo in index["convos"] if convo["char"] == char and convo_pack(convo) == pack]
        if rows:
            chars.append({"key": char, "ranks": meta["ranks"], "chem": sum(marks[convo["id"]]["chem"] for convo in rows if convo["id"] in marks), "convos": [
                {**{key: convo[key] for key in ("id", "group", "rank", "optional", "max", "patterns", "capped")}, **_name_parts(convo),
                 "before": links[convo["id"]][0], "after": links[convo["id"]][1], "record": marks.get(convo["id"])} for convo in rows]})
    return chars


def list_view(index: dict, done: set[str], marks: dict[str, dict] | None = None) -> dict:
    """会話の一覧: {game, limit(カウンターの値の範囲), packs: [{key, chars}]}。見せてよい区分だけ。
    marks は 会話の id -> 記録の印 {chem, odd, review}(record_marks)"""
    links = _links(index)
    return {"game": index["game"], "limit": KIM_COUNTER_RANGE,
            "packs": [{"key": pack, "chars": _pack_chars(index, pack, links, marks or {})} for pack in KIM_PACKS if pack_open(pack, done)]}


def asked_names(index: dict) -> dict[str, list[str]]:
    """会話の id -> その会話が調べるフラグ・カウンター"""
    names: dict[str, list[str]] = {}
    for name, row in _table(index).items():
        for convo_id in row.get("check", ()):
            names.setdefault(convo_id, []).append(name)
    return names


def record_marks(index: dict, log: list[dict], fits_now) -> dict[str, dict]:
    """記録ごとの印。review = 前の記録が変わって、記録した結果が今の前提では通れない(要確認)。
    見るのは、記録したときに分かっていた値と、前の記録が変えた値だけ(「まだ誰も変えていないはず」という見込みは使わない。
    過去の会話を順番どおりでなく入れても、要確認だらけにしないため)。記録したときと同じなら調べない。違うときだけ fits_now(会話, 記録, 前提) で確かめる(odd は確かめようが無いので要確認にする)"""
    convos, asked, state, marks = {convo["id"]: convo for convo in index["convos"]}, asked_names(index), {}, {}
    for row in log:
        convo = convos.get(row["id"])
        if convo is None:
            continue
        known = kimlog.known_before(index, convo, asked.get(row["id"], ()), log, state)
        known = {name: val for name, val in known.items() if name in row["seen"] or name in state}
        review = known != row["seen"] and (row["odd"] or not fits_now(convo, row, known))
        marks[row["id"]] = {"chem": row["chem"], "odd": row["odd"], "review": review}
        state = kimlog.replay([{"effects": state}, row])
    return marks


def pack_ids(index: dict, pack, done: set[str]) -> set[str]:
    """区分の会話の id(会話クリアの対象)。無い・まだ見せない区分なら KimLocked"""
    if not isinstance(pack, str) or pack not in KIM_PACKS or not pack_open(pack, done):
        raise KimLocked(txt("err.kim.pack"))
    return {convo["id"] for convo in index["convos"] if convo_pack(convo) == pack}


def find_convo(index: dict, convo_id, done: set[str]) -> dict:
    """見せてよい会話を id で探す。無い・まだ見せないなら KimLocked"""
    for convo in index["convos"]:
        if convo["id"] == convo_id and convo_open(convo, done):
            return convo
    raise KimLocked(txt("err.kim.convo"))


def _asked(nodes: list[dict], start: int) -> dict[str, str]:
    """会話が調べる名前 -> flag / counter"""
    names = {}
    for num in kimroute.reachable(nodes, start):
        kind = "counter" if "counter" in nodes[num] else "flag"
        names.update({name: kind for name in kimroute.asked(nodes[num])})
    return dict(sorted(names.items()))


def clean_known(raw, kinds: dict[str, str]) -> dict:
    """画面から来た「分かっている値」の検査: この会話が調べる名前だけ・フラグは真偽値・カウンターは範囲の中の整数。違えば TextError"""
    if raw is None:
        return {}
    if not isinstance(raw, dict) or len(raw) > KIM_KNOWN_MAX:
        raise TextError(txt("err.kim.known"))
    for name, val in raw.items():
        kind = kinds.get(name)
        good = isinstance(val, bool) if kind == "flag" else (
            kind == "counter" and type(val) is int and abs(val) <= KIM_COUNTER_RANGE)
        if not good:
            raise TextError(txt("err.kim.known"))
    return dict(raw)


def clean_picks(raw) -> list[int]:
    """画面から来た選択(選択肢の節の番号の並び)の検査"""
    if raw is None:
        return []
    if not isinstance(raw, list) or len(raw) > KIM_PICK_MAX or any(type(num) is not int for num in raw):
        raise TextError(txt("err.kim.picks"))
    return raw


def _shown(index: dict, done: set[str]) -> set[str]:
    """見せてよい会話の id"""
    return {convo["id"] for convo in index["convos"] if convo_open(convo, done)}


def _refs(ids: list[str], shown: set[str]) -> dict:
    """会話の id の並び -> {ids: 見せてよいもの(shown), hidden: まだ見せないものの数}"""
    ids_open = [cid for cid in ids if cid in shown]
    return {"ids": ids_open, "hidden": len(ids) - len(ids_open)}


def _names_locked(name: str, done: set[str]) -> bool:
    """フラグの名前に、まだ見せないキャラの名前が入っているか"""
    return any(word in name for char in KIM_CHAR_PACKS if not char_open(char, done) for word in KIM_NAME_WORDS.get(char, (char,)))


def _secrets(names, convo: dict, index: dict, done: set[str]) -> list[str]:
    """名前を伏せるフラグ・カウンター: 変えるほかの会話が、どれもまだ見せないものと、名前に先のキャラが入っているもの"""
    table, shown = _table(index), _shown(index, done)
    refs = {name: _refs(_makers(table.get(name, {}), convo["id"]), shown) for name in names}
    return [name for name, ref in refs.items() if ref["hidden"] and not ref["ids"] or _names_locked(name, done)]


def _before_rows(convo: dict, kinds: dict[str, str], index: dict, done: set[str]) -> list[dict]:
    """前提のフラグ・カウンター(ほかの会話か、会話の外で決まるもの): 名前・種類・変える会話・outside"""
    table, shown, rows = _table(index), _shown(index, done), []
    for name, kind in kinds.items():
        row = table.get(name, {})
        makers = _makers(row, convo["id"])
        if makers or _outside(row):
            rows.append({"name": name, "kind": kind, "outside": _outside(row), **_refs(makers, shown)})
    return rows


def _need(name: str, val, effects: dict):
    """道の条件を画面用に: 真偽値はそのまま、カウンターの範囲は端(それ以上・以下)を None にする。何でもよければ None"""
    if isinstance(val, bool):
        return val
    add, floor = effects.get(name, 0), -KIM_COUNTER_RANGE if name in KIM_SIGNED_COUNTERS else 0
    low = None if val[0] + min(0, add) <= floor else val[0]
    high = None if val[1] + max(0, add) >= KIM_COUNTER_RANGE else val[1]
    return None if low is None and high is None else [low, high]


def _mark_same(patterns: list[dict], strong: set[str]) -> None:
    """好感度と、効くもの(strong)の変わり方が同じパターンに同じ番号 same を付ける(先頭が代表 = 選ぶ回数がいちばん少ない)"""
    groups: dict[tuple, int] = {}
    for row in patterns:
        key = (row["chem"], tuple(item for item in sorted(row["effects"].items()) if item[0] in strong))
        row["same"] = groups.setdefault(key, len(groups))


def _shown_nodes(nodes: list[dict], nums: set[int]) -> dict[int, dict]:
    """画面に出す節(文・好感度・フラグの変化・別の会話への影響)だけ"""
    return {num: nodes[num] for num in sorted(nums) if nodes[num]["kind"] in ("say", "pick", "chem", "set", "reset", "count", "gift")}


def _known(index: dict, convo: dict, kinds: dict[str, str], raw_known, log: list[dict], fresh: bool) -> dict:
    """前提の値: 画面から来ていればそれ、来ていなければ(None)記録から分かるもの(fresh は kimlog.known_before)"""
    if raw_known is not None:
        return clean_known(raw_known, kinds)
    return kimlog.known_before(index, convo, kinds, log, fresh=fresh)


def _record_view(index: dict, convo: dict, base: dict, log: list[dict]) -> dict:
    """記録の欄: record(記録。無ければ None)・can(編集で直せるもの)・chems(もらえる好感度の候補)"""
    row = kimlog.find_record(log, convo["id"])
    return {"record": row and {key: row[key] for key in ("chem", "effects", "odd")}, "can": kimlog.can_change(index, convo["id"]),
            "chems": sorted(result_chems(base) | ({row["chem"]} if row else set()), reverse=True)}


def result_chems(found: dict) -> set[int]:
    """もらいうる好感度(found は kimlog.outcomes)"""
    return {row["chem"] for row in found["patterns"]}


def convo_view(index: dict, nodes: list[dict], convo: dict, raw_known, done: set[str], log: list[dict] = (),
               base: dict | None = None, fresh: bool = False) -> dict:
    """会話の中: 前提・パターンの一覧(代表の道 trail つき)・変わるフラグの行き先・出てくる節・記録。known は使った前提の値。
    base はどの前提もありうるとしたパターン(kimlog.outcomes。覚えてあれば渡す。書き換えない)"""
    log, kinds = list(log), _asked(nodes, convo["start"])
    given = _known(index, convo, kinds, raw_known, log, fresh)
    known, table = {**own_flags(convo["id"], index["flags"]), **given}, _table(index)
    base = base or kimlog.outcomes(nodes, convo, index)
    found = kimroute.find_patterns(nodes, convo["start"], known) if given else {**base, "patterns": [dict(row) for row in base["patterns"]]}
    unsure = {name: False for name, kind in kinds.items() if kind == "flag"}  # 道が前提にしていないフラグは、立っていないとしてたどる
    shown = _shown(index, done)
    before = _before_rows(convo, kinds, index, done)
    names = {name for row in found["patterns"] for name in row["effects"]}
    later = {name: _later(table.get(name, {}), convo["id"]) for name in sorted(names)}
    _mark_same(found["patterns"], {name for name, ids in later.items() if ids})
    asked_before, used = {row["name"] for row in before}, set()
    for row in found["patterns"]:
        row["trail"] = kimroute.walk(nodes, convo["start"], row["picks"], {**unsure, **known, **row["needs"]})["trail"]
        row["needs"] = {name: need for name, val in row["needs"].items()
                        if name in asked_before and (need := _need(name, val, row["effects"])) is not None}
        used.update(row["trail"])
    extra = _record_view(index, convo, base, log)
    return {"id": convo["id"], "before": before, "known": {row["name"]: given[row["name"]] for row in before if row["name"] in given},
            **extra, "secret": _secrets(names | set(kinds) | set(extra["can"]), convo, index, done), "later": {name: _refs(ids, shown) for name, ids in later.items()},
            "nodes": _shown_nodes(nodes, used), **found}


def step_view(index: dict, nodes: list[dict], convo: dict, raw_known, raw_picks, done: set[str]) -> dict:
    """1手ずつたどる表示: kimroute.walk の結果に、出てくる節と、聞く値の種類 ask_kind を付ける"""
    kinds = _asked(nodes, convo["start"])
    known = {**own_flags(convo["id"], index["flags"]), **clean_known(raw_known, kinds)}
    got = kimroute.walk(nodes, convo["start"], clean_picks(raw_picks), known)
    nums = set(got["trail"]) | {row["node"] for row in got.get("options", ())}
    names = set(kinds) | {nodes[num]["flag"] for num in nums if "flag" in nodes[num]}
    if got.get("end"):
        got["effects"] = kimroute.trail_effects(nodes, got["trail"])
    return {**got, "secret": _secrets(names, convo, index, done), "ask_kind": kinds.get(got.get("ask")), "nodes": _shown_nodes(nodes, nums)}


def _flag_row(name: str, kind: str, row: dict, chars: dict[str, str], shown: set[str], done: set[str], state: dict) -> dict | None:
    """フラグの一覧の1行。見せてよい会話がどれもかかわらない・名前を伏せるもの(_secrets と同じ決め方)なら None。
    later = ほかの会話で効くか・cross = 2つ以上のチャットにまたがるか・chars = かかわる(見せてよい)キャラ・now = 記録から分かる今の値(無ければ None)"""
    makers = list(dict.fromkeys(cid for use in _CHANGES for cid in row.get(use, ())))
    checks = row.get("check", [])
    used = dict.fromkeys(makers + checks)
    open_ids = [cid for cid in used if cid in shown]
    if not open_ids or _names_locked(name, done) or (makers and not any(cid in shown for cid in makers)):
        return None
    return {"name": name, "kind": kind, "outside": _outside(row), "checked": bool(checks), "now": state.get(name),
            "later": any(_later(row, cid) for cid in makers), "cross": len({chars[cid] for cid in used}) > 1,
            "chars": list(dict.fromkeys(chars[cid] for cid in open_ids)),
            "uses": {use: _refs(row[use], shown) for use in (*_CHANGES, "check") if row.get(use)}}


def flags_view(index: dict, done: set[str], log: list[dict] = ()) -> dict:
    """フラグとカウンターの一覧: 立てる・下ろす・足す・調べる会話(名前の順。見せてよい会話だけ)"""
    chars, shown = {convo["id"]: convo["char"] for convo in index["convos"]}, _shown(index, done)
    state = kimlog.replay(log)
    rows = [_flag_row(name, kind, row, chars, shown, done, state) for kind in ("flag", "counter") for name, row in index[kind + "s"].items()]
    return {"flags": sorted((row for row in rows if row), key=lambda row: row["name"].lower())}
