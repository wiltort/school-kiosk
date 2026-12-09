import logging
import sys
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi_crons import Crons, SQLiteStateBackend

from src.apps import apps_router
from src.apps.admin import autostart
from src.apps.settings.managers import SettingsManager
from src.apps.settings.repositories import SettingsRepository
from src.apps.settings.seed import seed_all
from src.core.app_settings import APP_SETTINGS_FILE
from src.core.config import runtime_paths, settings
from src.core.database import DBDependency, get_db_dependency
from src.core.http_redirect import start_http_redirect
from src.core.logging_setup import setup_logging
from src.core.migrations import _resource_dir, apply_schema
from src.core.settings_schema import SettingsKey
from src.tasks.crontab import register_cron_jobs

logger = logging.getLogger(__name__)


def _init_logging():
    """Инициализирует логирование: консоль + файл `<data_dir>/logs/backend.log`."""
    setup_logging(
        data_dir=settings.data_dir,
        level=settings.log_level,
        log_format=settings.log_format,
        datefmt=settings.date_format,
    )


_init_logging()
logger.info("=== School Kiosk backend: запуск ===")
logger.info(
    "version=%s debug=%s frozen=%s py=%s",
    settings.app_version,
    settings.debug,
    getattr(sys, "frozen", False),
    sys.version.split()[0],
)
logger.info("data_dir=%s", settings.data_dir)
logger.info("database_url=%s", settings.database_url)
logger.info("frontend_dir=%s", settings.frontend_dir)
logger.info("migrations_resources=%s", _resource_dir())

crons = Crons(
    state_backend=SQLiteStateBackend(db_path=str(settings.data_dir / "cron_state.db"))
)


async def _resolve_runtime_path(
    manager: SettingsManager,
    key: SettingsKey,
    fallback: Path,
) -> Path:
    """Возвращает путь из настроек либо фолбэк, если значение не задано."""
    stored = await manager.get_str(key)
    return Path(stored).expanduser() if stored else fallback


async def _bootstrap_runtime(db: DBDependency) -> None:
    """Загружает настройки из БД и применяет их к процессу."""

    legacy_file = settings.data_dir / APP_SETTINGS_FILE
    if not legacy_file.is_file():
        legacy_file = settings.legacy_settings_file
    await seed_all(db, legacy_file=legacy_file)
    manager = SettingsManager(db=db, repo=SettingsRepository())
    await manager.ensure_defaults()

    runtime_paths.static_dir = None
    runtime_paths.local_image_dir = None
    static_dir = await _resolve_runtime_path(
        manager, SettingsKey.SYSTEM_STATIC_DIR, settings.static_dir
    )
    local_image_dir = await _resolve_runtime_path(
        manager, SettingsKey.SYSTEM_LOCAL_IMAGE_DIR, settings.local_image_dir
    )
    runtime_paths.static_dir = static_dir
    runtime_paths.local_image_dir = local_image_dir
    static_dir.mkdir(parents=True, exist_ok=True)
    local_image_dir.mkdir(parents=True, exist_ok=True)

    if autostart.is_supported() and await manager.get_bool(
        SettingsKey.SYSTEM_AUTOSTART
    ):
        autostart.set_enabled(True)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    db = get_db_dependency()
    if db.db_engine is not None:
        try:
            await apply_schema(db.db_engine)
        except Exception:
            logger.exception(
                "Ошибка применения схемы БД при старте — бэкенд завершает работу"
            )
            raise
        finally:
            _init_logging()
        await _bootstrap_runtime(db)
    if settings.cron_enabled:
        register_cron_jobs(crons)
        await crons.start()
    try:
        yield
    finally:
        if settings.cron_enabled:
            await crons.stop()
        if db.db_engine is not None:
            await db.db_engine.dispose()


def create_app() -> FastAPI:
    """Create and configure the FastAPI application."""
    app: FastAPI = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        description=settings.app_description,
        lifespan=lifespan,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.middleware("http")
    async def _log_api_requests(request: Request, call_next):
        """Диагностика: логирует все API-запросы (метод, путь, статус, origin)."""
        response = await call_next(request)
        if request.url.path.startswith("/api/"):
            logger.info(
                "HTTP %s %s -> %s origin=%s ua=%s",
                request.method,
                request.url.path,
                response.status_code,
                request.headers.get("origin"),
                request.headers.get("user-agent", "")[:80],
            )
        return response

    app.include_router(apps_router)

    settings.data_dir.mkdir(parents=True, exist_ok=True)

    _mount_uploads(app)
    _mount_cert(app)
    _mount_spa(app)

    return app


def _mount_uploads(app: FastAPI) -> None:
    """Раздаёт загруженную статику (изображения) из каталога настроек.

    Каталог статики задаётся настройкой в БД и известен только после старта
    приложения (lifespan), поэтому вместо ``StaticFiles`` (фиксирует каталог
    при создании) используется маршрут, который разрешает путь на каждый
    запрос через :attr:`settings.static_dir`.

    Критично: маршрут регистрируется **до** SPA-fallback ``/{full_path:path}``
    в :func:`_mount_spa`. Starlette матчит маршруты по порядку, и если
    catch-all зарегистрирован раньше, он перехватывает ``/uploads/...`` и
    отдаёт ``index.html`` вместо файла — в киоске картинки «не загружаются».
    """

    @app.api_route(
        f"{settings.upload_url}/{{file_path:path}}",
        methods=["GET", "HEAD"],
        include_in_schema=False,
        name="uploads",
    )
    def serve_upload(file_path: str):
        root = settings.static_dir.resolve()
        target = (root / file_path).resolve()
        if not target.is_relative_to(root) or not target.is_file():
            raise HTTPException(status_code=404, detail="Not Found")
        return FileResponse(target)


def _mount_cert(app: FastAPI) -> None:
    """Отдаёт публичный сертификат (`/cert.pem`) для доверия на других устройствах.

    Нужен, чтобы устройство в локальной сети могло скачать самоподписанный
    сертификат киоска и добавить его в доверенные, после чего HTTPS-страница
    откроется без предупреждения браузера. Регистрируется до SPA-fallback,
    иначе catch-all перехватил бы путь.
    """
    cert_path = settings.ssl_certfile
    if not cert_path:
        return
    path = Path(cert_path)

    @app.get("/cert.pem", include_in_schema=False, name="cert_pem")
    def cert_pem():
        if not path.is_file():
            raise HTTPException(status_code=404, detail="Not Found")
        return FileResponse(
            path,
            media_type="application/x-pem-file",
            filename="school-kiosk.pem",
        )


def _mount_spa(app: FastAPI) -> None:
    """Раздаёт собранный фронтенд (SPA) по HTTP, если он собран."""
    index_file = settings.frontend_dir / "index.html"
    if not index_file.is_file():

        @app.get("/", tags=["root"])
        def root():
            return {"message": "Backend service is running."}

        return

    assets_dir = settings.frontend_dir / "assets"
    if assets_dir.is_dir():
        app.mount(
            "/assets",
            StaticFiles(directory=str(assets_dir)),
            name="assets",
        )
    spa_headers = {
        "Cache-Control": "no-cache, no-store, must-revalidate",
        "Pragma": "no-cache",
        "Expires": "0",
    }

    @app.get("/", include_in_schema=False)
    def root_spa():
        return FileResponse(index_file, headers=spa_headers)

    @app.get("/{full_path:path}", include_in_schema=False)
    def spa_fallback(full_path: str):
        if full_path.startswith("api/"):
            return JSONResponse(status_code=404, content={"detail": "Not Found"})
        return FileResponse(index_file, headers=spa_headers)


app = create_app()


def start():
    import uvicorn

    ssl_kwargs: dict = {}
    if settings.tls_enabled:
        ssl_kwargs["ssl_certfile"] = settings.ssl_certfile
        ssl_kwargs["ssl_keyfile"] = settings.ssl_keyfile
        if settings.http_redirect_port:
            start_http_redirect(settings.http_redirect_port, settings.server_port)

    uvicorn.run(
        app="src.main:app",
        host=settings.server_host,
        port=settings.server_port,
        reload=settings.debug,
        **ssl_kwargs,
    )
