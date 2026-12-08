import HomeButton from "../components/HomeButton";
import WeatherIcon from "../components/icons/WeatherIcon";
import { useWeatherForecast } from "../hooks/useWeather";
import { WeatherRequestError } from "../services/weather";

interface WeatherViewProps {
  onHome: () => void;
}

/**
 * Эмодзи для типа погоды (python-weather Kind).
 */
function kindEmoji(kind: string | null): string {
  if (!kind) {
    return "🌡️";
  }
  if (kind.includes("THUNDER")) {
    return "⛈️";
  }
  if (
    kind.includes("SNOW") ||
    kind.includes("BLIZZARD") ||
    kind.includes("ICE_PELLETS")
  ) {
    return "❄️";
  }
  if (kind.includes("SLEET")) {
    return "🌨️";
  }
  if (
    kind.includes("RAIN") ||
    kind.includes("DRIZZLE") ||
    kind.includes("SHOWER")
  ) {
    return "🌧️";
  }
  if (
    kind.includes("FOG") ||
    kind.includes("MIST") ||
    kind.includes("HAZE") ||
    kind.includes("SMOKE") ||
    kind.includes("SMOG")
  ) {
    return "🌫️";
  }
  if (kind.includes("DUST") || kind.includes("SAND")) {
    return "🌪️";
  }
  if (kind === "SUNNY") {
    return "☀️";
  }
  if (kind === "PARTLY_CLOUDY") {
    return "⛅";
  }
  if (kind === "CLOUDY" || kind === "OVERCAST") {
    return "☁️";
  }
  return "🌡️";
}

function formatDate(value: string | null): string {
  if (!value) {
    return "";
  }
  const date =
    value.length === 10 ? new Date(`${value}T00:00:00`) : new Date(value);
  if (Number.isNaN(date.getTime())) {
    return value;
  }
  return date.toLocaleDateString("ru-RU", {
    weekday: "short",
    day: "numeric",
    month: "short",
  });
}

function formatTime(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) {
    return value;
  }
  return date.toLocaleTimeString("ru-RU", {
    hour: "2-digit",
    minute: "2-digit",
  });
}

function temperature(value: number | null): string {
  return value === null ? "—" : `${Math.round(value)}°C`;
}

/** Человекочитаемое описание ошибки загрузки прогноза. */
function describeError(error: unknown): { title: string; hint: string } {
  const status =
    error instanceof WeatherRequestError ? error.status : undefined;
  if (status === 404) {
    return {
      title: "Погода отключена в настройках",
      hint: "Включите сервис погоды в админ-панели.",
    };
  }
  if (status === 503) {
    return {
      title: "Сервис погоды временно недоступен",
      hint: "Свежий прогноз получить не удалось. Попробуйте обновить позже.",
    };
  }
  return {
    title: "Не удалось загрузить прогноз погоды",
    hint:
      error instanceof Error && error.message
        ? error.message
        : "Проверьте подключение к интернету.",
  };
}

/** Экран прогноза погоды с офлайн-фолбэком на кеш бэкенда. */
export default function WeatherView({ onHome }: WeatherViewProps) {
  const { data, error, isLoading, isFetching, isError, refetch } =
    useWeatherForecast();
  const forecast = data?.forecast;
  const daily = forecast?.daily_forecasts ?? [];
  const errorInfo = describeError(error);

  return (
    <section className="weather">
      <header className="weather__topbar">
        <HomeButton onHome={onHome} />
      </header>

      <div className="weather__body">
        {isLoading && <p className="weather__message">Загрузка прогноза…</p>}

        {isError && !forecast && !isLoading && (
          <>
            <WeatherIcon size={96} />
            <p className="weather__message">{errorInfo.title}</p>
            <p className="weather__hint">{errorInfo.hint}</p>
            <button
              type="button"
              className="weather__retry"
              onClick={() => void refetch()}
              disabled={isFetching}
            >
              {isFetching ? "Обновление…" : "Повторить"}
            </button>
          </>
        )}

        {isError && forecast && (
          <p className="weather__warning">
            Не удалось обновить прогноз: {errorInfo.hint}
          </p>
        )}

        {data && forecast && (
          <>
            <div className="weather__current">
              <span className="weather__emoji" aria-hidden="true">
                {kindEmoji(forecast.kind)}
              </span>
              <div className="weather__current-text">
                <p className="weather__location">
                  {forecast.location ?? "Погода"}
                </p>
                <p className="weather__temperature">
                  {temperature(forecast.temperature)}
                </p>
                <p className="weather__description">
                  {forecast.description ?? ""}
                </p>
              </div>
            </div>

            <dl className="weather__details">
              <div className="weather__detail">
                <dt>Ощущается</dt>
                <dd>{temperature(forecast.feels_like)}</dd>
              </div>
              <div className="weather__detail">
                <dt>Влажность</dt>
                <dd>
                  {forecast.humidity === null ? "—" : `${forecast.humidity}%`}
                </dd>
              </div>
              <div className="weather__detail">
                <dt>Ветер</dt>
                <dd>
                  {forecast.wind_speed === null
                    ? "—"
                    : `${Math.round(forecast.wind_speed)} км/ч`}
                </dd>
              </div>
            </dl>

            {daily.length > 0 && (
              <ul className="weather__daily">
                {daily.slice(0, 5).map((day, index) => (
                  <li key={day.date ?? `day-${index}`} className="weather__day">
                    <span className="weather__day-date">
                      {formatDate(day.date)}
                    </span>
                    <span className="weather__day-temp">
                      {day.lowest_temperature === null
                        ? "—"
                        : `${Math.round(day.lowest_temperature)}°`}{" "}
                      /{" "}
                      {day.highest_temperature === null
                        ? "—"
                        : `${Math.round(day.highest_temperature)}°`}
                    </span>
                  </li>
                ))}
              </ul>
            )}

            <p className="weather__updated">
              {data.is_stale ? "Данные могли устареть · " : ""}
              Обновлено: {formatTime(data.fetched_at)}
              {isFetching ? " · обновление…" : ""}
            </p>
          </>
        )}
      </div>
    </section>
  );
}
