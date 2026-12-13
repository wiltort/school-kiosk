//! Запуск elevated helper для операций, требующих прав администратора.
//!
//! Helper — отдельный binary (`school-kiosk-helper.exe`) с manifest
//! `requireAdministrator`. Main-приложение запускает его через
//! `cmd /c start "" /MIN`, что вызывает UAC-диалог.
//!
//! Когда вызывается:
//!   - При первом запуске после обновления (если firewall-правила
//!     отсутствуют — NSIS-хук не сработал, т.к. обновление было
//!     через `tauri_plugin_updater`).
//!   - По кнопке в админ-панели (admin panel → "Применить firewall").
//!
//! Ошибки НЕ прерывают запуск приложения: если пользователь отменил UAC
//! или helper завершился с ошибкой — логируется предупреждение, но киоск
//! продолжает работу.

use std::path::PathBuf;
use std::process::Command;

use tauri::AppHandle;

/// Имя elevated helper binary.
const HELPER_NAME: &str = "school-kiosk-helper.exe";

// ============================================================================
// Путь к helper
// ============================================================================

/// Путь к school-kiosk-helper.exe в той же директории, что и kiosk.exe.
pub fn helper_path(_app: &AppHandle) -> PathBuf {
    std::env::current_exe()
        .ok()
        .and_then(|p| p.parent().map(PathBuf::from))
        .map(|dir| dir.join(HELPER_NAME))
        .unwrap_or_else(|| PathBuf::from(HELPER_NAME))
}

/// Проверяет, существует ли helper на диске.
pub fn helper_exists(app: &AppHandle) -> bool {
    helper_path(app).is_file()
}

// ============================================================================
// Проверка firewall-правил
// ============================================================================

/// Проверяет, существует ли правило брандмауэра для School Kiosk.
///
/// Возвращает `true`, если правило найдено (применять не нужно).
pub fn firewall_rule_exists() -> bool {
    let output = Command::new("netsh")
        .args(["advfirewall", "firewall", "show", "rule", "name", "all"])
        .output()
        .ok();

    let Some(output) = output else {
        return false;
    };

    let stdout = String::from_utf8_lossy(&output.stdout);
    stdout.contains("School Kiosk (TCP 8443,8765)")
}

// ============================================================================
// Запуск helper с elevation
// ============================================================================

/// Запускает elevated helper через `cmd /c start "" /MIN`.
///
/// `start "" /MIN` запускает окно в фоне, а manifest helper'а с
/// `requireAdministrator` вызывает UAC-диалог.
pub fn launch_elevated(app: &AppHandle, args: &[&str]) -> Result<(), String> {
    let helper = helper_path(app);

    if !helper.exists() {
        return Err(format!(
            "helper not found: {}; сборка может быть повреждена",
            helper.display()
        ));
    }

    eprintln!(
        "[elevated] launching helper with elevation: {}",
        args.join(" ")
    );

    let helper_str = helper.to_string_lossy();
    let cmd_args: String = args.join(" ");

    // `cmd /C start "" /MIN helper.exe args`
    // Пустой заголовок "" нужен, чтобы первый аргумент start не интерпретировался как имя окна.
    let output = Command::new("cmd")
        .args(["/C", "start", "", "/MIN", &helper_str, &cmd_args])
        .output();

    match output {
        Ok(out) if out.status.success() => {
            eprintln!("[elevated] helper launched successfully");
            Ok(())
        }
        Ok(out) => {
            let stderr = String::from_utf8_lossy(&out.stderr);
            Err(format!(
                "helper exited with code {:?}: {}",
                out.status.code(),
                stderr
            ))
        }
        Err(e) => Err(format!("failed to launch helper: {}", e)),
    }
}

/// Применяет firewall-правила через elevated helper.
pub fn apply_firewall(app: &AppHandle) -> Result<(), String> {
    launch_elevated(app, &["--apply-firewall"])
}

/// Проверяет и применяет firewall, если правило отсутствует.
///
/// Вызывается при старте приложения. Если правило уже есть — ничего не делает.
/// Если правила нет — запускает elevated helper для его создания.
pub fn ensure_firewall(app: &AppHandle) {
    if firewall_rule_exists() {
        eprintln!("[elevated] firewall rule already exists, skipping");
        return;
    }

    if !helper_exists(app) {
        eprintln!(
            "[elevated] helper not found: firewall rule will not be applied; \
             reinstall with admin rights or add rule manually"
        );
        return;
    }

    eprintln!("[elevated] firewall rule missing, launching helper for elevation");

    if let Err(e) = apply_firewall(app) {
        eprintln!("[elevated] failed to apply firewall: {}", e);
        eprintln!(
            "[elevated] LAN access may be blocked by firewall; \
             run installer as admin or add rule manually"
        );
    }
}
