"""Unit-тесты провайдера OpenMeteo (``src/apps/weather/managers.py``)."""

import pytest
from fastapi import HTTPException
from src.apps.weather import managers as weather_managers
from src.apps.weather.managers import OpenMeteoWeatherManager
from xsmeteo import HTTPError


class _FakeGeocodingResult:
    """Результат геокодинга OpenMeteo (только нужные поля)."""

    def __init__(self, latitude: float, longitude: float) -> None:
        self.latitude = latitude
        self.longitude = longitude


class _FakeGeocodingResponse:
    """Ответ ``search_locations``."""

    def __init__(self, results) -> None:
        self.results = results


class _FakeForecastResponse:
    """Ответ ``get_forecast``."""

    def __init__(self, current, daily) -> None:
        self.current = current
        self.daily = daily


class _FakeXSMeteoControl:
    """Управляемое состояние заглушки клиента ``AsyncXSMeteo``."""

    def __init__(self) -> None:
        self.instances: list = []
        self.geocoding = _FakeGeocodingResponse([_FakeGeocodingResult(55.75, 37.61)])
        self.current: dict = {
            "temperature_2m": 3.5,
            "apparent_temperature": 1.0,
            "relative_humidity_2m": 80,
            "cloud_cover": 40,
            "wind_speed_10m": 5.0,
            "wind_direction_10m": 90.0,
            "precipitation": 0.0,
            "pressure_msl": 1010.0,
            "visibility": 12000.0,
            "weather_code": 61,
        }
        self.daily: dict | None = {
            "time": ["2026-01-02", "2026-01-03"],
            "weather_code": [61, 0],
            "temperature_2m_max": [5.0, 7.0],
            "temperature_2m_min": [-1.0, 0.0],
            "temperature_2m_mean": [2.0, 3.0],
        }
        self.search_error: Exception | None = None
        self.forecast_error: Exception | None = None
        self.search_names: list[tuple[str, int | None]] = []
        self.forecast_kwargs: dict | None = None


@pytest.fixture
def fake_xsmeteo(monkeypatch):
    """Подменяет ``AsyncXSMeteo`` в модуле менеджеров управляемой заглушкой."""
    control = _FakeXSMeteoControl()
    weather_managers._GEOLOCATION_CACHE.clear()  # noqa: SLF001

    class FakeClient:
        def __init__(self, **kwargs) -> None:
            self.kwargs = kwargs
            control.instances.append(self)

        async def __aenter__(self) -> FakeClient:
            return self

        async def __aexit__(self, *exc_info) -> bool:  # noqa: ARG002
            return False

        async def search_locations(self, *, name, count=None, **kwargs):  # noqa: ARG002
            control.search_names.append((name, count))
            if control.search_error is not None:
                raise control.search_error
            return control.geocoding

        async def get_forecast(self, **kwargs):
            control.forecast_kwargs = kwargs
            if control.forecast_error is not None:
                raise control.forecast_error
            return _FakeForecastResponse(current=control.current, daily=control.daily)

    monkeypatch.setattr(weather_managers, "AsyncXSMeteo", FakeClient)
    yield control
    weather_managers._GEOLOCATION_CACHE.clear()  # noqa: SLF001


@pytest.mark.asyncio
async def test_get_weather_maps_current_and_daily(fake_xsmeteo):  # noqa: ARG001
    """Ответ OpenMeteo корректно маппится в ForecastSchema."""
    forecast = await OpenMeteoWeatherManager().get_weather("Москва")

    assert forecast.location == "Москва"
    assert forecast.temperature == 3.5
    assert forecast.feels_like == 1.0
    assert forecast.humidity == 80
    assert forecast.cloud_cover == 40
    assert forecast.wind_speed == 5.0
    assert forecast.wind_direction == "EAST"
    assert forecast.pressure == 1010.0
    assert forecast.visibility == 12000.0
    # weather_code=61 -> «Небольшой дождь»/RAIN из WMO_RU_MAP.
    assert forecast.description == "Небольшой дождь"
    assert forecast.kind == "RAIN"

    assert len(forecast.daily_forecasts) == 2
    first = forecast.daily_forecasts[0]
    assert first.date == "2026-01-02"
    assert first.highest_temperature == 5.0
    assert first.lowest_temperature == -1.0
    assert first.temperature == 2.0


@pytest.mark.asyncio
async def test_get_weather_requests_coordinates_and_fields(fake_xsmeteo):
    """Провайдер ищет локацию и запрашивает прогноз по её координатам."""
    await OpenMeteoWeatherManager().get_weather("Москва")

    assert fake_xsmeteo.search_names == [("Москва", 1)]
    kwargs = fake_xsmeteo.forecast_kwargs
    assert kwargs is not None
    assert kwargs["latitude"] == 55.75
    assert kwargs["longitude"] == 37.61
    assert kwargs["timezone"] == "auto"
    assert "temperature_2m" in kwargs["current"]
    assert "weather_code" in kwargs["current"]
    assert "temperature_2m_max" in kwargs["daily"]


@pytest.mark.asyncio
async def test_geolocation_is_cached(fake_xsmeteo):
    """Повторный поиск координат не обращается к API (кеш в памяти)."""
    first = await OpenMeteoWeatherManager._get_geolocation("Москва")  # noqa: SLF001
    second = await OpenMeteoWeatherManager._get_geolocation("Москва")  # noqa: SLF001

    assert first == second == (55.75, 37.61)
    assert fake_xsmeteo.search_names == [("Москва", 1)]


@pytest.mark.asyncio
async def test_geolocation_not_found_raises_404(fake_xsmeteo):
    """Пустой результат геокодинга превращается в 404."""
    fake_xsmeteo.geocoding = _FakeGeocodingResponse([])

    with pytest.raises(HTTPException) as exc:
        await OpenMeteoWeatherManager._get_geolocation("Атлантида")  # noqa: SLF001

    assert exc.value.status_code == 404


@pytest.mark.asyncio
async def test_geolocation_http_error_raises_400(fake_xsmeteo):
    """Сбой геокодинга (HTTPError) превращается в 400."""
    fake_xsmeteo.search_error = HTTPError("boom", 500)

    with pytest.raises(HTTPException) as exc:
        await OpenMeteoWeatherManager._get_geolocation("Москва")  # noqa: SLF001

    assert exc.value.status_code == 400


@pytest.mark.asyncio
async def test_forecast_http_error_raises_503(fake_xsmeteo):
    """Сбой получения прогноза (HTTPError) превращается в 503."""
    fake_xsmeteo.forecast_error = HTTPError("boom", 500)

    with pytest.raises(HTTPException) as exc:
        await OpenMeteoWeatherManager().get_weather("Москва")

    assert exc.value.status_code == 503


@pytest.mark.asyncio
async def test_unknown_weather_code_falls_back(fake_xsmeteo):
    """Неизвестный код WMO отдаёт безопасное описание-заглушку."""
    fake_xsmeteo.current["weather_code"] = 999

    forecast = await OpenMeteoWeatherManager().get_weather("Москва")

    assert forecast.kind == "unknown"
    assert forecast.description == "Неизвестный тип погоды"


@pytest.mark.asyncio
async def test_daily_forecast_index_error_is_skipped(fake_xsmeteo):
    """Несогласованная длина дневных массивов не роняет парсинг."""
    fake_xsmeteo.daily = {
        "time": ["2026-01-02", "2026-01-03"],
        "temperature_2m_max": [5.0],
        "temperature_2m_min": [-1.0],
        "temperature_2m_mean": [2.0],
    }

    forecast = await OpenMeteoWeatherManager().get_weather("Москва")

    # Валидный первый день попал в результат, второй пропущен без исключения.
    assert len(forecast.daily_forecasts) == 1
    assert forecast.daily_forecasts[0].date == "2026-01-02"


@pytest.mark.asyncio
async def test_no_daily_returns_empty_list(fake_xsmeteo):
    """Отсутствие дневного блока не ломает ответ."""
    fake_xsmeteo.daily = None

    forecast = await OpenMeteoWeatherManager().get_weather("Москва")

    assert forecast.daily_forecasts == []


@pytest.mark.asyncio
async def test_use_cache_passes_timeout(fake_xsmeteo):
    """При use_cache=True клиенту задаётся ограниченный таймаут."""
    await OpenMeteoWeatherManager().get_weather("Москва", use_cache=True)

    assert len(fake_xsmeteo.instances) == 2
    assert all("timeout" in instance.kwargs for instance in fake_xsmeteo.instances)


@pytest.mark.asyncio
async def test_without_use_cache_no_timeout(fake_xsmeteo):
    """Без use_cache клиент создаётся с таймаутом по умолчанию библиотеки."""
    await OpenMeteoWeatherManager().get_weather("Москва", use_cache=False)

    assert len(fake_xsmeteo.instances) == 2
    assert all("timeout" not in instance.kwargs for instance in fake_xsmeteo.instances)


@pytest.mark.parametrize(
    ("deg", "expected"),
    [
        (None, None),
        (0.0, "NORTH"),
        (22.5, "NORTH_NORTHEAST"),
        (45.0, "NORTHEAST"),
        (90.0, "EAST"),
        (180.0, "SOUTH"),
        (270.0, "WEST"),
        (360.0, "NORTH"),
    ],
)
def test_degrees_to_en(deg, expected):
    """Градусы направления ветра переводятся в строковые румбы."""
    assert OpenMeteoWeatherManager.degrees_to_en(deg) == expected
