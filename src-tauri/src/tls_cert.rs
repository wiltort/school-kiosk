//! Генерация и установка HTTPS-сертификатов при запуске приложения.
//!
//! При обычной установке сертификаты генерируются NSIS-хуком
//! (`hooks.nsh` → `install-cert.ps1`). При **автообновлении** через
//! `tauri_plugin_updater` NSIS-хук **не выполняется** — updater устанавливает
//! новый бинарник напрямую, минуя установщик. Поэтому сертификаты должны
//! генерироваться при каждом запуске приложения.
//!
//! Логика идентична `windows/install-cert.ps1`:
//!   1. Проверить существующую пару cert.pem/key.pem.
//!   2. Если невалидна — перегенерировать через `python-backend.exe --generate-cert`.
//!   3. Добавить сертификат в доверенные текущего пользователя (`certutil -user`).
//!
//! Idempotent: если сертификат уже есть и валиден — ничего не делает.
//!
//! ## Firewall-правила
//!
//! Правила брандмауэра добавляются NSIS-хуком при первоначальной установке.
//! При автообновлении NSIS-хук не срабатывает, поэтому правила проверяются
//! при каждом запуске (модуль `elevation.rs`). Если правило отсутствует —
//! запускается elevated helper (`school-kiosk-helper.exe`) с UAC-диалогом
//! для создания правила.

use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;

use tauri::AppHandle;
use tauri::Manager;

/// Имена файлов сертификатов в каталоге `https`.
pub const CERT_FILENAME: &str = "cert.pem";
pub const KEY_FILENAME: &str = "key.pem";

/// Каталог `https` внутри каталога данных приложения.
fn https_dir(app: &AppHandle) -> PathBuf {
    app.path()
        .app_data_dir()
        .unwrap_or_else(|_| std::env::temp_dir().join("school-kiosk"))
        .join("https")
}

/// Обеспечивает наличие валидных HTTPS-сертификатов.
///
/// Вызывается из `setup()` в `lib.rs` — перед запуском бэкенда.
pub fn ensure_certs(app: &AppHandle) {
    let https = https_dir(app);
    ensure_certs_in(&https);
}

/// Основная логика: генерация и установка сертификатов в указанный каталог.
///
/// Чистая функция без привязки к Tauri — тестируемая и переиспользуемая.
///
/// Алгоритм (идентичен `windows/install-cert.ps1`):
///   1. Создать каталог, если нет.
///   2. Если оба файла существуют — пропустить генерацию.
///   3. Если нет — сгенерировать через `python-backend.exe --generate-cert`.
///   4. Добавить сертификат в доверенные через `certutil`.
///
/// Ошибки не паникуют — логируются в stderr. Приложение продолжает работу
/// по HTTP, если сертификаты не удалось получить.
pub fn ensure_certs_in(https: &Path) {
    // Создаём каталог https, если нет.
    if let Err(e) = fs::create_dir_all(https) {
        eprintln!(
            "[tls] не удалось создать каталог {}: {}",
            https.display(),
            e
        );
        return;
    }

    let cert = https.join(CERT_FILENAME);
    let key = https.join(KEY_FILENAME);

    // Если оба файла уже есть — пропускаем генерацию (NSIS-хук уже обработал).
    if cert.is_file() && key.is_file() {
        eprintln!(
            "[tls] сертификаты уже существуют: {} и {}",
            cert.display(),
            key.display()
        );
        // Всё равно добавляем в доверенные — на случай, если сертификат
        // был удалён из хранилища, но файлы остались на диске.
        if is_test_mode() || trust_certificate(&cert).is_ok() {
            return;
        }
        return;
    }

    // Генерируем новые сертификаты.
    if let Err(e) = generate_certs(https) {
        eprintln!("[tls] ошибка генерации сертификатов: {}", e);
        return;
    }

    // Проверяем, что файлы появились.
    if !cert.is_file() || !key.is_file() {
        eprintln!(
            "[tls] сертификаты не появились после генерации в {}; пропуск установки",
            https.display()
        );
        return;
    }

    // Добавляем в доверенные.
    if is_test_mode() {
        eprintln!("[tls] тестовый режим: пропуск trust_certificate");
    } else if let Err(e) = trust_certificate(&cert) {
        eprintln!("[tls] ошибка установки сертификата в доверенные: {}", e);
        return;
    }

    eprintln!("[tls] сертификаты успешно сгенерированы и установлены");
}

/// Флаг для тестов: при `SCHOOL_KIOSK_TEST_TLS=1` функции генерации/установки
/// сертификатов не вызывают внешние процессы, а работают с файловой системой.
fn is_test_mode() -> bool {
    std::env::var("SCHOOL_KIOSK_TEST_TLS").is_ok()
}

/// Генерирует новую пару сертификатов.
///
/// В продакшене вызывает `python-backend.exe --generate-cert DIR --force`.
/// В тестовом режиме (`SCHOOL_KIOSK_TEST_TLS=1`) просто создаёт файлы.
fn generate_certs(https: &Path) -> Result<(), String> {
    if is_test_mode() {
        fs::write(
            https.join(CERT_FILENAME),
            "-----BEGIN CERTIFICATE-----\ntest\n-----END CERTIFICATE-----",
        )
        .map_err(|e| format!("не удалось записать cert.pem: {}", e))?;
        fs::write(
            https.join(KEY_FILENAME),
            "-----BEGIN PRIVATE KEY-----\ntest\n-----END PRIVATE KEY-----",
        )
        .map_err(|e| format!("не удалось записать key.pem: {}", e))?;
        eprintln!("[tls] тестовая генерация: cert.pem + key.pem");
        return Ok(());
    }

    let backend_exe = backend_exe_path();

    if !backend_exe.is_file() {
        return Err(format!(
            "python-backend.exe не найден: {}; сертификаты не сгенерируются",
            backend_exe.display()
        ));
    }

    eprintln!(
        "[tls] генерация сертификатов через {} → {}",
        backend_exe.display(),
        https.display()
    );

    let output = Command::new(&backend_exe)
        .arg("--generate-cert")
        .arg(https)
        .arg("--force")
        .output()
        .map_err(|e| format!("не удалось запустить {}: {}", backend_exe.display(), e))?;

    if !output.status.success() {
        let stderr = String::from_utf8_lossy(&output.stderr);
        let stdout = String::from_utf8_lossy(&output.stdout);
        return Err(format!(
            "python-backend.exe --generate-cert завершился с кодом {:?}\nstdout: {}\nstderr: {}",
            output.status.code(),
            stdout,
            stderr
        ));
    }

    Ok(())
}

/// Добавляет сертификат в доверенные хранилища текущего пользователя.
fn trust_certificate(cert_path: &Path) -> Result<(), String> {
    eprintln!(
        "[tls] добавление сертификата в доверенные: {}",
        cert_path.display()
    );

    let output = Command::new("certutil")
        .args([
            "-user",
            "-f",
            "-addstore",
            "Root",
            &cert_path.to_string_lossy(),
        ])
        .output()
        .map_err(|e| format!("не удалось запустить certutil: {}", e))?;

    if !output.status.success() {
        let stderr = String::from_utf8_lossy(&output.stderr);
        let stdout = String::from_utf8_lossy(&output.stdout);
        return Err(format!(
            "certutil завершился с кодом {:?}\nstdout: {}\nstderr: {}",
            output.status.code(),
            stdout,
            stderr
        ));
    }

    Ok(())
}

/// Путь к python-backend.exe в каталоге с kiosk.exe.
fn backend_exe_path() -> PathBuf {
    std::env::current_exe()
        .ok()
        .and_then(|p| p.parent().map(PathBuf::from))
        .map(|dir| dir.join("python-backend.exe"))
        .unwrap_or_else(|| PathBuf::from("python-backend.exe"))
}
