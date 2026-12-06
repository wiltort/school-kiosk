"""Тесты менеджера погоды: кеш, TTL и офлайн-фолбэк."""

import asyncio
from datetime import UTC, date, datetime, timedelta

import pytest
import python_weather
from fastapi import HTTPException
from sqlalchemy import func, select, update
from src.apps.settings.managers import (
    SettingsManager,
    invalidate_settings_cache,
)
from src.apps.settings.repositories import SettingsRepository
from src.apps.weather.managers import (
    AbstractWeatherManager,
    WeatherManager,
    WttrWeatherManager,
    get_weather_provider,
)
from src.apps.weather.repositories import WeatherForecastRepository
from src.apps.weather.schemas import ForecastSchema
from src.core.database import DBDependency
from src.core.settings_schema import SettingsKey
from src.enums.weather_api import WeatherAPIEnum
from src.models import WeatherForecast


class FakeProvider(AbstractWeatherManager):
    """Провайдер-заглушка без сетевых запросов."""

    name = "wttr.in"

    def __init__(self) -> None:
        self.calls = 0
        self.locations: list[str] = []
        self.error: Exception | None = None
        self.forecast = ForecastSchema(location="Москва", temperature=12.5)

    async def get_weather(
        self,
        location: str,
        use_cache: bool = False,  # noqa: ARG002
    ) -> ForecastSchema:
        self.calls += 1
        self.locations.append(location)
        if self.error is not None:
            raise self.error
        self.forecast.location = location
        return self.forecast


@pytest.fixture
def provider():
    return FakeProvider()


@pytest.fixture
def manager(async_session_maker, provider):
    """Менеджер погоды с фейковым провайдером."""
    invalidate_settings_cache()
    db = DBDependency(async_session_maker)
    return WeatherManager(
        db=db,
        settings_manager=SettingsManager(db=db, repo=SettingsRepository()),
        repo=WeatherForecastRepository(),
        provider=provider,
    )


@pytest.mark.asyncio
async def test_caches_forecast(manager, provider):
    """Повторный запрос в пределах TTL не обращается к провайдеру."""
    first = await manager.get_forecast()
    assert provider.calls == 1
    assert first.is_stale is False

    second = await manager.get_forecast()
    assert provider.calls == 1
    assert second.forecast.temperature == 12.5


@pytest.mark.asyncio
async def test_force_refresh_bypasses_cache(manager, provider):
    """force=True всегда запрашивает провайдера."""
    await manager.get_forecast()
    await manager.get_forecast(force=True)
    assert provider.calls == 2


@pytest.mark.asyncio
async def test_falls_back_to_stale_cache(manager, provider):
    """При ошибке провайдера отдаётся устаревший кеш."""
    await manager.get_forecast()
    provider.error = RuntimeError("offline")

    result = await manager.get_forecast(force=True)
    assert result.is_stale is True
    assert result.forecast.temperature == 12.5


@pytest.mark.asyncio
async def test_provider_error_without_cache(manager, provider):
    """Без кеша ошибка провайдера превращается в 503."""
    provider.error = RuntimeError("offline")
    with pytest.raises(HTTPException) as exc:
        await manager.get_forecast()
    assert exc.value.status_code == 503


@pytest.mark.asyncio
async def test_disabled_weather_returns_404(manager):
    """Отключённая погода не отдаётся публичному API."""
    with pytest.raises(HTTPException) as exc:
        await manager.get_forecast(require_enabled=True)
    assert exc.value.status_code == 404


@pytest.mark.asyncio
async def test_enabled_weather_returns_forecast(manager, provider):
    """Включённая погода отдаёт прогноз."""
    await manager.settings_manager.set(SettingsKey.WEATHER_ENABLED, True)

    result = await manager.get_forecast(require_enabled=True)
    assert result.forecast.location == "Москва"
    assert provider.calls == 1


@pytest.mark.asyncio
async def test_refresh_if_enabled_skips_when_disabled(manager, provider):
    """Cron-обновление не трогает провайдера при выключенной погоде."""
    result = await manager.refresh_if_enabled()
    assert result is None
    assert provider.calls == 0


@pytest.mark.asyncio
async def test_refresh_if_enabled_skips_fresh_cache(manager, provider):
    """Cron не обращается к провайдеру, пока кеш свежий."""
    await manager.settings_manager.set(SettingsKey.WEATHER_ENABLED, True)
    await manager.get_forecast()
    assert provider.calls == 1

    result = await manager.refresh_if_enabled()
    assert result is None
    assert provider.calls == 1


@pytest.mark.asyncio
async def test_refresh_if_enabled_refreshes_stale_cache(
    manager, provider, async_session_maker
):
    """Cron обновляет прогноз после истечения TTL."""
    await manager.settings_manager.set(SettingsKey.WEATHER_ENABLED, True)
    await manager.get_forecast()
    assert provider.calls == 1

    async with async_session_maker() as session:
        await session.execute(
            update(WeatherForecast).values(
                expires_at=datetime.now(UTC) - timedelta(minutes=1)
            )
        )
        await session.commit()

    provider.forecast = ForecastSchema(location="Москва", temperature=-3.0)
    result = await manager.refresh_if_enabled()

    assert result is not None
    assert result.is_stale is False
    assert result.forecast.temperature == -3.0
    assert provider.calls == 2


@pytest.mark.asyncio
async def test_refresh_if_enabled_reports_stale_on_provider_error(
    manager, provider, async_session_maker
):
    """При сбое провайдера cron отдаёт кеш с is_stale=True, а не «успех»."""
    await manager.settings_manager.set(SettingsKey.WEATHER_ENABLED, True)
    await manager.get_forecast()

    async with async_session_maker() as session:
        await session.execute(
            update(WeatherForecast).values(
                expires_at=datetime.now(UTC) - timedelta(minutes=1)
            )
        )
        await session.commit()

    provider.error = RuntimeError("offline")
    result = await manager.refresh_if_enabled()

    assert result is not None
    assert result.is_stale is True


class _NamedValue:
    """Заглушка enum-значения python-weather (используется только ``.name``)."""

    def __init__(self, name: str) -> None:
        self.name = name


class _FakeDailyForecast:
    """Дневной прогноз python-weather."""

    date = date(2026, 1, 2)
    highest_temperature = 5.0
    lowest_temperature = -1.0
    temperature = 2.0


class _FakeProviderForecast:
    """Ответ ``python_weather.Client.get`` с полным набором полей."""

    location = "Москва"
    description = "Ясно"
    kind = _NamedValue("CLEAR")
    temperature = 2.0
    feels_like = 0.0
    humidity = 70
    cloud_cover = 10
    wind_speed = 3.0
    wind_direction = _NamedValue("NORTH")
    precipitation = 0.0
    pressure = 750.0
    visibility = 10.0
    ultraviolet = _NamedValue("LOW")
    daily_forecasts = [_FakeDailyForecast()]


class _FakeWeatherClient:
    """Подмена ``python_weather.Client`` без сетевых запросов."""

    instances: list[_FakeWeatherClient] = []

    def __init__(self, **kwargs) -> None:
        self.kwargs = kwargs
        self.locations: list[str] = []
        _FakeWeatherClient.instances.append(self)

    async def __aenter__(self) -> _FakeWeatherClient:
        return self

    async def __aexit__(self, *exc_info) -> bool:  # noqa: ARG002
        return False

    async def get(self, location: str) -> _FakeProviderForecast:
        self.locations.append(location)
        return _FakeProviderForecast()


@pytest.mark.asyncio
async def test_wttr_provider_requests_and_maps_forecast(monkeypatch):
    """Провайдер wttr.in запрашивает локацию и маппит ответ библиотеки."""
    _FakeWeatherClient.instances.clear()
    monkeypatch.setattr(python_weather, "Client", _FakeWeatherClient)

    result = await WttrWeatherManager().get_weather("Казань")

    assert len(_FakeWeatherClient.instances) == 1
    client = _FakeWeatherClient.instances[0]
    assert client.locations == ["Казань"]
    assert client.kwargs["unit"] == python_weather.METRIC
    assert client.kwargs["locale"] == python_weather.enums.Locale.RUSSIAN
    assert client.kwargs["max_retries"] == 1
    assert "session" in client.kwargs
    assert client.kwargs["session"].timeout.total == 75.0
    assert result.location == "Москва"
    assert result.description == "Ясно"
    assert result.kind == "CLEAR"
    assert result.wind_direction == "NORTH"
    assert result.ultraviolet == "LOW"
    assert result.daily_forecasts[0].date == "2026-01-02"
    assert result.daily_forecasts[0].highest_temperature == 5.0


@pytest.mark.asyncio
async def test_provider_receives_configured_location(manager, provider):
    """Провайдеру передаётся локация из настроек, а не захардкоженная."""
    await manager.settings_manager.set(SettingsKey.WEATHER_LOCATION, "Казань")

    result = await manager.get_forecast()

    assert provider.locations == ["Казань"]
    assert result.forecast.location == "Казань"


@pytest.mark.asyncio
async def test_cache_is_scoped_by_location(manager, provider):
    """Смена локации не отдаёт прогноз из кеша другой локации."""
    await manager.get_forecast()
    await manager.settings_manager.set(SettingsKey.WEATHER_LOCATION, "Казань")

    result = await manager.get_forecast()

    assert provider.calls == 2
    assert provider.locations == ["Москва", "Казань"]
    assert result.forecast.location == "Казань"


@pytest.mark.asyncio
async def test_expired_cache_triggers_provider_without_force(
    manager, provider, async_session_maker
):
    """Истёкший TTL вынуждает запрос к провайдеру даже без force."""
    await manager.get_forecast()

    async with async_session_maker() as session:
        await session.execute(
            update(WeatherForecast).values(
                expires_at=datetime.now(UTC) - timedelta(minutes=1)
            )
        )
        await session.commit()

    provider.forecast = ForecastSchema(location="Москва", temperature=-7.0)
    result = await manager.get_forecast()

    assert provider.calls == 2
    assert result.is_stale is False
    assert result.forecast.temperature == -7.0


@pytest.mark.asyncio
async def test_cache_ttl_matches_refresh_interval(manager):
    """expires_at = fetched_at + интервал обновления из настроек."""
    await manager.settings_manager.set(SettingsKey.WEATHER_REFRESH_INTERVAL, 15)

    result = await manager.get_forecast()

    assert result.expires_at - result.fetched_at == timedelta(minutes=15)


@pytest.mark.asyncio
async def test_refresh_keeps_single_cache_row(manager, provider, async_session_maker):
    """Повторные обновления перезаписывают одну запись, а не плодят дубли."""
    await manager.get_forecast()
    await manager.get_forecast(force=True)

    async with async_session_maker() as session:
        count = await session.scalar(select(func.count()).select_from(WeatherForecast))

    assert provider.calls == 2
    assert count == 1


@pytest.mark.asyncio
async def test_stale_fallback_keeps_original_fetched_at(manager, provider):
    """Устаревший кеш отдаётся с исходным fetched_at, а не временем сбоя."""
    first = await manager.get_forecast()
    provider.error = RuntimeError("offline")

    result = await manager.get_forecast(force=True)

    assert result.is_stale is True
    assert result.fetched_at == first.fetched_at
    assert result.expires_at == first.expires_at


@pytest.mark.asyncio
async def test_response_source_is_provider_name(manager):
    """Ответ сообщает, из какого провайдера получен прогноз."""
    result = await manager.get_forecast()

    assert result.source == WeatherAPIEnum.WTTR.value


@pytest.mark.asyncio
async def test_get_weather_provider_reads_setting(async_session_maker):
    """Провайдер выбирается по настройке weather.api (регрессия cron)."""
    invalidate_settings_cache()
    db = DBDependency(async_session_maker)
    settings_manager = SettingsManager(db=db, repo=SettingsRepository())
    await settings_manager.set(SettingsKey.WEATHER_API, WeatherAPIEnum.OPENMETEO.value)

    provider = await get_weather_provider(settings_manager)

    assert provider.name == WeatherAPIEnum.OPENMETEO.value


class SlowProvider(AbstractWeatherManager):
    """Провайдер с задержкой, чтобы смоделировать одновременные запросы."""

    name = WeatherAPIEnum.WTTR.value

    def __init__(self) -> None:
        self.calls = 0

    async def get_weather(
        self,
        location: str,
        use_cache: bool = False,  # noqa ARG002
    ) -> ForecastSchema:
        self.calls += 1
        await asyncio.sleep(0.02)
        return ForecastSchema(location=location, temperature=1.0)


@pytest.mark.asyncio
async def test_concurrent_requests_do_not_break_upsert(async_session_maker):
    """Два одновременных запроса не должны падать на UNIQUE(location, api)."""
    invalidate_settings_cache()
    db = DBDependency(async_session_maker)
    provider = SlowProvider()
    manager = WeatherManager(
        db=db,
        settings_manager=SettingsManager(db=db, repo=SettingsRepository()),
        repo=WeatherForecastRepository(),
        provider=provider,
    )

    results = await asyncio.gather(
        manager.get_forecast(),
        manager.get_forecast(),
        return_exceptions=True,
    )

    errors = [r for r in results if isinstance(r, Exception)]
    assert errors == [], f"одновременные запросы упали: {errors!r}"
    assert provider.calls == 1
