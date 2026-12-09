"""Plain-HTTP слушатель, который 301-редиректит на HTTPS.

Нужен для обратной совместимости: старые закладки и клиенты, которые ходят на
``http://<host>:8765``, должны попадать на новый HTTPS-адрес
``https://<host>:8443``, а не получать ошибку соединения.

Запускается только в продакшене (когда задан ``http_redirect_port``); в dev
HTTPS не включён, поэтому редиректор не поднимается.
"""

from __future__ import annotations

import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

logger = logging.getLogger(__name__)


class _RedirectHandler(BaseHTTPRequestHandler):
    """Отвечает на любой GET/HEAD постоянным редиректом на HTTPS."""

    protocol_version = "HTTP/1.1"

    def _https_target(self) -> str:
        host = self.headers.get("Host", "")
        # Отбрасываем порт из заголовка Host; IPv6-адрес приходит в [скобках].
        if host.startswith("["):
            hostname = host.split("]", 1)[0] + "]"
        else:
            hostname = host.rsplit(":", 1)[0] if ":" in host else host
        if not hostname:
            hostname = "127.0.0.1"
        https_port = self.server.https_port  # type: ignore[attr-defined]
        return f"https://{hostname}:{https_port}{self.path}"

    def _redirect(self) -> None:
        self.send_response(301)
        self.send_header("Location", self._https_target())
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802 — имя задано базовым классом
        self._redirect()

    def do_HEAD(self) -> None:  # noqa: N802 — имя задано базовым классом
        self._redirect()

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        logger.debug("http-redirect: %s", format % args)


class RedirectServer(ThreadingHTTPServer):
    """HTTP-сервер, помнящий целевой HTTPS-порт."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: tuple[str, int], https_port: int) -> None:
        super().__init__(address, _RedirectHandler)
        self.https_port = https_port


def start_http_redirect(http_port: int, https_port: int) -> RedirectServer | None:
    """Запускает редиректор в фоновом демон-потоке.

    Возвращает сервер или ``None``, если порт занят (например, остался
    старый процесс) — в этом случае бэкенд продолжает работать, просто без
    редиректа.
    """
    try:
        server = RedirectServer(("0.0.0.0", http_port), https_port)  # noqa: S104
    except OSError as exc:
        logger.warning("HTTP-редиректор не запущен (порт %s): %s", http_port, exc)
        return None

    thread = threading.Thread(
        target=server.serve_forever,
        name="http-redirect",
        daemon=True,
    )
    thread.start()
    logger.info(
        "HTTP-редиректор активен: http://*:%s -> https://*:%s",
        http_port,
        https_port,
    )
    return server
