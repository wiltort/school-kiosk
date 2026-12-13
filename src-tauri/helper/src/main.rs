//! School Kiosk — elevated helper binary.
//!
//! Запускается с правами администратора (UAC) и выполняет операции, которые
//! требуют elevation:
//!   - Добавление/удаление правил брандмауэра
//!   - Установка сертификата в системное хранилище (LocalMachine\Root)
//!
//! Аргументы командной строки (выбирается ОДНА операция):
//!   --apply-firewall
//!   --remove-firewall
//!   --trust-cert-system <path>

mod elevated;

use std::path::PathBuf;
use std::process;

fn main() {
    let args: Vec<String> = std::env::args().collect();

    if args.len() < 2 {
        eprintln!("Usage: school-kiosk-helper.exe --apply-firewall | --remove-firewall | --trust-cert-system <path>");
        process::exit(1);
    }

    let result = match args[1].as_str() {
        "--apply-firewall" => elevated::apply_firewall(),
        "--remove-firewall" => elevated::remove_firewall(),
        "--trust-cert-system" => {
            let path = args
                .get(2)
                .map(PathBuf::from)
                .unwrap_or_else(|| PathBuf::from("cert.pem"));
            elevated::trust_cert_system(&path)
        }
        other => {
            eprintln!("Unknown command: {other}");
            eprintln!("Supported: --apply-firewall, --remove-firewall, --trust-cert-system <path>");
            process::exit(1);
        }
    };

    if let Err(e) = result {
        eprintln!("[helper] ERROR: {e}");
        process::exit(1);
    }
}
