//! Low-level Linux `/dev/uinput` and `evdev` structs & ioctls (x86_64/64-bit).

use libc::{c_int, c_ulong, c_ushort};
use std::fs::{File, OpenOptions};
use std::io::{self, Write};
use std::os::fd::AsRawFd;
use std::os::unix::fs::OpenOptionsExt;
use std::thread;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

pub const EV_SYN: u16 = 0x00;
pub const EV_KEY: u16 = 0x01;
pub const EV_REL: u16 = 0x02;
pub const EV_ABS: u16 = 0x03;
pub const SYN_REPORT: u16 = 0x00;

pub const REL_X: u16 = 0x00;
pub const REL_Y: u16 = 0x01;
pub const REL_HWHEEL: u16 = 0x06;
pub const REL_WHEEL: u16 = 0x08;

pub const BUS_VIRTUAL: u16 = 0x06;

const UI_DEV_CREATE: c_ulong = 0x5501;
const UI_DEV_DESTROY: c_ulong = 0x5502;
const UI_DEV_SETUP: c_ulong = 0x405C_5503;
const UI_SET_EVBIT: c_ulong = 0x4004_5564;
const UI_SET_KEYBIT: c_ulong = 0x4004_5565;
const UI_SET_RELBIT: c_ulong = 0x4004_5566;
pub const EVIOCGRAB: c_ulong = 0x4004_4590;

#[inline]
pub const fn eviocgabs(axis: u16) -> c_ulong {
    (2 << 30) | (24 << 16) | ((b'E' as c_ulong) << 8) | (0x40 + axis as c_ulong)
}

#[repr(C)]
#[derive(Clone, Copy, Default)]
pub struct InputEvent {
    pub tv_sec: libc::time_t,
    pub tv_usec: libc::suseconds_t,
    pub ev_type: u16,
    pub code: u16,
    pub value: i32,
}

#[repr(C)]
#[derive(Clone, Copy, Default)]
pub struct InputAbsInfo {
    pub value: i32,
    pub minimum: i32,
    pub maximum: i32,
    pub fuzz: i32,
    pub flat: i32,
    pub resolution: i32,
}

#[repr(C)]
struct UinputSetup {
    bustype: c_ushort,
    vendor: c_ushort,
    product: c_ushort,
    version: c_ushort,
    name: [u8; 80],
    ff_effects_max: u32,
}

pub struct UinputDevice {
    file: File,
}

impl UinputDevice {
    pub fn create(
        dev_name: &str,
        vendor: u16,
        product: u16,
        key_codes: &[u16],
        rel_codes: &[u16],
    ) -> io::Result<Self> {
        let file = OpenOptions::new()
            .write(true)
            .custom_flags(libc::O_NONBLOCK)
            .open("/dev/uinput")?;
        let fd = file.as_raw_fd();
        unsafe {
            if !key_codes.is_empty() {
                if libc::ioctl(fd, UI_SET_EVBIT, EV_KEY as c_int) < 0 {
                    return Err(io::Error::last_os_error());
                }
                for &kc in key_codes {
                    let _ = libc::ioctl(fd, UI_SET_KEYBIT, kc as c_int);
                }
            }
            if !rel_codes.is_empty() {
                if libc::ioctl(fd, UI_SET_EVBIT, EV_REL as c_int) < 0 {
                    return Err(io::Error::last_os_error());
                }
                for &rc in rel_codes {
                    let _ = libc::ioctl(fd, UI_SET_RELBIT, rc as c_int);
                }
            }
            let mut setup = UinputSetup {
                bustype: BUS_VIRTUAL,
                vendor,
                product,
                version: 1,
                name: [0u8; 80],
                ff_effects_max: 0,
            };
            let nb = dev_name.as_bytes();
            let copy_len = nb.len().min(79);
            setup.name[..copy_len].copy_from_slice(&nb[..copy_len]);
            if libc::ioctl(fd, UI_DEV_SETUP, &setup) < 0 {
                return Err(io::Error::last_os_error());
            }
            if libc::ioctl(fd, UI_DEV_CREATE) < 0 {
                return Err(io::Error::last_os_error());
            }
        }
        thread::sleep(Duration::from_millis(80));
        Ok(Self { file })
    }

    pub fn emit(&mut self, ev_type: u16, code: u16, value: i32) {
        let dur = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap_or_default();
        let ev = InputEvent {
            tv_sec: dur.as_secs() as libc::time_t,
            tv_usec: dur.subsec_micros() as libc::suseconds_t,
            ev_type,
            code,
            value,
        };
        let bytes = unsafe {
            std::slice::from_raw_parts(
                (&ev as *const InputEvent) as *const u8,
                std::mem::size_of::<InputEvent>(),
            )
        };
        let _ = self.file.write_all(bytes);
    }

    pub fn syn(&mut self) {
        self.emit(EV_SYN, SYN_REPORT, 0);
    }
}

impl Drop for UinputDevice {
    fn drop(&mut self) {
        unsafe {
            libc::ioctl(self.file.as_raw_fd(), UI_DEV_DESTROY);
        }
    }
}

pub fn read_abs_info(fd: c_int, axis: u16) -> Option<InputAbsInfo> {
    let mut info = InputAbsInfo::default();
    let rc = unsafe { libc::ioctl(fd, eviocgabs(axis), &mut info) };
    if rc == 0 && info.maximum > info.minimum {
        Some(info)
    } else {
        None
    }
}

pub fn set_evdev_grab(fd: c_int, grab: bool) -> bool {
    unsafe { libc::ioctl(fd, EVIOCGRAB, if grab { 1 as c_int } else { 0 as c_int }) == 0 }
}

pub fn read_input_events(fd: c_int, out: &mut Vec<InputEvent>) -> io::Result<bool> {
    let mut raw = [InputEvent::default(); 64];
    let elem_sz = std::mem::size_of::<InputEvent>();
    let buf_bytes = raw.len() * elem_sz;
    loop {
        let n = unsafe { libc::read(fd, raw.as_mut_ptr() as *mut libc::c_void, buf_bytes) };
        if n > 0 {
            let cnt = (n as usize) / elem_sz;
            out.extend_from_slice(&raw[..cnt]);
        } else if n == 0 {
            return Ok(false);
        } else {
            let err = io::Error::last_os_error();
            if err.raw_os_error() == Some(libc::EAGAIN) || err.raw_os_error() == Some(libc::EWOULDBLOCK) {
                return Ok(true);
            }
            return Err(err);
        }
    }
}
