//! School Kiosk — Tauri desktop shell (логика).

pub mod admin;
#[cfg(target_os = "windows")]
pub mod elevation;
#[cfg(target_os = "windows")]
pub mod kiosk;
pub mod process;
pub mod settings;
pub mod tls_cert;
pub mod updater;

use std::sync::Mutex;

use tauri::{Manager, WindowEvent};

pub const BACKEND_HTTP_PORT: u16 = 8765;
pub const BACKEND_HTTPS_PORT: u16 = 8443;

pub fn run() {
    let app = tauri::Builder::default()
        .setup(|app| {
            app.manage(updater::UpdaterState(std::sync::Mutex::new(
                updater::initial_status(app.handle()),
            )));

            #[cfg(not(debug_assertions))]
            if updater::is_enabled() {
                app.handle()
                    .plugin(tauri_plugin_updater::Builder::new().build())?;
                updater::spawn_auto_update(app.handle().clone());
            }

            #[cfg(not(debug_assertions))]
            tls_cert::ensure_certs(app.handle());

            #[cfg(not(debug_assertions))]
            elevation::ensure_firewall(app.handle());

            let backend = process::BackendProcess::spawn_and_wait(app.handle())?;
            app.manage(Mutex::new(backend));

            if let Some(window) = app.get_webview_window("main") {
                #[cfg(debug_assertions)]
                {
                    window.show()?;
                    window.open_devtools();
                    eprintln!("[kiosk] dev-режим: WebView на devUrl (Vite), DevTools открыты");
                }

                #[cfg(not(debug_assertions))]
                {
                    let frontend_url = process::frontend_url(app.handle());
                    let mut url =
                        tauri::Url::parse(&frontend_url).expect("frontend URL must be valid");
                    url.set_query(Some(&format!("v={}", app.package_info().version)));
                    window.navigate(url)?;
                    window.show()?;
                }
            }

            #[cfg(target_os = "windows")]
            kiosk::activate(app)?;

            Ok(())
        })
        .on_window_event(|_window, event| {
            if let WindowEvent::CloseRequested { api, .. } = event {
                api.prevent_close();
                eprintln!("[kiosk] попытка закрытия окна заблокирована (Alt+F4/WM_CLOSE)");
            }
        })
        .invoke_handler(tauri::generate_handler![
            admin::exit_app,
            admin::restart_app,
            admin::is_admin_active,
            admin::clear_admin_mode,
            admin::set_exit_allowed,
            admin::get_update_channel,
            updater::get_update_status,
        ])
        .build(tauri::generate_context!())
        .expect("error while building School Kiosk");

    app.run(|app_handle, event| match event {
        tauri::RunEvent::ExitRequested { code, .. } => {
            eprintln!("[kiosk] RunEvent::ExitRequested code={code:?}");
        }
        tauri::RunEvent::Exit => {
            eprintln!("[kiosk] RunEvent::Exit: останавливаю Python-бэкенд");
            process::shutdown_backend(app_handle);
        }
        _ => {}
    });
}
