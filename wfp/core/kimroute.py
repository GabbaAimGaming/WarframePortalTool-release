"""KIM の会話の道をたどって「パターン」にまとめる(節の形は core/kimdata)。

パターン = 得られる好感度・変わるフラグ・カウンターの増減が同じ道を1つにまとめたもの。代表の道(節の数がいちばん少ないもの)を1本付ける。
- 値の分からないフラグを調べる所では、立っている・いないの両方へ進み、どちらとみなしたか(needs)を持って進む。同じ会話の中では食い違わせない
- 値の分かっているフラグ(引数 known)があれば、その向きだけに進む
- 先でもう調べない値は忘れる(同じ状態をまとめて、道の数が増えすぎないように)
- 輪(前に戻る選択肢)の中の好感度は1回だけ数える
"""
from __future__ import annotations

import re
from collections import deque
from typing import NamedTuple

from wfp.core.const import KIM_COUNTER_RANGE, KIM_PATTERN_MAX, KIM_SIGNED_COUNTERS, KIM_STATE_MAX

_TERM = re.compile(r"\s*x\s*(>=|<=|==|!=|>|<)\s*(-?\d+)\s*")
_COMPARE = {
    ">=": lambda val, num: val >= num, "<=": lambda val, num: val <= num, "==": lambda val, num: val == num,
    "!=": lambda val, num: val != num, ">": lambda val, num: val > num, "<": lambda val, num: val < num,
}
_SIGNED_VALUES = frozenset(range(-KIM_COUNTER_RANGE, KIM_COUNTER_RANGE + 1))
_PLAIN_VALUES = frozenset(range(KIM_COUNTER_RANGE + 1))


class _State(NamedTuple):
    """たどっている途中の状態。同じなら1つにまとめる"""
    node: int
    chem: int
    facts: frozenset    # 分かっている値 (名前, 真偽値 | カウンターのありうる値)。先で調べるものだけ
    effects: frozenset  # この会話で変わった (名前, 真偽値 | 増減)
    once: frozenset     # 通った輪の中の好感度の節


class _Step(NamedTuple):
    """その状態までの道(前へたどるための控え)"""
    prev: "_State | None"
    pick: "int | None"      # 選んだ選択肢の節
    needs: tuple            # ここでみなした条件 (名前, 真偽値 | カウンターの会話の始まりでの (下限, 上限))


def next_ids(node: dict) -> list[int]:
    """節の行き先の番号(条件の分かれ道は全部)"""
    ids = list(node.get("next", ())) + list(node.get("yes", ())) + list(node.get("no", ()))
    for case in node.get("cases", ()):
        ids += case["next"]
    return ids


def reachable(nodes: list[dict], start: int) -> list[int]:
    """始まりの節から行ける節(始まりを含む。番号順)"""
    seen, todo = {start}, [start]
    while todo:
        for num in next_ids(nodes[todo.pop()]):
            if num not in seen:
                seen.add(num)
                todo.append(num)
    return sorted(seen)


def asked(node: dict) -> set[str]:
    """節が調べるフラグ・カウンター"""
    if node["kind"] == "check":
        return {node["flag"]}
    if node["kind"] == "cases":
        return {node["counter"]} if "counter" in node else {flag for case in node["cases"] for flag in case.get("all", ())}
    return set()


def _live(nodes: list[dict], nums: list[int]) -> dict[int, set[str]]:
    """節ごとの、そこから先で調べるフラグ・カウンター(その前に立てる・下ろすフラグは除く)"""
    live = {num: asked(nodes[num]) for num in nums}
    changed = True
    while changed:
        changed = False
        for num in reversed(nums):
            node, ahead = nodes[num], set()
            for to in next_ids(node):
                ahead |= live[to]
            if node["kind"] in ("set", "reset"):
                ahead.discard(node["flag"])
            if not ahead <= live[num]:
                live[num] |= ahead
                changed = True
    return live


def _looped(nodes: list[dict], nums: list[int]) -> set[int]:
    """輪の中にある好感度の節"""
    return {num for num in nums if nodes[num]["kind"] == "chem"
            and any(num in reachable(nodes, to) for to in next_ids(nodes[num]))}


def all_values(name: str) -> frozenset:
    """カウンターのありうる値の全部(分からないとき)"""
    return _SIGNED_VALUES if name in KIM_SIGNED_COUNTERS else _PLAIN_VALUES


def rule_values(rule: str) -> frozenset:
    """カウンターの式(「x >= 1」「x > 0 && x < 5」)に合う値。読めない式は ValueError"""
    values = _SIGNED_VALUES
    for part in rule.split("&&"):
        hit = _TERM.fullmatch(part)
        if not hit:
            raise ValueError(rule)
        compare, num = _COMPARE[hit.group(1)], int(hit.group(2))
        values = frozenset(val for val in values if compare(val, num))
    return values


def _shift(values: frozenset, add: int) -> frozenset:
    """カウンターのありうる値に add を足す(範囲の端で止める)"""
    return frozenset(max(-KIM_COUNTER_RANGE, min(KIM_COUNTER_RANGE, val + add)) for val in values)


def _check_ways(node: dict, facts: dict) -> list[tuple[list[int], dict, tuple]]:
    """フラグ1つを調べる節の進み方: (行き先, 新しく分かる値, みなした条件)"""
    flag, ways = node["flag"], []
    for value, ids in ((True, node["yes"]), (False, node["no"])):
        if flag not in facts:
            ways.append((ids, {flag: value}, ((flag, value),)))
        elif facts[flag] == value:
            ways.append((ids, {}, ()))
    return ways


def _counter_ways(node: dict, facts: dict) -> list[tuple[list[int], dict, tuple]]:
    """カウンターを上から順に調べる節の進み方。上の条件に合う値は下の条件には来ない"""
    name, ways = node["counter"], []
    left = facts.get(name, all_values(name))
    for case in node["cases"]:
        fits = left & rule_values(case["rule"]) if "rule" in case else left
        if fits:
            ways.append((case["next"], {name: fits}, () if fits == facts.get(name) else ((name, (min(fits), max(fits))),)))
        left -= fits
    return ways


def _deny(group: list[str], facts: dict) -> dict | None:
    """「group が全部立っている」が成り立たないとしたときに分かる値。もう全部立っていれば None(ここへは来ない)"""
    if any(facts.get(flag) is False for flag in group):
        return {}
    unknown = [flag for flag in group if flag not in facts]
    if not unknown:
        return None
    return {unknown[0]: False} if len(unknown) == 1 else {}  # 2つ以上分からないときは、どれが下りているか決められない


def _flag_ways(node: dict, facts: dict) -> list[tuple[list[int], dict, tuple]]:
    """フラグの組を上から順に調べる節の進み方"""
    ways = []
    for pos, case in enumerate(node["cases"]):
        group = case.get("all", [])
        if any(facts.get(flag) is False for flag in group):
            continue
        learned = {flag: True for flag in group if flag not in facts}
        for upper in node["cases"][:pos]:
            denied = _deny(upper.get("all", []), {**facts, **learned})
            if denied is None:
                break
            learned.update(denied)
        else:
            ways.append((case["next"], learned, tuple(sorted(learned.items()))))
    return ways


def _ways(node: dict, facts: dict) -> list[tuple[list[int], dict, tuple]]:
    """節からの進み方: (行き先, 新しく分かる値, みなした条件) の一覧"""
    if node["kind"] == "check":
        return _check_ways(node, facts)
    if node["kind"] == "cases":
        return _counter_ways(node, facts) if "counter" in node else _flag_ways(node, facts)
    return [(node["next"], {}, ())]


def _apply(node: dict, facts: dict, effects: dict) -> None:
    """フラグ・カウンターを変える節の結果を facts と effects に入れる"""
    kind = node["kind"]
    if kind in ("set", "reset"):
        facts[node["flag"]] = effects[node["flag"]] = kind == "set"
    elif kind == "count":
        name = node["counter"]
        facts[name] = _shift(facts.get(name, all_values(name)), node["add"])
        effects[name] = effects.get(name, 0) + node["add"]


def _from_start(name: str, val, effects: dict) -> tuple:
    """みなした条件を会話の始まりの値で言い直す(カウンターは、この会話で足した分を引く)"""
    if isinstance(val, bool):
        return name, val
    add = effects.get(name, 0)
    return name, (val[0] - add, val[1] - add)


class _Walk:
    """1つの会話をたどる入れ物"""

    def __init__(self, nodes: list[dict], start: int, known: dict, chem_only: bool = False, once: frozenset = frozenset()):
        self.nodes, self.start, self.known, self.chem_only, self.once = nodes, start, known, chem_only, once
        nums = reachable(nodes, start)
        self.live, self.looped = _live(nodes, nums), _looped(nodes, nums)

    def first(self) -> _State:
        facts = {name: val if isinstance(val, bool) else frozenset((val,)) for name, val in self.known.items()}
        return _State(self.start, 0, self._facts(facts, self.start), frozenset(), self.once)

    def _facts(self, facts: dict, num: int) -> frozenset:
        """先で調べる値だけを残す(カウンターが何でもありうるなら、分からないのと同じ)"""
        return frozenset((name, val) for name, val in facts.items() if name in self.live[num] and val != all_values(name))

    def after(self, state: _State) -> list[tuple[_State | None, _Step, tuple]]:
        """次の状態の一覧: (状態。終わりなら None, 道の控え, (好感度, 変わったもの))"""
        node, facts, effects = self.nodes[state.node], dict(state.facts), dict(state.effects)
        chem, once = state.chem, state.once
        if node["kind"] == "chem" and state.node not in once:
            chem += node["add"]
            once = once | {state.node} if state.node in self.looped else once
        _apply(node, facts, effects)
        if self.chem_only:  # カウンターの増減は、前提を会話の始まりの値に直すのに要るので残す
            effects = {name: val for name, val in effects.items() if not isinstance(val, bool)}
        changed, rows = frozenset(effects.items()), []
        for ids, learned, needs in _ways(node, facts):
            needs = tuple(_from_start(name, val, effects) for name, val in needs)
            if not ids:
                rows.append((None, _Step(state, None, needs), (chem, changed)))
            for num in ids:
                pick = num if len(ids) > 1 else None
                rows.append((_State(num, chem, self._facts({**facts, **learned}, num), changed, once), _Step(state, pick, needs), ()))
        return rows


def _trace(step: _Step, steps: dict[_State, _Step]) -> tuple[list[int], dict]:
    """道の控えを始まりまで戻り、(選んだ選択肢の番号の並び, みなした条件) にする。条件は 名前 -> 真偽値 か [下限, 上限]"""
    trail = [step]
    while trail[-1].prev is not None:
        trail.append(steps[trail[-1].prev])
    picks, needs = [], {}
    for part in reversed(trail):
        if part.pick is not None:
            picks.append(part.pick)
        for name, val in part.needs:
            if isinstance(val, bool):
                needs.setdefault(name, val)
            else:
                low, high = needs.get(name, val)
                needs[name] = [max(low, val[0]), min(high, val[1])]
    return picks, needs


def _pattern(result: tuple[int, frozenset], step: _Step, steps: dict[_State, _Step]) -> dict:
    """パターン1つ: 好感度・変わるもの・代表の道の選択肢・代表の道で前提にした条件"""
    picks, needs = _trace(step, steps)
    return {"chem": result[0], "effects": dict(sorted(result[1])), "picks": picks, "needs": needs}


def _replay(nodes: list[dict], start: int, row: dict) -> dict:
    """好感度だけでたどったパターンの代表の道を、前提の条件どおりにもう一度たどって、変わるフラグを入れる"""
    facts = {name: val if isinstance(val, bool) else frozenset(range(val[0], val[1] + 1)) for name, val in row["needs"].items()}
    effects, picks, num = {}, iter(row["picks"]), start
    while True:
        node = nodes[num]
        _apply(node, facts, effects)
        ids = _ways(node, facts)[0][0]
        if not ids:
            return {**row, "effects": dict(sorted(effects.items()))}
        num = ids[0] if len(ids) == 1 else next(picks)


def _explore(walk: _Walk, limit: int) -> tuple[dict, dict[_State, _Step], bool]:
    """幅優先でたどる: ({(好感度, 変わったもの): 道の控え}, 状態ごとの道の控え, 打ち切ったか)。limit は結果の数の上限"""
    first = walk.first()
    steps: dict[_State, _Step] = {first: _Step(None, None, ())}
    todo, found = deque([first]), {}
    while todo:
        for state, step, result in walk.after(todo.popleft()):
            if state is None:
                found.setdefault(result, step)  # 幅優先なので、最初に着いた道がいちばん短い
            elif state not in steps:
                steps[state] = step
                todo.append(state)
        if len(steps) > KIM_STATE_MAX or len(found) > limit:
            return found, steps, True
    return found, steps, False


def find_patterns(nodes: list[dict], start: int, known: dict | None = None) -> dict:
    """会話のパターンの一覧。好感度の多い順・選ぶ回数の少ない順。
    {"patterns": [...], "max": 最大の好感度, "min": 最小の好感度, "capped": 打ち切ったか}

    known は分かっている値(フラグ -> 真偽値・カウンター -> 数)。渡すと、今のフラグで通れるパターンだけになる。
    max・min は一覧を打ち切っても正しい(変わるフラグを見ずに好感度だけでたどり直す)。最大の道も一覧に必ず入れる"""
    known = known or {}
    found, steps, capped = _explore(_Walk(nodes, start, known), KIM_PATTERN_MAX)
    rows = [_pattern(result, step, steps) for result, step in found.items()]
    if capped:
        chems, chem_steps, _ = _explore(_Walk(nodes, start, known, chem_only=True), KIM_STATE_MAX)
        have = {row["chem"] for row in rows}
        extra = {result[0]: _pattern(result, step, chem_steps) for result, step in reversed(chems.items()) if result[0] not in have}
        rows += [_replay(nodes, start, row) for row in extra.values()]
    rows.sort(key=lambda row: (-row["chem"], len(row["picks"]), row["picks"]))
    amounts = [row["chem"] for row in rows]
    return {"patterns": rows, "max": max(amounts, default=0), "min": min(amounts, default=0), "capped": capped}


def _best(nodes: list[dict], num: int, facts: dict, once: frozenset) -> int:
    """その選択肢から先で得られる好感度の最大(once はもう数えた好感度の節)"""
    found, _, _ = _explore(_Walk(nodes, num, facts, chem_only=True, once=once), KIM_STATE_MAX)
    return max((result[0] for result in found), default=0)


def _single(val) -> bool:
    """値が1つに決まっているか(真偽値か、ありうる値が1つのカウンター)"""
    return isinstance(val, bool) or len(val) == 1


def _next_pick(ids: list[int], picks: list[int], used: int) -> int | None:
    """次に進む節。1つしか無ければそれ、分かれ道なら used 番目の選択。まだ選んでいない・そこに無い選択なら None"""
    if len(ids) == 1:
        return ids[0]
    return picks[used] if used < len(picks) and picks[used] in ids else None


def walk(nodes: list[dict], start: int, picks: list[int], known: dict) -> dict:
    """選んだ選択肢(picks)のとおりに会話を進め、選ぶ所・値の分からない条件・終わりのどれかで止まる。
    {"trail": 通った節の番号, "chem": ここまでの好感度, "used": 使った選択の数} と、止まった理由に合わせて
    "ask": 値を聞くフラグ・カウンター / "options": [{"node": 選択肢の節, "best": そこから先の最大}] / "end": True。
    known は会話の始まりの値(フラグ -> 真偽値・カウンター -> 数か [下限, 上限])"""
    facts = {name: val if isinstance(val, bool) else frozenset(range(val[0], val[1] + 1) if isinstance(val, (list, tuple)) else (val,))
             for name, val in known.items()}
    num, chem, used, trail, counted = start, 0, 0, [], set()
    while len(trail) < KIM_STATE_MAX:
        node = nodes[num]
        trail.append(num)
        if node["kind"] == "chem" and num not in counted:
            counted.add(num)
            chem += node["add"]
        _apply(node, facts, {})
        state = {"trail": trail, "chem": chem, "used": used}
        ways = _ways(node, facts)
        if len(ways) > 1:
            return {**state, "ask": next(name for name in sorted(asked(node)) if name not in facts or not _single(facts[name]))}
        ids = ways[0][0]
        if not ids:
            return {**state, "end": True}
        num = _next_pick(ids, picks, used)
        if num is None:
            plain = {name: val if isinstance(val, bool) else next(iter(val)) for name, val in facts.items() if _single(val)}
            return {**state, "options": [{"node": pick, "best": _best(nodes, pick, plain, frozenset(counted))} for pick in ids]}
        used += len(ids) > 1
    return {"trail": trail, "chem": chem, "used": used, "end": True}


def trail_effects(nodes: list[dict], trail: list[int]) -> dict:
    """通った節の並びで変わるもの(フラグ -> 真偽値・カウンター -> 増減)"""
    effects: dict = {}
    for num in trail:
        _apply(nodes[num], {}, effects)
    return dict(sorted(effects.items()))
