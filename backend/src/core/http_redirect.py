"""Plain-HTTP слушатель, который 301-редиректит на HTTPS."""

from __future__ import annotations

import logging
import re
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

logger = logging.getLogger(__name__)


_HOST_RE = re.compile(r"^[a-zA-Z0-9.\-:\[\]]+$")


def _is_ipv4_addr(host: str) -> bool:
    """Проверяет, что ``host`` — валидный IPv4-адрес."""
    parts = host.split(".")
    if len(parts) != 4:
        return False
    try:
        return all(0 <= int(p) <= 255 for p in parts)
    except ValueError:
        return False


def _resolve_host(host: str) -> str | None:
    """Разрешает hostname в IPv4-адрес."""
    # mDNS — всегда локальный, резолвить не нужно.
    if host.lower().endswith(".local"):
        return host

    # Уже IP — возвращаем как есть.
    if _is_ipv4_addr(host):
        return host

    try:
        addrinfo = socket.getaddrinfo(host, None, socket.AF_INET, socket.SOCK_STREAM)
        if addrinfo:
            return addrinfo[0][4][0]
    except socket.gaierror:
        pass

    # Не удалось разрешить — это внешний hostname.
    return None


def _is_local_host(host: str) -> bool:
    """Проверяет, что хост — локальный (loopback, LAN или LAN-имя)."""
    # Убираем скобки IPv6: [::1] → ::1
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]

    # IPv6 loopback
    if host == "::1":
        return True
    # Доменное имя localhost
    if host.lower() == "localhost":
        return True

    # mDNS — всегда локальный.
    if host.lower().endswith(".local"):
        return True

    # Разрешаем hostname в IP.
    resolved = _resolve_host(host)

    # Если резолв вернул None — не удалось разрешить, и это не mDNS/не IP.
    # Считаем внешним хостом.
    if resolved is None:
        return False

    # Проверяем IP-адрес (разрешённый или исходный).
    ip = resolved
    if ip == "127.0.0.1":
        return True
    if ip.startswith("10."):
        return True
    if ip.startswith("192.168."):
        return True
    parts = ip.split(".")
    if len(parts) == 4 and parts[0] == "172":
        second = int(parts[1])
        if 16 <= second <= 31:
            return True

    return False


def _rewrite_to_https(host_header: str, https_port: int, path: str) -> str | None:
    """Переводит URL из HTTP в HTTPS, заменяя хост и порт.

    Берёт ``Host`` из заголовка запроса, валидирует что это локальный хост,
    заменяет порт на HTTPS-порт и протокол на ``https``.

    Примеры:
        ``192.168.1.100:8765`` → ``https://192.168.1.100:8443``
        ``127.0.0.1``          → ``https://127.0.0.1:8443``
        ``[::1]:8765``         → ``https://[::1]:8443``

    Args:
        host_header: Значение заголовка ``Host`` из запроса.
        https_port: Порт HTTPS-бэкенда (обычно 8443).
        path: Путь и query-строка из ``self.path``.

    Returns:
        Переведённый URL. Если хост не локальный — возвращает ``None``.
    """
    # Извлекаем хост и порт из Host-заголовка.
    if host_header.startswith("["):
        # IPv6: [::1]:8765 или [::1]
        bracket_end = host_header.index("]")
        host = host_header[: bracket_end + 1]  # [::1]
    else:
        # IPv4 или домен: 192.168.1.100:8765 или 192.168.1.100
        if ":" in host_header:
            host, _, _ = host_header.partition(":")
        else:
            host = host_header

    if not _HOST_RE.match(host):
        return None

    if not _is_local_host(host):
        return None

    return f"https://{host}:{https_port}{path}"


class _RedirectHandler(BaseHTTPRequestHandler):
    """Отвечает на любой GET/HEAD постоянным редиректом на HTTPS."""

    protocol_version = "HTTP/1.1"

    def _redirect(self) -> None:
        host_header = self.headers.get("Host") or self.server.server_address[0]
        https_port = self.server.https_port  # type: ignore[attr-defined]

        target = _rewrite_to_https(host_header, https_port, self.path)
        if target is None:
            self.send_response(400)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        self.send_response(301)
        self.send_header("Location", target)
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


def start_http_redirect(
    http_port: int,
    https_port: int,
) -> RedirectServer | None:
    """Запускает редиректор в фоновом демон-потоке.

    Редиректор берёт ``Host`` из заголовка запроса, валидирует что это
    локальный хост (loopback или LAN), и переводит URL на HTTPS с новым
    портом. Это решает проблему LAN-доступа: клиент подключается к
    ``http://192.168.1.100:8765/`` и получает редирект на
    ``https://192.168.1.100:8443/``.

    Args:
        http_port: Порт HTTP-редиректора (обычно 8765).
        https_port: Порт HTTPS-бэкенда (обычно 8443).

    Returns:
        Запущенный сервер или ``None``, если не удалось bind-нуться.
    """
    try:
        server = RedirectServer(
            ("0.0.0.0", http_port),  # noqa: S104
            https_port,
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
        "HTTP-редиректор активен: http://*:%s -> https://<Host>:%s",
        http_port,
        https_port,
    )
    return server
