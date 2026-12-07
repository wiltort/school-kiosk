from datetime import datetime
from typing import Any
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from src.models import WeatherForecast


class WeatherForecastRepository:
    """Репозиторий кеша прогноза погоды."""

    model = WeatherForecast

    async def get(
        self, session: AsyncSession, *, location: str, api: str
    ) -> WeatherForecast | None:
        """Возвращает кеш прогноза для пары локация + провайдер."""
        query = select(self.model).where(
            self.model.location == location,
            self.model.api == api,
        )
        result = await session.execute(query)
        return result.scalar_one_or_none()

    async def upsert(
        self,
        session: AsyncSession,
        *,
        location: str,
        api: str,
        payload: dict[str, Any],
        fetched_at: datetime,
        expires_at: datetime,
    ) -> WeatherForecast:
        """Создаёт или обновляет кеш прогноза атомарно.

        Используется SQLite ``INSERT ... ON CONFLICT(location, api) DO UPDATE``,
        поэтому одновременные обновления одного кеша не приводят к
        ``IntegrityError`` на уникальном ограничении.
        """
        stmt = (
            sqlite_insert(self.model)
            .values(
                id=uuid4(),
                location=location,
                api=api,
                payload=payload,
                fetched_at=fetched_at,
                expires_at=expires_at,
            )
            .on_conflict_do_update(
                index_elements=[self.model.location, self.model.api],
                set_={
                    "payload": payload,
                    "fetched_at": fetched_at,
                    "expires_at": expires_at,
                },
            )
            .returning(self.model)
        )
        result = await session.execute(stmt)
        return result.scalar_one()
