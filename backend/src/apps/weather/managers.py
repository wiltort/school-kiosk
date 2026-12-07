"""Провайдеры прогноза погоды и сервис кеширования."""

import asyncio
import logging
import time
from abc import ABC, abstractmethod
from datetime import UTC, datetime, timedelta
from typing import Annotated

import aiohttp
import python_weather
from fastapi import Depends, HTTPException, status
from xsmeteo import AsyncXSMeteo, ForecastResponse, HTTPError

from src.apps.settings.managers import SettingsManager
from src.apps.weather.repositories import WeatherForecastRepository
from src.apps.weather.schemas import (
    DailyForecast,
    ForecastSchema,
    WeatherResponse,
)
from src.core.database import DBDependency, get_db_dependency
from src.core.settings_schema import SettingsKey
from src.enums.weather_api import WeatherAPIEnum
from src.models import WeatherForecast
from src.utils.retry import with_retry_commit

logger = logging.getLogger(__name__)


WMO_RU_MAP = {
    0: ("Ясно", "SUNNY"),
    1: ("Преимущественно ясно", "SUNNY"),
    2: ("Переменная облачность", "PARTLY_CLOUDY"),
    3: ("Пасмурно", "CLOUDY"),
    45: ("Туман", "FOG"),
    48: ("Туман с изморозью", "FOG"),
    51: ("Слабая морось", "DRIZZLE"),
    53: ("Умеренная морось", "DRIZZLE"),
    55: ("Сильная морось", "DRIZZLE"),
    56: ("Слабая ледяная морось", "DRIZZLE"),
    57: ("Сильная ледяная морось", "DRIZZLE"),
    61: ("Небольшой дождь", "RAIN"),
    63: ("Умеренный дождь", "RAIN"),
    65: ("Сильный дождь", "RAIN"),
    66: ("Небольшой ледяной дождь", "RAIN"),
    67: ("Сильный ледяной дождь", "RAIN"),
    71: ("Небольшой снег", "SNOW"),
    73: ("Умеренный снег", "SNOW"),
    75: ("Сильный снег", "SNOW"),
    77: ("Снежные зёрна", "SNOW"),
    80: ("Небольшие ливни", "RAIN"),
    81: ("Умеренные ливни", "RAIN"),
    82: ("Сильные ливни", "RAIN"),
    85: ("Небольшие снегопады", "SNOW"),
    86: ("Сильные снегопады", "SNOW"),
    95: ("Гроза", "THUNDER"),
    96: ("Гроза с небольшим градом", "THUNDER"),
    99: ("Гроза с сильным градом", "THUNDER"),
}


class AbstractWeatherManager(ABC):
    """Интерфейс провайдера прогноза погоды."""

    name: str

    @abstractmethod
    async def get_weather(self, location: str, use_cache: bool) -> ForecastSchema:
        """Возвращает прогноз для указанной локации."""


def _enum_name(value: object) -> str | None:
    """Возвращает имя enum-значения либо ``None``."""
    if value is None:
        return None
    return getattr(value, "name", str(value))


class WttrWeatherManager(AbstractWeatherManager):
    """Провайдер wttr.in через библиотеку ``python-weather``."""

    name = WeatherAPIEnum.WTTR.value

    _timeout = aiohttp.ClientTimeout(
        total=75.0,
        sock_connect=15.0,
        sock_read=60.0,
    )
    _max_attempts = 3
    _retry_backoff = (3.0, 6.0)

    async def get_weather(
        self, location: str, use_cache: bool = False
    ) -> ForecastSchema:

        max_attempts = 1 if use_cache else self._max_attempts
        for attempt in range(1, max_attempts + 1):
            started = time.perf_counter()
            try:
                timeout = 10 if use_cache else None
                forecast = await self._fetch(location, timeout=timeout)
            except (TimeoutError, aiohttp.ClientError) as exc:
                logger.warning(
                    "Запрос к wttr.in не удался (попытка %d/%d): "
                    "location=%s elapsed=%.2fs: %r",
                    attempt,
                    max_attempts,
                    location,
                    time.perf_counter() - started,
                    exc,
                )
                if attempt >= max_attempts:
                    raise
                await asyncio.sleep(self._retry_backoff[attempt - 1])
            else:
                logger.info(
                    "Ответ wttr.in получен (попытка %d/%d): location=%s elapsed=%.2fs",
                    attempt,
                    max_attempts,
                    location,
                    time.perf_counter() - started,
                )
                return forecast

        raise AssertionError("unreachable: get_weather loop must return or raise")

    async def _fetch(self, location: str, timeout: int | None = None) -> ForecastSchema:
        """Выполняет один запрос к wttr.in и маппит ответ библиотеки."""
        async with (
            aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=timeout)
                if timeout is not None
                else self._timeout,
                connector=aiohttp.TCPConnector(),
            ) as session,
            python_weather.Client(
                unit=python_weather.METRIC,
                locale=python_weather.enums.Locale.RUSSIAN,
                session=session,
                max_retries=1,
            ) as client,
        ):
            forecast = await client.get(location)
        return ForecastSchema(
            location=forecast.location,
            description=forecast.description,
            kind=_enum_name(forecast.kind),
            temperature=forecast.temperature,
            feels_like=forecast.feels_like,
            humidity=forecast.humidity,
            cloud_cover=forecast.cloud_cover,
            wind_speed=forecast.wind_speed,
            wind_direction=_enum_name(forecast.wind_direction),
            precipitation=forecast.precipitation,
            pressure=forecast.pressure,
            visibility=forecast.visibility,
            ultraviolet=_enum_name(forecast.ultraviolet),
            daily_forecasts=[
                DailyForecast(
                    date=item.date.isoformat() if item.date else None,
                    highest_temperature=item.highest_temperature,
                    lowest_temperature=item.lowest_temperature,
                    temperature=item.temperature,
                )
                for item in forecast.daily_forecasts
            ],
        )


async def get_weather_provider(
    settings_manager: Annotated[SettingsManager, Depends()],
) -> AbstractWeatherManager:
    """Возвращает провайдера погоды согласно настройке ``weather.api``."""
    name = await settings_manager.get(SettingsKey.WEATHER_API)
    for provider in (WttrWeatherManager, OpenMeteoWeatherManager):
        if provider.name == name:
            return provider()
    logger.warning(
        "Неизвестный weather.api=%r, использую провайдера по умолчанию %r",
        name,
        WttrWeatherManager.name,
    )
    return WttrWeatherManager()


_refresh_locks: dict[tuple[str, str], asyncio.Lock] = {}


def _get_refresh_lock(location: str, api: str) -> asyncio.Lock:
    """Возвращает lock обновления кеша для пары ``(location, api)``.

    Сериализует одновременные обновления одного и того же кеша в пределах
    процесса. Без него два запроса на пустом кеше параллельно вставляют
    строку в ``weather_forecasts`` и второй падает на
    ``UNIQUE(location, api)``. Лок также убирает дублирующий запрос
    к провайдеру.
    """
    key = (location, api)
    lock = _refresh_locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _refresh_locks[key] = lock
    return lock


class WeatherManager:
    """Отдаёт прогноз с кешированием и фолбэком на устаревшие данные."""

    def __init__(
        self,
        db: Annotated[DBDependency, Depends(get_db_dependency)],
        settings_manager: Annotated[SettingsManager, Depends()],
        repo: Annotated[WeatherForecastRepository, Depends()],
        provider: Annotated[AbstractWeatherManager, Depends(get_weather_provider)],
    ) -> None:
        self.db = db
        self.settings_manager = settings_manager
        self.repo = repo
        self.provider = provider

    async def get_forecast(
        self,
        *,
        force: bool = False,
        require_enabled: bool = False,
        use_cache: bool = False,
    ) -> WeatherResponse:
        """Возвращает прогноз из кеша или от провайдера.

        Args:
            force: Игнорировать TTL кеша и запросить провайдера.
            require_enabled: Вернуть 404, если погода отключена в настройках.

        Raises:
            HTTPException: 404, если погода отключена; 503, если провайдер
                недоступен и кеша нет.
        """
        if require_enabled and not await self.settings_manager.get_bool(
            SettingsKey.WEATHER_ENABLED
        ):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Погода отключена в настройках",
            )

        location, api, cached, now = await self._load_cache()

        if cached is not None and not force and self._is_fresh(cached, now):
            return self._response(cached, is_stale=False)

        if use_cache and cached is not None and not force:
            return self._response(cached, is_stale=True)

        async with _get_refresh_lock(location, api):
            location, api, cached, now = await self._load_cache()
            if cached is not None and not force and self._is_fresh(cached, now):
                return self._response(cached, is_stale=False)

            if use_cache and cached is not None and not force:
                return self._response(cached, is_stale=True)

            try:
                forecast = await self.provider.get_weather(
                    location, use_cache=use_cache
                )
            except Exception as exc:
                logger.warning("Провайдер погоды недоступен: %s", exc)
                if cached is not None:
                    logger.info(
                        "Отдан устаревший прогноз: location=%s fetched_at=%s "
                        "expires_at=%s",
                        cached.location,
                        cached.fetched_at,
                        cached.expires_at,
                    )
                    return self._response(cached, is_stale=True)
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail="Не удалось получить прогноз погоды",
                ) from exc

            interval = max(
                1,
                await self.settings_manager.get_int(
                    SettingsKey.WEATHER_REFRESH_INTERVAL
                ),
            )
            fetched_at = datetime.now(UTC)
            expires_at = fetched_at + timedelta(minutes=interval)
            async with self.db.db_session() as session:
                row = await self.repo.upsert(
                    session,
                    location=location,
                    api=api,
                    payload=forecast.model_dump(mode="json"),
                    fetched_at=fetched_at,
                    expires_at=expires_at,
                )
                await with_retry_commit(session)
            logger.info(
                "Прогноз погоды обновлён: location=%s fetched_at=%s expires_at=%s",
                row.location,
                row.fetched_at,
                row.expires_at,
            )
            return self._response(row, is_stale=False)

    async def refresh_if_enabled(self) -> WeatherResponse | None:
        """Обновляет прогноз для cron, только если кеш устарел.

        Задача планировщика запускается часто (каждые 5 минут), но провайдер
        опрашивается только после истечения TTL из настройки
        ``weather.refresh_interval_minutes``.

        Returns:
            ``None``, если погода отключена или кеш ещё свежий. Иначе —
            ответ провайдера; при его недоступности это устаревший кеш
            с ``is_stale=True``.
        """
        if not await self.settings_manager.get_bool(SettingsKey.WEATHER_ENABLED):
            return None

        _, _, cached, now = await self._load_cache()
        if self._is_fresh(cached, now):
            return None

        return await self.get_forecast(force=True)

    async def _load_cache(
        self,
    ) -> tuple[str, str, WeatherForecast | None, datetime]:
        """Читает локацию, провайдера и текущий кеш прогноза."""
        location = (
            await self.settings_manager.get_str(SettingsKey.WEATHER_LOCATION)
            or "Москва"
        )
        api = (
            await self.settings_manager.get(SettingsKey.WEATHER_API)
            or WeatherAPIEnum.WTTR.value
        )
        now = datetime.now(UTC)
        async with self.db.db_session() as session:
            cached = await self.repo.get(session, location=location, api=api)
        return location, api, cached, now

    @staticmethod
    def _is_fresh(cached: WeatherForecast | None, now: datetime) -> bool:
        """True, если кеш существует и его TTL ещё не истёк."""
        return cached is not None and cached.expires_at > now

    @staticmethod
    def _response(row: WeatherForecast, *, is_stale: bool) -> WeatherResponse:
        return WeatherResponse(
            forecast=ForecastSchema.model_validate(row.payload),
            fetched_at=row.fetched_at,
            expires_at=row.expires_at,
            is_stale=is_stale,
            source=row.api,
        )


_GEOLOCATION_CACHE: dict[str, tuple[float, float]] = {}


class OpenMeteoWeatherManager(AbstractWeatherManager):
    """Менеджер погоды через OpenMeteo."""

    name = WeatherAPIEnum.OPENMETEO.value

    @staticmethod
    async def _get_geolocation(
        location: str, timeout: float | None = None
    ) -> tuple[float, float]:
        """Возвращает координаты локации, кешируя результат в памяти."""
        cached = _GEOLOCATION_CACHE.get(location)
        if cached is not None:
            return cached
        params = {}
        if timeout is not None:
            params["timeout"] = timeout
        async with AsyncXSMeteo(**params) as client:
            try:
                geolocs = await client.search_locations(name=location, count=1)
            except HTTPError as exc:
                logger.warning("Ошибка поиска локации: %s", exc)
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Ошибка поиска локации: {location}",
                ) from exc
        if not geolocs or not geolocs.results:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Не найдена локация {location}",
            )
        city = geolocs.results[0]
        coords = (city.latitude, city.longitude)
        _GEOLOCATION_CACHE[location] = coords
        return coords

    @staticmethod
    def degrees_to_en(deg: float | None) -> str | None:
        if deg is None:
            return None
        dirs = [
            "NORTH",
            "NORTH_NORTHEAST",
            "NORTHEAST",
            "EAST_NORTHEAST",
            "EAST",
            "EAST_SOUTHEAST",
            "SOUTHEAST",
            "SOUTH_SOUTHEAST",
            "SOUTH",
            "SOUTH_SOUTHWEST",
            "SOUTHWEST",
            "WEST_SOUTHWEST",
            "WEST",
            "WEST_NORTHWEST",
            "NORTHWEST",
            "NORTH_NORTHWEST",
        ]
        idx = int((deg + 11.25) / 22.5) % 16
        return dirs[idx]

    async def get_weather(
        self, location: str, use_cache: bool = False
    ) -> ForecastSchema:
        started = time.perf_counter()
        params = {}
        if use_cache:
            params["timeout"] = 10.0
        lat, lon = await OpenMeteoWeatherManager._get_geolocation(location, **params)
        if use_cache:
            params["timeout"] = 14 - (time.perf_counter() - started)

        async with AsyncXSMeteo(**params) as client:
            try:
                forecast: ForecastResponse = await client.get_forecast(
                    latitude=lat,
                    longitude=lon,
                    current=[
                        "temperature_2m",
                        "apparent_temperature",
                        "relative_humidity_2m",
                        "cloud_cover",
                        "wind_speed_10m",
                        "wind_direction_10m",
                        "precipitation",
                        "pressure_msl",
                        "visibility",
                        "weather_code",
                    ],
                    daily=[
                        "weather_code",
                        "temperature_2m_max",
                        "temperature_2m_min",
                        "temperature_2m_mean",
                    ],
                    timezone="auto",
                )
            except HTTPError as exc:
                logger.warning(
                    "Ошибка получения прогноза OpenMeteo, elapsed=%.2fs: %s",
                    time.perf_counter() - started,
                    exc,
                )
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail=f"Ошибка получения прогноза OpenMeteo: {location}",
                ) from exc
            else:
                logger.info(
                    "Получен прогноз погоды от OpenMeteo, elapsed=%.2fs",
                    time.perf_counter() - started,
                )

            current = forecast.current
            daily = forecast.daily
            daily_forecasts = []
            if daily and daily.get("time"):
                for i, date_str in enumerate(daily["time"]):
                    try:
                        daily_forecasts.append(
                            DailyForecast(
                                date=str(date_str) if date_str else "",
                                highest_temperature=float(
                                    daily.get("temperature_2m_max")[i]
                                )
                                if daily.get("temperature_2m_max")
                                else 0,
                                lowest_temperature=daily.get("temperature_2m_min")[i],
                                temperature=daily.get("temperature_2m_mean")[i],
                            )
                        )
                    except IndexError:
                        logger.warning("Ошибка парсинга ответа от OpenMeteo")
            try:
                descr, kind = WMO_RU_MAP.get(
                    current.get("weather_code"), ("Неизвестный тип погоды", "unknown")
                )
            except Exception:
                logger.warning("Ошибка парсинга ответа от OpenMeteo")
                descr, kind = "Неизвестный тип погоды", "unknown"

            return ForecastSchema(
                location=location,
                description=descr,
                kind=kind,
                temperature=current.get("temperature_2m"),
                feels_like=current.get("apparent_temperature"),
                humidity=current.get("relative_humidity_2m"),
                cloud_cover=current.get("cloud_cover"),
                wind_speed=current.get("wind_speed_10m"),
                wind_direction=OpenMeteoWeatherManager.degrees_to_en(
                    current.get("wind_direction_10m")
                ),
                precipitation=current.get("precipitation"),
                pressure=current.get("pressure_msl"),
                visibility=current.get("visibility"),
                daily_forecasts=daily_forecasts,
            )
