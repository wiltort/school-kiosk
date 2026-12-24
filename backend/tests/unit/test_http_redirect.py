"""Юнит-тесты plain-HTTP редиректора на HTTPS."""

from __future__ import annotations

import http.client
import socket
import threading
import time

import pytest
from src.core.http_redirect import (
    RedirectServer,
    _is_local_host,
    _rewrite_to_https,
)

HTTPS_PORT = 8443


@pytest.fixture
def redirect_server():
    """Запускает редиректор на эфемерном порту в фоновом потоке."""
    server = RedirectServer(("127.0.0.1", 0), https_port=HTTPS_PORT)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    time.sleep(0.1)
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _request(server, host_header, path="/", method="GET"):
    """Делает HTTP-запрос с произвольным заголовком Host и возвращает ответ."""
    port = server.server_address[1]
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request(method, path, headers={"Host": host_header})
        response = conn.getresponse()
        response.read()
        return response.status, (response.getheader("Location") or "")
    finally:
        conn.close()


# =============================================================================
# _is_local_host
# =============================================================================


def test_is_local_host_loopback_ipv4():
    """127.0.0.1 — локальный."""
    assert _is_local_host("127.0.0.1") is True


def test_is_local_host_loopback_ipv6():
    """::1 — локальный."""
    assert _is_local_host("::1") is True


def test_is_local_host_localhost():
    """localhost — локальный."""
    assert _is_local_host("localhost") is True
    assert _is_local_host("LOCALHOST") is True


def test_is_local_host_lan_10():
    """10.0.0.0/8 — LAN."""
    assert _is_local_host("10.0.0.1") is True
    assert _is_local_host("10.255.255.255") is True


def test_is_local_host_lan_172():
    """172.16.0.0/12 — LAN."""
    assert _is_local_host("172.16.0.1") is True
    assert _is_local_host("172.31.255.255") is True
    assert _is_local_host("172.15.0.1") is False
    assert _is_local_host("172.32.0.1") is False


def test_is_local_host_lan_192():
    """192.168.0.0/16 — LAN."""
    assert _is_local_host("192.168.0.1") is True
    assert _is_local_host("192.168.255.255") is True


def test_is_local_host_external():
    """Внешние хосты — не локальные."""
    assert _is_local_host("evil.com") is False
    assert _is_local_host("attacker.test") is False
    assert _is_local_host("8.8.8.8") is False


def test_is_local_host_rejects_invalid_host():
    """Хост с @ - не локальный."""
    assert _is_local_host("evil.com@192.168.1.100") is False


# =============================================================================
# _rewrite_to_https
# =============================================================================


def test_rewrite_preserves_host_and_path():
    """Заменяет порт на HTTPS-порт, сохраняет хост и путь."""
    result = _rewrite_to_https("192.168.1.100:8765", 8443, "/api/v1/schedule")
    assert result == "https://192.168.1.100:8443/api/v1/schedule"


def test_rewrite_ipv4_no_port():
    """IPv4 без порта — порт не добавляется."""
    result = _rewrite_to_https("192.168.1.100", 8443, "/path")
    assert result == "https://192.168.1.100:8443/path"


def test_rewrite_ipv6():
    """IPv6 — в скобках."""
    result = _rewrite_to_https("[::1]:8765", 8443, "/")
    assert result == "https://[::1]:8443/"


def test_rewrite_localhost():
    """localhost — работает."""
    result = _rewrite_to_https("localhost:8765", 8443, "/admin")
    assert result == "https://localhost:8443/admin"


def test_rewrite_rejects_external_host():
    """Внешний хост — None (400)."""
    result = _rewrite_to_https("evil.com:8765", 8443, "/")
    assert result is None


def test_rewrite_preserves_query_string():
    """Query-строка сохраняется."""
    result = _rewrite_to_https(
        "192.168.1.100:8765",
        8443,
        "/api/v1/items?table_id=abc&day=monday",
    )
    assert result == "https://192.168.1.100:8443/api/v1/items?table_id=abc&day=monday"


def test_rewrite_rejects_attacker_with_port():
    """Атакующий с портом — None."""
    result = _rewrite_to_https("attacker.test:1234", 8443, "/x")
    assert result is None


# =============================================================================
# RedirectServer — HTTP → HTTPS
# =============================================================================


def test_redirect_local_host_returns_301(redirect_server):
    """Локальный хост → 301 с Location на HTTPS."""
    status, location = _request(redirect_server, "127.0.0.1", "/some/path")

    assert status == 301
    assert location == "https://127.0.0.1:8443/some/path"


def test_redirect_local_host_preserves_path(redirect_server):
    """Путь сохраняется при редиректе."""
    status, location = _request(redirect_server, "127.0.0.1", "/api/v1/items?x=1")

    assert status == 301
    assert location == "https://127.0.0.1:8443/api/v1/items?x=1"


def test_redirect_local_host_preserves_port_in_host(redirect_server):
    """Порт из Host заменяется на HTTPS-порт."""
    status, location = _request(redirect_server, "127.0.0.1:8765", "/")

    assert status == 301
    assert location == "https://127.0.0.1:8443/"
    assert ":8765" not in location


def test_redirect_external_host_returns_400(redirect_server):
    """Внешний хост → 400 (нет open redirect)."""
    status, location = _request(redirect_server, "evil.com", "/")

    assert status == 400
    assert location == ""


@pytest.mark.slow
def test_redirect_external_host_with_path(redirect_server):
    """Внешний хост с путём → 400."""
    status, location = _request(
        redirect_server, "evil.com", "/oauth/callback?url=https://evil.com"
    )

    assert status == 400
    assert location == ""


@pytest.mark.slow
def test_redirect_head(redirect_server):
    """HEAD-запросы тоже получают редирект."""
    status, location = _request(redirect_server, "127.0.0.1", "/head", method="HEAD")

    assert status == 301
    assert location == "https://127.0.0.1:8443/head"


@pytest.mark.slow
def test_redirect_lan_ip(redirect_server):
    """LAN-IP → редирект на тот же LAN-IP с HTTPS-портом."""
    status, location = _request(redirect_server, "192.168.1.100:8765", "/admin")

    assert status == 301
    assert location == "https://192.168.1.100:8443/admin"


@pytest.mark.slow
def test_redirect_lan_ip_preserves_query(redirect_server):
    """LAN-IP с query-строкой — путь сохраняется."""
    status, location = _request(
        redirect_server,
        "10.0.0.50:8765",
        "/api/v1/schedule-images?table_id=abc&day=monday",
    )

    assert status == 301
    assert location == (
        "https://10.0.0.50:8443/api/v1/schedule-images?table_id=abc&day=monday"
    )


@pytest.mark.slow
def test_redirect_172_lan_range(redirect_server):
    """172.16.0.0/12 — LAN, редирект работает."""
    status, location = _request(redirect_server, "172.16.0.1:8765", "/")

    assert status == 301
    assert location == "https://172.16.0.1:8443/"


@pytest.mark.slow
def test_redirect_10_lan_range(redirect_server):
    """10.0.0.0/8 — LAN, редирект работает."""
    status, location = _request(redirect_server, "10.255.255.255:8765", "/")

    assert status == 301
    assert location == "https://10.255.255.255:8443/"


# =============================================================================
# LAN-имена (hostname) — динамические IP
# =============================================================================


@pytest.mark.slow
def test_is_local_host_mdns_local():
    """mDNS .local — всегда локальный."""
    assert _is_local_host("kiosk.local") is True
    assert _is_local_host("School-Kiosk.local") is True
    assert _is_local_host("desktop-pc.local") is True


@pytest.mark.slow
def test_is_local_host_resolved_to_lan_ip(monkeypatch):
    """Hostname, разрешённый в LAN-IP — локальный."""

    def mock_getaddrinfo(host, port, family, socktype):  # noqa: ARG001
        return [(None, None, None, None, ("192.168.1.100", 0))]

    monkeypatch.setattr("src.core.http_redirect.socket.getaddrinfo", mock_getaddrinfo)
    assert _is_local_host("kiosk.localnet") is True


@pytest.mark.slow
def test_is_local_host_resolved_to_loopback(monkeypatch):
    """Hostname, разрешённый в loopback — локальный."""

    def mock_getaddrinfo(host, port, family, socktype):  # noqa: ARG001
        return [(None, None, None, None, ("127.0.0.1", 0))]

    monkeypatch.setattr("src.core.http_redirect.socket.getaddrinfo", mock_getaddrinfo)
    assert _is_local_host("myhost") is True


@pytest.mark.slow
def test_is_local_host_unresolvable_hostname():
    """Hostname, который не удалось разрешить — внешний (не локальный)."""
    assert _is_local_host("some-random-hostname") is False


@pytest.mark.slow
def test_rewrite_mdns_keeps_hostname():
    """mDNS-хост — редирект на тот же hostname."""
    result = _rewrite_to_https("kiosk.local:8765", 8443, "/admin")
    assert result == "https://kiosk.local:8443/admin"


@pytest.mark.slow
def test_rewrite_mdns_preserves_path_and_query():
    """mDNS — путь и query сохраняются."""
    result = _rewrite_to_https(
        "kiosk.local:8765",
        8443,
        "/api/v1/schedule?day=monday",
    )
    assert result == "https://kiosk.local:8443/api/v1/schedule?day=monday"


@pytest.mark.slow
def test_rewrite_hostname_resolved_to_lan(monkeypatch):
    """Hostname, разрешённый в LAN-IP — редирект на hostname."""

    def mock_getaddrinfo(host, port, family, socktype):  # noqa: ARG001
        if "kiosk.localnet" in host:
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.1.100", 0))]
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 0))]

    monkeypatch.setattr("src.core.http_redirect.socket.getaddrinfo", mock_getaddrinfo)
    result = _rewrite_to_https("kiosk.localnet:8765", 8443, "/")
    assert result == "https://kiosk.localnet:8443/"
