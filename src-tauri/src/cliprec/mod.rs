//! 클립보드 기록(1.5.4): 사이드바 '클립보드 기록' 화면.
//!
//! JB업무ON 이 켜져 있는 동안 클립보드가 바뀌면(Windows 알림) 그때 들어온 형식을 모두 원래 바이트 그대로 받아 이 PC 에
//! 남기고, 다시 복사하면 그대로 되돌려 넣는다(원래 클립보드와 같은 품질). Windows 클립보드 기록(Win+V)은 읽지 않는다.
//! - 50개까지, 고정은 20개까지(고정도 50개 안에 든다). 넘으면 고정하지 않은 것 가운데 가장 오래된 것부터 지운다.
//! - 용량 상한은 두지 않는다. 형식은 항목마다 deflate 로 줄여 저장한다(손실 없음).
//! - 저장 위치: %LOCALAPPDATA%\kr.go.jbe.automation-suite\cliprec\ (index.json + items\<id>.bin)
//! - 파일 복사는 경로만 남는다(Windows 클립보드와 같음). 잘라내기한 파일도 되돌려 넣을 때는 '복사'로 넣는다.
//! - 비밀번호 관리자 등이 '기록하지 말라'고 표시한 복사는 남기지 않는다.
//!
//! 다른 도구는 이 모듈을 쓰지 않는다.

#[cfg(windows)]
mod win;

use serde::{Deserialize, Serialize};
use std::io::{Read as _, Write as _};
use std::path::{Path, PathBuf};
use std::sync::{Mutex, OnceLock};
use tauri::{AppHandle, Emitter, Manager};

pub const MAX_ITEMS: usize = 50;
pub const MAX_PINNED: usize = 20;
/// 목록에 실어 보내는 글의 최대 글자 수(찾기·미리보기용). 전체 글은 따로 읽는다.
const LIST_TEXT_CHARS: usize = 20_000;

/// 형식 하나. 표준 형식은 name 이 비어 있고 id 로, 등록 형식은 이름으로 다시 찾는다(번호는 켤 때마다 다르다).
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Format {
    pub id: u32,
    pub name: String,
    pub data: Vec<u8>,
}

/// 목록에 남기는 요약(index.json)
#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct Meta {
    pub id: String,
    /// 복사한 시각(유닉스 초)
    pub time: i64,
    /// 글 형식의 글(앞 LIST_TEXT_CHARS 글자까지)
    pub text: String,
    pub text_len: usize,
    pub has_html: bool,
    pub has_image: bool,
    #[serde(default)]
    pub image_size: Option<(u32, u32)>,
    /// 파일 복사의 파일 경로
    #[serde(default)]
    pub files: Vec<String>,
    /// 들어 있는 형식 이름(화면 표시용)
    pub formats: Vec<String>,
    /// 원래 크기(바이트) 합
    pub bytes: u64,
    /// 복사한 프로그램(실행 파일 이름)
    #[serde(default)]
    pub source: String,
    #[serde(default)]
    pub pinned: bool,
    /// 같은 복사가 거듭 들어오는지 가릴 값
    #[serde(default)]
    pub hash: u64,
}

#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct FileEntry {
    pub path: String,
    pub exists: bool,
}

#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct ListItem {
    #[serde(flatten)]
    pub meta: Meta,
    pub file_entries: Vec<FileEntry>,
}

#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct ClipList {
    pub recording: bool,
    /// 기록기를 켜지 못했으면 그 까닭
    pub error: Option<String>,
    pub items: Vec<ListItem>,
    pub max_items: usize,
    pub max_pinned: usize,
    /// 저장 폴더가 차지하는 바이트
    pub disk_bytes: u64,
}

#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct ImageData {
    pub png_base64: String,
    pub width: u32,
    pub height: u32,
}

#[derive(Debug, Deserialize)]
pub struct SaveRequest {
    pub id: String,
    pub name: String,
}

#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct SaveResult {
    pub saved: Vec<String>,
    pub failed: Vec<String>,
}

/// 합쳐 복사의 한 조각: 글이거나(text), 기록의 그림(image_id)
#[derive(Debug, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct MergePart {
    pub text: Option<String>,
    pub image_id: Option<String>,
}

// ── 저장소 ─────────────────────────────────────────────────────

struct Store {
    dir: PathBuf,
    items: Vec<Meta>,
    recording: bool,
    error: Option<String>,
}

static STORE: OnceLock<Mutex<Store>> = OnceLock::new();
static APP: OnceLock<AppHandle> = OnceLock::new();

fn store() -> Result<std::sync::MutexGuard<'static, Store>, String> {
    STORE
        .get()
        .ok_or_else(|| "클립보드 기록을 아직 준비하지 못했습니다.".to_string())?
        .lock()
        .map_err(|_| "클립보드 기록을 읽지 못했습니다.".to_string())
}

fn items_dir(dir: &Path) -> PathBuf {
    dir.join("items")
}

fn item_path(dir: &Path, id: &str) -> PathBuf {
    items_dir(dir).join(format!("{id}.bin"))
}

fn save_index(dir: &Path, items: &[Meta]) -> Result<(), String> {
    let json = serde_json::to_vec(items).map_err(|e| e.to_string())?;
    let tmp = dir.join("index.json.tmp");
    std::fs::write(&tmp, json).map_err(|e| format!("기록을 저장하지 못했습니다: {e}"))?;
    std::fs::rename(&tmp, dir.join("index.json")).map_err(|e| format!("기록을 저장하지 못했습니다: {e}"))
}

fn load_index(dir: &Path) -> Vec<Meta> {
    let mut items: Vec<Meta> = std::fs::read(dir.join("index.json"))
        .ok()
        .and_then(|b| serde_json::from_slice(&b).ok())
        .unwrap_or_default();
    // 파일이 없는 항목은 뺀다
    items.retain(|m| item_path(dir, &m.id).exists());
    // 목록에 없는 파일은 지운다
    if let Ok(rd) = std::fs::read_dir(items_dir(dir)) {
        for e in rd.flatten() {
            let name = e.file_name().to_string_lossy().to_string();
            let id = name.trim_end_matches(".bin");
            if !items.iter().any(|m| m.id == id) {
                let _ = std::fs::remove_file(e.path());
            }
        }
    }
    items
}

/// 형식 묶음 → 파일 바이트(머리 "JBCLIP1" + 개수 + [id, 이름, 길이, 바이트]… 를 deflate)
pub fn encode_formats(formats: &[Format]) -> Result<Vec<u8>, String> {
    let mut raw = Vec::new();
    raw.extend_from_slice(&(formats.len() as u32).to_le_bytes());
    for f in formats {
        raw.extend_from_slice(&f.id.to_le_bytes());
        raw.extend_from_slice(&(f.name.len() as u32).to_le_bytes());
        raw.extend_from_slice(f.name.as_bytes());
        raw.extend_from_slice(&(f.data.len() as u64).to_le_bytes());
        raw.extend_from_slice(&f.data);
    }
    let mut out = b"JBCLIP1".to_vec();
    let mut enc = flate2::write::DeflateEncoder::new(&mut out, flate2::Compression::fast());
    enc.write_all(&raw).map_err(|e| e.to_string())?;
    enc.finish().map_err(|e| e.to_string())?;
    Ok(out)
}

pub fn decode_formats(bytes: &[u8]) -> Result<Vec<Format>, String> {
    let bad = || "기록 파일이 손상되었습니다.".to_string();
    let body = bytes.strip_prefix(b"JBCLIP1").ok_or_else(bad)?;
    let mut raw = Vec::new();
    flate2::read::DeflateDecoder::new(body).read_to_end(&mut raw).map_err(|_| bad())?;
    let mut p = 0usize;
    let mut take = |n: usize| -> Result<&[u8], String> {
        let s = raw.get(p..p + n).ok_or_else(bad)?;
        p += n;
        Ok(s)
    };
    let count = u32::from_le_bytes(take(4)?.try_into().unwrap()) as usize;
    let mut out = Vec::with_capacity(count);
    for _ in 0..count {
        let id = u32::from_le_bytes(take(4)?.try_into().unwrap());
        let nl = u32::from_le_bytes(take(4)?.try_into().unwrap()) as usize;
        let name = String::from_utf8(take(nl)?.to_vec()).map_err(|_| bad())?;
        let dl = u64::from_le_bytes(take(8)?.try_into().unwrap()) as usize;
        let data = take(dl)?.to_vec();
        out.push(Format { id, name, data });
    }
    Ok(out)
}

fn read_item(dir: &Path, id: &str) -> Result<Vec<Format>, String> {
    let bytes = std::fs::read(item_path(dir, id)).map_err(|_| "그 기록을 찾지 못했습니다.".to_string())?;
    decode_formats(&bytes)
}

fn fnv(data: &[Format]) -> u64 {
    let mut h: u64 = 0xcbf29ce484222325;
    for f in data {
        for b in f.name.as_bytes().iter().chain(f.id.to_le_bytes().iter()).chain(f.data.iter()) {
            h ^= *b as u64;
            h = h.wrapping_mul(0x100000001b3);
        }
    }
    h
}

// ── 형식에서 뜻 읽기 ───────────────────────────────────────────

const CF_DIB: u32 = 8;
const CF_UNICODETEXT: u32 = 13;
const CF_HDROP: u32 = 15;
const CF_DIBV5: u32 = 17;

fn utf16z(data: &[u8]) -> String {
    let units: Vec<u16> = data.chunks_exact(2).map(|c| u16::from_le_bytes([c[0], c[1]])).collect();
    let end = units.iter().position(|&u| u == 0).unwrap_or(units.len());
    String::from_utf16_lossy(&units[..end])
}

/// CF_HDROP(DROPFILES 머리 + 0 으로 나뉜 경로 목록)
pub fn hdrop_paths(data: &[u8]) -> Vec<String> {
    if data.len() < 20 {
        return Vec::new();
    }
    let offset = u32::from_le_bytes([data[0], data[1], data[2], data[3]]) as usize;
    let wide = u32::from_le_bytes([data[16], data[17], data[18], data[19]]) != 0;
    let Some(body) = data.get(offset..) else { return Vec::new() };
    let mut out = Vec::new();
    if wide {
        let units: Vec<u16> = body.chunks_exact(2).map(|c| u16::from_le_bytes([c[0], c[1]])).collect();
        for part in units.split(|&u| u == 0) {
            if part.is_empty() {
                break;
            }
            out.push(String::from_utf16_lossy(part));
        }
    } else {
        for part in body.split(|&b| b == 0) {
            if part.is_empty() {
                break;
            }
            out.push(String::from_utf8_lossy(part).to_string());
        }
    }
    out
}

fn label_of(f: &Format) -> String {
    if !f.name.is_empty() {
        return f.name.clone();
    }
    match f.id {
        1 => "CF_TEXT",
        2 => "CF_BITMAP",
        3 => "CF_METAFILEPICT",
        4 => "CF_SYLK",
        5 => "CF_DIF",
        6 => "CF_TIFF",
        7 => "CF_OEMTEXT",
        8 => "CF_DIB",
        10 => "CF_PENDATA",
        11 => "CF_RIFF",
        12 => "CF_WAVE",
        13 => "CF_UNICODETEXT",
        14 => "CF_ENHMETAFILE",
        15 => "CF_HDROP",
        16 => "CF_LOCALE",
        17 => "CF_DIBV5",
        _ => "",
    }
    .to_string()
}

/// 형식 묶음에서 목록 요약을 만든다
pub fn summarize(id: String, time: i64, source: String, formats: &[Format]) -> Meta {
    let text = full_text(formats);
    let has_html = formats.iter().any(|f| f.name == "HTML Format" || f.name == "Rich Text Format");
    let image = image_source(formats);
    let image_size = image.as_ref().and_then(|(kind, data)| image_dims(*kind, data));
    let files = formats.iter().find(|f| f.id == CF_HDROP && f.name.is_empty()).map(|f| hdrop_paths(&f.data)).unwrap_or_default();
    let text_len = text.chars().count();
    Meta {
        id,
        time,
        text: text.chars().take(LIST_TEXT_CHARS).collect(),
        text_len,
        has_html,
        has_image: image.is_some(),
        image_size,
        files,
        formats: formats.iter().map(label_of).filter(|s| !s.is_empty()).collect(),
        bytes: formats.iter().map(|f| f.data.len() as u64).sum(),
        source,
        pinned: false,
        hash: fnv(formats),
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum ImgKind {
    Png,
    Dib,
}

/// 미리보기에 쓸 그림 자료: 'PNG' 형식이 있으면 그것, 없으면 DIB(V5)
fn image_source(formats: &[Format]) -> Option<(ImgKind, &[u8])> {
    if let Some(f) = formats.iter().find(|f| f.name == "PNG") {
        return Some((ImgKind::Png, &f.data));
    }
    formats
        .iter()
        .find(|f| f.name.is_empty() && (f.id == CF_DIBV5 || f.id == CF_DIB))
        .map(|f| (ImgKind::Dib, f.data.as_slice()))
}

fn image_dims(kind: ImgKind, data: &[u8]) -> Option<(u32, u32)> {
    match kind {
        ImgKind::Png => png::Decoder::new(std::io::Cursor::new(data)).read_info().ok().map(|r| (r.info().width, r.info().height)),
        ImgKind::Dib => {
            if data.len() < 16 {
                return None;
            }
            let w = i32::from_le_bytes(data[4..8].try_into().ok()?);
            let h = i32::from_le_bytes(data[8..12].try_into().ok()?);
            Some((w.unsigned_abs(), h.unsigned_abs()))
        }
    }
}

/// 그림을 RGBA 로 푼다(위에서 아래로)
fn decode_rgba(kind: ImgKind, data: &[u8]) -> Result<(u32, u32, Vec<u8>), String> {
    let bad = || "그림을 읽지 못했습니다.".to_string();
    match kind {
        ImgKind::Png => {
            let mut dec = png::Decoder::new(std::io::Cursor::new(data));
            dec.set_transformations(png::Transformations::normalize_to_color8());
            let mut r = dec.read_info().map_err(|_| bad())?;
            let mut buf = vec![0; r.output_buffer_size().ok_or_else(bad)?];
            let info = r.next_frame(&mut buf).map_err(|_| bad())?;
            let (w, h) = (info.width, info.height);
            let src = &buf[..info.buffer_size()];
            let rgba: Vec<u8> = match info.color_type {
                png::ColorType::Rgba => src.to_vec(),
                png::ColorType::Rgb => src.chunks_exact(3).flat_map(|p| [p[0], p[1], p[2], 255]).collect(),
                png::ColorType::GrayscaleAlpha => src.chunks_exact(2).flat_map(|p| [p[0], p[0], p[0], p[1]]).collect(),
                png::ColorType::Grayscale => src.iter().flat_map(|&v| [v, v, v, 255]).collect(),
                png::ColorType::Indexed => return Err(bad()),
            };
            Ok((w, h, rgba))
        }
        ImgKind::Dib => dib_to_rgba(data).ok_or_else(bad),
    }
}

/// DIB(BITMAPINFOHEADER·V4·V5, 1·4·8·24·32비트)를 RGBA 로
pub fn dib_to_rgba(d: &[u8]) -> Option<(u32, u32, Vec<u8>)> {
    let u32_at = |o: usize| d.get(o..o + 4).map(|s| u32::from_le_bytes(s.try_into().unwrap()));
    let header = u32_at(0)? as usize;
    let w = i32::from_le_bytes(d.get(4..8)?.try_into().ok()?);
    let h = i32::from_le_bytes(d.get(8..12)?.try_into().ok()?);
    let bpp = u16::from_le_bytes(d.get(14..16)?.try_into().ok()?) as u32;
    let compression = u32_at(16)?;
    let used = u32_at(32).unwrap_or(0);
    if w <= 0 || h == 0 || !matches!(bpp, 1 | 4 | 8 | 24 | 32) || !(compression == 0 || compression == 3) {
        return None;
    }
    let (w, top_down, h) = (w as u32, h < 0, h.unsigned_abs());
    let palette_len = if bpp <= 8 { if used == 0 { 1u32 << bpp } else { used } } else { 0 };
    // BI_BITFIELDS 이고 머리가 40바이트면 뒤에 색 가림 3개(12바이트)가 붙는다
    let masks = if compression == 3 && header == 40 { 12 } else { 0 };
    let palette_at = header + masks;
    let pixels_at = palette_at + palette_len as usize * 4;
    let stride = ((w * bpp).div_ceil(32) * 4) as usize;
    if d.len() < pixels_at + stride * h as usize {
        return None;
    }
    let mut out = vec![0u8; (w * h * 4) as usize];
    let mut any_alpha = false;
    for y in 0..h {
        let src_row = if top_down { y } else { h - 1 - y } as usize;
        let row = &d[pixels_at + src_row * stride..pixels_at + (src_row + 1) * stride];
        for x in 0..w as usize {
            let (b, g, r, a) = match bpp {
                32 => (row[x * 4], row[x * 4 + 1], row[x * 4 + 2], row[x * 4 + 3]),
                24 => (row[x * 3], row[x * 3 + 1], row[x * 3 + 2], 255),
                _ => {
                    let bit = x * bpp as usize;
                    let byte = row[bit / 8];
                    let idx = match bpp {
                        8 => byte,
                        4 => (byte >> (4 - (bit % 8))) & 0x0F,
                        _ => (byte >> (7 - (bit % 8))) & 1,
                    } as usize;
                    let p = palette_at + idx * 4;
                    (*d.get(p)?, *d.get(p + 1)?, *d.get(p + 2)?, 255)
                }
            };
            if bpp == 32 && a != 0 {
                any_alpha = true;
            }
            let o = (y as usize * w as usize + x) * 4;
            out[o..o + 4].copy_from_slice(&[r, g, b, a]);
        }
    }
    // 32비트인데 알파가 모두 0 이면(화면 캡처 등) 불투명으로 본다
    if bpp == 32 && !any_alpha {
        for p in out.chunks_exact_mut(4) {
            p[3] = 255;
        }
    }
    Some((w, h, out))
}

/// 긴 변이 max_side 이하가 되게 줄인다(칸 평균)
fn shrink(w: u32, h: u32, rgba: &[u8], max_side: u32) -> (u32, u32, Vec<u8>) {
    if max_side == 0 || w.max(h) <= max_side {
        return (w, h, rgba.to_vec());
    }
    let s = max_side as f64 / w.max(h) as f64;
    let (nw, nh) = (((w as f64 * s).round() as u32).max(1), ((h as f64 * s).round() as u32).max(1));
    let mut out = vec![0u8; (nw * nh * 4) as usize];
    for ny in 0..nh {
        let y0 = (ny as u64 * h as u64 / nh as u64) as u32;
        let y1 = (((ny + 1) as u64 * h as u64).div_ceil(nh as u64) as u32).max(y0 + 1).min(h);
        for nx in 0..nw {
            let x0 = (nx as u64 * w as u64 / nw as u64) as u32;
            let x1 = (((nx + 1) as u64 * w as u64).div_ceil(nw as u64) as u32).max(x0 + 1).min(w);
            let mut acc = [0u64; 4];
            let mut n = 0u64;
            for y in y0..y1 {
                for x in x0..x1 {
                    let o = ((y * w + x) * 4) as usize;
                    for c in 0..4 {
                        acc[c] += rgba[o + c] as u64;
                    }
                    n += 1;
                }
            }
            let o = ((ny * nw + nx) * 4) as usize;
            for c in 0..4 {
                out[o + c] = (acc[c] / n.max(1)) as u8;
            }
        }
    }
    (nw, nh, out)
}

fn rgba_to_png(w: u32, h: u32, rgba: &[u8]) -> Result<Vec<u8>, String> {
    let mut out = Vec::new();
    {
        let mut enc = png::Encoder::new(&mut out, w, h);
        enc.set_color(png::ColorType::Rgba);
        enc.set_depth(png::BitDepth::Eight);
        let mut wr = enc.write_header().map_err(|e| format!("PNG 로 바꾸지 못했습니다: {e}"))?;
        wr.write_image_data(rgba).map_err(|e| format!("PNG 로 바꾸지 못했습니다: {e}"))?;
    }
    Ok(out)
}

/// 항목의 그림을 PNG 로(max_side > 0 이면 줄여서)
fn item_png(formats: &[Format], max_side: u32) -> Result<(u32, u32, Vec<u8>), String> {
    let (kind, data) = image_source(formats).ok_or_else(|| "그림이 없는 기록입니다.".to_string())?;
    if kind == ImgKind::Png && max_side == 0 {
        let (w, h) = image_dims(kind, data).unwrap_or((0, 0));
        return Ok((w, h, data.to_vec()));
    }
    let (w, h, rgba) = decode_rgba(kind, data)?;
    let (nw, nh, small) = shrink(w, h, &rgba, max_side);
    Ok((w, h, rgba_to_png(nw, nh, &small)?))
}

// ── 합쳐 복사·PNG 저장 도우미 ──────────────────────────────────

/// 파일 이름에 쓸 수 없는 글자를 '_'로 바꾸고 .png 를 붙인다.
pub fn safe_png_name(name: &str) -> String {
    let mut s: String = name
        .chars()
        .map(|c| if "\\/:*?\"<>|".contains(c) || c.is_control() { '_' } else { c })
        .collect::<String>()
        .trim()
        .trim_end_matches('.')
        .to_string();
    if s.is_empty() {
        s = "클립보드그림".to_string();
    }
    if !s.to_lowercase().ends_with(".png") {
        s.push_str(".png");
    }
    s
}

/// 같은 이름이 있으면 "이름 (2).png" 처럼 비어 있는 이름을 찾는다(덮어쓰지 않음).
pub fn unique_path(dir: &Path, name: &str) -> PathBuf {
    let first = dir.join(name);
    if !first.exists() {
        return first;
    }
    let stem = name.strip_suffix(".png").unwrap_or(name);
    (2..10_000).map(|n| dir.join(format!("{stem} ({n}).png"))).find(|p| !p.exists()).unwrap_or(first)
}

/// 합쳐 복사에서 그림을 문서에 보일 최대 폭(px). A4 본문 폭(약 16cm ≈ 600px)을 넘지 않게 줄여 보인다(그림 자체는 원래 크기).
pub const MERGE_MAX_WIDTH: u32 = 600;

pub fn html_escape(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    for ch in text.chars() {
        match ch {
            '&' => out.push_str("&amp;"),
            '<' => out.push_str("&lt;"),
            '>' => out.push_str("&gt;"),
            '"' => out.push_str("&quot;"),
            '\t' => out.push_str("&nbsp;&nbsp;&nbsp;&nbsp;"),
            '\r' => {}
            '\n' => out.push_str("<br>"),
            c => out.push(c),
        }
    }
    out
}

pub fn shown_size(width: u32, height: u32) -> (u32, u32) {
    if width <= MERGE_MAX_WIDTH || width == 0 {
        (width, height)
    } else {
        (MERGE_MAX_WIDTH, ((height as f64) * MERGE_MAX_WIDTH as f64 / width as f64).round().max(1.0) as u32)
    }
}

/// Windows 클립보드의 "HTML Format"(CF_HTML): 머리글의 위치 값은 UTF-8 바이트 기준. 끝에 0 을 붙인다.
pub fn cf_html(fragment: &str) -> Vec<u8> {
    let pre = "<html><head><meta charset=\"utf-8\"></head><body>\r\n<!--StartFragment-->";
    let post = "<!--EndFragment-->\r\n</body></html>";
    let head_len = "Version:0.9\r\nStartHTML:0000000000\r\nEndHTML:0000000000\r\nStartFragment:0000000000\r\nEndFragment:0000000000\r\n".len();
    let start_frag = head_len + pre.len();
    let end_frag = start_frag + fragment.len();
    let end_html = end_frag + post.len();
    let mut s = format!(
        "Version:0.9\r\nStartHTML:{head_len:010}\r\nEndHTML:{end_html:010}\r\nStartFragment:{start_frag:010}\r\nEndFragment:{end_frag:010}\r\n"
    );
    s.push_str(pre);
    s.push_str(fragment);
    s.push_str(post);
    let mut bytes = s.into_bytes();
    bytes.push(0);
    bytes
}

fn utf16z_bytes(text: &str) -> Vec<u8> {
    text.replace("\r\n", "\n").replace('\n', "\r\n").encode_utf16().chain(std::iter::once(0)).flat_map(|u| u.to_le_bytes()).collect()
}

// ── 기록 받기(Windows 기록기가 부른다) ─────────────────────────

#[cfg_attr(not(windows), allow(dead_code))]
fn now_unix() -> i64 {
    std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.as_secs() as i64).unwrap_or(0)
}

/// 새 복사를 기록한다. 바로 앞 기록과 똑같거나 그 일부뿐이면(같은 복사를 다시 넣은 것) 남기지 않는다.
#[cfg_attr(not(windows), allow(dead_code))]
pub(crate) fn add_capture(formats: Vec<Format>, source: String) {
    let changed = (|| -> Result<bool, String> {
        let mut st = store()?;
        let hash = fnv(&formats);
        if st.items.first().is_some_and(|m| m.hash == hash || is_reduced_copy(m, &formats)) {
            return Ok(false);
        }
        let id = format!(
            "{:x}",
            std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.as_nanos()).unwrap_or(0)
        );
        let meta = summarize(id.clone(), now_unix(), source, &formats);
        let bytes = encode_formats(&formats)?;
        let dir = st.dir.clone();
        std::fs::create_dir_all(items_dir(&dir)).map_err(|e| e.to_string())?;
        std::fs::write(item_path(&dir, &id), bytes).map_err(|e| e.to_string())?;
        st.items.insert(0, meta);
        let removed = evict(&mut st.items);
        for id in removed {
            let _ = std::fs::remove_file(item_path(&dir, &id));
        }
        save_index(&dir, &st.items)?;
        Ok(true)
    })();
    if let Ok(true) = changed {
        notify();
    }
}

/// 바로 앞 기록과 같은 글이고 형식이 그 일부뿐이면, 같은 복사를 프로그램이 다시 넣은 것으로 본다.
/// (1.5.4 시험: 엑셀은 닫힐 때 복사해 둔 범위를 형식 3가지로 줄여 클립보드에 다시 넣는다 → 같은 표가 두 번 남지 않게)
pub fn is_reduced_copy(first: &Meta, formats: &[Format]) -> bool {
    let text = full_text(formats);
    if text.is_empty() || first.text_len != text.chars().count() || first.text != text.chars().take(LIST_TEXT_CHARS).collect::<String>() {
        return false;
    }
    formats.iter().map(label_of).all(|l| l.is_empty() || first.formats.contains(&l))
}

/// 50개가 넘으면 고정하지 않은 것 가운데 가장 오래된 것부터 뺀다. 뺀 id 를 돌려준다.
pub fn evict(items: &mut Vec<Meta>) -> Vec<String> {
    let mut removed = Vec::new();
    while items.len() > MAX_ITEMS {
        match items.iter().rposition(|m| !m.pinned) {
            Some(i) => removed.push(items.remove(i).id),
            None => break,
        }
    }
    removed
}

/// 고정·풀기. 고정은 MAX_PINNED 개까지.
pub fn set_pinned(items: &mut [Meta], id: &str, pinned: bool) -> Result<(), String> {
    if pinned && !items.iter().any(|m| m.id == id && m.pinned) && items.iter().filter(|m| m.pinned).count() >= MAX_PINNED {
        return Err(format!("고정은 {MAX_PINNED}개까지입니다. 다른 항목의 고정을 푼 뒤 다시 누르세요."));
    }
    let m = items.iter_mut().find(|m| m.id == id).ok_or_else(|| "그 기록을 찾지 못했습니다.".to_string())?;
    m.pinned = pinned;
    Ok(())
}

fn notify() {
    if let Some(app) = APP.get() {
        let _ = app.emit("cliprec-changed", ());
    }
}

fn dir_bytes(dir: &Path) -> u64 {
    std::fs::read_dir(items_dir(dir))
        .map(|rd| rd.flatten().filter_map(|e| e.metadata().ok()).map(|m| m.len()).sum())
        .unwrap_or(0)
}

// ── 시작 ─────────────────────────────────────────────────────

/// 앱이 켜질 때: 저장한 기록을 읽고 기록기를 켠다.
pub fn start(app: &AppHandle) {
    let _ = APP.set(app.clone());
    let dir = match app.path().app_local_data_dir() {
        Ok(d) => d.join("cliprec"),
        Err(e) => {
            let _ = STORE.set(Mutex::new(Store { dir: PathBuf::new(), items: Vec::new(), recording: false, error: Some(format!("저장 폴더를 찾지 못했습니다: {e}")) }));
            return;
        }
    };
    let _ = std::fs::create_dir_all(items_dir(&dir));
    let mut items = load_index(&dir);
    if repair_ansi_text(&dir, &mut items) {
        let _ = save_index(&dir, &items);
    }
    let _ = STORE.set(Mutex::new(Store { dir, items, recording: false, error: None }));
    #[cfg(windows)]
    {
        let result = win::start_listener();
        if let Ok(mut st) = store() {
            match result {
                Ok(()) => st.recording = true,
                Err(e) => st.error = Some(e),
            }
        }
    }
    #[cfg(not(windows))]
    if let Ok(mut st) = store() {
        st.error = Some("클립보드 기록은 Windows 에서만 됩니다.".to_string());
    }
}

// ── 명령 ─────────────────────────────────────────────────────

async fn blocking<T: Send + 'static>(f: impl FnOnce() -> Result<T, String> + Send + 'static) -> Result<T, String> {
    tauri::async_runtime::spawn_blocking(f).await.map_err(|e| format!("처리하지 못했습니다: {e}"))?
}

#[tauri::command]
pub async fn cliprec_list() -> Result<ClipList, String> {
    blocking(|| {
        let st = store()?;
        let items = st
            .items
            .iter()
            .map(|m| ListItem {
                meta: m.clone(),
                file_entries: m.files.iter().map(|p| FileEntry { path: p.clone(), exists: Path::new(p).exists() }).collect(),
            })
            .collect();
        Ok(ClipList {
            recording: st.recording,
            error: st.error.clone(),
            items,
            max_items: MAX_ITEMS,
            max_pinned: MAX_PINNED,
            disk_bytes: dir_bytes(&st.dir),
        })
    })
    .await
}

/// 글 전체(목록에는 앞부분만 실린다)
#[tauri::command]
pub async fn cliprec_text(id: String) -> Result<String, String> {
    blocking(move || {
        let dir = store()?.dir.clone();
        let formats = read_item(&dir, &id)?;
        Ok(full_text(&formats))
    })
    .await
}

/// CF_TEXT(옛 방식 글)를 읽는다. 한국어 Windows 의 CP949 글자다(encoding_rs 의 EUC_KR 이 CP949 까지 읽음).
/// 1.6.3까지는 UTF-8 로 읽어, 유니코드 글을 넣지 않는 메신저에서 복사한 한글이 '��û'처럼 깨져 보였다.
/// UTF-8 을 먼저 보면 안 된다: CP949 의 '청'(C3 BB)은 UTF-8 로도 읽혀 'û'가 된다.
fn ansi_text(data: &[u8]) -> String {
    let raw = data.split(|&b| b == 0).next().unwrap_or(&[]);
    let (text, bad) = encoding_rs::EUC_KR.decode_without_bom_handling(raw);
    if bad {
        if let Ok(utf8) = std::str::from_utf8(raw) {
            return utf8.to_string();
        }
    }
    text.into_owned()
}

/// 1.6.3까지 깨진 글로 남긴 기록을 원래 자료로 다시 읽는다. 고친 것이 있으면 true.
fn repair_ansi_text(dir: &Path, items: &mut [Meta]) -> bool {
    let mut changed = false;
    for m in items.iter_mut() {
        // 유니코드 글이 있는 기록은 처음부터 제대로 읽었다. 영어·숫자뿐이면 깨지지 않는다.
        if m.text.is_ascii() || !m.formats.iter().any(|f| f == "CF_TEXT") || m.formats.iter().any(|f| f == "CF_UNICODETEXT") {
            continue;
        }
        let Ok(formats) = read_item(dir, &m.id) else { continue };
        let text = full_text(&formats);
        let shown: String = text.chars().take(LIST_TEXT_CHARS).collect();
        if shown != m.text {
            m.text_len = text.chars().count();
            m.text = shown;
            changed = true;
        }
    }
    changed
}

/// 글 형식의 글(유니코드가 없으면 CF_TEXT)
fn full_text(formats: &[Format]) -> String {
    formats
        .iter()
        .find(|f| f.id == CF_UNICODETEXT && f.name.is_empty())
        .map(|f| utf16z(&f.data))
        .or_else(|| {
            formats
                .iter()
                .find(|f| f.id == 1 && f.name.is_empty())
                .map(|f| ansi_text(&f.data))
        })
        .unwrap_or_default()
}

/// 기록을 그대로(형식 전부) 지금 클립보드로
#[tauri::command]
pub async fn cliprec_copy(id: String) -> Result<(), String> {
    blocking(move || {
        let dir = store()?.dir.clone();
        let formats = read_item(&dir, &id)?;
        #[cfg(windows)]
        {
            win::restore(&formats)
        }
        #[cfg(not(windows))]
        {
            let _ = formats;
            Err("클립보드 기록은 Windows 에서만 됩니다.".to_string())
        }
    })
    .await
}

/// 글을 클립보드로(합쳐 복사·고른 열 복사). 새 복사로 기록된다.
#[tauri::command]
pub async fn cliprec_copy_text(text: String) -> Result<(), String> {
    blocking(move || {
        let formats = vec![Format { id: CF_UNICODETEXT, name: String::new(), data: utf16z_bytes(&text) }];
        put_new(formats)
    })
    .await
}

fn put_new(formats: Vec<Format>) -> Result<(), String> {
    #[cfg(windows)]
    {
        win::put_new(&formats)
    }
    #[cfg(not(windows))]
    {
        let _ = formats;
        Err("클립보드 기록은 Windows 에서만 됩니다.".to_string())
    }
}

/// 합쳐 복사: 글·그림을 차례로 이은 HTML 한 덩어리와, 글만 이은 글을 함께 넣는다.
/// 1.5.3 시험: 한글 2020·Word 에서 글과 그림이 따로따로 들어감(한글은 붙일 때 '원본 형식 유지'를 골라야 함).
#[tauri::command]
pub async fn cliprec_copy_merged(parts: Vec<MergePart>, sep: String) -> Result<(), String> {
    use base64::{engine::general_purpose::STANDARD, Engine as _};
    blocking(move || {
        let dir = store()?.dir.clone();
        let mut html = String::new();
        let mut plain: Vec<String> = Vec::new();
        for part in parts {
            if let Some(id) = part.image_id {
                let formats = read_item(&dir, &id)?;
                let (w, h, png) = item_png(&formats, 0)?;
                let (sw, sh) = shown_size(w, h);
                html.push_str(&format!("<p><img src=\"data:image/png;base64,{}\" width=\"{sw}\" height=\"{sh}\"></p>", STANDARD.encode(png)));
            } else if let Some(text) = part.text {
                html.push_str(&format!("<p>{}</p>", html_escape(&text)));
                plain.push(text);
            }
        }
        let mut formats = vec![Format { id: 0, name: "HTML Format".into(), data: cf_html(&html) }];
        let joined = plain.join(&sep);
        if !joined.is_empty() {
            formats.push(Format { id: CF_UNICODETEXT, name: String::new(), data: utf16z_bytes(&joined) });
        }
        put_new(formats)
    })
    .await
}

#[tauri::command]
pub async fn cliprec_image(id: String, max_side: u32) -> Result<ImageData, String> {
    use base64::{engine::general_purpose::STANDARD, Engine as _};
    blocking(move || {
        let dir = store()?.dir.clone();
        let formats = read_item(&dir, &id)?;
        let (w, h, png) = item_png(&formats, max_side.max(1))?;
        Ok(ImageData { png_base64: STANDARD.encode(png), width: w, height: h })
    })
    .await
}

/// 고른 그림을 원래 크기 PNG 로 폴더에 저장한다(같은 이름이 있으면 번호를 붙여 덮어쓰지 않음).
#[tauri::command]
pub async fn cliprec_save_png(items: Vec<SaveRequest>, dir: String) -> Result<SaveResult, String> {
    blocking(move || {
        let folder = PathBuf::from(&dir);
        if !folder.is_dir() {
            return Err("저장할 폴더를 찾지 못했습니다.".to_string());
        }
        let store_dir = store()?.dir.clone();
        let mut result = SaveResult { saved: Vec::new(), failed: Vec::new() };
        for req in items {
            let name = safe_png_name(&req.name);
            let outcome = read_item(&store_dir, &req.id).and_then(|f| item_png(&f, 0)).and_then(|(_, _, png)| {
                let path = unique_path(&folder, &name);
                std::fs::write(&path, png).map(|_| path).map_err(|e| e.to_string())
            });
            match outcome {
                Ok(path) => result.saved.push(path.to_string_lossy().into_owned()),
                Err(e) => result.failed.push(format!("{name}: {e}")),
            }
        }
        Ok(result)
    })
    .await
}

#[tauri::command]
pub async fn cliprec_pin(id: String, pinned: bool) -> Result<(), String> {
    blocking(move || {
        let mut st = store()?;
        set_pinned(&mut st.items, &id, pinned)?;
        let dir = st.dir.clone();
        save_index(&dir, &st.items)
    })
    .await?;
    notify();
    Ok(())
}

#[tauri::command]
pub async fn cliprec_delete(id: String) -> Result<(), String> {
    blocking(move || {
        let mut st = store()?;
        st.items.retain(|m| m.id != id);
        let dir = st.dir.clone();
        let _ = std::fs::remove_file(item_path(&dir, &id));
        save_index(&dir, &st.items)
    })
    .await?;
    notify();
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn meta(id: &str, pinned: bool) -> Meta {
        let mut m = summarize(id.into(), 0, String::new(), &[]);
        m.pinned = pinned;
        m
    }

    #[test]
    fn formats_round_trip() {
        let f = vec![
            Format { id: 13, name: String::new(), data: utf16z_bytes("가나\n다") },
            Format { id: 0, name: "HTML Format".into(), data: cf_html("<b>가</b>") },
            Format { id: 0, name: "Biff12".into(), data: vec![0; 10_000] },
        ];
        let enc = encode_formats(&f).unwrap();
        assert!(enc.len() < 2_000);
        assert_eq!(decode_formats(&enc).unwrap(), f);
        assert!(decode_formats(b"JBCLIP1xx").is_err());
    }

    #[test]
    fn keeps_fifty_and_never_drops_pinned() {
        let mut items: Vec<Meta> = (0..51).map(|i| meta(&i.to_string(), i == 50)).collect();
        // 맨 끝(가장 오래된 것)이 고정 → 그 앞의 고정 안 한 것이 빠진다
        let removed = evict(&mut items);
        assert_eq!(removed, vec!["49".to_string()]);
        assert_eq!(items.len(), 50);
        assert!(items.iter().any(|m| m.id == "50"));
    }

    #[test]
    fn reduced_copy_of_the_same_range_is_not_a_new_item() {
        let text = Format { id: 13, name: String::new(), data: utf16z_bytes("과목\t점수\n국어\t95") };
        let full = vec![text.clone(), Format { id: 0, name: "Biff12".into(), data: vec![1; 50] }, Format { id: 16, name: String::new(), data: vec![18, 4, 0, 0] }];
        let first = summarize("1".into(), 0, "EXCEL.EXE".into(), &full);
        assert!(is_reduced_copy(&first, &[text.clone(), Format { id: 16, name: String::new(), data: vec![18, 4, 0, 0] }]));
        // 글이 다르거나, 앞 기록에 없던 형식이 있으면 새 복사
        let other = Format { id: 13, name: String::new(), data: utf16z_bytes("과목\t점수") };
        assert!(!is_reduced_copy(&first, &[other]));
        assert!(!is_reduced_copy(&first, &[text, Format { id: 0, name: "HTML Format".into(), data: vec![1] }]));
    }

    #[test]
    fn pin_limit_is_twenty() {
        let mut items: Vec<Meta> = (0..30).map(|i| meta(&i.to_string(), i < 20)).collect();
        assert!(set_pinned(&mut items, "25", true).unwrap_err().contains("20개까지"));
        set_pinned(&mut items, "5", true).unwrap(); // 이미 고정
        set_pinned(&mut items, "0", false).unwrap();
        set_pinned(&mut items, "25", true).unwrap();
        assert_eq!(items.iter().filter(|m| m.pinned).count(), 20);
    }

    #[test]
    fn summary_of_kinds() {
        let mut drop = vec![20u8, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0];
        for p in ["C:\\a\\가.hwpx", "C:\\b.xlsx"] {
            drop.extend(p.encode_utf16().chain(std::iter::once(0)).flat_map(|u| u.to_le_bytes()));
        }
        drop.extend([0, 0]);
        let m = summarize("1".into(), 0, "explorer.exe".into(), &[Format { id: CF_HDROP, name: String::new(), data: drop }]);
        assert_eq!(m.files, vec!["C:\\a\\가.hwpx".to_string(), "C:\\b.xlsx".to_string()]);
        let t = summarize("2".into(), 0, String::new(), &[Format { id: 13, name: String::new(), data: utf16z_bytes("가\t나") }, Format { id: 0, name: "HTML Format".into(), data: vec![1] }]);
        assert_eq!(t.text, "가\t나");
        assert!(t.has_html && !t.has_image);
    }

    fn ansi_only(bytes: &[u8]) -> Vec<Format> {
        let mut data = bytes.to_vec();
        data.push(0);
        vec![Format { id: 1, name: String::new(), data }, Format { id: 16, name: String::new(), data: vec![0x12, 0x04, 0, 0] }]
    }

    #[test]
    fn ansi_text_is_read_as_cp949() {
        for text in ["요청", "청", "대화형 AI를 활용한 업무 요청 드립니다.", "abc 123", "", "똠방각하 뷁"] {
            let (cp, _, bad) = encoding_rs::EUC_KR.encode(text);
            assert!(!bad);
            assert_eq!(full_text(&ansi_only(&cp)), text);
        }
        // CP949 로 읽히지 않을 때만 UTF-8
        assert_eq!(full_text(&ansi_only("가나다라".as_bytes())), "가나다라");
        // 유니코드 글이 있으면 그것을 쓴다
        let mut both = ansi_only(b"x");
        both.push(Format { id: CF_UNICODETEXT, name: String::new(), data: utf16z_bytes("학교") });
        assert_eq!(full_text(&both), "학교");
    }

    #[test]
    fn broken_records_are_read_again() {
        let dir = std::env::temp_dir().join(format!("cliprec_ansi_{}", std::process::id()));
        std::fs::create_dir_all(items_dir(&dir)).unwrap();
        let (cp, _, _) = encoding_rs::EUC_KR.encode("업무 요청");
        let ansi = ansi_only(&cp);
        std::fs::write(item_path(&dir, "a"), encode_formats(&ansi).unwrap()).unwrap();
        let mut old = summarize("a".into(), 1, "messenger".into(), &ansi);
        old.text = String::from_utf8_lossy(&cp).to_string(); // 1.6.3까지의 모양
        old.text_len = old.text.chars().count();
        old.pinned = true;
        let uni = vec![Format { id: CF_UNICODETEXT, name: String::new(), data: utf16z_bytes("그대로") }];
        let mut items = vec![old, summarize("없는파일".into(), 2, "x".into(), &uni)];
        assert!(repair_ansi_text(&dir, &mut items));
        assert_eq!((items[0].text.as_str(), items[0].text_len, items[0].pinned), ("업무 요청", 5, true));
        assert_eq!(items[1].text, "그대로");
        assert!(!repair_ansi_text(&dir, &mut items), "두 번째에는 고칠 것이 없다");
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn dib_24_and_32() {
        // 2x1 24비트, 아래에서 위로: 한 줄(6바이트 + 2 채움)
        let mut d = vec![0u8; 40];
        d[0] = 40;
        d[4] = 2;
        d[8] = 1;
        d[12] = 1;
        d[14] = 24;
        d.extend([1, 2, 3, 4, 5, 6, 0, 0]);
        let (w, h, px) = dib_to_rgba(&d).unwrap();
        assert_eq!((w, h), (2, 1));
        assert_eq!(px, vec![3, 2, 1, 255, 6, 5, 4, 255]);
        // 32비트, 알파 0 → 불투명
        let mut e = vec![0u8; 40];
        e[0] = 40;
        e[4] = 1;
        e[8] = 1;
        e[12] = 1;
        e[14] = 32;
        e.extend([10, 20, 30, 0]);
        assert_eq!(dib_to_rgba(&e).unwrap().2, vec![30, 20, 10, 255]);
        let (sw, sh, small) = shrink(4, 2, &[100u8; 32], 2);
        assert_eq!((sw, sh, small.len()), (2, 1, 8));
    }

    #[test]
    fn png_names_and_html() {
        assert_eq!(safe_png_name("a/b:c?.png"), "a_b_c_.png");
        assert_eq!(safe_png_name("  "), "클립보드그림.png");
        assert_eq!(html_escape("a<b>&\"\r\nc"), "a&lt;b&gt;&amp;&quot;<br>c");
        assert_eq!(shown_size(1200, 800), (600, 400));
        let bytes = cf_html("<p>가나</p>");
        let s = std::str::from_utf8(&bytes[..bytes.len() - 1]).unwrap();
        let num = |key: &str| -> usize {
            let i = s.find(key).unwrap() + key.len();
            s[i..i + 10].parse().unwrap()
        };
        assert_eq!(&s.as_bytes()[num("StartFragment:")..num("EndFragment:")], "<p>가나</p>".as_bytes());
    }
}
