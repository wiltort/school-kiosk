"""Plain-HTTP слушатель, который 301-редиректит на HTTPS."""

from __future__ import annotations

import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

logger = logging.getLogger(__name__)

# Хост по умолчанию для редиректа. Заголовок `Host` из запроса НЕ используется:
# его подделка приводила бы к open redirect / host-header injection. Киоск
# слушает локально, поэтому по умолчанию редиректим на loopback.
DEFAULT_REDIRECT_HOST = "127.0.0.1"


class _RedirectHandler(BaseHTTPRequestHandler):
    """Отвечает на любой GET/HEAD постоянным редиректом на HTTPS."""

    protocol_version = "HTTP/1.1"

    def _https_target(self) -> str:
        """Собирает целевой URL из доверенного хоста и порта, сохраняя путь.

        Значение хоста берётся из конфигурации сервера (``redirect_host``), а
        не из клиентского заголовка ``Host`` — это исключает open redirect.
        """
        https_port = self.server.https_port  # type: ignore[attr-defined]
        host = getattr(self.server, "redirect_host", DEFAULT_REDIRECT_HOST)
        return f"https://{host}:{https_port}{self.path}"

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
    """HTTP-сервер, помнящий целевой HTTPS-порт и доверенный хост."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        address: tuple[str, int],
        https_port: int,
        redirect_host: str = DEFAULT_REDIRECT_HOST,
    ) -> None:
        super().__init__(address, _RedirectHandler)
        self.https_port = https_port
        self.redirect_host = redirect_host


def start_http_redirect(
    http_port: int,
    https_port: int,
    redirect_host: str = DEFAULT_REDIRECT_HOST,
) -> RedirectServer | None:
    """Запускает редиректор в фоновом демон-потоке."""
    try:
        server = RedirectServer(
            ("0.0.0.0", http_port),  # noqa: S104
            https_port,
            redirect_host,
        )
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
        "HTTP-редиректор активен: http://*:%s -> https://%s:%s",
        http_port,
        redirect_host,
        https_port,
    )
    return server
