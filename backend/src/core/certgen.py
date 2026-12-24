"""Генерация самоподписанного HTTPS-сертификата для киоска."""

from __future__ import annotations

import argparse
import datetime as dt
import ipaddress
import logging
import os
import socket
import subprocess
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

logger = logging.getLogger(__name__)

CERT_FILENAME = "cert.pem"
KEY_FILENAME = "key.pem"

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
    """IP-адреса для SAN: loopback + все адреса, резолвящиеся для имени ПК."""
    ips = {"127.0.0.1", "::1"}
    try:
        _, _, addrs = socket.gethostbyname_ex(socket.gethostname())
        ips.update(addrs)
    except OSError:
        pass

    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("8.8.8.8", 80))
            ips.add(sock.getsockname()[0])
    except OSError:
        pass
    return sorted(ips)


def _restrict_key_permissions_windows(key_path: Path) -> None:
    """Снимает наследование ACL и оставляет доступ к ключу только текущему пользователю."""
    username = os.environ.get("USERNAME") or os.environ.get("USER") or ""
    subprocess.run(  # noqa: S603 — команда формируется из доверенных значений
        ["icacls", str(key_path), "/inheritance:r", "/grant:r", f"{username}:F"],  # noqa: S607
        check=True,
        capture_output=True,
    )


def _restrict_key_permissions(key_path: Path) -> None:
    """Best-effort ограничение прав доступа к приватному ключу.

    На POSIX выставляем режим ``0o600``, на Windows снимаем наследование ACL
    и выдаём полный доступ только текущему пользователю. Ключ хранится без
    шифрования, поэтому ограничение доступа снижает blast radius. Ошибки не
    фатальны: ключ уже записан — лишь логируем предупреждение.
    """
    try:
        if os.name == "nt":
            _restrict_key_permissions_windows(key_path)
        else:
            os.chmod(key_path, 0o600)
    except Exception as exc:  # noqa: BLE001 — не валим генерацию из-за прав
        logger.warning(
            "Не удалось ограничить права доступа к ключу %s: %s", key_path, exc
        )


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
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]),
            critical=False,
        )
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=True,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        # ca=False: самоподписанный leaf-сертификат нельзя использовать как CA
        # для выпуска других сертификатов (ключ хранится без шифрования).
        .add_extension(
            x509.BasicConstraints(ca=False, path_length=None),
            critical=True,
        )
        .sign(key, hashes.SHA256())
    )

    cert_path.parent.mkdir(parents=True, exist_ok=True)
    key_path.parent.mkdir(parents=True, exist_ok=True)

    key_path.write_bytes(
        key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.TraditionalOpenSSL,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    _restrict_key_permissions(key_path)
    cert_path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))


def ensure_cert(cert_path: Path, key_path: Path, *, force: bool = False) -> bool:
    """Гарантирует наличие сертификата. Возвращает ``True``, если он создан."""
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
    print(f"[certgen] {'has created' if created else 'is already exists'}: {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
