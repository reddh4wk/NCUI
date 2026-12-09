//! High-speed multi-threaded PNG ASCII-art renderer (`nc-asciifier`).
//! Preserves 1:1 cache format (`_RENDER_VERSION = 2`), Bayer 2x2 dithering,
//! color modes, fullwidth CJK density sorting, and preview/full pipelines.

#![allow(unknown_lints, clippy::chunks_exact_to_as_chunks)]

mod ffi;

use ffi::{cairo_rgb24_stride, load_rgb_image, write_rgb24_png, GlyphMask, GlyphRasterizer, RgbImage};
use nc_common::paths::atomic_write_text;
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::collections::{HashMap, HashSet};
use std::f64::consts::PI;
use std::fs;
use std::io::{self, Read};
use std::path::Path;

const BASE_TARGET_ROWS: f64 = 120.0;
const FONT_TO_HEIGHT_RATIO: f64 = 20.0 / 24.0;
const BAYER_2X2: [[f64; 2]; 2] = [[0.125, 0.625], [0.875, 0.375]];

#[derive(Debug, Deserialize)]
struct RenderJob {
    image_path: String,
    out_path: String,
    char_set_key: String,
    ascii_chars: String,
    #[serde(default)]
    fullwidth: bool,
    mode: String,
    density: f64,
    tint: f64,
    scale: f64,
    contrast: f64,
    brightness: f64,
    invert: bool,
    preview: bool,
    #[serde(default)]
    order_cache_path: String,
}

#[derive(Debug, Deserialize)]
#[serde(tag = "op", rename_all = "snake_case")]
enum Request {
    Render { job: RenderJob },
    RenderBatch { jobs: Vec<RenderJob> },
    SortChars {
        chars: String,
        fullwidth: bool,
        #[serde(default)]
        order_cache_path: String,
    },
}

#[derive(Debug, Serialize)]
struct JobResult {
    ok: bool,
    out_path: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    error: Option<String>,
}

fn font_chain(fullwidth: bool) -> &'static str {
    if fullwidth {
        "Noto Sans CJK JP, Noto Sans Mono CJK JP, DejaVu Sans Mono, Liberation Mono, monospace"
    } else {
        "DejaVu Sans Mono, Liberation Mono, FreeMono, monospace"
    }
}

fn sha256_hex_prefix(input: &str, len: usize) -> String {
    let mut h = Sha256::new();
    h.update(input.as_bytes());
    let digest = h.finalize();
    let mut hex = String::with_capacity(digest.len() * 2);
    for b in digest {
        use std::fmt::Write;
        let _ = write!(&mut hex, "{b:02x}");
    }
    hex.truncate(len);
    hex
}

fn sort_chars_by_density(chars: &str, fullwidth: bool, order_cache_path: &str) -> String {
    let chain = font_chain(fullwidth);
    let disk_key = sha256_hex_prefix(&format!("pango:{chain}:{chars}"), 24);
    let mut disk_map: HashMap<String, String> = if !order_cache_path.is_empty() {
        fs::read_to_string(order_cache_path)
            .ok()
            .and_then(|s| serde_json::from_str(&s).ok())
            .unwrap_or_default()
    } else {
        HashMap::new()
    };
    if let Some(hit) = disk_map.get(&disk_key) {
        if hit.chars().count() >= 2 {
            return hit.clone();
        }
    }

    let mut seen = HashSet::new();
    let mut rast = GlyphRasterizer::new(chain, 24.0, 36, 36);
    let mut scores: Vec<(u64, char)> = Vec::new();
    for ch in chars.chars() {
        if !seen.insert(ch) {
            continue;
        }
        if ch == ' ' || ch == '\u{3000}' {
            scores.push((0, ch));
            continue;
        }
        let m = rast.rasterize(ch);
        let ink: u64 = m.alpha.iter().map(|&a| a as u64).sum();
        if ink > 0 {
            scores.push((ink, ch));
        }
    }
    scores.sort_by_key(|&(ink, _)| ink);
    let result: String = scores.into_iter().map(|(_, ch)| ch).collect();
    let final_s = if result.chars().count() >= 2 {
        result
    } else {
        chars.to_string()
    };
    if !order_cache_path.is_empty() {
        disk_map.insert(disk_key, final_s.clone());
        if let Ok(json) = serde_json::to_string(&disk_map) {
            let _ = atomic_write_text(Path::new(order_cache_path), &json, None);
        }
    }
    final_s
}

#[inline]
fn sinc(x: f64) -> f64 {
    if x.abs() < 1e-12 {
        1.0
    } else {
        let px = PI * x;
        px.sin() / px
    }
}

#[inline]
fn lanczos3(x: f64) -> f64 {
    let ax = x.abs();
    if ax < 3.0 {
        sinc(ax) * sinc(ax / 3.0)
    } else {
        0.0
    }
}

fn build_lanczos_coeffs(src_len: usize, dst_len: usize) -> Vec<(usize, Vec<f32>)> {
    let scale = src_len as f64 / dst_len.max(1) as f64;
    let filter_scale = scale.max(1.0);
    let support = 3.0 * filter_scale;
    let mut out = Vec::with_capacity(dst_len);
    for i in 0..dst_len {
        let center = (i as f64 + 0.5) * scale;
        let xmin = ((center - support + 0.5).floor() as isize).max(0) as usize;
        let xmax = ((center + support + 0.5).floor() as isize).min(src_len as isize) as usize;
        let mut weights = Vec::with_capacity(xmax.saturating_sub(xmin).max(1));
        let mut sum = 0.0f64;
        for x in xmin..xmax {
            let w = lanczos3((x as f64 + 0.5 - center) / filter_scale);
            weights.push(w);
            sum += w;
        }
        let inv = if sum.abs() > 1e-12 { 1.0 / sum } else { 1.0 };
        let wf: Vec<f32> = weights.into_iter().map(|w| (w * inv) as f32).collect();
        out.push((xmin, wf));
    }
    out
}

fn resize_lanczos(img: &RgbImage, dst_w: usize, dst_h: usize) -> RgbImage {
    let dw = dst_w.max(1);
    let dh = dst_h.max(1);
    if img.width == dw && img.height == dh {
        return RgbImage { width: dw, height: dh, data: img.data.clone() };
    }
    let sw = img.width;
    let sh = img.height;
    let nthreads = std::thread::available_parallelism().map(|n| n.get()).unwrap_or(4).min(16);

    // Horizontal pass: sw x sh -> dw x sh (f32)
    let x_coeffs = build_lanczos_coeffs(sw, dw);
    let mut tmp = vec![0.0f32; dw * sh * 3];
    let rows_per = sh.div_ceil(nthreads).max(1);
    std::thread::scope(|scope| {
        let src = &img.data;
        let xc = &x_coeffs;
        for (bi, chunk) in tmp.chunks_mut(rows_per * dw * 3).enumerate() {
            let y0 = bi * rows_per;
            let cnt = chunk.len() / (dw * 3);
            scope.spawn(move || {
                for ry in 0..cnt {
                    let srow = &src[(y0 + ry) * sw * 3..(y0 + ry + 1) * sw * 3];
                    let drow = &mut chunk[ry * dw * 3..(ry + 1) * dw * 3];
                    for (dx, (xmin, ws)) in xc.iter().enumerate() {
                        let (mut r, mut g, mut b) = (0.0f32, 0.0f32, 0.0f32);
                        let mut si = xmin * 3;
                        for &w in ws {
                            r += srow[si] as f32 * w;
                            g += srow[si + 1] as f32 * w;
                            b += srow[si + 2] as f32 * w;
                            si += 3;
                        }
                        let di = dx * 3;
                        drow[di] = r;
                        drow[di + 1] = g;
                        drow[di + 2] = b;
                    }
                }
            });
        }
    });

    // Vertical pass: dw x sh -> dw x dh (u8)
    let y_coeffs = build_lanczos_coeffs(sh, dh);
    let mut dst = vec![0u8; dw * dh * 3];
    let drows_per = dh.div_ceil(nthreads).max(1);
    std::thread::scope(|scope| {
        let tmp_ref = &tmp;
        let yc = &y_coeffs;
        for (bi, chunk) in dst.chunks_mut(drows_per * dw * 3).enumerate() {
            let y0 = bi * drows_per;
            let cnt = chunk.len() / (dw * 3);
            scope.spawn(move || {
                for ry in 0..cnt {
                    let (ymin, ref ws) = yc[y0 + ry];
                    let drow = &mut chunk[ry * dw * 3..(ry + 1) * dw * 3];
                    for dx in 0..dw {
                        let (mut r, mut g, mut b) = (0.0f32, 0.0f32, 0.0f32);
                        let base_x = dx * 3;
                        for (k, &w) in ws.iter().enumerate() {
                            let ti = (ymin + k) * dw * 3 + base_x;
                            r += tmp_ref[ti] * w;
                            g += tmp_ref[ti + 1] * w;
                            b += tmp_ref[ti + 2] * w;
                        }
                        drow[base_x] = r.round().clamp(0.0, 255.0) as u8;
                        drow[base_x + 1] = g.round().clamp(0.0, 255.0) as u8;
                        drow[base_x + 2] = b.round().clamp(0.0, 255.0) as u8;
                    }
                }
            });
        }
    });

    RgbImage { width: dw, height: dh, data: dst }
}

fn apply_enhance(img: &mut RgbImage, brightness: f64, contrast: f64, invert: bool) {
    if (brightness - 1.0).abs() > 1e-6 {
        let f = brightness as f32;
        for b in &mut img.data {
            *b = (*b as f32 * f).round().clamp(0.0, 255.0) as u8;
        }
    }
    if (contrast - 1.0).abs() > 1e-6 {
        // Matches Pillow ImageEnhance.Contrast (blend with mean grayscale image).
        let px_count = (img.width * img.height).max(1) as f64;
        let mut luma_sum = 0.0f64;
        for px in img.data.chunks_exact(3) {
            luma_sum += (px[0] as f64 * 0.299 + px[1] as f64 * 0.587 + px[2] as f64 * 0.114)
                .round();
        }
        let mean = (luma_sum / px_count + 0.5).floor() as f32;
        let f = contrast as f32;
        for b in &mut img.data {
            *b = (mean + (*b as f32 - mean) * f).round().clamp(0.0, 255.0) as u8;
        }
    }
    if invert {
        for b in &mut img.data {
            *b = 255 - *b;
        }
    }
}

#[inline]
fn apply_color_mode(r: u8, g: u8, b: u8, lum: f64, mode: &str) -> (u8, u8, u8) {
    match mode {
        "grayscale" => {
            let v = (lum * 1.05).round().clamp(0.0, 255.0) as u8;
            (v, v, v)
        }
        "matrix" => {
            let v = (lum * 1.15).round().clamp(0.0, 255.0) as u8;
            (((v as f64) * 0.10) as u8, v, ((v as f64) * 0.22) as u8)
        }
        "amber" => {
            let v = (lum * 1.15).round().clamp(0.0, 255.0) as u8;
            (v, ((v as f64) * 0.70) as u8, ((v as f64) * 0.08) as u8)
        }
        _ => (r, g, b),
    }
}

fn render_job(job: &RenderJob, sort_cache: &mut HashMap<(bool, String), String>) -> Result<String, String> {
    let mut img = load_rgb_image(Path::new(&job.image_path))?;
    let orig_w = img.width as f64;
    let orig_h = img.height as f64;

    let chars_owned = if job.fullwidth {
        let key = (job.fullwidth, job.ascii_chars.clone());
        sort_cache
            .entry(key)
            .or_insert_with(|| sort_chars_by_density(&job.ascii_chars, true, &job.order_cache_path))
            .clone()
    } else {
        job.ascii_chars.clone()
    };
    let ascii_chars: Vec<char> = chars_owned.chars().collect();
    if ascii_chars.is_empty() {
        return Err("empty ascii_chars".to_string());
    }
    let cell_aspect = if job.fullwidth { 1.0 } else { 0.5 };

    let (out_w, out_h, cols, rows, sampled) = if job.preview {
        let max_dim = 640.0;
        let fit_scale = (max_dim / orig_w.max(orig_h).max(1.0)).min(1.0);
        let mut ow = (orig_w * fit_scale * job.scale).round().max(16.0) as usize;
        let mut oh = (orig_h * fit_scale * job.scale).round().max(16.0) as usize;
        if ow.max(oh) > 640 {
            let cap = max_dim / ow.max(oh) as f64;
            ow = (ow as f64 * cap).round().max(16.0) as usize;
            oh = (oh as f64 * cap).round().max(16.0) as usize;
        }
        let base_ch = (orig_h / BASE_TARGET_ROWS) * fit_scale;
        let base_cw = base_ch * cell_aspect;
        let mut rows = ((oh as f64 / base_ch.max(1e-3)) * job.density).round().max(4.0) as usize;
        let mut cols = ((ow as f64 / base_cw.max(1e-3)) * job.density).round().max(4.0) as usize;
        let max_rows = (oh as f64 / 4.0).floor().max(4.0) as usize;
        if rows > max_rows {
            let ratio = max_rows as f64 / rows as f64;
            rows = max_rows;
            cols = (cols as f64 * ratio).round().max(4.0) as usize;
        }
        let mut s = resize_lanczos(&img, cols, rows);
        apply_enhance(&mut s, job.brightness, job.contrast, job.invert);
        (ow, oh, cols, rows, s)
    } else {
        apply_enhance(&mut img, job.brightness, job.contrast, job.invert);
        let ow = (orig_w * job.scale).round().max(1.0) as usize;
        let oh = (orig_h * job.scale).round().max(1.0) as usize;
        let base_ch = orig_h / BASE_TARGET_ROWS;
        let base_cw = base_ch * cell_aspect;
        let rows = ((oh as f64 / base_ch.max(1e-6)) * job.density).round().max(1.0) as usize;
        let cols = ((ow as f64 / base_cw.max(1e-6)) * job.density).round().max(1.0) as usize;
        let s = resize_lanczos(&img, cols, rows);
        (ow, oh, cols, rows, s)
    };

    let cell_w = out_w as f64 / cols as f64;
    let cell_h = out_h as f64 / rows as f64;
    let font_size = (cell_h * FONT_TO_HEIGHT_RATIO).round().max(1.0);

    let is_mono = job.mode != "color";
    let is_binary = job.char_set_key == "binary";
    let base_bg: (u8, u8, u8) = if job.invert { (245, 245, 237) } else { (10, 10, 18) };
    let num_chars = ascii_chars.len();
    let last_idx = num_chars - 1;

    let mut lums = Vec::with_capacity(cols * rows);
    let mut sigs = Vec::with_capacity(cols * rows);
    let mut vis_sigs = if is_binary { Vec::with_capacity(cols * rows) } else { Vec::new() };
    for px in sampled.data.chunks_exact(3) {
        let (r, g, b) = (px[0] as f64, px[1] as f64, px[2] as f64);
        let luma = 0.299 * r + 0.587 * g + 0.114 * b;
        let eff = if is_mono { 0.65 * luma + 0.35 * r.max(g).max(b) } else { luma };
        let sig = if job.invert { 255.0 - eff } else { eff };
        lums.push(eff);
        sigs.push(sig);
        if is_binary && sig >= 6.0 {
            vis_sigs.push(sig);
        }
    }
    let (bin_p10, bin_span) = if is_binary {
        if !vis_sigs.is_empty() {
            vis_sigs.sort_by(|a, b| a.total_cmp(b));
            let p10 = vis_sigs[(vis_sigs.len() as f64 * 0.10) as usize];
            let p90 = vis_sigs[(vis_sigs.len() as f64 * 0.90) as usize];
            (p10, (p90 - p10).max(12.0))
        } else {
            (10.0, 190.0)
        }
    } else {
        (0.0, 1.0)
    };

    // Precompute cell glyphs, fg colors, bg colors, and unique glyph set.
    let mut cell_chars = vec![' '; cols * rows];
    let mut cell_fg = vec![(0u8, 0u8, 0u8); cols * rows];
    let mut cell_bg = if job.tint > 0.0 { vec![base_bg; cols * rows] } else { Vec::new() };
    let mut unique_glyphs: HashSet<char> = HashSet::new();

    for r in 0..rows {
        let brow = BAYER_2X2[r & 1];
        for c in 0..cols {
            let idx = r * cols + c;
            let sig = sigs[idx];
            let ch = if is_binary {
                if sig < 6.0 {
                    ' '
                } else {
                    let norm = ((sig - bin_p10) / bin_span).clamp(0.0, 1.0);
                    if norm > brow[c & 1] { '0' } else { '1' }
                }
            } else {
                let ci = (((sig / 256.0) * num_chars as f64) as usize).min(last_idx);
                ascii_chars[ci]
            };
            let pi = idx * 3;
            let fg = apply_color_mode(sampled.data[pi], sampled.data[pi + 1], sampled.data[pi + 2], lums[idx], &job.mode);
            cell_chars[idx] = ch;
            cell_fg[idx] = fg;
            if job.tint > 0.0 {
                cell_bg[idx] = if job.invert {
                    (
                        (base_bg.0 as f64 - (255 - fg.0) as f64 * job.tint).clamp(0.0, 255.0) as u8,
                        (base_bg.1 as f64 - (255 - fg.1) as f64 * job.tint).clamp(0.0, 255.0) as u8,
                        (base_bg.2 as f64 - (255 - fg.2) as f64 * job.tint).clamp(0.0, 255.0) as u8,
                    )
                } else {
                    (
                        (base_bg.0 as f64 + fg.0 as f64 * job.tint).clamp(0.0, 255.0) as u8,
                        (base_bg.1 as f64 + fg.1 as f64 * job.tint).clamp(0.0, 255.0) as u8,
                        (base_bg.2 as f64 + fg.2 as f64 * job.tint).clamp(0.0, 255.0) as u8,
                    )
                };
            }
            if ch != ' ' && ch != '\u{3000}' {
                unique_glyphs.insert(ch);
            }
        }
    }

    // Pre-rasterize every unique glyph ONCE via PangoCairo (single-threaded, ~1-5 ms).
    let cap_w = (cell_w * 2.5).ceil().max(font_size * 2.0) as usize + 8;
    let cap_h = (cell_h * 2.0).ceil().max(font_size * 2.0) as usize + 8;
    let mut rast = GlyphRasterizer::new(font_chain(job.fullwidth), font_size, cap_w, cap_h);
    let mut masks: HashMap<char, GlyphMask> = HashMap::with_capacity(unique_glyphs.len());
    for ch in unique_glyphs {
        masks.insert(ch, rast.rasterize(ch));
    }
    drop(rast);

    // Allocate Cairo native RGB24 (little-endian BGRx) output buffer and render in parallel bands.
    let stride = cairo_rgb24_stride(out_w);
    let mut out_buf = vec![0u8; stride * out_h];
    let nthreads = std::thread::available_parallelism().map(|n| n.get()).unwrap_or(4).min(32);
    let rows_per = rows.div_ceil(nthreads).max(1);

    // Step 1: Fill background (solid or nearest-upscaled tint grid) in parallel scanlines.
    let y_per = out_h.div_ceil(nthreads).max(1);
    std::thread::scope(|scope| {
        let bg_ref = &cell_bg;
        for (bi, chunk) in out_buf.chunks_mut(y_per * stride).enumerate() {
            let y0 = bi * y_per;
            let h_cnt = chunk.len() / stride;
            scope.spawn(move || {
                if bg_ref.is_empty() {
                    let px_bytes = [base_bg.2, base_bg.1, base_bg.0, 0xFF];
                    for ly in 0..h_cnt {
                        let row = &mut chunk[ly * stride..ly * stride + out_w * 4];
                        for dst in row.chunks_exact_mut(4) {
                            dst.copy_from_slice(&px_bytes);
                        }
                    }
                } else {
                    for ly in 0..h_cnt {
                        let gy = (((y0 + ly) * rows) / out_h).min(rows - 1);
                        let row = &mut chunk[ly * stride..ly * stride + out_w * 4];
                        let grow = &bg_ref[gy * cols..(gy + 1) * cols];
                        for x in 0..out_w {
                            let gx = ((x * cols) / out_w).min(cols - 1);
                            let c = grow[gx];
                            let di = x * 4;
                            row[di] = c.2;
                            row[di + 1] = c.1;
                            row[di + 2] = c.0;
                            row[di + 3] = 0xFF;
                        }
                    }
                }
            });
        }
    });

    // Step 2: Alpha-composite glyphs in disjoint vertical output strips (safe & race-free!).
    let max_glyph_h = masks.values().map(|m| m.height).max().unwrap_or(0);
    std::thread::scope(|scope| {
        let cc = &cell_chars;
        let cf = &cell_fg;
        let mk = &masks;
        for (bi, chunk) in out_buf.chunks_mut(y_per * stride).enumerate() {
            let band_y0 = bi * y_per;
            let band_h = chunk.len() / stride;
            let band_y1 = band_y0 + band_h;
            let r_start = ((band_y0.saturating_sub(max_glyph_h)) as f64 / cell_h).floor().max(0.0) as usize;
            let r_end = ((band_y1 as f64 / cell_h).ceil() as usize + 1).min(rows);
            let _ = rows_per;
            scope.spawn(move || {
                for r in r_start..r_end {
                    let y0 = (r as f64 * cell_h) as isize;
                    for c in 0..cols {
                        let idx = r * cols + c;
                        let ch = cc[idx];
                        if ch == ' ' || ch == '\u{3000}' {
                            continue;
                        }
                        let Some(mask) = mk.get(&ch) else { continue };
                        if mask.width == 0 || mask.height == 0 {
                            continue;
                        }
                        let x0 = (c as f64 * cell_w) as usize;
                        if x0 >= out_w {
                            continue;
                        }
                        let (fr, fg, fb) = cf[idx];
                        let copy_w = mask.width.min(out_w - x0);
                        let my_start = (band_y0 as isize - y0).max(0) as usize;
                        let my_end = ((band_y1 as isize - y0).max(0) as usize).min(mask.height);
                        for my in my_start..my_end {
                            let dy = (y0 + my as isize) as usize - band_y0;
                            let drow = &mut chunk[dy * stride + x0 * 4..dy * stride + (x0 + copy_w) * 4];
                            let arow = &mask.alpha[my * mask.width..my * mask.width + copy_w];
                            for (mx, &alpha_b) in arow.iter().enumerate().take(copy_w) {
                                let a = alpha_b as u32;
                                if a == 0 {
                                    continue;
                                }
                                let di = mx * 4;
                                if a == 255 {
                                    drow[di] = fb;
                                    drow[di + 1] = fg;
                                    drow[di + 2] = fr;
                                } else {
                                    let inv = 255 - a;
                                    drow[di] = ((fb as u32 * a + drow[di] as u32 * inv + 127) / 255) as u8;
                                    drow[di + 1] = ((fg as u32 * a + drow[di + 1] as u32 * inv + 127) / 255) as u8;
                                    drow[di + 2] = ((fr as u32 * a + drow[di + 2] as u32 * inv + 127) / 255) as u8;
                                }
                            }
                        }
                    }
                }
            });
        }
    });

    let out_p = Path::new(&job.out_path);
    if let Some(parent) = out_p.parent().filter(|p| !p.as_os_str().is_empty()) {
        fs::create_dir_all(parent).map_err(|e| format!("mkdir failed: {e}"))?;
    }
    let tmp_p = out_p.with_extension(format!("tmp.{}.png", std::process::id()));
    let wres = write_rgb24_png(&mut out_buf, out_w, out_h, stride, &tmp_p);
    if let Err(e) = wres {
        let _ = fs::remove_file(&tmp_p);
        return Err(e);
    }
    fs::rename(&tmp_p, out_p).map_err(|e| {
        let _ = fs::remove_file(&tmp_p);
        format!("rename failed: {e}")
    })?;
    Ok(job.out_path.clone())
}

fn main() {
    let mut input = String::new();
    if let Err(e) = io::stdin().read_to_string(&mut input) {
        eprintln!("nc-asciifier: failed reading stdin: {e}");
        std::process::exit(2);
    }
    let req: Request = match serde_json::from_str(&input) {
        Ok(r) => r,
        Err(e) => {
            eprintln!("nc-asciifier: invalid JSON request: {e}");
            std::process::exit(2);
        }
    };
    let mut sort_cache = HashMap::new();
    match req {
        Request::Render { job } => match render_job(&job, &mut sort_cache) {
            Ok(out_path) => {
                println!("{}", serde_json::to_string(&JobResult { ok: true, out_path, error: None }).unwrap());
            }
            Err(e) => {
                println!("{}", serde_json::to_string(&JobResult { ok: false, out_path: job.out_path, error: Some(e) }).unwrap());
                std::process::exit(1);
            }
        },
        Request::RenderBatch { jobs } => {
            let results: Vec<JobResult> = jobs
                .iter()
                .map(|j| match render_job(j, &mut sort_cache) {
                    Ok(out_path) => JobResult { ok: true, out_path, error: None },
                    Err(e) => JobResult { ok: false, out_path: j.out_path.clone(), error: Some(e) },
                })
                .collect();
            let all_ok = results.iter().all(|r| r.ok);
            println!("{}", serde_json::to_string(&results).unwrap());
            if !all_ok {
                std::process::exit(1);
            }
        }
        Request::SortChars { chars, fullwidth, order_cache_path } => {
            let sorted = sort_chars_by_density(&chars, fullwidth, &order_cache_path);
            println!("{}", serde_json::json!({"ok": true, "chars": sorted}));
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn color_modes_match_python() {
        assert_eq!(apply_color_mode(100, 150, 200, 140.0, "color"), (100, 150, 200));
        assert_eq!(apply_color_mode(100, 150, 200, 100.0, "grayscale"), (105, 105, 105));
        assert_eq!(apply_color_mode(100, 150, 200, 100.0, "matrix"), (11, 115, 25));
        assert_eq!(apply_color_mode(100, 150, 200, 100.0, "amber"), (115, 80, 9));
    }

    #[test]
    fn lanczos_identity_and_downsample() {
        let src = RgbImage { width: 8, height: 8, data: vec![128; 8 * 8 * 3] };
        let dst = resize_lanczos(&src, 4, 4);
        assert_eq!(dst.width, 4);
        assert_eq!(dst.height, 4);
        assert!(dst.data.iter().all(|&v| v == 128));
    }
}
