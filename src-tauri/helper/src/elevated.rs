//! elevated-операции: firewall и системный trust сертификатов.
//!
//! Этот модуль — код для `school-kiosk-helper.exe` (отдельный binary с
//! manifest `requireAdministrator`). Main-приложение запускает helper через
//! `ShellExecute "runas"`, что вызывает UAC-диалог.
//!
//! Команды helper (argv):
//!   --apply-firewall              — добавить правило брандмауэра
//!   --remove-firewall             — удалить правило брандмауэра
//!   --trust-cert-system <path>    — установить сертификат в LocalMachine\Root

use std::path::PathBuf;
use std::process::Command;

/// Имя правила брандмауэра.
const FIREWALL_RULE_NAME: &str = "School Kiosk (TCP 8443,8765)";

/// Порты для правила брандмауэра.
const FIREWALL_PORTS: &str = "8443,8765";

// ============================================================================
// Firewall
// ============================================================================

/// Добавляет правило брандмауэра для python-backend.exe.
///
/// Разрешает входящие TCP-соединения на портах 8443 (HTTPS) и 8765 (HTTP
/// редиректор) только для профиля "Private" и только для python-backend.exe.
pub fn apply_firewall() -> Result<(), String> {
    eprintln!("[helper] application firewall rule");

    // Удаляем старое правило (если есть) — чтобы не плодить дубликаты.
    let _ = Command::new("netsh")
        .args([
            "advfirewall",
            "firewall",
            "delete",
            "rule",
            "name",
            FIREWALL_RULE_NAME,
        ])
        .output();

    let _ = Command::new("netsh")
        .args([
            "advfirewall",
            "firewall",
            "delete",
            "rule",
            "name",
            "School Kiosk (TCP 8765)",
        ])
        .output();

    // Получаем путь к python-backend.exe из той же директории, что и helper.
    let backend_path = backend_exe_path();

    let output = Command::new("netsh")
        .args([
            "advfirewall",
            "firewall",
            "add",
            "rule",
            "name",
            FIREWALL_RULE_NAME,
            "dir=in",
            "action=allow",
            "protocol=TCP",
            &format!("localport={FIREWALL_PORTS}"),
            &format!("program={}", backend_path.display()),
            "profile=private",
        ])
        .output()
        .map_err(|e| format!("netsh не запустился: {e}"))?;

    if !output.status.success() {
        let stderr = String::from_utf8_lossy(&output.stderr);
        return Err(format!(
            "netsh завершился с кодом {:?}\nstderr: {}",
            output.status.code(),
            stderr
        ));
    }

    eprintln!("[helper] firewall rule applied successfully");
    Ok(())
}

/// Удаляет правило брандмауэра.
pub fn remove_firewall() -> Result<(), String> {
    eprintln!("[helper] removing firewall rule");

    let output = Command::new("netsh")
        .args([
            "advfirewall",
            "firewall",
            "delete",
            "rule",
            "name",
            FIREWALL_RULE_NAME,
        ])
        .output()
        .map_err(|e| format!("netsh не запустился: {e}"))?;

    if !output.status.success() {
        let stderr = String::from_utf8_lossy(&output.stderr);
        return Err(format!(
            "netsh завершился с кодом {:?}\nstderr: {}",
            output.status.code(),
            stderr
        ));
    }

    eprintln!("[helper] firewall rule removed");
    Ok(())
}

// ============================================================================
// Certificate trust (system-wide)
// ============================================================================

/// Устанавливает сертификат в LocalMachine\Root (системное хранилище).
///
/// Требует прав администратора. В отличие от `certutil -user` (CurrentUser),
/// этот сертификат будет доверенным для всех пользователей системы.
pub fn trust_cert_system(cert_path: &PathBuf) -> Result<(), String> {
    eprintln!(
        "[helper] trusting certificate in LocalMachine\\Root: {}",
        cert_path.display()
    );

    let output = Command::new("certutil")
        .args(["-f", "-addstore", "Root", &cert_path.to_string_lossy()])
        .output()
        .map_err(|e| format!("certutil не запустился: {e}"))?;

    if !output.status.success() {
        let stderr = String::from_utf8_lossy(&output.stderr);
        return Err(format!(
            "certutil завершился с кодом {:?}\nstderr: {}",
            output.status.code(),
            stderr
        ));
    }

    eprintln!("[helper] certificate trusted in LocalMachine\\Root");
    Ok(())
}

// ============================================================================
// Helpers
// ============================================================================

/// Путь к python-backend.exe в той же директории, что и helper.
fn backend_exe_path() -> PathBuf {
    std::env::current_exe()
        .ok()
        .and_then(|p| p.parent().map(std::path::Path::to_path_buf))
        .map(|dir| dir.join("python-backend.exe"))
        .unwrap_or_else(|| PathBuf::from("python-backend.exe"))
}
