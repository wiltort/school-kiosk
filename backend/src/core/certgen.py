"""Генерация самоподписанного HTTPS-сертификата для киоска.

Сертификат создаётся **на машине пользователя** (в установщике, см.
``src-tauri/windows/install-cert.ps1``), потому что его список SAN должен
содержать реальное имя компьютера и текущие LAN-адреса — их нельзя зашить при
сборке.

Модуль намеренно без внешних бинарников (не требует ``openssl``): используется
библиотека ``cryptography``, которая уже попадает в PyInstaller-сборку
бэкенда. Публичный ключ/сертификат нужен uvicorn (``ssl_certfile`` /
``ssl_keyfile``), поэтому оба файла пишутся в формате PEM.
"""

from __future__ import annotations

import argparse
import datetime as dt
import ipaddress
import socket
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

CERT_FILENAME = "cert.pem"
KEY_FILENAME = "key.pem"

# 10 лет — сертификат самоподписанный и переиспользуется между обновлениями,
# чтобы не приходилось заново добавлять его в доверенные.
VALID_DAYS = 3650

COMMON_NAME = "School Kiosk"


def _detect_dns_names() -> list[str]:
    """DNS-имена для SAN: localhost, имя ПК и `<имя>.local` (mDNS)."""
    names = {"localhost"}
    hostname = socket.gethostname()
    if hostname:
        names.add(hostname)
        names.add(f"{hostname}.local")
    return sorted(names)


def _detect_ip_addresses() -> list[str]:
    """IP-адреса для SAN: loopback + все адреса, резолвящиеся для имени ПК.

    Адреса берутся на момент генерации; при динамическом IP они могут устареть,
    поэтому клиенты должны подключаться по имени (оно в SAN всегда).
    """
    ips = {"127.0.0.1", "::1"}
    try:
        _, _, addrs = socket.gethostbyname_ex(socket.gethostname())
        ips.update(addrs)
    except OSError:
        pass
    # Адрес основного интерфейса (UDP-«connect» не отправляет пакетов).
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("8.8.8.8", 80))
            ips.add(sock.getsockname()[0])
    except OSError:
        pass
    return sorted(ips)


def generate_cert(cert_path: Path, key_path: Path) -> None:
    """Создаёт самоподписанный сертификат и ключ (PEM) по указанным путям."""
    dns_names = _detect_dns_names()
    ip_addresses = _detect_ip_addresses()

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, COMMON_NAME)])

    san_entries: list[x509.GeneralName] = [x509.DNSName(name) for name in dns_names]
    for raw_ip in ip_addresses:
        try:
            san_entries.append(x509.IPAddress(ipaddress.ip_address(raw_ip)))
        except ValueError:
            continue

    now = dt.datetime.now(dt.UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(days=VALID_DAYS))
        .add_extension(x509.SubjectAlternativeName(san_entries), critical=False)
        .add_extension(
            x509.BasicConstraints(ca=True, path_length=None),
            critical=True,
        )
        .sign(key, hashes.SHA256())
    )

    cert_path.parent.mkdir(parents=True, exist_ok=True)
    key_path.write_bytes(
        key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.TraditionalOpenSSL,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    cert_path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))


def ensure_cert(cert_path: Path, key_path: Path, *, force: bool = False) -> bool:
    """Гарантирует наличие сертификата. Возвращает ``True``, если он создан.

    Идемпотентность важна: установщик вызывается и при обновлении, поэтому уже
    существующий сертификат переиспользуется и доверие к нему не сбрасывается.
    """
    if not force and cert_path.is_file() and key_path.is_file():
        return False
    generate_cert(cert_path, key_path)
    return True


def main(argv: list[str] | None = None) -> int:
    """CLI: ``--generate-cert DIR`` — создать ``cert.pem``/``key.pem`` в каталоге."""
    parser = argparse.ArgumentParser(
        description="Самоподписанный HTTPS-сертификат киоска",
    )
    parser.add_argument(
        "--generate-cert",
        metavar="DIR",
        help="каталог, в который записать cert.pem и key.pem",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="перегенерировать, даже если сертификат уже существует",
    )
    args = parser.parse_args(argv)

    if not args.generate_cert:
        parser.error("нужен --generate-cert DIR")

    target = Path(args.generate_cert).expanduser()
    created = ensure_cert(
        target / CERT_FILENAME,
        target / KEY_FILENAME,
        force=args.force,
    )
    print(f"[certgen] {'создан' if created else 'уже существует'}: {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
