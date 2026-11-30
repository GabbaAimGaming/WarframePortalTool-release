"""画面サーバー(PC 版): 127.0.0.1 だけで待ち受け、画面(HTML)と /api/* を返す

/api/* の経路は各グループの ROUTES から集める(wfp/api/router。共用のグループ COMMON_GROUPS に、PC 版だけのグループを足したのが GROUPS)。
ページを足すときは、そのグループに処理と ROUTES の1行を足せばよい(ここは触らなくてよい)。
経路の呼び分け・本文の検査・エラーの形は router の Request・dispatch。ここは HTTP の受け渡し・要求の検査(_guard)・再起動だけ
"""
from __future__ import annotations

import argparse
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from wfp.api import app, clicker, ocr, pages, router, scan, tips
from wfp.api.router import Request, Response
from wfp.api.store import ApiError, Raw, Store
from wfp.core import common
from wfp.core.const import API_FETCH_SITES, APP_RESTART_DELAY, APP_RESTART_EXIT, DEFAULT_PORT, SERVER_HEADERS
from wfp.core.i18n import txt
from wfp.fetch import logos
from wfp.store import datadir, userdb

GROUPS = router.COMMON_GROUPS + (scan, app, ocr, tips, clicker)  # PC 版で集めるグループ(共用 + 画面の読み取り・ツールの更新・文字認識・Tips・隠しページのクリッカー)


def collect_routes(groups=GROUPS) -> tuple[dict, dict]:
    """PC 版の経路を (完全一致, 前方一致) で集める(router の collect_routes。同じ経路が2か所にあればエラー)"""
    routes = router.collect_routes(groups)
    return routes.exact, routes.prefix


def ui_page(c: Request) -> Raw:
    """メイン画面: web/ctrl.html・menu.html・view.html・i18n.html を組み立てた1枚(wfp/api/pages.py)"""
    return Raw(pages.ui_html(), "text/html; charset=utf-8")


def builder_page(c: Request) -> Raw:
    """シミュレータ: web/wfportal_builder.html に i18n.html と言語の表を差し込んだもの(wfp/api/pages.py)"""
    return Raw(pages.builder_html(), "text/html; charset=utf-8")


def logo(c: Request) -> Raw:
    """各自の PC に取得した公式ファンキットのロゴ(同梱はしていない)"""
    ld = logos.find_logos_dir(c.store.d)
    if ld is None:
        raise ApiError(txt("err.logo.none"), 404)
    return Raw((ld / "LotusFlower.png").read_bytes(), "image/png", "private, max-age=86400")


# 画面とロゴ(/api/* と重ならない。collect_routes が重なりを検査する)
PAGES = {
    ("GET", "/"): ui_page,
    ("GET", "/index.html"): ui_page,
    # シミュレータ(メニューの「シミュレータ」の中に表示する。単独のページとしても開ける)
    ("GET", "/builder"): builder_page,
    ("GET", "/simulator"): builder_page,
    ("GET", "/logo.png"): logo,
}


def restarter(server) -> "callable":
    """画面のサーバーを止めて、終了コード APP_RESTART_EXIT で終わらせる関数(起動用の bat が起動し直す)。
    応答を返せるように、APP_RESTART_DELAY 秒あとに止める"""
    def restart():
        server.exit_code = APP_RESTART_EXIT
        threading.Timer(APP_RESTART_DELAY, server.shutdown).start()
    return restart


def make_handler(store: Store, tips_dir: Path | None = None):
    tips_path = tips_dir or tips.tips_root()
    routes = router.collect_routes(GROUPS, extra=PAGES)

    class Handler(BaseHTTPRequestHandler):
        server_version = "wfportal"

        def log_message(self, fmt, *args):  # 静かにする
            pass

        def _send(self, res: Response):
            self.send_response(res.status)
            self.send_header("Content-Type", res.ctype)
            self.send_header("Content-Length", str(len(res.body)))
            self.send_header("Cache-Control", res.cache)
            for name, value in SERVER_HEADERS.items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(res.body)

        def _guard(self) -> bool:
            """DNSリバインディング/他サイトからの操作を防ぐ"""
            host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]")
            origin = self.headers.get("Origin")
            # ほかのサイトのページからの API の呼び出し(Origin が付かない GET も)。画面のページへの移動は止めない
            site = self.headers.get("Sec-Fetch-Site")
            if (host not in ("127.0.0.1", "localhost")
                    or (origin and urlparse(origin).netloc != self.headers.get("Host"))
                    or (site and site not in API_FETCH_SITES and urlparse(self.path).path.startswith("/api/"))):
                self._send(router.error_response(txt("err.req.forbidden"), 403))
                return False
            return True

        def _dispatch(self, method: str):
            if not self._guard():
                return
            req = Request(method, self.path, self.headers.items(), self.rfile, store, tips_path, restarter(self.server))
            try:
                self._send(router.dispatch(routes, req))
            except (BrokenPipeError, ConnectionResetError):
                pass  # ブラウザ側が先に接続を閉じた

        def do_GET(self):
            self._dispatch("GET")

        def do_POST(self):
            self._dispatch("POST")

        def do_DELETE(self):
            self._dispatch("DELETE")

    return Handler


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="wfportal ローカルUI")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--data-dir")
    ap.add_argument("--no-open", action="store_true", help="ブラウザを自動で開かない")
    args = ap.parse_args(argv)

    store = Store(datadir.data_dir(args.data_dir))
    try:  # 起動したときに1回: 利用者データの検査・引っ越し・バックアップ。使えなければ知らせて、利用者データを使わないページは動かす
        userdb.ready(store.d)
    except userdb.UserDbError as e:
        print(f"[注意] {e}")
    userdb.start_backup_timer(store.d)
    server = None
    for port in range(args.port, args.port + 10):
        try:
            server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(store))
            break
        except OSError:
            continue
    if server is None:
        raise SystemExit(f"ポート {args.port}〜{args.port + 9} が使用中です。--port で別の番号を指定してください。")
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    print(f"Warframe Portal v{common.app_version()}: {url}  (終了は Ctrl+C)\nデータ: {store.d}")
    if not args.no_open:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n終了します。")
    finally:
        server.server_close()
    if code := getattr(server, "exit_code", None):  # 更新のあとの起動し直し(Request.restart)
        print("\n更新を反映するため、起動し直します。")
        raise SystemExit(code)
