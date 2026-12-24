use std::path::PathBuf;
use std::process::Command;

const FIREWALL_RULE_NAME: &str = "School Kiosk (TCP 8443,8765)";

const FIREWALL_PORTS: &str = "8443,8765";

pub fn apply_firewall() -> Result<(), String> {
    eprintln!("[helper] application firewall rule");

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

fn backend_exe_path() -> PathBuf {
    std::env::current_exe()
        .ok()
        .and_then(|p| p.parent().map(std::path::Path::to_path_buf))
        .map(|dir| dir.join("python-backend.exe"))
        .unwrap_or_else(|| PathBuf::from("python-backend.exe"))
}
