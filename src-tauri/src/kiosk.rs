//! Киоск-режим (Windows API).

use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::OnceLock;

use tauri::{App, AppHandle, Emitter, Manager, WebviewWindow};

static ADMIN_MODE: AtomicBool = AtomicBool::new(false);

static EXIT_ALLOWED: AtomicBool = AtomicBool::new(false);

static APP_HANDLE: OnceLock<AppHandle> = OnceLock::new();

fn log(msg: &str) {
    eprintln!("[kiosk] {msg}");
    if let Some(app) = APP_HANDLE.get() {
        if let Ok(dir) = app.path().app_data_dir() {
            let logs_dir = dir.join("logs");
            if std::fs::create_dir_all(&logs_dir).is_ok() {
                use std::io::Write;
                if let Ok(mut f) = std::fs::OpenOptions::new()
                    .create(true)
                    .append(true)
                    .open(logs_dir.join("kiosk.log"))
                {
                    let _ = writeln!(f, "{msg}");
                }
            }
        }
    }
}

const ADMIN_SHORTCUT: (&str, &str) = ("Ctrl", "Shift+A");
const EXIT_SHORTCUT: &str = "Ctrl+Alt+X";

pub fn is_admin_active() -> bool {
    ADMIN_MODE.load(Ordering::SeqCst)
}

pub fn exit_allowed() -> bool {
    EXIT_ALLOWED.load(Ordering::SeqCst)
}

pub fn set_exit_allowed(allowed: bool) {
    EXIT_ALLOWED.store(allowed, Ordering::SeqCst);
    log(&format!(
        "exit (Ctrl+Alt+X): {}",
        if allowed {
            "разрешён"
        } else {
            "запрещён"
        }
    ));
}

pub fn request_exit() {
    match APP_HANDLE.get() {
        Some(app) => {
            log("request_exit: запрашиваю выход (AppHandle::exit(0))");
            app.exit(0);
        }
        None => log("request_exit: APP_HANDLE ещё не инициализирован, выход невозможен"),
    }
}

pub fn activate(app: &App) -> Result<(), Box<dyn std::error::Error>> {
    let window = app
        .get_webview_window("main")
        .ok_or("окно 'main' не найдено")?;

    let _ = APP_HANDLE.set(app.handle().clone());

    if let Ok(url) = window.url() {
        log(&format!("WebView URL: {url}"));
    }

    apply_window_state(&window)?;
    start_keyboard_hook();

    println!(
        "Kiosk guard active. Admin: {} , Exit: {}",
        {
            let (c, k) = ADMIN_SHORTCUT;
            format!("{c}+{k}")
        },
        EXIT_SHORTCUT
    );

    Ok(())
}

fn apply_window_state(window: &WebviewWindow) -> tauri::Result<()> {
    window.set_fullscreen(true)?;
    window.set_always_on_top(true)?;
    Ok(())
}

#[cfg(target_os = "windows")]
mod hook {
    use std::ffi::c_void;
    use std::sync::atomic::{AtomicUsize, Ordering};

    use windows::Win32::Foundation::{LPARAM, LRESULT, WPARAM};
    use windows::Win32::UI::Input::KeyboardAndMouse::{
        GetAsyncKeyState, RegisterHotKey, MOD_ALT, MOD_CONTROL, MOD_SHIFT,
    };
    use windows::Win32::UI::WindowsAndMessaging::{
        CallNextHookEx, DispatchMessageW, GetMessageW, SetWindowsHookExW, TranslateMessage, HHOOK,
        KBDLLHOOKSTRUCT, MSG, WH_KEYBOARD_LL, WM_HOTKEY,
    };

    const WM_KEYDOWN: u32 = 0x0100;
    const WM_SYSKEYDOWN: u32 = 0x0104;
    const HC_ACTION: i32 = 0;

    const VK_CTRL: i32 = 0x11;
    const VK_SHIFT: i32 = 0x10;
    const VK_ALT: i32 = 0x12;
    const VK_ESC: i32 = 0x1B;
    const VK_TAB: i32 = 0x09;
    const VK_F4: i32 = 0x73;
    const VK_LWIN: i32 = 0x5B;
    const VK_RWIN: i32 = 0x5C;
    const VK_A: i32 = 0x41;
    const VK_X: i32 = 0x58;

    static HOOK: AtomicUsize = AtomicUsize::new(0);

    const HOTKEY_ID: i32 = 1;
    const EXIT_HOTKEY_ID: i32 = 2;

    pub unsafe fn install() -> Result<(), windows::core::Error> {
        let hook = SetWindowsHookExW(WH_KEYBOARD_LL, Some(hook_proc), None, 0)?;
        HOOK.store(hook.0 as usize, Ordering::SeqCst);
        eprintln!("[kiosk] LL-хук клавиатуры установлен");

        match RegisterHotKey(None, HOTKEY_ID, MOD_CONTROL | MOD_SHIFT, VK_A as u32) {
            Ok(()) => {
                eprintln!("[kiosk] резервная горячая клавиша Ctrl+Shift+A зарегистрирована")
            }
            Err(e) => eprintln!("[kiosk] RegisterHotKey(Ctrl+Shift+A) не удался: {e}"),
        }

        match RegisterHotKey(None, EXIT_HOTKEY_ID, MOD_CONTROL | MOD_ALT, VK_X as u32) {
            Ok(()) => eprintln!("[kiosk] горячая клавиша выхода Ctrl+Alt+X зарегистрирована"),
            Err(e) => eprintln!("[kiosk] RegisterHotKey(Ctrl+Alt+X) не удался: {e}"),
        }

        let mut msg = MSG::default();
        loop {
            let ret = GetMessageW(&mut msg, None, 0, 0);
            if ret.0 <= 0 {
                break;
            }
            if msg.message == WM_HOTKEY {
                match msg.wParam.0 as i32 {
                    HOTKEY_ID => super::toggle_admin_mode_throttled(),
                    EXIT_HOTKEY_ID if super::exit_allowed() => {
                        eprintln!("[kiosk] выход по Ctrl+Alt+X");
                        super::request_exit();
                    }
                    _ => {}
                }
                continue;
            }
            let _ = TranslateMessage(&msg);
            let _ = DispatchMessageW(&msg);
        }
        Ok(())
    }

    extern "system" fn hook_proc(code: i32, wparam: WPARAM, lparam: LPARAM) -> LRESULT {
        if code == HC_ACTION {
            let kb = lparam.0 as *const KBDLLHOOKSTRUCT;
            if !kb.is_null() {
                let key = unsafe { &*kb };
                let msg = wparam.0 as u32;
                let is_down = msg == WM_KEYDOWN || msg == WM_SYSKEYDOWN;

                if is_down {
                    let vk = key.vkCode as i32;

                    if vk == VK_A && is_pressed(VK_CTRL) && is_pressed(VK_SHIFT) {
                        super::toggle_admin_mode_throttled();
                        return LRESULT(1);
                    }

                    if vk == VK_X
                        && is_pressed(VK_CTRL)
                        && is_pressed(VK_ALT)
                        && super::exit_allowed()
                    {
                        eprintln!("[kiosk] выход по Ctrl+Alt+X");
                        super::request_exit();
                        return LRESULT(1);
                    }

                    if is_blocked(vk, is_pressed(VK_ALT)) {
                        return LRESULT(1);
                    }
                }
            }
        }
        let hhk = HHOOK(HOOK.load(Ordering::SeqCst) as *mut c_void);
        unsafe { CallNextHookEx(hhk, code, wparam, lparam) }
    }

    fn is_pressed(vk: i32) -> bool {
        unsafe { GetAsyncKeyState(vk) as u16 & 0x8000 != 0 }
    }

    fn is_blocked(vk: i32, alt: bool) -> bool {
        matches!(vk, VK_ESC | VK_LWIN | VK_RWIN) || (alt && matches!(vk, VK_TAB | VK_F4))
    }
}

static LAST_TOGGLE_MS: AtomicU64 = AtomicU64::new(0);

const TOGGLE_DEBOUNCE_MS: u64 = 500;

fn toggle_admin_mode_throttled() {
    let now = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_millis() as u64)
        .unwrap_or(0);
    let last = LAST_TOGGLE_MS.load(Ordering::SeqCst);
    if now.saturating_sub(last) < TOGGLE_DEBOUNCE_MS {
        return;
    }
    LAST_TOGGLE_MS.store(now, Ordering::SeqCst);
    toggle_admin_mode();
}

fn toggle_admin_mode() {
    ADMIN_MODE.store(!ADMIN_MODE.load(Ordering::SeqCst), Ordering::SeqCst);
    let state = if is_admin_active() { "ON" } else { "OFF" };
    log(&format!("admin mode: {state}"));
    if let Some(app) = APP_HANDLE.get() {
        if let Err(e) = app.emit("admin-mode", is_admin_active()) {
            log(&format!("не удалось отправить событие admin-mode: {e}"));
        } else {
            log("событие admin-mode отправлено");
        }
    }
}

pub fn clear_admin_mode() {
    ADMIN_MODE.store(false, Ordering::SeqCst);
}

fn start_keyboard_hook() {
    #[cfg(target_os = "windows")]
    std::thread::spawn(|| unsafe {
        if let Err(e) = hook::install() {
            eprintln!("[kiosk] не удалось установить хук клавиатуры: {e}");
        }
    });
}
