//! Регрессионный тест B1: выбор порта/схемы бэкенда по факту наличия TLS.
//!
//! Ранее `backend_port()` возвращал HTTPS-порт в любой release-сборке, даже
//! когда сертификата нет и бэкенд поднимается по HTTP (см.
//! `spawn_packaged_backend`). Health-check стучался на 8443, ждал 60 секунд и
//! приложение не запускалось (Err(TimedOut)) — это противоречило заявленному
//! поведению «киоск не должен окирпичиться из-за отсутствия TLS».
//!
//! Теперь порт/схема определяются реальным наличием `cert.pem`/`key.pem`, что
//! и проверяем здесь без запуска сервера (детерминированно, на temp-каталоге).

use std::path::PathBuf;

use school_kiosk_lib::process::{backend_port_for_tls, backend_url_for_tls, tls_enabled_in};
use school_kiosk_lib::{BACKEND_HTTPS_PORT, BACKEND_HTTP_PORT};

/// Уникальный временный каталог под тест (без внешних крейтов).
fn unique_temp_dir(tag: &str) -> PathBuf {
    let nanos = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .expect("system time after epoch")
        .as_nanos();
    let pid = std::process::id();
    let dir = std::env::temp_dir().join(format!("school-kiosk-{tag}-{pid}-{nanos}"));
    std::fs::create_dir_all(&dir).expect("создать временный каталог");
    dir
}

/// При наличии `cert.pem`/`key.pem` выбирается HTTPS-порт и `https`-схема.
#[test]
fn tls_port_selected_when_cert_and_key_present() {
    let dir = unique_temp_dir("b1-tls-on");
    std::fs::write(dir.join("cert.pem"), "cert").expect("write cert");
    std::fs::write(dir.join("key.pem"), "key").expect("write key");

    assert!(tls_enabled_in(&dir), "TLS должен определиться по cert+key");
    assert_eq!(
        backend_port_for_tls(tls_enabled_in(&dir)),
        BACKEND_HTTPS_PORT
    );
    assert_eq!(backend_port_for_tls(true), 8443);
    assert_eq!(backend_url_for_tls(true), "https://127.0.0.1:8443/");

    std::fs::remove_dir_all(&dir).ok();
}

/// Без сертификата выбирается HTTP-порт и `http`-схема (фолбэк).
#[test]
fn http_port_selected_when_tls_missing() {
    let dir = unique_temp_dir("b1-tls-off");

    // Пустой каталог — сертификата нет.
    assert!(!tls_enabled_in(&dir), "без сертификата TLS выключен");
    assert_eq!(
        backend_port_for_tls(tls_enabled_in(&dir)),
        BACKEND_HTTP_PORT
    );
    assert_eq!(backend_port_for_tls(false), 8765);
    assert_eq!(backend_url_for_tls(false), "http://127.0.0.1:8765/");

    // Полу-состояние: только cert без key — TLS тоже выключен.
    std::fs::write(dir.join("cert.pem"), "cert").expect("write cert");
    assert!(!tls_enabled_in(&dir), "cert без key не включает TLS");
    assert_eq!(
        backend_port_for_tls(tls_enabled_in(&dir)),
        BACKEND_HTTP_PORT
    );

    std::fs::remove_dir_all(&dir).ok();
}
