//! Hex / RGBA color parsing and blending matching `core/config.py`.

pub fn parse_hex_rgb(s: &str) -> Option<(u8, u8, u8)> {
    let h = s.trim().strip_prefix('#').unwrap_or(s.trim());
    match h.len() {
        3 => {
            let r = u8::from_str_radix(&h[0..1], 16).ok()? * 17;
            let g = u8::from_str_radix(&h[1..2], 16).ok()? * 17;
            let b = u8::from_str_radix(&h[2..3], 16).ok()? * 17;
            Some((r, g, b))
        }
        6 | 8 => {
            let r = u8::from_str_radix(&h[0..2], 16).ok()?;
            let g = u8::from_str_radix(&h[2..4], 16).ok()?;
            let b = u8::from_str_radix(&h[4..6], 16).ok()?;
            Some((r, g, b))
        }
        _ => None,
    }
}

pub fn parse_rgba_components(s: &str) -> (u8, u8, u8, f64) {
    let t = s.trim();
    if let Some(inner) = t.strip_prefix("rgba(").and_then(|x| x.strip_suffix(')')) {
        let parts: Vec<&str> = inner.split(',').map(str::trim).collect();
        if parts.len() == 4 {
            let r = parts[0].parse::<f64>().unwrap_or(8.0).clamp(0.0, 255.0) as u8;
            let g = parts[1].parse::<f64>().unwrap_or(10.0).clamp(0.0, 255.0) as u8;
            let b = parts[2].parse::<f64>().unwrap_or(15.0).clamp(0.0, 255.0) as u8;
            let a = parts[3].parse::<f64>().unwrap_or(1.0).clamp(0.0, 1.0);
            return (r, g, b, a);
        }
    }
    if let Some(inner) = t.strip_prefix("rgb(").and_then(|x| x.strip_suffix(')')) {
        let parts: Vec<&str> = inner.split(',').map(str::trim).collect();
        if parts.len() == 3 {
            let r = parts[0].parse::<f64>().unwrap_or(8.0).clamp(0.0, 255.0) as u8;
            let g = parts[1].parse::<f64>().unwrap_or(10.0).clamp(0.0, 255.0) as u8;
            let b = parts[2].parse::<f64>().unwrap_or(15.0).clamp(0.0, 255.0) as u8;
            return (r, g, b, 1.0);
        }
    }
    if let Some((r, g, b)) = parse_hex_rgb(t) {
        let h = t.strip_prefix('#').unwrap_or(t);
        let a = if h.len() == 8 {
            u8::from_str_radix(&h[6..8], 16).unwrap_or(255) as f64 / 255.0
        } else {
            1.0
        };
        return (r, g, b, a);
    }
    (8, 10, 15, 0.92)
}

pub fn hex_to_rgba_f(s: &str, alpha_override: Option<f64>) -> (f64, f64, f64, f64) {
    let (r, g, b, a) = parse_rgba_components(s);
    (
        r as f64 / 255.0,
        g as f64 / 255.0,
        b as f64 / 255.0,
        alpha_override.unwrap_or(a).clamp(0.0, 1.0),
    )
}

pub fn mix_rgb(a: (u8, u8, u8), b: (u8, u8, u8), t: f64) -> (u8, u8, u8) {
    let k = t.clamp(0.0, 1.0);
    let mix = |x: u8, y: u8| -> u8 { ((x as f64) * (1.0 - k) + (y as f64) * k).round().clamp(0.0, 255.0) as u8 };
    (mix(a.0, b.0), mix(a.1, b.1), mix(a.2, b.2))
}

pub fn rgba_css(rgb: (u8, u8, u8), alpha: f64) -> String {
    format!("rgba({}, {}, {}, {:.3})", rgb.0, rgb.1, rgb.2, alpha.clamp(0.0, 1.0))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parse_colors() {
        assert_eq!(parse_hex_rgb("#00f0ff"), Some((0, 240, 255)));
        assert_eq!(parse_hex_rgb("#f0a"), Some((255, 0, 170)));
        assert_eq!(parse_rgba_components("rgba(10, 20, 30, 0.5)"), (10, 20, 30, 0.5));
        assert_eq!(mix_rgb((0, 0, 0), (100, 200, 50), 0.5), (50, 100, 25));
    }
}
