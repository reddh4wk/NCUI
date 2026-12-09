fn main() {
    for lib in ["gdk-pixbuf-2.0", "gobject-2.0", "cairo", "pango", "pangocairo"] {
        pkg_config::Config::new()
            .probe(lib)
            .unwrap_or_else(|e| panic!("missing system library {lib}: {e}"));
    }
}
