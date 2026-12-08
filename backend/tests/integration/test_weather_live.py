"""Живые тесты интеграции с реальным API погоды (wttr.in).

Эти тесты обращаются к настоящей сети, поэтому:

* помечены ``network`` и ``slow``;
* по умолчанию пропускаются (см. ``pytest_collection_modifyitems`` в
  ``tests/conftest.py``);
* запускаются явно: ``WEATHER_LIVE_TESTS=1 make test-weather-live``.

Они проверяют не бизнес-логику кеша (её покрывают быстрые unit-тесты с
фейковым провайдером), а фактическую совместимость с библиотекой
``python-weather`` и доступность сервиса. В pre-commit и CI по умолчанию
намеренно не входят: они недетерминированы и зависят от сети.
"""

import pytest
from src.apps.settings.managers import (
    SettingsManager,
    invalidate_settings_cache,
)
from src.apps.settings.repositories import SettingsRepository
from src.apps.weather.managers import (
    AbstractWeatherManager,
    OpenMeteoWeatherManager,
    WeatherManager,
    WttrWeatherManager,
)
from src.apps.weather.repositories import WeatherForecastRepository
from src.apps.weather.schemas import ForecastSchema
from src.core.database import DBDependency

pytestmark = [pytest.mark.slow, pytest.mark.network]

LOCATION = "Москва"


class _CountingProvider(AbstractWeatherManager):
    """Оборачивает реальный провайдер и считает обращения к нему."""

    name = WttrWeatherManager.name

    def __init__(self) -> None:
        self._inner = WttrWeatherManager()
        self.calls = 0

    async def get_weather(
        self,
        location: str,
        use_cache: bool = False,  # noqa: ARG002
    ) -> ForecastSchema:
        self.calls += 1
        return await self._inner.get_weather(location)


@pytest.fixture
def live_manager(async_session_maker):
    """Менеджер погоды с реальным провайдером и счётчиком обращений."""
    invalidate_settings_cache()
    provider = _CountingProvider()
    db = DBDependency(async_session_maker)
    manager = WeatherManager(
        db=db,
        settings_manager=SettingsManager(db=db, repo=SettingsRepository()),
        repo=WeatherForecastRepository(),
        provider=provider,
    )
    return manager, provider


@pytest.mark.asyncio
async def test_live_provider_returns_forecast():
    """Реальный wttr.in отвечает и отдаёт осмысленный прогноз."""
    try:
        forecast = await WttrWeatherManager().get_weather(LOCATION)
    except ValueError as exc:
        pytest.fail(
            "Установленная python-weather не смогла разобрать ответ wttr.in "
            f"({exc}). Скорее всего сервис вернул новый код погоды, которого "
            "нет в текущей версии библиотеки. Обновите зависимость: "
            "poetry -C backend update python-weather",
        )

    assert forecast.location
    assert forecast.temperature is not None
    assert forecast.daily_forecasts


@pytest.mark.asyncio
async def test_live_forecast_is_cached(live_manager):
    """Реальный прогноз кешируется: повторный запрос не идёт в сеть."""
    manager, provider = live_manager

    first = await manager.get_forecast()
    second = await manager.get_forecast()

    assert provider.calls == 1
    assert second.fetched_at == first.fetched_at
    assert second.is_stale is False


@pytest.mark.asyncio
async def test_live_force_refresh_hits_api_again(live_manager):
    """force=True повторно обращается к реальному API и обновляет кеш."""
    manager, provider = live_manager

    await manager.get_forecast()
    refreshed = await manager.get_forecast(force=True)

    assert provider.calls == 2
    assert refreshed.is_stale is False


@pytest.mark.asyncio
async def test_live_openmeteo_provider_returns_forecast():
    """Реальный wttr.in отвечает и отдаёт осмысленный прогноз."""
    try:
        forecast = await OpenMeteoWeatherManager().get_weather("Moscow")
        print(forecast)
    except ValueError:
        pytest.fail(
            "Установленная python-weather не смогла разобрать ответ openmeteo ",
        )

    assert forecast.location
    assert forecast.temperature is not None
    assert forecast.daily_forecasts
