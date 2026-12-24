"""Тесты LAN-доступа и HTTP→HTTPS редиректа."""

from __future__ import annotations

import http.client
import threading
import time

import pytest
from src.core.http_redirect import (
    RedirectServer,
    start_http_redirect,
)

pytestmark = pytest.mark.slow

HTTPS_PORT = 8443
HTTP_REDIRECT_PORT = 8765


def _make_redirect_server(bind_port: int | None = None):
    """Создаёт и запускает редиректор, возвращает (server, port)."""
    port = bind_port or 0
    server = RedirectServer(("0.0.0.0", port), https_port=HTTPS_PORT)  # noqa: S104
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    time.sleep(0.1)
    actual_port = server.server_address[1]
    return server, actual_port


def _http_request(port: int, path: str = "/", host_header: str | None = None):
    """Делает HTTP-запрос к редиректору и возвращает (status, location)."""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        headers = {}
        if host_header:
            headers["Host"] = host_header
        conn.request("GET", path, headers=headers)
        response = conn.getresponse()
        response.read()
        location = response.getheader("Location") or ""
        return response.status, location
    finally:
        conn.close()


def _shutdown_server(server: RedirectServer):
    """Останавливает редиректор."""
    server.shutdown()
    server.server_close()


# =============================================================================
# LAN-клиент (критический кейс: LAN-клиент не должен попасть на 127.0.0.1)
# =============================================================================


def test_lan_client_redirects_to_lan_ip_not_loopback():
    """LAN-клиент получает редирект на LAN-IP, а не на 127.0.0.1.

    Сценарий:
      - Киоск на 192.168.1.100 запускает редиректор на 0.0.0.0:8765.
      - LAN-клиент подключается к http://192.168.1.100:8765/.
      - Редиректор должен ответить 301 Location: https://192.168.1.100:8443/.
      - Если редирект на 127.0.0.1 — LAN-клиент попадёт на свой localhost!
    """
    lan_ip = "192.168.1.100"

    server, port = _make_redirect_server()
    try:
        status, location = _http_request(
            port, "/api/v1/schedule", host_header=f"{lan_ip}:8765"
        )

        assert status == 301, f"Ожидался 301, получен {status}"
        assert location == (f"https://{lan_ip}:{HTTPS_PORT}/api/v1/schedule"), (
            f"Редирект должен вести на LAN-IP {lan_ip}, "
            f"а не на 127.0.0.1. Получено: {location}"
        )
        assert "127.0.0.1" not in location, (
            "LAN-клиент не должен получить редирект на 127.0.0.1"
        )
    finally:
        _shutdown_server(server)


def test_lan_client_with_port_in_host():
    """LAN-клиент с портом в Host → редирект на LAN-IP с HTTPS-портом."""
    lan_ip = "192.168.1.100"

    server, port = _make_redirect_server()
    try:
        status, location = _http_request(port, "/admin", host_header=f"{lan_ip}:8765")

        assert status == 301
        assert location == f"https://{lan_ip}:{HTTPS_PORT}/admin"
    finally:
        _shutdown_server(server)


def test_lan_client_without_port_in_host():
    """LAN-клиент без порта в Host → редирект на LAN-IP с HTTPS-портом."""
    lan_ip = "10.0.0.50"

    server, port = _make_redirect_server()
    try:
        status, location = _http_request(port, "/", host_header=lan_ip)

        assert status == 301
        assert location == f"https://{lan_ip}:{HTTPS_PORT}/"
    finally:
        _shutdown_server(server)


def test_lan_redirect_preserves_path_and_query():
    """LAN-редирект сохраняет путь и query-строку."""
    lan_ip = "192.168.1.100"

    server, port = _make_redirect_server()
    try:
        status, location = _http_request(
            port,
            "/api/v1/schedule-images?table_id=abc&day=monday",
            host_header=f"{lan_ip}:8765",
        )

        assert status == 301
        assert location == (
            f"https://{lan_ip}:{HTTPS_PORT}"
            "/api/v1/schedule-images?table_id=abc&day=monday"
        )
    finally:
        _shutdown_server(server)


def test_lan_172_range_redirect():
    """172.16.0.0/12 — LAN, редирект работает."""
    lan_ip = "172.16.0.1"

    server, port = _make_redirect_server()
    try:
        status, location = _http_request(port, "/", host_header=f"{lan_ip}:8765")

        assert status == 301
        assert location == f"https://{lan_ip}:{HTTPS_PORT}/"
    finally:
        _shutdown_server(server)


def test_lan_10_range_redirect():
    """10.0.0.0/8 — LAN, редирект работает."""
    lan_ip = "10.255.255.255"

    server, port = _make_redirect_server()
    try:
        status, location = _http_request(port, "/", host_header=f"{lan_ip}:8765")

        assert status == 301
        assert location == f"https://{lan_ip}:{HTTPS_PORT}/"
    finally:
        _shutdown_server(server)


# =============================================================================
# Локальный клиент (loopback)
# =============================================================================


def test_loopback_client_redirects_to_loopback():
    """Локальный клиент → редирект на 127.0.0.1:8443."""
    server, port = _make_redirect_server()
    try:
        status, location = _http_request(port, "/", host_header="127.0.0.1:8765")

        assert status == 301
        assert location == f"https://127.0.0.1:{HTTPS_PORT}/"
    finally:
        _shutdown_server(server)


def test_localhost_client_redirects():
    """localhost → редирект на localhost:8443."""
    server, port = _make_redirect_server()
    try:
        status, location = _http_request(port, "/admin", host_header="localhost:8765")

        assert status == 301
        assert location == f"https://localhost:{HTTPS_PORT}/admin"
    finally:
        _shutdown_server(server)


# =============================================================================
# HTTP→HTTPS миграция (0.5.0 → 0.6.3)
# =============================================================================


def test_http_redirect_to_https_migration():
    """HTTP→HTTPS миграция: клиент получает 301 на HTTPS-адрес.

    Сценарий миграции с 0.5.0 (только HTTP, порт 8765) на 0.6.3
    (HTTPS на 8443 + HTTP-редиректор на 8765):

      1. Клиент с 0.5.0: http://kiosk:8765/ → работает по HTTP.
      2. Обновление до 0.6.3: редиректор запускается на 8765.
      3. Клиент делает http://kiosk:8765/ → 301 на https://kiosk:8443/.
      4. Клиент получает HTTPS-страницу.
    """
    lan_ip = "192.168.1.100"

    server, port = _make_redirect_server()
    try:
        status, location = _http_request(port, "/", host_header=f"{lan_ip}:8765")

        assert status == 301, "Миграция: должен быть постоянный редирект (301)"
        assert location.startswith("https://"), (
            f"Миграция: Location должен начинаться с https://, получено: {location}"
        )
        assert f"https://{lan_ip}:{HTTPS_PORT}/" == location
    finally:
        _shutdown_server(server)


def test_http_redirect_to_https_preserves_api_paths():
    """Миграция: API-путь сохраняется при редиректе на HTTPS.

    Сценарий:
      - Клиент делает GET http://kiosk:8765/api/v1/announcements/active
      - Ожидаемый редирект: 301 → https://kiosk:8443/api/v1/announcements/active
    """
    lan_ip = "192.168.1.100"

    server, port = _make_redirect_server()
    try:
        status, location = _http_request(
            port,
            "/api/v1/announcements/active",
            host_header=f"{lan_ip}:8765",
        )

        assert status == 301
        assert location == (
            f"https://{lan_ip}:{HTTPS_PORT}/api/v1/announcements/active"
        )
    finally:
        _shutdown_server(server)


# =============================================================================
# Open redirect protection (безопасность)
# =============================================================================


def test_redirect_rejects_external_host():
    """Внешний хост → 400 (нет open redirect).

    Атака: клиент отправляет Host: evil.com → редирект на evil.com.
    Защита: редирект только на локальные хосты.
    """
    server, port = _make_redirect_server()
    try:
        status, location = _http_request(
            port,
            "/oauth/callback?url=https://evil.com",
            host_header="evil.com:8765",
        )

        assert status == 400, f"Ожидался 400 для внешнего хоста, получен {status}"
        assert location == ""
    finally:
        _shutdown_server(server)


def test_redirect_rejects_external_host_with_port():
    """Внешний хост с портом → 400."""
    server, port = _make_redirect_server()
    try:
        status, location = _http_request(
            port,
            "/",
            host_header="attacker.test:4443",
        )

        assert status == 400
        assert location == ""
    finally:
        _shutdown_server(server)


def test_redirect_rejects_external_ip():
    """Внешний IP → 400."""
    server, port = _make_redirect_server()
    try:
        status, location = _http_request(
            port,
            "/",
            host_header="8.8.8.8:8765",
        )

        assert status == 400
        assert location == ""
    finally:
        _shutdown_server(server)


def test_redirect_rejects_host_with_userinfo():
    """Хост с userinfo → 400."""
    server, port = _make_redirect_server()
    try:
        status, location = _http_request(
            port,
            "/",
            host_header="evil.com@192.168.0.1",
        )

        assert status == 400
        assert location == ""
    finally:
        _shutdown_server(server)


# =============================================================================
# start_http_redirect (интеграция)
# =============================================================================


def test_start_http_redirect_works():
    """start_http_redirect запускает редиректор на заданном порту."""
    server = start_http_redirect(HTTP_REDIRECT_PORT, HTTPS_PORT)
    try:
        assert server is not None, "start_http_redirect должен вернуть сервер"

        status, location = _http_request(HTTP_REDIRECT_PORT, "/")
        assert status == 301
        assert "https://" in location
        assert f":{HTTPS_PORT}/" in location
    finally:
        _shutdown_server(server)


def test_start_http_redirect_lan_client():
    """start_http_redirect: LAN-клиент получает редирект на LAN-IP."""
    lan_ip = "192.168.1.100"
    server = start_http_redirect(HTTP_REDIRECT_PORT, HTTPS_PORT)
    try:
        status, location = _http_request(
            HTTP_REDIRECT_PORT,
            "/admin",
            host_header=f"{lan_ip}:8765",
        )

        assert status == 301
        assert location == f"https://{lan_ip}:{HTTPS_PORT}/admin"
    finally:
        _shutdown_server(server)


# =============================================================================
# IPv6
# =============================================================================


def test_ipv6_loopback_redirect():
    """IPv6 loopback → редирект на [::1]:8443."""
    server, port = _make_redirect_server()
    try:
        status, location = _http_request(port, "/", host_header="[::1]:8765")

        assert status == 301
        assert location == f"https://[::1]:{HTTPS_PORT}/"
    finally:
        _shutdown_server(server)


# =============================================================================
# LAN-имена (hostname) — динамические IP
# =============================================================================


def test_mdns_hostname_redirects_to_mdns():
    """mDNS-хост → редирект на тот же mDNS-хост с HTTPS-портом.

    Сценарий: клиент подключается по mDNS-имени (например,
    ``http://kiosk.local:8765/``) и получает редирект на
    ``https://kiosk.local:8443/``.
    """
    server, port = _make_redirect_server()
    try:
        status, location = _http_request(port, "/admin", host_header="kiosk.local:8765")

        assert status == 301
        assert location == f"https://kiosk.local:{HTTPS_PORT}/admin"
    finally:
        _shutdown_server(server)


def test_mdns_hostname_preserves_path_and_query():
    """mDNS — путь и query сохраняются при редиректе."""
    server, port = _make_redirect_server()
    try:
        status, location = _http_request(
            port,
            "/api/v1/schedule?day=monday&table=1",
            host_header="kiosk.local:8765",
        )

        assert status == 301
        assert location == (
            f"https://kiosk.local:{HTTPS_PORT}/api/v1/schedule?day=monday&table=1"
        )
    finally:
        _shutdown_server(server)


def test_mdns_hostname_case_insensitive():
    """mDNS-хост регистронезависимый."""
    server, port = _make_redirect_server()
    try:
        status, location = _http_request(port, "/", host_header="KIOSK.LOCAL:8765")

        assert status == 301
        assert location == f"https://KIOSK.LOCAL:{HTTPS_PORT}/"
    finally:
        _shutdown_server(server)


def test_unresolvable_hostname_returns_400():
    """Hostname, который не удалось разрешить → 400."""
    server, port = _make_redirect_server()
    try:
        # Имя, которое не разрешается в DNS — 400.
        status, location = _http_request(
            port, "/", host_header="nonexistent-host-xyz:8765"
        )

        assert status == 400
        assert location == ""
    finally:
        _shutdown_server(server)
