//! IPC-команды для админ-режима.
//!
//! Вызываются из React через `@tauri-apps/api/core` (invoke). Доступны только
//! когда активен админ-режим (см. kiosk.rs).
//!
//! Настройки (папка изображений, автозагрузка) здесь НЕ живут: их владелец —
//! бэкенд, и админ-панель работает с ними через тот же HTTP-API, что и браузер
//! (см. backend/src/apps/admin). Здесь остаются только команды управления
//! жизненным циклом приложения и проверка админ-режима.

use tauri::AppHandle;

#[tauri::command]
pub fn exit_app(app: AppHandle) {
    eprintln!("[kiosk] exit_app: останавливаю бэкенд и вызываю AppHandle::exit(0)");
    crate::process::shutdown_backend(&app);
    app.exit(0);
}

#[tauri::command]
pub fn restart_app(app: AppHandle) {
    eprintln!("[kiosk] restart_app: останавливаю бэкенд и перезапускаю приложение");
    crate::process::shutdown_backend(&app);
    app.restart();
}

#[tauri::command]
pub fn clear_admin_mode() {
    #[cfg(target_os = "windows")]
    crate::kiosk::clear_admin_mode();
}

#[tauri::command]
pub fn is_admin_active() -> bool {
    #[cfg(target_os = "windows")]
    {
        crate::kiosk::is_admin_active()
    }
    #[cfg(not(target_os = "windows"))]
    {
        false
    }
}

#[tauri::command]
pub fn set_exit_allowed(allowed: bool) {
    #[cfg(target_os = "windows")]
    crate::kiosk::set_exit_allowed(allowed);
    #[cfg(not(target_os = "windows"))]
    let _ = allowed;
}

#[tauri::command]
pub fn get_update_channel() -> String {
    crate::updater::channel().to_string()
}
