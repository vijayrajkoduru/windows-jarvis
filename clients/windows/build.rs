//! Embeds app.manifest in freefall-app when linking with the MSVC linker,
//! and the JARVIS icon (assets/jarvis.ico) in both programs as icon group 1,
//! the one Explorer and the taskbar show. Other targets (the `make
//! check-windows` cross-check) build without them: the app then still runs,
//! with older-looking forms and Windows' plain program icon.

use std::path::Path;

fn main() {
    println!("cargo:rerun-if-changed=build.rs");
    println!("cargo:rerun-if-changed=app.manifest");
    println!("cargo:rerun-if-changed=assets/jarvis.ico");
    let os = std::env::var("CARGO_CFG_TARGET_OS").unwrap_or_default();
    let env = std::env::var("CARGO_CFG_TARGET_ENV").unwrap_or_default();
    if os != "windows" || env != "msvc" {
        return;
    }
    let dir = std::env::var("CARGO_MANIFEST_DIR").expect("cargo sets CARGO_MANIFEST_DIR");
    let manifest = Path::new(&dir).join("app.manifest");
    println!("cargo:rustc-link-arg-bin=freefall-app=/MANIFEST:EMBED");
    println!(
        "cargo:rustc-link-arg-bin=freefall-app=/MANIFESTINPUT:{}",
        manifest.display()
    );

    let ico = std::fs::read(Path::new(&dir).join("assets").join("jarvis.ico")).expect("assets/jarvis.ico");
    let out = std::env::var("OUT_DIR").expect("cargo sets OUT_DIR");
    let res = Path::new(&out).join("jarvis.res");
    std::fs::write(&res, icon_res(&ico)).expect("write jarvis.res");
    // link.exe takes a compiled resource file as an input.
    for bin in ["freefall-app", "freefall-windows"] {
        println!("cargo:rustc-link-arg-bin={bin}={}", res.display());
    }
}

/// A compiled resource file (.res) holding the .ico's images as RT_ICON 1..n
/// and RT_GROUP_ICON 1 that lists them, as rc.exe writes for an ICON line.
fn icon_res(ico: &[u8]) -> Vec<u8> {
    const RT_ICON: u16 = 3;
    const RT_GROUP_ICON: u16 = 14;
    const EN_US: u16 = 0x0409;
    let le16 = |i: usize| u16::from_le_bytes([ico[i], ico[i + 1]]);
    let le32 = |i: usize| u32::from_le_bytes([ico[i], ico[i + 1], ico[i + 2], ico[i + 3]]);
    assert!(le16(0) == 0 && le16(2) == 1, "assets/jarvis.ico is not an icon file");
    let count = le16(4);
    let mut out = Vec::new();
    // Every .res starts with an empty entry.
    entry(&mut out, 0, 0, 0, 0, &[]);
    let mut group = Vec::new();
    for v in [0u16, 1, count] {
        group.extend(v.to_le_bytes());
    }
    for n in 0..count {
        let e = 6 + 16 * n as usize;
        let (len, offset) = (le32(e + 8) as usize, le32(e + 12) as usize);
        let id = n + 1;
        entry(&mut out, RT_ICON, id, 0x1010, EN_US, &ico[offset..offset + len]);
        // GRPICONDIRENTRY: the ICONDIRENTRY's first 12 bytes, then the id.
        group.extend(&ico[e..e + 12]);
        group.extend(id.to_le_bytes());
    }
    entry(&mut out, RT_GROUP_ICON, 1, 0x1030, EN_US, &group);
    out
}

/// One resource: its header (ordinal type and name) and data, each padded to
/// four bytes.
fn entry(out: &mut Vec<u8>, kind: u16, name: u16, flags: u16, lang: u16, data: &[u8]) {
    out.extend((data.len() as u32).to_le_bytes());
    out.extend(32u32.to_le_bytes());
    for v in [0xFFFF, kind, 0xFFFF, name] {
        out.extend(v.to_le_bytes());
    }
    out.extend(0u32.to_le_bytes()); // data version
    out.extend(flags.to_le_bytes());
    out.extend(lang.to_le_bytes());
    out.extend(0u32.to_le_bytes()); // version
    out.extend(0u32.to_le_bytes()); // characteristics
    out.extend(data);
    while out.len() % 4 != 0 {
        out.push(0);
    }
}
