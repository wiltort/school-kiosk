"""Точка входа standalone-сборки Python-бэкенда (PyInstaller)."""

import sys


def main() -> None:
    argv = sys.argv[1:]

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
