"""KIM の会話の記録(終えた会話)と、記録から計算する今のフラグ・好感度。

記録は終えた順の一覧。1件 = {id, chem: もらった好感度, effects: その会話が変えたもの(フラグ -> 真偽値・カウンター -> 増減),
seen: 記録したときに分かっていた前提の値, odd: データのどのパターンとも合わないか}。
今のフラグはどこにも保存しない。いつも記録を順に重ねて求めるので、1件直しても消しても、その会話のぶんだけが変わる
"""
from __future__ import annotations

from wfp.core import kimroute
from wfp.core.const import KIM_COUNTER_RANGE
from wfp.core.errors import TextError
from wfp.core.i18n import txt
from wfp.core.kimdata import own_flags


def replay(log: list[dict]) -> dict:
    """記録を順に重ねた値: フラグ -> 真偽値(後の会話が優先)・カウンター -> 合計"""
    state: dict = {}
    for row in log:
        for name, val in row["effects"].items():
            state[name] = val if isinstance(val, bool) else state.get(name, 0) + val
    return state


def find_record(log: list[dict], convo_id: str) -> dict | None:
    """その会話の記録(無ければ None)"""
    return next((row for row in log if row["id"] == convo_id), None)


def prior(log: list[dict], convo_id: str) -> list[dict]:
    """その会話より前の記録(記録の無い会話なら全部)"""
    ids = [row["id"] for row in log]
    return log[:ids.index(convo_id)] if convo_id in ids else log


def known_before(index: dict, convo: dict, names, log: list[dict], state: dict | None = None, fresh: bool = False) -> dict:
    """その会話の始まりで分かっている値(names のうち)。記録で値が決まっているフラグはその値。記録の無い会話が変えたかもしれないものは
    「不明」= 入れない(ランクの順に終えるとは限らないので、上のランクの会話も「まだ」とは決めつけない)。
    fresh なら、記録の無い会話はまだ終えていないとみなす。state は prior(log) の replay(あれば)"""
    recorded = {row["id"] for row in log}
    state = replay(prior(log, convo["id"])) if state is None else state
    known = {}
    for name in names:
        counter = name in index["counters"]
        row = index["counters" if counter else "flags"].get(name, {})
        makers = {cid for use in ("set", "reset", "add") for cid in row.get(use, ())}
        outside = row.get("outside") or not makers  # 変える会話が無い(カウンターも)= 会話の外で決まるので、いつも不明
        sure = not outside and (fresh or not makers - recorded - {convo["id"]})
        if name in state and (sure or not counter):
            val = state[name]
            known[name] = val if isinstance(val, bool) else max(-KIM_COUNTER_RANGE, min(KIM_COUNTER_RANGE, val))
        elif name not in state and sure:
            known[name] = 0 if counter else False
    return known


def solid(effects: dict) -> dict:
    """差し引き 0 のカウンターを除いた、変えたもの(比べる・記録するときの形)"""
    return {name: val for name, val in sorted(effects.items()) if isinstance(val, bool) or val}


def outcomes(nodes: list[dict], convo: dict, index: dict, known: dict | None = None) -> dict:
    """その会話のパターン(kimroute.find_patterns の結果)。known は前提の値(無ければ、どの前提もありうるとして)"""
    return kimroute.find_patterns(nodes, convo["start"], {**own_flags(convo["id"], index["flags"]), **(known or {})})


def fits(found: dict, row: dict) -> bool:
    """記録の結果(好感度と変えたもの)が、パターン(outcomes)にあるか。打ち切った一覧なら、あるとみなす"""
    want = (row["chem"], solid(row["effects"]))
    return found["capped"] or any((got["chem"], solid(got["effects"])) == want for got in found["patterns"])


def can_change(index: dict, convo_id: str) -> dict[str, list]:
    """その会話が変えうるもの: フラグ -> 取りうる値 [true / false]・カウンター -> ["add"]"""
    out: dict[str, list] = {}
    for use, val in (("set", True), ("reset", False)):
        for name, row in index["flags"].items():
            if convo_id in row.get(use, ()):
                out.setdefault(name, []).append(val)
    out.update({name: ["add"] for name, row in index["counters"].items() if convo_id in row.get("add", ())})
    return dict(sorted(out.items()))


def clean_result(body: dict, can: dict[str, list], chems: set[int]) -> dict:
    """画面から来た記録の検査: 好感度はその会話でもらえる値・変えたものはその会話が変えうるものだけ。違えば TextError"""
    chem, effects = body.get("chem"), body.get("effects")
    if type(chem) is not int or chem not in chems or not isinstance(effects, dict):
        raise TextError(txt("err.kim.record"))
    for name, val in effects.items():
        allowed = can.get(name, [])
        good = val in allowed if isinstance(val, bool) else type(val) is int and allowed == ["add"] and abs(val) <= KIM_COUNTER_RANGE
        if not good:
            raise TextError(txt("err.kim.record"))
    return {"chem": chem, "effects": solid(effects)}


def put_record(log: list[dict], row: dict) -> None:
    """記録を入れる。前の記録があればその場所で置き換え(終えた順は変えない)、無ければ最後に足す"""
    for pos, old in enumerate(log):
        if old["id"] == row["id"]:
            log[pos] = row
            return
    log.append(row)


def drop_records(log: list[dict], ids: set[str]) -> int:
    """その会話の記録を消して、消した数を返す"""
    kept = [row for row in log if row["id"] not in ids]
    count = len(log) - len(kept)
    log[:] = kept
    return count
