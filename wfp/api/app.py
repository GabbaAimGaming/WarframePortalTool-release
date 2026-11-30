"""画面向け API(PC 版だけ): ツールの手動の更新(wfportal_update.py を別のプロセスで呼ぶ)と、更新のあとの起動し直し。

タブレット版は Pages のファイルを差し替えるだけで更新されるので要らない(Project の claude/tablet_plan.md §6)。2026-11-29 に admin から移した
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading

from wfp.api.store import ApiError
from wfp.core import const
from wfp.core.const import (APP_LAUNCHER_BAT, APP_LAUNCHER_ENV, APP_UPDATE_APPLY_TIMEOUT, APP_UPDATE_CHECK_TIMEOUT,
                            APP_UPDATE_SCRIPT, APP_UPDATE_STATES)
from wfp.core.i18n import txt

# 確認と更新は同時に1つだけ
_app_update_lock = threading.Lock()


def restart_mode() -> str:
    """更新のあとの起動し直し方。"auto" = bat から起動していて自動で起動し直せる / "manual" = 手で起動し直してもらう"""
    return "auto" if os.environ.get(APP_LAUNCHER_ENV) == APP_LAUNCHER_BAT else "manual"


def run_updater(args: list[str], timeout: int) -> dict:
    """wfportal_update.py --json を呼んで、最後の行の結果(state current remote download delete)を返す。
    呼べない・時間切れ・結果の形が違う → 502"""
    cmd = [sys.executable, str(const.APP_DIR / APP_UPDATE_SCRIPT), "--json", "--dir", str(const.APP_DIR), *args]
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=timeout, cwd=const.APP_DIR, env=env)
    except (OSError, subprocess.TimeoutExpired):
        raise ApiError(txt("err.appupd.run"), 502)
    lines = proc.stdout.decode("utf-8", "replace").strip().splitlines()
    try:
        res = json.loads(lines[-1])
    except (IndexError, ValueError):
        raise ApiError(txt("err.appupd.run"), 502)
    if not isinstance(res, dict) or res.get("state") not in APP_UPDATE_STATES:
        raise ApiError(txt("err.appupd.run"), 502)
    return res


def app_update(check_only: bool) -> dict:
    """確認(check_only)か更新。ほかの確認・更新が動いていれば 409。restart は restart_mode"""
    if not _app_update_lock.acquire(blocking=False):
        raise ApiError(txt("err.appupd.busy"), 409)
    try:
        if check_only:
            res = run_updater(["--check"], APP_UPDATE_CHECK_TIMEOUT)
        else:
            res = run_updater([], APP_UPDATE_APPLY_TIMEOUT)
    finally:
        _app_update_lock.release()
    return {**res, "restart": restart_mode()}


def app_restart(c) -> dict:
    """更新のあとに画面のサーバーを起動し直す(bat から起動したときだけ。ほかは 409)。応答を返してから止まる"""
    if restart_mode() != "auto":
        raise ApiError(txt("err.appupd.no_restart"), 409)
    c.restart()
    return {"ok": True}


# (メソッド, パス) -> 処理。c はリクエスト(wfp/api/router.py の Request)
ROUTES = {
    ("POST", "/api/app-update/check"): lambda c: c.empty_body() or app_update(check_only=True),
    ("POST", "/api/app-update/apply"): lambda c: c.empty_body() or app_update(check_only=False),
    ("POST", "/api/app-update/restart"): lambda c: c.empty_body() or app_restart(c),
}
