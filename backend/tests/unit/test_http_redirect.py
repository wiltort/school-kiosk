"""Юнит-тесты plain-HTTP редиректора на HTTPS."""

from __future__ import annotations

import http.client
import threading

import pytest
from src.core.http_redirect import DEFAULT_REDIRECT_HOST, RedirectServer

HTTPS_PORT = 8443


@pytest.fixture
def redirect_server():
    """Запускает редиректор на эфемерном порту в фоновом потоке."""
    server = RedirectServer(("127.0.0.1", 0), https_port=HTTPS_PORT)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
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


def test_redirect_returns_301_to_trusted_host(redirect_server):
    """Ответ — 301, Location ведёт на доверенный хост, а не на подставленный."""
    status, location = _request(redirect_server, "evil.example", "/some/path")

    assert status == 301
    assert location == f"https://{DEFAULT_REDIRECT_HOST}:{HTTPS_PORT}/some/path"
    assert "evil.example" not in location


def test_redirect_ignores_arbitrary_host(redirect_server):
    """Произвольный Host (с портом) не попадает в Location (нет open redirect)."""
    status, location = _request(redirect_server, "attacker.test:1234", "/x")

    assert status == 301
    assert location.startswith(f"https://{DEFAULT_REDIRECT_HOST}:")
    assert "attacker.test" not in location


def test_redirect_preserves_path_and_query(redirect_server):
    """Путь и query-строка запроса сохраняются при редиректе."""
    status, location = _request(redirect_server, "evil.example", "/api/v1/items?x=1")

    assert status == 301
    assert location == (
        f"https://{DEFAULT_REDIRECT_HOST}:{HTTPS_PORT}/api/v1/items?x=1"
    )


def test_redirect_head(redirect_server):
    """HEAD-запросы тоже получают 301 на доверенный хост."""
    status, location = _request(redirect_server, "evil.example", "/head", method="HEAD")

    assert status == 301
    assert location == f"https://{DEFAULT_REDIRECT_HOST}:{HTTPS_PORT}/head"


def test_redirect_uses_configured_host():
    """redirect_host из конфигурации используется вместо loopback по умолчанию."""
    server = RedirectServer(
        ("127.0.0.1", 0), https_port=HTTPS_PORT, redirect_host="kiosk.local"
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        status, location = _request(server, "evil.example", "/p")
        assert status == 301
        assert location == f"https://kiosk.local:{HTTPS_PORT}/p"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
