"""ネットワーク取得(User-Agent・候補 URL を順に試す)。

取得の出口は request の1つ(中身は差し替えられる transport。既定は urllib の urllib_transport)。
タブレット版(ブラウザの中の Pyodide)は urllib が使えないので、set_transport で Worker の同期 XHR に差し替える
(tablet/webnet.py。2026-11-29)。大きなファイルを少しずつ読む http_download は PC 版だけ(高精度の文字認識の部品)なので urllib のまま
"""
from __future__ import annotations

import urllib.request
from typing import Callable, Tuple

from wfp.core.const import NET_CHUNK_BYTES
from wfp.core.i18n import txt
from wfp.core.log import say
from wfp.fetch import decode


# サイトによっては見慣れない User-Agent を拒否する(403)ため、ブラウザに近い名乗り方にする
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) wfportal/1.0"


Transport = Callable[[str, int], Tuple[bytes, dict]]  # (URL, 待つ秒) -> (本文, 小文字にしたヘッダー)。失敗は例外


def urllib_transport(url: str, timeout: int) -> tuple[bytes, dict]:
    """既定の取得(PC 版)。gzip を頼み、届いたらほどく。ヘッダーは名前を小文字にして返す"""
    req = urllib.request.Request(url, headers={
        "User-Agent": USER_AGENT, "Accept": "application/json, text/plain, */*", "Accept-Encoding": "gzip"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = r.read()
        headers = {k.lower(): v for k, v in r.headers.items()}
    if headers.get("content-encoding", "").lower() == "gzip" or data[:2] == b"\x1f\x8b":
        import gzip
        data = gzip.decompress(data)
    return data, headers


_transport: Transport = urllib_transport


def set_transport(transport: Transport | None) -> Transport:
    """取得の中身を差し替える(None なら既定の urllib に戻す)。前の中身を返す(テストで戻す用)"""
    global _transport
    prev, _transport = _transport, transport or urllib_transport
    return prev


def request(url: str, timeout: int = 60) -> tuple[bytes, dict]:
    """取得の出口: (本文, 小文字にしたヘッダー)。ブラウザの中では別オリジンのヘッダーはほとんど読めない(無いものとして扱う)"""
    return _transport(url, timeout)


def http_get(url: str, timeout: int = 60) -> bytes:
    """本文だけを返す取得"""
    return request(url, timeout)[0]


def http_download(url: str, timeout: int = 60, on_chunk: Callable[[int], None] | None = None) -> bytes:
    """大きなファイル(ホイール・モデル)を NET_CHUNK_BYTES ずつ読む。読むたびに on_chunk(ここまでの量) を呼ぶ。
    中身をそのまま照合する(SHA-256)ので gzip は頼まない・ほどかない"""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
    parts, got = [], 0
    with urllib.request.urlopen(req, timeout=timeout) as r:
        while True:
            chunk = r.read(NET_CHUNK_BYTES)
            if not chunk:
                break
            parts.append(chunk)
            got += len(chunk)
            if on_chunk:
                on_chunk(got)
    return b"".join(parts)


def fetch_json(urls: list[str], verbose: bool = False) -> bytes:
    """候補 URL を順に試し、JSON として読めた最初の内容を返す。"""
    errors = []
    for url in urls:
        try:
            raw = http_get(url)
            decode.parse_json_bytes(raw)
            if verbose:
                say(txt("log.source", src=url), 1)
            return raw
        except Exception as e:  # noqa: BLE001
            errors.append(f"{url} ({e})")
            if verbose:
                say(txt("log.failed.what", what=url, e=str(e)), 1)
    raise RuntimeError(" / ".join(errors))
