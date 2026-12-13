//! Встраивает manifest.xml в school-kiosk-helper.exe.
//!
//! Manifest запрашивает права администратора (`requireAdministrator`),
//! поэтому при запуске появляется UAC-диалог.

fn main() {
    #[cfg(target_os = "windows")]
    {
        let mut res = winres::WindowsResource::new();
        res.set_manifest_file("src/manifest.xml");
        res.compile().expect("failed to compile manifest");
    }
}
