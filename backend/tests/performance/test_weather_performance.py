"""Скоростные и нагрузочные тесты эндпойнтов погоды.

Измеряются:

* задержка публичного ``GET /api/v1/weather/forecast`` из кеша;
* пропускная способность кешированного эндпойнта под нагрузкой;
* задержка ``POST /api/v1/admin/weather/refresh`` (принудительное обновление);
* быстрый отказ, когда погода отключена в настройках.

Провайдер подменяется заглушкой, поэтому результаты отражают накладные
расходы самого бэкенда (HTTP + SQLite), а не скорость внешнего API.

Пороги можно ослабить или ужесточить через переменные окружения:

* ``PERF_MAX_P95_MS`` (по умолчанию 500);
* ``PERF_MAX_P99_MS`` (по умолчанию 1000);
* ``PERF_MIN_RPS`` (по умолчанию 30);
* ``PERF_MIN_REFRESH_RPS`` (по умолчанию 5);
* ``PERF_MAX_REFRESH_P95_MS`` (по умолчанию 3000).

Запуск:

    $env:RUN_PERFORMANCE_TESTS="1"
    poetry run pytest tests/performance -m performance -s

Live-тест с реальным провайдером дополнительно требует
``WEATHER_LIVE_TESTS=1``.
"""

import pytest

from tests.performance.perf_utils import (
    env_float,
    format_result,
    run_load,
    warmup,
)

pytestmark = [pytest.mark.performance, pytest.mark.asyncio]

FORECAST_URL = "/api/v1/weather/forecast"
REFRESH_URL = "/api/v1/admin/weather/refresh"

MAX_P95_MS = env_float("PERF_MAX_P95_MS", 500.0)
MAX_P99_MS = env_float("PERF_MAX_P99_MS", 1000.0)
MIN_RPS = env_float("PERF_MIN_RPS", 30.0)
MIN_REFRESH_RPS = env_float("PERF_MIN_REFRESH_RPS", 5.0)
MAX_REFRESH_P95_MS = env_float("PERF_MAX_REFRESH_P95_MS", 3000.0)


@pytest.mark.usefixtures("weather_enabled")
async def test_cached_forecast_latency(
    perf_client,
    fake_provider,
):
    """Кешированный прогноз отдаётся быстро и не ходит к провайдеру."""
    cold = await perf_client.get(FORECAST_URL)
    assert cold.status_code == 200, cold.text
    assert cold.json()["is_stale"] is False
    assert fake_provider.calls == 1

    await warmup(lambda: perf_client.get(FORECAST_URL), attempts=5)
    result = await run_load(
        lambda: perf_client.get(FORECAST_URL),
        requests=50,
        concurrency=1,
    )
    report = format_result("GET /weather/forecast (кеш, 1 поток)", result)
    print(report)

    assert result.errors == 0, report
    assert set(result.statuses) == {200}, report
    assert fake_provider.calls == 1, "Кеш не должен повторно обращаться к провайдеру"
    assert result.p95_ms < MAX_P95_MS, report


@pytest.mark.usefixtures("weather_enabled")
async def test_cached_forecast_load(
    perf_client,
    fake_provider,
):
    """Кешированный прогноз выдерживает параллельную нагрузку."""
    prime = await perf_client.get(FORECAST_URL)
    assert prime.status_code == 200, prime.text
    await warmup(lambda: perf_client.get(FORECAST_URL), attempts=5)

    result = await run_load(
        lambda: perf_client.get(FORECAST_URL),
        requests=200,
        concurrency=10,
    )
    report = format_result(
        "\nGET /weather/forecast (кеш, 10 потоков)",
        result,
    )
    print(report)

    assert result.errors == 0, report
    assert set(result.statuses) == {200}, report
    assert fake_provider.calls == 1, "Кеш не должен повторно обращаться к провайдеру"
    assert result.rps >= MIN_RPS, report
    assert result.p95_ms < MAX_P95_MS, report
    assert result.p99_ms < MAX_P99_MS, report


@pytest.mark.usefixtures("weather_disabled")
async def test_disabled_weather_fast_path(
    perf_client,
    fake_provider,
):
    """Отключённая погода отвечает 404, не трогая провайдера и кеш."""
    await warmup(lambda: perf_client.get(FORECAST_URL), attempts=5)
    result = await run_load(
        lambda: perf_client.get(FORECAST_URL),
        requests=100,
        concurrency=1,
    )
    report = format_result("\nGET /weather/forecast (погода выключена)", result)
    print(report)

    assert result.errors == 0, report
    assert set(result.statuses) == {404}, report
    assert fake_provider.calls == 0
    assert result.p95_ms < MAX_P95_MS, report


@pytest.mark.usefixtures("weather_enabled")
async def test_force_refresh_latency(
    perf_client,
    fake_provider,
    admin_headers,
):
    """Принудительное обновление добавляет к задержке провайдера лишь оверхед."""
    fake_provider.latency = 0.02
    first = await perf_client.post(REFRESH_URL, headers=admin_headers)
    assert first.status_code == 200, first.text
    assert first.json()["is_stale"] is False
    assert fake_provider.calls == 1

    await warmup(
        lambda: perf_client.post(REFRESH_URL, headers=admin_headers),
        attempts=3,
    )
    calls_before = fake_provider.calls

    result = await run_load(
        lambda: perf_client.post(REFRESH_URL, headers=admin_headers),
        requests=10,
        concurrency=1,
    )
    report = format_result("\nPOST /admin/weather/refresh (провайдер 20мс)", result)
    print(report)

    assert result.errors == 0, report
    assert set(result.statuses) == {200}, report
    assert fake_provider.calls == calls_before + 10, "force=True должен бить в API"
    assert result.p95_ms < MAX_P95_MS, report


@pytest.mark.usefixtures("weather_enabled")
async def test_force_refresh_load(
    perf_client,
    fake_provider,
    admin_headers,
):
    """Параллельные принудительные обновления не теряют запросы.

    ``WeatherManager`` сериализует обновления одного кеша через
    ``_get_refresh_lock``, поэтому параллельные ``force``-запросы встают в
    очередь: p95 здесь ожидаемо выше, чем у кешированного GET. Это защита от
    дублирующих вызовов провайдера и гонок на ``UNIQUE(location, api)``, а не
    деградация.
    """
    fake_provider.latency = 0.01
    result = await run_load(
        lambda: perf_client.post(REFRESH_URL, headers=admin_headers),
        requests=30,
        concurrency=5,
    )
    report = format_result(
        "\nPOST /admin/weather/refresh (10мс, 5 потоков)",
        result,
    )
    print(report)

    assert result.errors == 0, report
    assert set(result.statuses) == {200}, report
    assert fake_provider.calls == 30, "Каждый force-запрос должен идти в провайдер"
    assert result.rps >= MIN_REFRESH_RPS, report
    assert result.p95_ms < MAX_REFRESH_P95_MS, report


@pytest.mark.network
@pytest.mark.slow
@pytest.mark.usefixtures("weather_enabled")
async def test_live_cached_forecast_load(
    perf_client_real_provider,
):
    """Реальный провайдер: первый запрос в сеть, затем нагрузка по кешу.

    Тест помечен ``network`` и по умолчанию пропускается. Запуск:

        $env:WEATHER_LIVE_TESTS="1"
        $env:RUN_PERFORMANCE_TESTS="1"
        poetry run pytest tests/performance -m "performance and network" -s
    """
    cold = await perf_client_real_provider.get(FORECAST_URL, timeout=120.0)
    if cold.status_code != 200:
        pytest.skip(
            "Реальный провайдер погоды недоступен: "
            f"{cold.status_code} {cold.text[:200]}"
        )
    assert cold.json()["is_stale"] is False

    await warmup(
        lambda: perf_client_real_provider.get(FORECAST_URL),
        attempts=5,
    )
    result = await run_load(
        lambda: perf_client_real_provider.get(FORECAST_URL),
        requests=50,
        concurrency=10,
    )
    report = format_result(
        "\nGET /weather/forecast (реальный кеш, 10 потоков)",
        result,
    )
    print(report)

    assert result.errors == 0, report
    assert set(result.statuses) == {200}, report
    assert result.p95_ms < MAX_P95_MS, report
