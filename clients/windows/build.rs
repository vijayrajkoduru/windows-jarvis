//! Embeds app.manifest in freefall-app when linking with the MSVC linker.
//! Other targets (the `make check-windows` cross-check) build without it:
//! the app then still runs, with older-looking forms.

fn main() {
    println!("cargo:rerun-if-changed=build.rs");
    println!("cargo:rerun-if-changed=app.manifest");
    let os = std::env::var("CARGO_CFG_TARGET_OS").unwrap_or_default();
    let env = std::env::var("CARGO_CFG_TARGET_ENV").unwrap_or_default();
    if os != "windows" || env != "msvc" {
        return;
    }
    let dir = std::env::var("CARGO_MANIFEST_DIR").expect("cargo sets CARGO_MANIFEST_DIR");
    let manifest = std::path::Path::new(&dir).join("app.manifest");
    println!("cargo:rustc-link-arg-bin=freefall-app=/MANIFEST:EMBED");
    println!(
        "cargo:rustc-link-arg-bin=freefall-app=/MANIFESTINPUT:{}",
        manifest.display()
    );
}
