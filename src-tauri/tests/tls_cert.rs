//! Тесты для кейса автообновления и генерации HTTPS-сертификатов.
//!
//! Сценарий: после автообновления через `tauri_plugin_updater` NSIS-хук
//! (`hooks.nsh` → `install-cert.ps1`) **не выполняется**, поэтому при
//! первом запуске нового бинарника сертификатов нет и бэкенд запускается
//! по HTTP. Функция `ensure_certs_in` должна генерировать сертификаты при
//! каждом запуске приложения, а не только при чистой установке.
//!
//! Тесты запускаются в тестовом режиме (`SCHOOL_KIOSK_TEST_TLS=1`), чтобы
//! не вызывать внешние процессы (`python-backend.exe`, `certutil`).

use std::env;
use std::path::PathBuf;

use school_kiosk_lib::tls_cert::{ensure_certs_in, CERT_FILENAME, KEY_FILENAME};

/// Уникальный временный каталог под тест (без внешних крейтов).
fn unique_temp_dir(tag: &str) -> PathBuf {
    let nanos = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .expect("system time after epoch")
        .as_nanos();
    let pid = std::process::id();
    let dir = std::env::temp_dir().join(format!("school-kiosk-tls-{tag}-{pid}-{nanos}"));
    std::fs::create_dir_all(&dir).expect("создать временный каталог");
    dir
}

/// Устанавливаем флаг тестового режима.
fn enable_test_mode() {
    env::set_var("SCHOOL_KIOSK_TEST_TLS", "1");
}

/// Кейс 1: Первый запуск после автообновления — каталог `https/` пуст.
///
/// Симулирует наш кейс: NSIS-хук не выполнялся, сертификатов нет.
/// `ensure_certs_in` должен создать каталог и сгенерировать файлы.
#[test]
fn generates_certs_when_https_dir_empty() {
    enable_test_mode();

    let https = unique_temp_dir("1-empty");

    // Каталог существует, но пуст — как после NSIS-хука, который создал
    // каталог, но не успел записать файлы (или updater не вызвал хук).
    assert!(https.is_dir());
    assert_eq!(
        std::fs::read_dir(&https).expect("read dir").count(),
        0,
        "каталог https должен быть пустым"
    );

    // Вызываем реальную функцию — она должна сгенерировать сертификаты.
    ensure_certs_in(&https);

    // Проверяем, что файлы появились.
    assert!(
        https.join(CERT_FILENAME).is_file(),
        "cert.pem должен появиться после ensure_certs_in"
    );
    assert!(
        https.join(KEY_FILENAME).is_file(),
        "key.pem должен появиться после ensure_certs_in"
    );

    std::fs::remove_dir_all(&https).ok();
}

/// Кейс 2: Сертификаты уже существуют — `ensure_certs_in` пропускает генерацию.
///
/// Симулирует чистую установку: NSIS-хук уже сгенерировал сертификаты.
/// Функция должна пропустить генерацию и не перезаписать файлы.
#[test]
fn skips_generation_when_certs_exist() {
    enable_test_mode();

    let https = unique_temp_dir("2-exist");

    // Создаём "старые" сертификаты (как будто NSIS-хук уже отработал).
    std::fs::write(https.join(CERT_FILENAME), "existing-cert").expect("write cert");
    std::fs::write(https.join(KEY_FILENAME), "existing-key").expect("write key");

    let original_cert_mtime = std::fs::metadata(https.join(CERT_FILENAME))
        .expect("read cert meta")
        .modified()
        .expect("modified time");

    // Небольшая пауза, чтобы убедиться, что mtime не изменится.
    std::thread::sleep(std::time::Duration::from_millis(10));

    // Вызываем реальную функцию.
    ensure_certs_in(&https);

    // Проверяем, что файлы не перезаписаны (mtime не изменилось).
    let new_cert_mtime = std::fs::metadata(https.join(CERT_FILENAME))
        .expect("read cert meta")
        .modified()
        .expect("modified time");

    assert_eq!(
        original_cert_mtime, new_cert_mtime,
        "mtime cert.pem не должен измениться — файлы не перезаписаны"
    );

    std::fs::remove_dir_all(&https).ok();
}

/// Кейс 3: Только один файл сертификата — пара неполная.
///
/// Симулирует повреждённое состояние: после сбоя или ручной правки один
/// из файлов был удалён. `ensure_certs_in` должен перегенерировать оба.
#[test]
fn regenerates_when_only_one_cert_exists() {
    enable_test_mode();

    let https = unique_temp_dir("3-partial");

    // Только cert.pem, key.pem нет — пара неполная.
    std::fs::write(https.join(CERT_FILENAME), "old-cert").expect("write cert");
    assert!(https.join(CERT_FILENAME).is_file());
    assert!(!https.join(KEY_FILENAME).is_file());

    let old_mtime = std::fs::metadata(https.join(CERT_FILENAME))
        .expect("read cert meta")
        .modified()
        .expect("modified time");

    // Пауза, чтобы отличить старую и новую версии.
    std::thread::sleep(std::time::Duration::from_millis(10));

    // Вызываем реальную функцию.
    ensure_certs_in(&https);

    // key.pem должен появиться.
    assert!(
        https.join(KEY_FILENAME).is_file(),
        "key.pem должен появиться после ensure_certs_in"
    );

    // cert.pem должен быть перезаписан (новый контент из тестового режима).
    let new_mtime = std::fs::metadata(https.join(CERT_FILENAME))
        .expect("read cert meta")
        .modified()
        .expect("modified time");

    assert!(
        new_mtime > old_mtime,
        "cert.pem должен быть перезаписан (mtime изменился)"
    );

    std::fs::remove_dir_all(&https).ok();
}

/// Кейс 4: Каталог `https/` не существует — функция должна его создать.
///
/// Симулирует первый запуск на чистой машине: каталог данных есть,
/// но подкаталог `https/` ещё не создан.
#[test]
fn creates_https_dir_if_missing() {
    enable_test_mode();

    let parent = unique_temp_dir("4-parent");
    let https = parent.join("https");

    // Каталог не существует.
    assert!(!https.is_dir());

    // Вызываем реальную функцию.
    ensure_certs_in(&https);

    // Каталог и файлы должны появиться.
    assert!(https.is_dir(), "каталог https должен быть создан");
    assert!(
        https.join(CERT_FILENAME).is_file(),
        "cert.pem должен появиться"
    );
    assert!(
        https.join(KEY_FILENAME).is_file(),
        "key.pem должен появиться"
    );

    std::fs::remove_dir_all(&parent).ok();
}

/// Кейс 5: Idempotency — второй вызов `ensure_certs_in` не перезаписывает файлы.
///
/// Симулирует второй запуск приложения: сертификаты уже есть от первого вызова.
/// Функция должна пропустить генерацию.
#[test]
fn idempotent_on_second_call() {
    enable_test_mode();

    let https = unique_temp_dir("5-idempotent");

    // Первый вызов — генерирует.
    ensure_certs_in(&https);
    assert!(https.join(CERT_FILENAME).is_file());
    assert!(https.join(KEY_FILENAME).is_file());

    let mtime_after_first = std::fs::metadata(https.join(CERT_FILENAME))
        .expect("read cert meta")
        .modified()
        .expect("modified time");

    // Пауза, чтобы отличить вызовы.
    std::thread::sleep(std::time::Duration::from_millis(10));

    // Второй вызов — должен пропустить генерацию.
    ensure_certs_in(&https);

    let mtime_after_second = std::fs::metadata(https.join(CERT_FILENAME))
        .expect("read cert meta")
        .modified()
        .expect("modified time");

    assert_eq!(
        mtime_after_first, mtime_after_second,
        "второй вызов ensure_certs_in не должен перезаписывать файлы"
    );

    std::fs::remove_dir_all(&https).ok();
}
