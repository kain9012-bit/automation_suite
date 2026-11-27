//! 클립보드 기록(1.5.4)의 Windows 부분: 클립보드가 바뀌면 알림을 받아 형식을 모두 읽고, 저장한 형식을 그대로 되돌려 넣는다.
//!
//! - 형식은 원래 바이트 그대로 남긴다(다시 넣을 때 같은 품질). 다만 Windows 가 다른 형식에서 저절로 만들어 주는
//!   형식은 하나만 남긴다: 글(CF_TEXT·CF_OEMTEXT·CF_UNICODETEXT)·그림(CF_BITMAP·CF_DIB·CF_DIBV5)·도형 그림
//!   (CF_METAFILEPICT·CF_ENHMETAFILE)은 프로그램이 먼저 넣은 것(목록에서 앞에 있는 것) 하나만.
//!   CF_BITMAP(화면 캡처 키 등)은 핸들이라 CF_DIB 로, 도형 그림은 EMF 바이트로 바꿔 둔다.
//! - 핸들로만 오가는 형식(CF_PALETTE·CF_OWNERDISPLAY·CF_DSP*·개인/GDI 형식 범위)은 남기지 않는다.
//! - 비밀번호 관리자 등이 '기록하지 말라'고 표시한 복사(ExcludeClipboardContentFromMonitorProcessing,
//!   CanIncludeInClipboardHistory=0)와 이 기능이 되돌려 넣은 복사(RESTORE_MARK)는 기록하지 않는다.
//! - 파일을 잘라내기(Ctrl+X)한 기록도 되돌려 넣을 때는 '복사'로 넣는다(원본이 옮겨지지 않게).
//! - 사용자 PC 시험(1.5.4): 엑셀 범위(25가지 형식, 145KB, 읽기 0.5초)를 엑셀을 닫은 뒤 되돌려 붙여도 굵은 글씨·숫자 정렬이 그대로.
//!   한글 표·각주는 'Hwp_Native_Info' 를 빼야 붙여넣기가 되고(있으면 붙지 않음), 그러면 'Hwp Native' 로 원래 순서·모양대로 붙음.
#![allow(clippy::not_unsafe_ptr_arg_deref)]

use super::Format;
use std::time::{Duration, Instant};
use windows_sys::Win32::Foundation::{GlobalFree, HANDLE, HWND};
use windows_sys::Win32::Graphics::Gdi::{DeleteEnhMetaFile, GetEnhMetaFileBits, SetEnhMetaFileBits, HENHMETAFILE};
use windows_sys::Win32::System::DataExchange::{
    CloseClipboard, EmptyClipboard, EnumClipboardFormats, GetClipboardData, GetClipboardFormatNameW, GetClipboardOwner,
    IsClipboardFormatAvailable, OpenClipboard, RegisterClipboardFormatW, SetClipboardData,
};
use windows_sys::Win32::System::Memory::{GlobalAlloc, GlobalLock, GlobalSize, GlobalUnlock, GMEM_MOVEABLE};

pub const CF_TEXT: u32 = 1;
pub const CF_BITMAP: u32 = 2;
pub const CF_METAFILEPICT: u32 = 3;
pub const CF_OEMTEXT: u32 = 7;
pub const CF_DIB: u32 = 8;
pub const CF_PALETTE: u32 = 9;
pub const CF_UNICODETEXT: u32 = 13;
pub const CF_ENHMETAFILE: u32 = 14;
pub const CF_DIBV5: u32 = 17;

/// 이 기능이 되돌려 넣은 복사에 붙이는 표시(다시 기록하지 않게)
pub const RESTORE_MARK: &str = "JBEdu Clipboard Restore";

/// 원본 프로그램의 살아 있는 객체를 가리키는 표시. 되돌려 넣을 때 있으면 한글이 붙여넣기를 못 한다(1.5.4 시험:
/// 한글 표·각주 복사 → 'Hwp_Native_Info' 를 빼면 'Hwp Native' 로 원래대로 붙고, 'Hwp Native' 까지 빼면 표와 글의 순서가
/// 바뀜). OLE 의 'DataObject'·'Ole Private Data' 도 원본 프로그램 안의 객체를 가리킬 뿐이라 남기지 않는다.
const OLE_LIVE: &[&str] = &["DataObject", "Ole Private Data", "Hwp_Native_Info"];

pub struct Captured {
    pub formats: Vec<Format>,
    pub owner_exe: String,
    pub read_ms: u128,
}

pub enum Read {
    Ok(Captured),
    /// 기록하지 말라는 표시가 있음
    Excluded,
    /// 이 기능이 되돌려 넣은 것
    OwnRestore,
    Empty,
}


fn wide(s: &str) -> Vec<u16> {
    s.encode_utf16().chain(std::iter::once(0)).collect()
}

pub fn register(name: &str) -> u32 {
    let w = wide(name);
    unsafe { RegisterClipboardFormatW(w.as_ptr()) }
}

fn format_name(id: u32) -> String {
    if id < 0xC000 {
        return String::new();
    }
    let mut buf = [0u16; 256];
    let n = unsafe { GetClipboardFormatNameW(id, buf.as_mut_ptr(), buf.len() as i32) };
    String::from_utf16_lossy(&buf[..n.max(0) as usize])
}

fn open(owner: HWND) -> bool {
    for _ in 0..20 {
        if unsafe { OpenClipboard(owner) } != 0 {
            return true;
        }
        std::thread::sleep(Duration::from_millis(25));
    }
    false
}

unsafe fn global_bytes(h: HANDLE) -> Option<Vec<u8>> {
    if h.is_null() {
        return None;
    }
    let size = GlobalSize(h);
    if size == 0 {
        return None;
    }
    let p = GlobalLock(h) as *const u8;
    if p.is_null() {
        return None;
    }
    let v = std::slice::from_raw_parts(p, size).to_vec();
    GlobalUnlock(h);
    Some(v)
}

fn owner_exe() -> String {
    use windows_sys::Win32::System::Threading::{OpenProcess, QueryFullProcessImageNameW, PROCESS_QUERY_LIMITED_INFORMATION};
    use windows_sys::Win32::UI::WindowsAndMessaging::GetWindowThreadProcessId;
    unsafe {
        let w = GetClipboardOwner();
        if w.is_null() {
            return String::new();
        }
        let mut pid = 0u32;
        GetWindowThreadProcessId(w, &mut pid);
        if pid == 0 {
            return String::new();
        }
        let h = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid);
        if h.is_null() {
            return String::new();
        }
        let mut buf = [0u16; 520];
        let mut len = buf.len() as u32;
        let ok = QueryFullProcessImageNameW(h, 0, buf.as_mut_ptr(), &mut len);
        windows_sys::Win32::Foundation::CloseHandle(h);
        if ok == 0 {
            return String::new();
        }
        let path = String::from_utf16_lossy(&buf[..len as usize]);
        path.rsplit('\\').next().unwrap_or("").to_string()
    }
}

/// 지금 클립보드를 읽는다. owner 는 이 기능의 숨은 창.
pub fn read(owner: HWND) -> Result<Read, String> {
    if !open(owner) {
        return Err("클립보드를 열지 못함".into());
    }
    let started = Instant::now();
    let result = unsafe { read_open() };
    unsafe { CloseClipboard() };
    result.map(|r| match r {
        Read::Ok(mut c) => {
            c.read_ms = started.elapsed().as_millis();
            Read::Ok(c)
        }
        other => other,
    })
}

unsafe fn read_open() -> Result<Read, String> {
    let mark = register(RESTORE_MARK);
    if IsClipboardFormatAvailable(mark) != 0 {
        return Ok(Read::OwnRestore);
    }
    let excl = register("ExcludeClipboardContentFromMonitorProcessing");
    if IsClipboardFormatAvailable(excl) != 0 {
        return Ok(Read::Excluded);
    }
    let can = register("CanIncludeInClipboardHistory");
    if IsClipboardFormatAvailable(can) != 0 {
        if let Some(v) = global_bytes(GetClipboardData(can)) {
            if v.len() >= 4 && u32::from_le_bytes([v[0], v[1], v[2], v[3]]) == 0 {
                return Ok(Read::Excluded);
            }
        }
    }
    // 목록 순서 = 프로그램이 넣은 순서(저절로 만들어지는 형식은 뒤에 붙는다)
    let mut ids = Vec::new();
    let mut f = 0u32;
    loop {
        f = EnumClipboardFormats(f);
        if f == 0 {
            break;
        }
        ids.push(f);
    }
    if ids.is_empty() {
        return Ok(Read::Empty);
    }
    let first_of = |group: &[u32]| ids.iter().copied().find(|i| group.contains(i));
    let text_keep = first_of(&[CF_TEXT, CF_OEMTEXT, CF_UNICODETEXT]);
    let img_keep = first_of(&[CF_BITMAP, CF_DIB, CF_DIBV5]);
    let meta_keep = first_of(&[CF_METAFILEPICT, CF_ENHMETAFILE]);
    let owner = owner_exe();
    let mut formats = Vec::new();
    for id in ids {
        let name = format_name(id);
        match id {
            CF_TEXT | CF_OEMTEXT | CF_UNICODETEXT if Some(id) != text_keep => continue,
            CF_BITMAP | CF_DIB | CF_DIBV5 if Some(id) != img_keep => {
                continue;
            }
            CF_METAFILEPICT | CF_ENHMETAFILE if Some(id) != meta_keep => continue,
            CF_PALETTE | 0x80..=0x8E | 0x200..=0x3FF => continue,
            _ => {}
        }
        if OLE_LIVE.contains(&name.as_str()) {
            continue;
        }
        if id == CF_BITMAP {
            // 핸들이라 저장할 수 없다 → Windows 가 만들어 주는 CF_DIB 로 남긴다
            if let Some(data) = global_bytes(GetClipboardData(CF_DIB)) {
                formats.push(Format { id: CF_DIB, name: String::new(), data });
            }
            continue;
        }
        if id == CF_METAFILEPICT || id == CF_ENHMETAFILE {
            let h = GetClipboardData(CF_ENHMETAFILE) as HENHMETAFILE;
            let n = if h.is_null() { 0 } else { GetEnhMetaFileBits(h, 0, std::ptr::null_mut()) };
            if n == 0 {
                continue;
            }
            let mut data = vec![0u8; n as usize];
            GetEnhMetaFileBits(h, n, data.as_mut_ptr());
            formats.push(Format { id: CF_ENHMETAFILE, name: String::new(), data });
            continue;
        }
        if let Some(data) = global_bytes(GetClipboardData(id)) {
            formats.push(Format { id, name, data });
        }
    }
    if formats.is_empty() {
        return Ok(Read::Empty);
    }
    Ok(Read::Ok(Captured { formats, owner_exe: owner, read_ms: 0 }))
}

/// 저장한 형식을 그대로 클립보드에 넣는다. 파일을 잘라내기한 기록은 '복사'로 바꿔 넣는다.
/// mark 면 이 기능이 되돌려 넣은 것이라는 표시를 붙인다(다시 기록하지 않게).
fn restore_with(owner: HWND, formats: &[Format], mark: bool) -> Result<(), String> {
    if !open(owner) {
        return Err("다른 프로그램이 클립보드를 쓰고 있습니다. 잠시 뒤 다시 누르세요.".into());
    }
    let result = unsafe { restore_open(formats, mark) };
    unsafe { CloseClipboard() };
    result
}

unsafe fn put_global(id: u32, data: &[u8]) -> bool {
    let mem = GlobalAlloc(GMEM_MOVEABLE, data.len().max(1));
    if mem.is_null() {
        return false;
    }
    let p = GlobalLock(mem) as *mut u8;
    if p.is_null() {
        GlobalFree(mem);
        return false;
    }
    std::ptr::copy_nonoverlapping(data.as_ptr(), p, data.len());
    GlobalUnlock(mem);
    if SetClipboardData(id, mem as HANDLE).is_null() {
        GlobalFree(mem);
        return false;
    }
    true
}

unsafe fn restore_open(formats: &[Format], mark: bool) -> Result<(), String> {
    if EmptyClipboard() == 0 {
        return Err("클립보드를 비우지 못했습니다.".into());
    }
    let drop_effect = register("Preferred DropEffect");
    let mut put = 0;
    for f in formats {
        if OLE_LIVE.contains(&f.name.as_str()) {
            continue;
        }
        let id = if f.name.is_empty() { f.id } else { register(&f.name) };
        if id == 0 {
            continue;
        }
        if id == CF_ENHMETAFILE {
            let h = SetEnhMetaFileBits(f.data.len() as u32, f.data.as_ptr());
            if !h.is_null() {
                if SetClipboardData(CF_ENHMETAFILE, h as HANDLE).is_null() {
                    DeleteEnhMetaFile(h);
                } else {
                    put += 1;
                }
            }
            continue;
        }
        if id == drop_effect && f.data.len() >= 4 {
            // DROPEFFECT_MOVE(2) → COPY|LINK(5, 탐색기 복사와 같은 값)
            let v = u32::from_le_bytes([f.data[0], f.data[1], f.data[2], f.data[3]]);
            let v = if v & 2 != 0 { 5 } else { v };
            if put_global(id, &v.to_le_bytes()) {
                put += 1;
            }
            continue;
        }
        if put_global(id, &f.data) {
            put += 1;
        }
    }
    if mark {
        put_global(register(RESTORE_MARK), &[1]);
    }
    if put == 0 {
        return Err("클립보드에 넣지 못했습니다.".into());
    }
    Ok(())
}

// ── 창·기록기 ────────────────────────────────────────────────

use std::sync::Once;
use windows_sys::Win32::System::DataExchange::AddClipboardFormatListener;
use windows_sys::Win32::System::LibraryLoader::GetModuleHandleW;
use windows_sys::Win32::UI::WindowsAndMessaging::{
    CreateWindowExW, DefWindowProcW, DestroyWindow, DispatchMessageW, GetMessageW, KillTimer, RegisterClassW, SetTimer,
    TranslateMessage, HWND_MESSAGE, MSG, WM_CLIPBOARDUPDATE, WM_TIMER, WNDCLASSW,
};

const CLASS: &str = "JBEduClipboardRecorder";
static CLASS_ONCE: Once = Once::new();
/// 클립보드가 바뀐 뒤 이만큼 더 바뀌지 않으면 읽는다(프로그램이 형식을 나눠 넣는 동안 읽지 않게)
const SETTLE_MS: u32 = 150;
const TIMER_ID: usize = 1;

unsafe extern "system" fn wnd_proc(hwnd: HWND, msg: u32, wparam: usize, lparam: isize) -> isize {
    DefWindowProcW(hwnd, msg, wparam, lparam)
}

fn message_window() -> HWND {
    let class = wide(CLASS);
    unsafe {
        CLASS_ONCE.call_once(|| {
            let wc = WNDCLASSW {
                lpfnWndProc: Some(wnd_proc),
                hInstance: GetModuleHandleW(std::ptr::null()),
                lpszClassName: class.as_ptr(),
                ..std::mem::zeroed()
            };
            RegisterClassW(&wc);
        });
        CreateWindowExW(
            0,
            class.as_ptr(),
            class.as_ptr(),
            0,
            0,
            0,
            0,
            0,
            HWND_MESSAGE,
            std::ptr::null_mut(),
            GetModuleHandleW(std::ptr::null()),
            std::ptr::null(),
        )
    }
}

/// 이 스레드에 잠깐 창을 만들어 클립보드 주인으로 쓴다
fn with_window<T>(f: impl FnOnce(HWND) -> Result<T, String>) -> Result<T, String> {
    let hwnd = message_window();
    if hwnd.is_null() {
        return Err("클립보드를 쓸 준비를 하지 못했습니다.".into());
    }
    let result = f(hwnd);
    unsafe { DestroyWindow(hwnd) };
    result
}

/// 기록의 항목을 되돌려 넣는다(다시 기록하지 않음)
pub fn restore(formats: &[Format]) -> Result<(), String> {
    with_window(|hwnd| restore_with(hwnd, formats, true))
}

/// 새로 만든 내용을 넣는다(합쳐 복사 등, 새 복사로 기록됨)
pub fn put_new(formats: &[Format]) -> Result<(), String> {
    with_window(|hwnd| restore_with(hwnd, formats, false))
}

/// 기록기 스레드를 띄운다: 숨은 창으로 클립보드 변경 알림을 받는다.
pub fn start_listener() -> Result<(), String> {
    let (tx, rx) = std::sync::mpsc::channel::<Result<(), String>>();
    std::thread::Builder::new()
        .name("clipboard-recorder".into())
        .spawn(move || {
            let hwnd = message_window();
            if hwnd.is_null() {
                let _ = tx.send(Err("클립보드 기록 창을 만들지 못했습니다.".into()));
                return;
            }
            if unsafe { AddClipboardFormatListener(hwnd) } == 0 {
                let _ = tx.send(Err("클립보드 변경 알림을 받지 못했습니다.".into()));
                return;
            }
            let _ = tx.send(Ok(()));
            unsafe {
                let mut msg: MSG = std::mem::zeroed();
                while GetMessageW(&mut msg, std::ptr::null_mut(), 0, 0) > 0 {
                    if msg.hwnd == hwnd && msg.message == WM_CLIPBOARDUPDATE {
                        SetTimer(hwnd, TIMER_ID, SETTLE_MS, None);
                        continue;
                    }
                    if msg.hwnd == hwnd && msg.message == WM_TIMER && msg.wParam == TIMER_ID {
                        KillTimer(hwnd, TIMER_ID);
                        if let Ok(Read::Ok(c)) = read(hwnd) {
                            super::add_capture(c.formats, c.owner_exe);
                        }
                        continue;
                    }
                    TranslateMessage(&msg);
                    DispatchMessageW(&msg);
                }
            }
        })
        .map_err(|e| format!("클립보드 기록을 시작하지 못했습니다: {e}"))?;
    rx.recv_timeout(Duration::from_secs(5)).map_err(|_| "클립보드 기록을 시작하지 못했습니다.".to_string())?
}
