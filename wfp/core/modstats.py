"""MOD/アルケイン検索: Export の levelStats(ランク0〜最大の効果テキスト)を、名前・影響先(アビリティ威力など)・全文で探す。

- データ更新で ExportUpgrades / ExportAvionics(en・ja)から mod_stats.json を作る(make_mod_stats)。ダウンロードは増えない
- アルケインは別のファイル arcane_stats.json(作るのは core/arcstats)。読み込むときに MOD と同じ形の行にそろえ、種類 kind で見分ける
- 影響先は保存しない。読み込むときに data/mod_stats/targets.json(開発側が手で編集)と突き合わせる(辞書を直せばデータ更新なしで反映)
- 判定は en の行で行い、表示は同じ位置の ja の行(ja はランク数・行数が en と違えば使わない)
- 区分(MOD_GROUPS)は MOD_GROUP_RULES を上から当てはめ、最初に当たった行の区分を全部付ける(ペット共通は robotic と beast の両方)
"""
from __future__ import annotations

import re
from pathlib import Path

from wfp.core.errors import TextError
from wfp.core.i18n import txt
from wfp.core.const import MOD_GROUPS, MOD_STATS_LIMIT, STAT_KINDS
from wfp.core.names import is_conclave_mod, is_listed_mod
from wfp.core.text import fold_case, norm
from wfp.store import appdata, gamedata

# 効果テキストを持つ Export のキー -> 区分を決める方法(ExportAvionics はすべてレールジャック)
MOD_EXPORT_KEYS = ("ExportUpgrades", "ExportAvionics")
RAILJACK_KEY = "ExportAvionics"

CLAW_COMPATS = ("Claws", "Kubrow Claws", "Helminth Claws")  # コンパニオン(ビースト)の爪。STANCE の Claws はプレイヤーの爪武器(melee)とコンパニオン(beast。uniqueName で見分ける)の両方がある
# 区分の判定(上から順に当てはめ、最初に当たった行の区分を付ける)。条件: uid = uniqueName に含む文字列 / type / compat = compatName
MOD_GROUP_RULES = (
    ({"uid": "/Necromech/"}, ("necramech",)),
    ({"uid": "/Antiques/"}, ("amp",)),
    ({"uid": "/Pets/BeastWeapons/", "type": ("STANCE",)}, ("beast",)),  # コンパニオンの爪のスタンス(〜Posture。compatName は Claws)
    ({"type": ("MELEE",), "compat": CLAW_COMPATS}, ("comp_weapon",)),
    ({"type": ("SENTINEL",), "compat": ("COMPANION",)}, ("robotic", "beast")),  # ペット共通(Pack Leader など)
    ({"type": ("SENTINEL",), "compat": ("BEAST",)}, ("beast",)),
    ({"type": ("SENTINEL",)}, ("robotic",)),  # Sentinel・Moa・Hound・ROBOTIC・各センチネル名
    ({"type": ("KUBROW", "KAVAT", "HELMINTH CHARGER")}, ("beast",)),
    ({"type": ("WARFRAME", "AURA")}, ("warframe",)),
    ({"type": ("PRIMARY",)}, ("primary",)),
    ({"type": ("---",), "compat": ("Sniper",)}, ("primary",)),  # Sniper Ammo Mutation
    ({"type": ("SECONDARY",)}, ("secondary",)),
    ({"type": ("MELEE", "STANCE")}, ("melee",)),
    ({"type": ("ARCHWING",)}, ("archwing",)),
    ({"type": ("ARCH-GUN",)}, ("archgun",)),
    ({"type": ("ARCH-MELEE",)}, ("archmelee",)),
    ({"type": ("---",), "compat": ("K-Drive",)}, ("kdrive",)),
    ({"type": ("PARAZON",)}, ("parazon",)),
)
# 条件付きの効果の見分け方(en の行。大文字小文字は区別しない)。見出し付き(On Kill:)・条件の語・時間制限・クールダウン
MOD_COND_PATTERNS = tuple(re.compile(p, re.I) for p in (
    r"^[^\n:]{1,40}:\s*\n",
    r"\b(on|when|while|whenever|after|during|upon|if|vs)\b",
    r"\bfor [\d.,]+\s*s\b",
    r"\bcooldown\b",
))
_TAG_RE = re.compile(r"<[^<>]*>")
_SPACE_RE = re.compile(r"[ \t]+")


def strip_tags(text: str) -> str:
    """表示用の文字列から色タグ(<DT_FIRE_COLOR> など)を消し、改行を \\n にそろえる"""
    text = _TAG_RE.sub("", text).replace("\r\n", "\n").replace("\r", "\n")
    return "\n".join(_SPACE_RE.sub(" ", ln).strip() for ln in text.split("\n")).strip()


def mod_groups(it: dict, export_key: str = "ExportUpgrades") -> list[str]:
    """MOD の区分キーの一覧(MOD_GROUP_RULES の最初に当たった行。どれにも当たらなければ other)"""
    if export_key == RAILJACK_KEY:
        return ["railjack"]
    uid, mod_type, compat = it.get("uniqueName") or "", it.get("type") or "", it.get("compatName") or ""
    for cond, groups in MOD_GROUP_RULES:
        if "uid" in cond and cond["uid"] not in uid:
            continue
        if "type" in cond and mod_type not in cond["type"]:
            continue
        if "compat" in cond and compat not in cond["compat"]:
            continue
        return list(groups)
    return ["other"]


def desc_text(it: dict) -> str:
    """説明文(文字列か、文字列の配列)。アルケインの取り出し(core/arcstats)でも使う"""
    desc = it.get("description") or ""
    if isinstance(desc, list):
        desc = "\n".join(s for s in desc if isinstance(s, str))
    return strip_tags(desc) if isinstance(desc, str) else ""


def rank_texts(it: dict) -> list[list[str]]:
    """levelStats をランクごとの効果テキスト(タグを消したもの)の配列にする。アルケインの取り出し(core/arcstats)でも使う"""
    out = []
    for lv in it.get("levelStats") or []:
        stats = lv.get("stats") if isinstance(lv, dict) else None
        out.append([strip_tags(s) for s in stats or [] if isinstance(s, str)])
    return out


def mod_set(it: dict) -> dict:
    """セット MOD(Umbra など)の印: {"set": Export の modSet, "set_values": modSetValues(2枚・3枚…の増加率。小数4桁)}。
    セットでなければ空(シミュレータのプリセットの倍率に使う)"""
    set_id, values = it.get("modSet"), it.get("modSetValues")
    if not isinstance(set_id, str) or not set_id:
        return {}
    out = {"set": set_id}
    if isinstance(values, list) and values and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in values):
        out["set_values"] = [round(float(v), 4) for v in values]
    return out


def same_shape(ranks_en: list, ranks_ja: list) -> bool:
    """ja の効果テキストが en と同じランク数・行数か(違えば表示に使わない)"""
    return isinstance(ranks_ja, list) and len(ranks_ja) == len(ranks_en) and all(
        isinstance(ja_lns, list) and len(ja_lns) == len(en_lns) for en_lns, ja_lns in zip(ranks_en, ranks_ja))


def build_mod_stats(en_docs: list[dict], ja_docs: list[dict]) -> list[dict]:
    """Export(en・ja)から MOD ごとの効果テキストを抜き出す。対象外は is_listed_mod と同じ + コンクレーヴ専用(is_conclave_mod)。
    同じ名前は最初の1件(names の MOD 一覧と同じ)"""
    ja_by_uid: dict[str, dict] = {}
    for doc in ja_docs:
        for key in MOD_EXPORT_KEYS:
            for it in doc.get(key) or []:
                if isinstance(it, dict) and it.get("uniqueName"):
                    ja_by_uid[it["uniqueName"]] = it
    rows, seen = [], set()
    for doc in en_docs:
        for key in MOD_EXPORT_KEYS:
            for it in doc.get(key) or []:
                if not isinstance(it, dict) or not it.get("uniqueName") or not is_listed_mod(it) or is_conclave_mod(it):
                    continue
                ranks_en = rank_texts(it)
                desc_en = "" if ranks_en else desc_text(it)
                name_key = (key, it["name"].lower())
                if (not ranks_en and not desc_en) or name_key in seen:
                    continue
                seen.add(name_key)
                ja_it = ja_by_uid.get(it["uniqueName"]) or {}
                ranks_ja = rank_texts(ja_it)
                rows.append({
                    "uid": it["uniqueName"], "en": it["name"], "ja": ja_it.get("name") or it["name"],
                    "groups": mod_groups(it, key), "compat": it.get("compatName") or "",
                    "rarity": (it.get("rarity") or "").capitalize(), "polarity": it.get("polarity") or "",
                    "max_rank": len(ranks_en) - 1 if ranks_en else (it.get("fusionLimit") or 0),
                    "stats_en": ranks_en, "stats_ja": ranks_ja if same_shape(ranks_en, ranks_ja) else [],
                    "desc_en": desc_en, "desc_ja": desc_text(ja_it) if desc_en else "",
                    **mod_set(it),
                })
    return sorted(rows, key=lambda r: r["en"].lower())


def make_mod_stats(en_docs: list[dict], ja_docs: list[dict], source: str, updated: str) -> dict:
    """mod_stats.json の中身(データ更新で保存する)"""
    return {"source": source, "updated": updated, "mods": build_mod_stats(en_docs, ja_docs)}


def check_targets(raw: object) -> dict[str, dict]:
    """影響先の辞書(targets.json)の形を確かめる。{キー: {"ja", "en", "match": [en の判定語…]}}。形の悪い項目は黙って外す"""
    out: dict[str, dict] = {}
    if not isinstance(raw, dict):
        return out
    for key, ent in raw.items():
        if not isinstance(ent, dict) or not isinstance(ent.get("ja"), str) or not isinstance(ent.get("en"), str):
            continue
        words = [w for w in ent.get("match") or [] if isinstance(w, str) and w.strip()]
        if words:
            out[str(key)] = {"ja": ent["ja"], "en": ent["en"], "match": words}
    return out


def check_mods(raw: object) -> list[dict]:
    """mod_stats.json の mods の形を確かめる(種類は mod)"""
    return check_rows(raw.get("mods") if isinstance(raw, dict) else None, "mod")


def check_arcanes(raw: object) -> list[dict]:
    """arcane_stats.json の arcanes の形を確かめる(種類は arcane)"""
    return check_rows(raw.get("arcanes") if isinstance(raw, dict) else None, "arcane")


def check_rows(rows: object, kind: str) -> list[dict]:
    """効果の行の並びの形を確かめ、種類 kind を付ける。形の悪い行は黙って外し、ja の行が en とずれていれば ja を使わない"""
    out = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or not isinstance(row.get("en"), str):
            continue
        ranks_en = row.get("stats_en", [])
        if not isinstance(ranks_en, list) or not all(isinstance(lns, list) and all(isinstance(s, str) for s in lns) for lns in ranks_en):
            continue
        if not ranks_en and not row.get("desc_en"):
            continue
        ranks_ja = row.get("stats_ja")
        groups = [g for g in row.get("groups") or [] if g in MOD_GROUPS] or ["other"]
        out.append({**row, "kind": kind, "stats_en": ranks_en, "stats_ja": ranks_ja if same_shape(ranks_en, ranks_ja) else [],
                    "groups": groups, "ja": row.get("ja") if isinstance(row.get("ja"), str) else row["en"],
                    "desc_en": str(row.get("desc_en") or ""), "desc_ja": str(row.get("desc_ja") or "")})
    return out


def mod_effect(row: dict, lang: str = "ja") -> str:
    """MOD の最大ランクの効果の文(行は「 / 」でつなぐ)。ランクごとの値が無ければ説明文。lang の文が無ければ英語"""
    ranks = row.get(f"stats_{lang}") or row.get("stats_en") or []
    lines = ranks[-1] if ranks else [row.get(f"desc_{lang}") or row.get("desc_en") or ""]
    return " / ".join(" ".join(ln.split("\n")).strip() for ln in lines if ln and ln.strip())


class ModStats:
    """MOD/アルケイン検索のデータ(読み込み時に影響先・条件付きを判定しておく)。
    mods は MOD だけ(ビルド管理・シミュレータが名前・内部パスで引く)、rows は MOD のあとにアルケイン(検索の対象)"""

    def __init__(self, mods: list[dict], targets: dict[str, dict], arcanes: list[dict] | None = None):
        self.targets = targets
        # 長い判定語から当てて、当たった部分は消す("Critical Damage" を "Damage" で二重に拾わないため)
        terms = sorted(((w, key) for key, ent in targets.items() for w in ent["match"]), key=lambda p: -len(p[0]))
        self._terms = [(re.compile(r"(?<![A-Za-z])" + re.escape(w) + r"(?![A-Za-z])", re.I), key) for w, key in terms]
        self.mods = [self._analyze(row) for row in mods]
        self.arcanes = [self._analyze(row) for row in arcanes or []]
        self.rows = self.mods + self.arcanes
        self._by_en = {}
        self._by_uid = {}
        for row in self.mods:
            self._by_en.setdefault(row["en"].lower(), row)
            if isinstance(row.get("uid"), str):
                self._by_uid.setdefault(row["uid"], row)

    def by_uids(self, uids) -> dict[str, dict]:
        """内部パスの一覧 -> {内部パス: 行}(stats_en・set・set_values など)。無い MOD は入れない(シミュレータのプリセット用)"""
        return {u: self._by_uid[u] for u in uids if u in self._by_uid}

    def effect(self, name: str, lang: str = "ja") -> str:
        """MOD(英名。大文字小文字は区別しない)の最大ランクの効果の文(lang が無ければ英語)。無い MOD は空"""
        row = self._by_en.get(name.strip().lower())
        return mod_effect(row, lang) if row else ""

    def effects(self, names: list[str]) -> dict[str, dict]:
        """名前の一覧(英名)の効果 {英名(小文字): {ja, en}}。無い MOD は入れない(ビルド管理の一覧用)"""
        out: dict[str, dict] = {}
        for name in names:
            row = self._by_en.get(name.strip().lower())
            if row and row["en"].lower() not in out:
                out[row["en"].lower()] = {"ja": mod_effect(row, "ja"), "en": mod_effect(row, "en")}
        return out

    def line_targets(self, line_en: str) -> list[str]:
        """en の1行に当たる影響先キー(辞書の並び順)"""
        rest, hits = line_en, set()
        for term_re, key in self._terms:
            if term_re.search(rest):
                hits.add(key)
                rest = term_re.sub(" ", rest)
        return [key for key in self.targets if key in hits]

    def _analyze(self, row: dict) -> dict:
        last = row["stats_en"][-1] if row["stats_en"] else ([row["desc_en"]] if row["desc_en"] else [])
        lines = [{"targets": self.line_targets(ln), "cond": is_conditional(ln)} for ln in last]
        texts = [row["en"], row["ja"], row["desc_en"], row["desc_ja"]]
        texts += [s for lns in row["stats_en"] + row["stats_ja"] for s in lns]
        targets = list(dict.fromkeys(k for ln in lines for k in ln["targets"]))
        return {**row, "kind": row.get("kind") or "mod", "lines": lines, "targets": targets,
                "_hay": fold_case("\n".join(texts)), "_names": (norm(row["en"]), norm(row["ja"]))}

    def _usable(self, row: dict, kinds: set[str] | None, groups: set[str] | None) -> bool:
        """種類・区分のチェックに入る行か(None は全部)"""
        return (kinds is None or row["kind"] in kinds) and (groups is None or bool(set(row["groups"]) & groups))

    def suggest_names(self, query: str, kinds: set[str] | None = None, groups: set[str] | None = None,
                      limit: int = 10) -> list[dict]:
        """名前(ja・en。ひらがな・全角半角・記号の違いは無視)に部分一致する MOD・アルケイン [{kind, en, ja}]。
        完全一致・前方一致を先に、あとは並びの順"""
        q = norm(query)
        if not q:
            return []
        hits = []
        for idx, row in enumerate(self.rows):
            names = row["_names"]
            if self._usable(row, kinds, groups) and any(q in n for n in names):
                hits.append((q not in names, not any(n.startswith(q) for n in names), idx))
        return [{"kind": self.rows[idx]["kind"], "en": self.rows[idx]["en"], "ja": self.rows[idx]["ja"]}
                for *_, idx in sorted(hits)[:limit]]

    def find_name(self, name: str, kind: str = "") -> dict:
        """英名(大文字小文字は区別しない)で1件引く。kind が空ならどちらの種類でも。結果の形は find と同じ"""
        key = name.strip().lower()
        rows = [r for r in self.rows if r["en"].lower() == key and (not kind or r["kind"] == kind)][:1]
        return self._result(rows, rows, None)

    def suggest(self, query: str, limit: int = 10) -> list[dict]:
        """影響先の候補(表示名の ja・en のどちらかに部分一致。完全一致・前方一致を先に、あとは辞書の並び)"""
        q = fold_case(query.strip())
        if not q:
            return []
        hits = []
        for idx, (key, ent) in enumerate(self.targets.items()):
            names = (fold_case(ent["ja"]), fold_case(ent["en"]))
            if any(q in n for n in names):
                hits.append((q not in names, not any(n.startswith(q) for n in names), idx, key))
        return [{"key": key, "ja": self.targets[key]["ja"], "en": self.targets[key]["en"]} for *_, key in sorted(hits)[:limit]]

    def find(self, target: str = "", query: str = "", groups: set[str] | None = None, limit: int = MOD_STATS_LIMIT,
             kinds: set[str] | None = None) -> dict:
        """影響先キー(target)か全文(query。部分一致)で探す。どちらも空なら区分の中の全部。
        groups は区分キー・kinds は種類(mod・arcane)。どちらも None は全部"""
        if target and target not in self.targets:
            raise TextError(txt("err.modstats.target", name=target))
        q = fold_case(query.strip())
        rows = [r for r in self.rows
                if self._usable(r, kinds, groups)
                and (target in r["targets"] if target else (q in r["_hay"] if q else True))]
        tgt = {"key": target, **{k: self.targets[target][k] for k in ("ja", "en")}} if target else None
        return self._result(rows, rows[:limit], tgt, limit)

    def _result(self, rows: list[dict], shown: list[dict], tgt: dict | None, limit: int = MOD_STATS_LIMIT) -> dict:
        """検索の結果の形(表示する行・件数・選んだ影響先・表示する影響先の表示名)"""
        used = dict.fromkeys(k for r in shown for k in r["targets"])  # 表示する行の影響先の表示名(画面が列の見出しに使う)
        names = {k: {"ja": self.targets[k]["ja"], "en": self.targets[k]["en"]} for k in used}
        return {"rows": [_public(r) for r in shown], "total": len(rows), "limit": limit, "target": tgt, "names": names}


def _public(row: dict) -> dict:
    return {k: v for k, v in row.items() if not k.startswith("_")}


def is_conditional(line_en: str) -> bool:
    """条件付きの効果か(On Kill: など。MOD_COND_PATTERNS)"""
    return any(p.search(line_en) for p in MOD_COND_PATTERNS)


def parse_kinds(text: str) -> set[str] | None:
    """"mod,arcane" -> 種類の集合(空なら None = 全部)。知らない種類は TextError"""
    keys = {k.strip() for k in (text or "").split(",") if k.strip()}
    bad = sorted(keys - set(STAT_KINDS))
    if bad:
        raise TextError(txt("err.modstats.kind", name=", ".join(bad)))
    return keys or None


def parse_groups(text: str) -> set[str] | None:
    """"warframe,primary" -> 区分キーの集合(空なら None = 全部)。知らないキーは TextError"""
    keys = {k.strip() for k in (text or "").split(",") if k.strip()}
    bad = sorted(keys - set(MOD_GROUPS))
    if bad:
        raise TextError(txt("err.modstats.group", name=", ".join(bad)))
    return keys or None


def load_mod_stats(d: Path) -> ModStats | None:
    """mod_stats.json・arcane_stats.json と影響先の辞書を読む。どちらも無い・読めなければ None
    (片方だけならその種類だけ。辞書が無ければ影響先なしで名前・全文検索だけ)"""
    raw_mods, raw_arcanes = gamedata.read_mod_stats(d), gamedata.read_arcane_stats(d)
    if raw_mods is None and raw_arcanes is None:
        return None
    return ModStats(check_mods(raw_mods), check_targets(appdata.read_mod_targets()), check_arcanes(raw_arcanes))
