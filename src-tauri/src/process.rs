//! Управление Python-бэкендом как child process.

use std::io;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::thread;
use std::time::{Duration, Instant};

use tauri::{AppHandle, Manager};

use crate::{BACKEND_HTTPS_PORT, BACKEND_HTTP_PORT};

const STARTUP_TIMEOUT: Duration = Duration::from_secs(60);
const POLL_INTERVAL: Duration = Duration::from_millis(300);

pub struct BackendProcess {
    child: Child,

    #[cfg(target_os = "windows")]
    job: Option<job::JobObject>,

    stopped: bool,
}

impl BackendProcess {
    pub fn spawn_and_wait(app: &AppHandle) -> io::Result<Self> {
        let port = backend_port(app);
        if is_port_busy(port) {
            return Err(io::Error::new(
                io::ErrorKind::AddrInUse,
                format!(
                    "порт {port} уже занят: вероятно, остался бэкенд от прошлого \
                     запуска. Остановите его (`make kill-backend`) и запустите приложение снова"
                ),
            ));
        }

        let child = spawn_backend(app)?;

        #[cfg(target_os = "windows")]
        let job = match job::JobObject::create_and_assign(child.id()) {
            Ok(job) => {
                eprintln!(
                    "[backend] Job Object создан, pid={} привязан (kill-on-close)",
                    child.id()
                );
                Some(job)
            }
            Err(e) => {
                eprintln!(
                    "[backend] не удалось привязать pid={} к Job Object: {e}; \
                     останавливать будем через taskkill",
                    child.id()
                );
                None
            }
        };

        #[cfg(target_os = "windows")]
        let mut proc = Self {
            child,
            job,
            stopped: false,
        };
        #[cfg(not(target_os = "windows"))]
        let mut proc = Self {
            child,
            stopped: false,
        };

        let deadline = Instant::now() + STARTUP_TIMEOUT;
        while Instant::now() < deadline {
            if is_backend_ready(port) {
                return Ok(proc);
            }
            thread::sleep(POLL_INTERVAL);
        }

        proc.shutdown();
        Err(io::Error::new(
            io::ErrorKind::TimedOut,
            format!("Python backend не ответил на порту {port} за {STARTUP_TIMEOUT:?}"),
        ))
    }

    pub fn shutdown(&mut self) {
        if self.stopped {
            return;
        }
        self.stopped = true;

        let pid = self.child.id();
        eprintln!("[backend] shutdown: останавливаю дерево процессов pid={pid}");

        #[cfg(target_os = "windows")]
        {
            use std::os::windows::process::CommandExt;

            const CREATE_NO_WINDOW: u32 = 0x0800_0000;
            let status = Command::new("taskkill")
                .args(["/F", "/T", "/PID", &pid.to_string()])
                .creation_flags(CREATE_NO_WINDOW)
                .stdout(Stdio::null())
                .stderr(Stdio::null())
                .status();
            eprintln!("[backend] taskkill /F /T /PID {pid} -> {status:?}");

            if let Some(job) = self.job.take() {
                drop(job);
                eprintln!("[backend] Job Object закрыт (потомки убиты ОС)");
            }
        }

        let _ = self.child.kill();
        let _ = self.child.wait();
        eprintln!("[backend] shutdown: завершено для pid={pid}");
    }
}

impl Drop for BackendProcess {
    fn drop(&mut self) {
        eprintln!(
            "[backend] Drop для BackendProcess вызван (pid={})",
            self.child.id()
        );
        self.shutdown();
    }
}

pub fn shutdown_backend(app: &AppHandle) {
    let Some(state) = app.try_state::<std::sync::Mutex<BackendProcess>>() else {
        return;
    };
    let mut backend = match state.inner().lock() {
        Ok(guard) => guard,
        Err(poisoned) => poisoned.into_inner(),
    };
    backend.shutdown();
}

#[cfg(target_os = "windows")]
mod job {
    use std::ffi::c_void;
    use std::io;

    use windows::core::PCWSTR;
    use windows::Win32::Foundation::{CloseHandle, HANDLE};
    use windows::Win32::System::JobObjects::{
        AssignProcessToJobObject, CreateJobObjectW, JobObjectExtendedLimitInformation,
        SetInformationJobObject, JOBOBJECT_EXTENDED_LIMIT_INFORMATION,
        JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
    };
    use windows::Win32::System::Threading::{OpenProcess, PROCESS_SET_QUOTA, PROCESS_TERMINATE};

    pub struct JobObject(usize);

    impl JobObject {
        pub fn create_and_assign(pid: u32) -> io::Result<Self> {
            unsafe {
                let job = CreateJobObjectW(None, PCWSTR::null()).map_err(to_io)?;

                let mut info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION::default();
                info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
                SetInformationJobObject(
                    job,
                    JobObjectExtendedLimitInformation,
                    &info as *const _ as *const c_void,
                    std::mem::size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>() as u32,
                )
                .map_err(to_io)?;

                let process = OpenProcess(PROCESS_SET_QUOTA | PROCESS_TERMINATE, false, pid)
                    .map_err(to_io)?;
                let assigned = AssignProcessToJobObject(job, process);
                let _ = CloseHandle(process);
                assigned.map_err(to_io)?;

                Ok(Self(job.0 as usize))
            }
        }
    }

    impl Drop for JobObject {
        fn drop(&mut self) {
            unsafe {
                let _ = CloseHandle(HANDLE(self.0 as *mut c_void));
            }
        }
    }

    fn to_io(err: windows::core::Error) -> io::Error {
        io::Error::other(err.to_string())
    }
}

fn drain_child_output(mut child: Child) -> Child {
    if let Some(reader) = child.stdout.take() {
        drain_pipe(reader, "stdout");
    }
    if let Some(reader) = child.stderr.take() {
        drain_pipe(reader, "stderr");
    }
    child
}

fn drain_pipe<R: io::Read + Send + 'static>(reader: R, label: &'static str) {
    std::thread::spawn(move || {
        use std::io::{BufRead, BufReader};
        let mut lines = BufReader::new(reader).lines();
        while let Some(Ok(line)) = lines.next() {
            eprintln!("[backend:{label}] {line}");
        }
    });
}

fn spawn_backend(app: &AppHandle) -> io::Result<Child> {
    if backend_command_override() {
        let mut cmd = Command::new(backend_command());
        cmd.args(backend_args());
        let child = cmd.stdout(Stdio::piped()).stderr(Stdio::piped()).spawn()?;
        return Ok(drain_child_output(child));
    }

    #[cfg(debug_assertions)]
    {
        let mut cmd = Command::new("poetry");
        cmd.current_dir(backend_dir()).args([
            "run",
            "uvicorn",
            "src.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            &BACKEND_HTTP_PORT.to_string(),
        ]);
        apply_runtime_env(&mut cmd, app);
        let child = cmd.stdout(Stdio::piped()).stderr(Stdio::piped()).spawn()?;
        Ok(drain_child_output(child))
    }

    #[cfg(not(debug_assertions))]
    {
        spawn_packaged_backend(app)
    }
}

fn apply_runtime_env(cmd: &mut Command, app: &AppHandle) {
    if let Ok(exe) = std::env::current_exe() {
        cmd.env("SCHOOL_KIOSK_APP_EXE", exe);
    }
    if let Some(legacy) = legacy_settings_file(app) {
        cmd.env("SCHOOL_KIOSK_LEGACY_SETTINGS_FILE", legacy);
    }
}

fn legacy_settings_file(app: &AppHandle) -> Option<PathBuf> {
    let cfg_dir = app.path().app_config_dir().ok()?;
    Some(crate::settings::settings_file_path(&cfg_dir))
}

#[cfg(not(debug_assertions))]
fn spawn_packaged_backend(app: &AppHandle) -> io::Result<Child> {
    let exe_dir = std::env::current_exe()?
        .parent()
        .map(PathBuf::from)
        .ok_or_else(|| {
            io::Error::new(io::ErrorKind::NotFound, "нет каталога исполняемого файла")
        })?;

    let backend_exe = if cfg!(windows) {
        exe_dir.join("python-backend.exe")
    } else {
        exe_dir.join("python-backend")
    };

    let frontend_dir = exe_dir.join("web").join("dist");

    let https_dir = https_dir(app);
    let cert = https_dir.join("cert.pem");
    let key = https_dir.join("key.pem");

    let mut cmd = Command::new(backend_exe);
    cmd.env("SCHOOL_KIOSK_DATA_DIR", data_dir(app))
        .env("BACKEND_SERVER_HOST", "0.0.0.0")
        .env("BACKEND_DEBUG", "false")
        .env("SCHOOL_KIOSK_FRONTEND_DIR", &frontend_dir);
    if cert.is_file() && key.is_file() {
        cmd.env("BACKEND_SERVER_PORT", BACKEND_HTTPS_PORT.to_string())
            .env("BACKEND_HTTP_REDIRECT_PORT", BACKEND_HTTP_PORT.to_string())
            .env("BACKEND_SSL_CERTFILE", &cert)
            .env("BACKEND_SSL_KEYFILE", &key);
        eprintln!(
            "[backend] TLS включён: https://0.0.0.0:{BACKEND_HTTPS_PORT} \
             (HTTP {BACKEND_HTTP_PORT} -> HTTPS)"
        );
    } else {
        cmd.env("BACKEND_SERVER_PORT", BACKEND_HTTP_PORT.to_string());
        eprintln!(
            "[backend] сертификат не найден ({}), запускаю по HTTP на порту {BACKEND_HTTP_PORT}",
            https_dir.display()
        );
    }
    apply_runtime_env(&mut cmd, app);
    let child = cmd.stdout(Stdio::piped()).stderr(Stdio::piped()).spawn()?;
    Ok(drain_child_output(child))
}

fn backend_port(app: &AppHandle) -> u16 {
    backend_port_for_tls(tls_effective(app))
}

#[cfg(not(debug_assertions))]
fn tls_effective(app: &AppHandle) -> bool {
    tls_enabled(app)
}

#[cfg(debug_assertions)]
fn tls_effective(_app: &AppHandle) -> bool {
    false
}

pub fn backend_port_for_tls(tls_enabled: bool) -> u16 {
    if tls_enabled {
        BACKEND_HTTPS_PORT
    } else {
        BACKEND_HTTP_PORT
    }
}

pub fn backend_url_for_tls(tls_enabled: bool) -> String {
    let scheme = if tls_enabled { "https" } else { "http" };
    let port = backend_port_for_tls(tls_enabled);
    format!("{scheme}://127.0.0.1:{port}/")
}

#[cfg(not(debug_assertions))]
fn https_dir(app: &AppHandle) -> PathBuf {
    data_dir(app).join("https")
}

#[cfg(not(debug_assertions))]
pub fn tls_enabled(app: &AppHandle) -> bool {
    tls_enabled_in(&https_dir(app))
}

pub fn tls_enabled_in(https_dir: &Path) -> bool {
    https_dir.join("cert.pem").is_file() && https_dir.join("key.pem").is_file()
}

#[cfg(not(debug_assertions))]
pub fn frontend_url(app: &AppHandle) -> String {
    backend_url_for_tls(tls_enabled(app))
}

#[cfg(not(debug_assertions))]
fn data_dir(app: &AppHandle) -> PathBuf {
    use tauri::Manager;
    app.path()
        .app_data_dir()
        .unwrap_or_else(|_| std::env::temp_dir().join("school-kiosk"))
}

#[cfg(debug_assertions)]
fn backend_dir() -> PathBuf {
    std::env::var_os("SCHOOL_KIOSK_BACKEND_DIR")
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../backend"))
}

fn backend_command() -> String {
    std::env::var("SCHOOL_KIOSK_BACKEND_CMD").unwrap_or_else(|_| "poetry".into())
}

fn backend_command_override() -> bool {
    std::env::var("SCHOOL_KIOSK_BACKEND_CMD").is_ok()
}

fn backend_args() -> Vec<String> {
    std::env::var("SCHOOL_KIOSK_BACKEND_CMD")
        .map(|s| vec![s])
        .unwrap_or_default()
}

fn is_port_busy(port: u16) -> bool {
    use std::net::TcpListener;

    TcpListener::bind(("127.0.0.1", port)).is_err()
}

fn is_backend_ready(port: u16) -> bool {
    use std::net::TcpStream;
    TcpStream::connect_timeout(
        &format!("127.0.0.1:{port}")
            .parse()
            .expect("valid socket addr"),
        Duration::from_millis(200),
    )
    .is_ok()
}
