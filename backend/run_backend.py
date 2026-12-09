"""Точка входа standalone-сборки Python-бэкенда (PyInstaller).

В dev-режиме бэкенд запускается через `poetry run uvicorn src.main:app`.
При упаковке в один `.exe` импорт по строке `"src.main:app"` ненадёжен,
поэтому здесь используется явный импорт объекта `app` и вызов uvicorn
программно — это гарантирует корректную работу внутри PyInstaller.

Параметры (порт/хост/каталог данных/сертификат) приходят через переменные
окружения, которые задаёт Rust-оболочка Tauri (`BACKEND_*`,
`SCHOOL_KIOSK_DATA_DIR`).

Дополнительно поддерживается служебный режим `--generate-cert DIR`, который
использует установщик (см. `src-tauri/windows/install-cert.ps1`) для создания
самоподписанного HTTPS-сертификата на машине пользователя.
"""

import sys


def main() -> None:
    argv = sys.argv[1:]

    # Служебный режим генерации сертификата: не поднимаем приложение и не
    # импортируем тяжёлые модули (src.main, БД).
    if argv and argv[0] == "--generate-cert":
        from src.core.certgen import main as cert_main

        raise SystemExit(cert_main(argv))

    import uvicorn
    from src.core.config import settings
    from src.core.http_redirect import start_http_redirect
    from src.main import app

    ssl_kwargs: dict = {}
    if settings.tls_enabled:
        ssl_kwargs["ssl_certfile"] = settings.ssl_certfile
        ssl_kwargs["ssl_keyfile"] = settings.ssl_keyfile
        if settings.http_redirect_port:
            start_http_redirect(settings.http_redirect_port, settings.server_port)

    uvicorn.run(
        app,
        host=settings.server_host,
        port=settings.server_port,
        reload=False,
        log_level=settings.log_level.lower(),
        **ssl_kwargs,
    )


if __name__ == "__main__":
    main()
