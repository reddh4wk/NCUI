fn main() {
    // CRITICAL: link gtk4-layer-shell BEFORE gtk4 / wayland-client so no LD_PRELOAD is needed.
    println!("cargo:rustc-link-arg=-Wl,--no-as-needed");
    pkg_config::Config::new()
        .probe("gtk4-layer-shell-0")
        .expect("missing gtk4-layer-shell-0");
    println!("cargo:rustc-link-arg=-Wl,--as-needed");
    for lib in ["gtk4", "cairo", "pango", "pangocairo"] {
        pkg_config::Config::new()
            .probe(lib)
            .unwrap_or_else(|e| panic!("missing {lib}: {e}"));
    }
    println!("cargo:rustc-link-lib=dl");
}
