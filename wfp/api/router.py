"""画面向け API の経路を、HTTP サーバーに依らずに呼び分ける(PC 版・タブレット版で共用。2026-11-29)。

- 経路は各グループ(wfp/api の search・personal など)の ROUTES から集める(collect_routes)。
  どのグループを集めるかは版で違う: 共用のグループは COMMON_GROUPS、PC 版はそれに PC 版だけのグループを足す(api/server の GROUPS)、
  タブレット版は COMMON_GROUPS だけ(tablet/app)
- 経路の処理に渡すのは Request(method・パス・ヘッダー・本文の読み口)。本文の検査(形式・長さ・中身)はここの1か所
- dispatch が処理を呼び、結果とエラーを Response(状態・本文・種類・控え)にする。HTTP の送り方は呼ぶ側(api/server・tablet/app)
"""
from __future__ import annotations

import json
from typing import Callable, NamedTuple
from urllib.parse import parse_qs, urlparse

import wfportal_builder as wb
from wfp.api import admin, info, kim, personal, qa, search, sim
from wfp.api.store import ApiError, Raw, Store
from wfp.core.const import IMAGE_MAX_BYTES, REQUEST_MAX_BYTES
from wfp.core.i18n import txt
from wfp.store import gamedata, userdb

COMMON_GROUPS = (search, personal, info, admin, sim, qa, kim)  # PC 版・タブレット版の両方で集めるグループ


class Routes(NamedTuple):
    """集めた経路: 完全一致 {(method, path): 処理} と前方一致(パスが / で終わる)"""
    exact: dict
    prefix: dict

    def find(self, method: str, path: str):
        """経路の処理(無ければ None)。完全一致を先に見る"""
        if fn := self.exact.get((method, path)):
            return fn
        return next((fn for (m, p), fn in self.prefix.items() if m == method and path.startswith(p)), None)


def collect_routes(groups=COMMON_GROUPS, extra: dict | None = None) -> Routes:
    """各グループの ROUTES を集める。パスが / で終わるものは前方一致。extra(画面のページなど)はいつも完全一致
    (「/」を前方一致にするとすべてに当たるため)。同じ経路が2か所にあればエラー"""
    exact, prefix = {}, {}
    tables = [(g.ROUTES, False) for g in groups] + ([(extra, True)] if extra else [])
    for routes, always_exact in tables:
        for (method, path), fn in routes.items():
            table = exact if always_exact or not path.endswith("/") else prefix
            if (method, path) in table:
                raise RuntimeError(f"経路が重複しています: {method} {path}")
            table[(method, path)] = fn
    return Routes(exact, prefix)


class Request:
    """経路の処理に渡すリクエスト。本文は処理が必要としたときにだけ読む(read(バイト数) の読み口)。

    headers は名前の大文字小文字を問わない。restart は PC 版のサーバーだけが渡す(画面のサーバーを止めて起動し直す)
    """

    def __init__(self, method: str, raw_path: str, headers, rfile, store: Store, tips_dir,
                 restart: Callable[[], None] | None = None):
        u = urlparse(raw_path)
        self.method, self.store, self.tips, self.path, self.raw_path = method, store, tips_dir, u.path, raw_path
        self.headers = {str(k).lower(): str(v) for k, v in dict(headers or {}).items()}
        self.rfile, self._restart = rfile, restart
        self.q = {k: v[0] for k, v in parse_qs(u.query).items()}

    def flag(self, k: str, default: bool = False) -> bool:
        return self.q.get(k, "1" if default else "0") == "1"

    def _length(self, limit: int, too_large) -> int:
        """本文の長さ(Content-Length。無ければ 0)。数字でない・負の数は 400、limit を超えたら too_large(テキスト指定)で 413"""
        raw = (self.headers.get("content-length") or "0").strip()
        if not (raw.isascii() and raw.isdigit()):  # int() は "-1" "+5" "1_0" も通すので、数字だけかを先に見る
            raise ApiError(txt("err.req.bad_length"), 400)
        size = int(raw)
        if size > limit:
            raise ApiError(too_large, 413)
        return size

    def body(self) -> dict:
        """JSON の本文(オブジェクト)。形式・長さ・中身を検査する。オブジェクトでなければ(配列・数など)400。
        経路の処理は dict が来る前提で書いてよい(処理ごとに isinstance で確かめない)"""
        if "application/json" not in (self.headers.get("content-type") or ""):
            raise ApiError(txt("err.req.json_type"), 415)
        size = self._length(REQUEST_MAX_BYTES, txt("err.req.too_large"))
        try:
            data = json.loads(self.rfile.read(size) or b"{}")
        except json.JSONDecodeError:
            raise ApiError(txt("err.req.bad_json"))
        if not isinstance(data, dict):
            raise ApiError(txt("err.req.object"))
        return data

    def empty_body(self) -> None:
        """本文を使わない POST でも、形式(JSON)の検査はする。戻り値は常に None"""
        self.body()

    def image(self) -> bytes:
        if not (self.headers.get("content-type") or "").startswith("image/"):
            raise ApiError(txt("err.req.image_type"), 415)
        size = self._length(IMAGE_MAX_BYTES, txt("err.req.image_large", mb=str(IMAGE_MAX_BYTES // 1024 // 1024)))
        return self.rfile.read(size)

    def restart(self) -> None:
        """画面のサーバーを止めて起動し直す(PC 版だけ。渡されていなければ 404 = その経路は無い)"""
        if self._restart is None:
            raise ApiError(txt("err.req.no_route"), 404)
        self._restart()


class Response(NamedTuple):
    """経路の処理の結果: 状態・本文・Content-Type・Cache-Control"""
    status: int
    body: bytes
    ctype: str
    cache: str = "no-store"


JSON_TYPE = "application/json; charset=utf-8"


def json_response(obj, status: int = 200) -> Response:
    return Response(status, json.dumps(obj, ensure_ascii=False).encode("utf-8"), JSON_TYPE)


def error_response(text, status: int) -> Response:
    """共通のエラー(テキスト指定)。形は ApiError と同じ"""
    return json_response(ApiError(text, status).payload(), status)


def dispatch(routes: Routes, req: Request) -> Response:
    """経路を探して処理を呼び、結果を Response にする。処理の外の失敗は 500(起動した画面にも残す)"""
    try:
        fn = routes.find(req.method, req.path)
        if fn is None:
            return error_response(txt("err.req.no_route"), 404)
        out = fn(req)
        if isinstance(out, Raw):
            return Response(200, out.body, out.ctype, out.cache)
        return json_response(out)
    except ApiError as e:
        return json_response(e.payload(), e.status)
    except (wb.BuilderError, userdb.UserDbError, gamedata.DataBroken) as e:
        # シミュレータの入力の誤り・利用者データが壊れていて戻せない・names.json やドロップ表が壊れている(文で案内する)
        return json_response({"error": str(e), "text": e.text}, getattr(e, "status", 500))
    except Exception as e:  # noqa: BLE001
        print(f"[エラー] {req.method} {req.raw_path}: {e!r}")
        return error_response(txt("err.internal", msg=str(e)), 500)
