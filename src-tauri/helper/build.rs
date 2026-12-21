fn main() {
    #[cfg(target_os = "windows")]
    {
        let mut res = winres::WindowsResource::new();
        res.set_manifest_file("src/manifest.xml");
        res.compile().expect("failed to compile manifest");
    }
}
