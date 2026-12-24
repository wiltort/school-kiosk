"""Юнит-тесты генерации самоподписанного HTTPS-сертификата."""

from __future__ import annotations

import datetime as dt
import os
import socket

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from src.core.certgen import (
    CERT_FILENAME,
    KEY_FILENAME,
    VALID_DAYS,
    ensure_cert,
    generate_cert,
)


def _generate(tmp_path):
    cert_path = tmp_path / "certs" / CERT_FILENAME
    key_path = tmp_path / "certs" / KEY_FILENAME
    generate_cert(cert_path, key_path)
    return cert_path, key_path


def _load_cert(cert_path):
    return x509.load_pem_x509_certificate(cert_path.read_bytes())


def test_generate_cert_creates_self_signed_leaf(tmp_path):
    """Создаётся валидный самоподписанный сертификат (subject == issuer)."""
    cert_path, key_path = _generate(tmp_path)

    assert cert_path.is_file()
    assert key_path.is_file()

    cert = _load_cert(cert_path)
    assert cert.subject == cert.issuer
    assert cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)


def test_generate_cert_san_contains_expected_names(tmp_path):
    """SAN содержит localhost, имя ПК, `<имя>.local` и loopback-адреса."""
    cert_path, _ = _generate(tmp_path)
    cert = _load_cert(cert_path)

    san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    dns_names = set(san.get_values_for_type(x509.DNSName))
    ip_addresses = {str(ip) for ip in san.get_values_for_type(x509.IPAddress)}

    hostname = socket.gethostname()
    assert "localhost" in dns_names
    assert hostname in dns_names
    assert f"{hostname}.local" in dns_names
    assert "127.0.0.1" in ip_addresses
    assert "::1" in ip_addresses


def test_generate_cert_has_server_auth_eku(tmp_path):
    """EKU ограничен serverAuth (сертификат валиден как серверный leaf)."""
    cert_path, _ = _generate(tmp_path)
    cert = _load_cert(cert_path)

    eku = cert.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
    assert ExtendedKeyUsageOID.SERVER_AUTH in eku
    assert list(eku) == [ExtendedKeyUsageOID.SERVER_AUTH]


def test_generate_cert_key_usage(tmp_path):
    """KeyUsage допускает digitalSignature и keyEncipherment."""
    cert_path, _ = _generate(tmp_path)
    cert = _load_cert(cert_path)

    key_usage = cert.extensions.get_extension_for_class(x509.KeyUsage).value
    assert key_usage.digital_signature is True
    assert key_usage.key_encipherment is True
    assert key_usage.key_cert_sign is False
    assert key_usage.crl_sign is False


def test_generate_cert_is_not_ca(tmp_path):
    """BasicConstraints.ca == False: сертификат нельзя использовать как CA."""
    cert_path, _ = _generate(tmp_path)
    cert = _load_cert(cert_path)

    basic_constraints = cert.extensions.get_extension_for_class(
        x509.BasicConstraints
    ).value
    assert basic_constraints.ca is False
    assert basic_constraints.path_length is None


def test_generate_cert_validity_period(tmp_path):
    """Срок действия начинается в прошлом и длится около VALID_DAYS."""
    cert_path, _ = _generate(tmp_path)
    cert = _load_cert(cert_path)

    now = dt.datetime.now(dt.UTC)
    assert cert.not_valid_before_utc <= now
    assert cert.not_valid_after_utc > now

    span = cert.not_valid_after_utc - cert.not_valid_before_utc
    assert (
        dt.timedelta(days=VALID_DAYS)
        <= span
        <= dt.timedelta(days=VALID_DAYS, minutes=10)
    )


def test_ensure_cert_is_idempotent(tmp_path):
    """Повторный вызов ensure_cert не перезаписывает существующие файлы."""
    cert_path = tmp_path / CERT_FILENAME
    key_path = tmp_path / KEY_FILENAME

    assert ensure_cert(cert_path, key_path) is True
    cert_before = cert_path.read_bytes()
    key_before = key_path.read_bytes()

    assert ensure_cert(cert_path, key_path) is False
    assert cert_path.read_bytes() == cert_before
    assert key_path.read_bytes() == key_before


def test_ensure_cert_force_regenerates(tmp_path):
    """force=True перегенерирует сертификат, даже если файлы уже есть."""
    cert_path = tmp_path / CERT_FILENAME
    key_path = tmp_path / KEY_FILENAME

    ensure_cert(cert_path, key_path)
    cert_before = cert_path.read_bytes()

    assert ensure_cert(cert_path, key_path, force=True) is True
    assert cert_path.read_bytes() != cert_before


def test_private_key_not_in_public_cert(tmp_path):
    """Публичный сертификат не содержит приватный ключ и соответствует ему."""
    cert_path, key_path = _generate(tmp_path)

    cert_bytes = cert_path.read_bytes()
    assert b"PRIVATE KEY" not in cert_bytes

    cert = _load_cert(cert_path)
    key = serialization.load_pem_private_key(key_path.read_bytes(), password=None)
    assert cert.public_key().public_bytes(
        serialization.Encoding.DER,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    ) == key.public_key().public_bytes(
        serialization.Encoding.DER,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )


@pytest.mark.skipif(os.name == "nt", reason="POSIX-права не применимы к Windows")
def test_private_key_permissions_restricted_on_posix(tmp_path):
    """На POSIX приватный ключ доступен только владельцу (0o600)."""
    _, key_path = _generate(tmp_path)

    mode = key_path.stat().st_mode & 0o777
    assert mode == 0o600
