//! The only unsafe boundary: documented synchronous Win32 calls.
//! A cooperating mutex is NOT proof of ownership relative to ACPI.sys.
use super::*;
use std::fs::{File, OpenOptions};
use std::io::{self, Read};
use std::marker::PhantomData;
use std::os::windows::fs::OpenOptionsExt;
use std::os::windows::io::AsRawHandle;
use std::path::Path;
use std::ptr::{null, null_mut};
use std::rc::Rc;
use std::time::Instant;
use theseus_thermal_core::{Budget, Observation, ObservationPort, ObservationSession, Offset};
use windows_sys::Win32::Foundation::{CloseHandle, ERROR_SUCCESS, HANDLE};
use windows_sys::Win32::System::Registry::{RegGetValueW, HKEY_LOCAL_MACHINE, RRF_RT_REG_SZ};
use windows_sys::Win32::System::Threading::{CreateMutexW, ReleaseMutex, WaitForSingleObject};
use windows_sys::Win32::System::IO::DeviceIoControl;

#[derive(Debug)]
pub enum AdapterError {
    Profile(ProfileError),
    Os(io::Error),
    Busy,
    Abandoned { release_error: Option<io::Error> },
    Quarantined,
    ModuleLoad(CallSpan),
}

fn wide(s: &str) -> Vec<u16> {
    s.encode_utf16().chain(Some(0)).collect()
}

fn bios_field(name: &str) -> io::Result<String> {
    let key = wide(r"HARDWARE\DESCRIPTION\System\BIOS");
    let value = wide(name);
    let mut buffer = [0u16; 256];
    let mut size = (buffer.len() * 2) as u32;
    // SAFETY: keys are NUL terminated, buffer is writable for size bytes.
    let result = unsafe {
        RegGetValueW(
            HKEY_LOCAL_MACHINE,
            key.as_ptr(),
            value.as_ptr(),
            RRF_RT_REG_SZ,
            null_mut(),
            buffer.as_mut_ptr().cast(),
            &mut size,
        )
    };
    if result != ERROR_SUCCESS {
        return Err(io::Error::from_raw_os_error(result as i32));
    }
    if size < 2 || size % 2 != 0 || size as usize > buffer.len() * 2 {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "invalid registry size",
        ));
    }
    let words = &buffer[..size as usize / 2];
    let text = words
        .strip_suffix(&[0])
        .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidData, "unterminated registry value"))?;
    if text.contains(&0) {
        return Err(io::Error::new(io::ErrorKind::InvalidData, "embedded NUL"));
    }
    String::from_utf16(text).map_err(|e| io::Error::new(io::ErrorKind::InvalidData, e))
}

struct Lease {
    handle: HANDLE,
    held: bool,
    // Mutex ownership is thread-affine. Do not move or share the guard.
    _thread: PhantomData<Rc<()>>,
}

impl Lease {
    fn acquire(name: &str) -> Result<Self, AdapterError> {
        let name = wide(name);
        // SAFETY: no custom security descriptor; valid NUL-terminated name.
        let handle = unsafe { CreateMutexW(null(), 0, name.as_ptr()) };
        if handle == 0 {
            return Err(AdapterError::Os(io::Error::last_os_error()));
        }
        let mut lease = Self {
            handle,
            held: false,
            _thread: PhantomData,
        };
        // SAFETY: handle remains valid through this nonblocking wait.
        match lease_outcome(unsafe { WaitForSingleObject(handle, 0) }) {
            LeaseOutcome::Acquired => {
                lease.held = true;
                Ok(lease)
            }
            LeaseOutcome::Abandoned => {
                lease.held = true;
                Err(AdapterError::Abandoned {
                    release_error: lease.release().err(),
                })
            }
            LeaseOutcome::Busy => Err(AdapterError::Busy),
            LeaseOutcome::Failed => Err(AdapterError::Os(io::Error::last_os_error())),
        }
    }

    fn release(mut self) -> io::Result<()> {
        // SAFETY: called on the acquiring thread for a held mutex, once.
        if unsafe { ReleaseMutex(self.handle) } == 0 {
            return Err(io::Error::last_os_error());
        }
        self.held = false;
        Ok(())
    }
}

impl Drop for Lease {
    fn drop(&mut self) {
        // SAFETY: this guard owns the handle and cannot move between threads.
        unsafe {
            if self.held {
                ReleaseMutex(self.handle);
            }
            CloseHandle(self.handle);
        }
    }
}

fn qpc() -> io::Result<i64> {
    let mut ticks = 0i64;
    // SAFETY: QPC writes one initialized, writable i64.
    if unsafe { windows_sys::Win32::System::Performance::QueryPerformanceCounter(&mut ticks) } == 0
    {
        return Err(io::Error::last_os_error());
    }
    Ok(ticks)
}

fn anchored_clock() -> io::Result<(Instant, ClockAnchor)> {
    let mut frequency = 0i64;
    // SAFETY: QPF writes one initialized, writable i64; GetCurrentThreadId takes no pointers.
    if unsafe { windows_sys::Win32::System::Performance::QueryPerformanceFrequency(&mut frequency) }
        == 0
    {
        return Err(io::Error::last_os_error());
    }
    let tid = unsafe { windows_sys::Win32::System::Threading::GetCurrentThreadId() };
    let before = qpc()?;
    let clock = Instant::now();
    let after = qpc()?;
    let anchor = ClockAnchor::new(std::process::id(), tid, frequency, before, after)
        .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidData, "invalid QPC anchor"))?;
    Ok((clock, anchor))
}

/// Passive timestamp preflight, no driver or EC access.
pub fn clock_preflight() -> io::Result<ClockAnchor> {
    anchored_clock().map(|(_, anchor)| anchor)
}

struct Port {
    file: File,
    clock: Instant,
    spans: Vec<CallSpan>,
}

impl Port {
    fn elapsed(&self) -> u64 {
        self.clock.elapsed().as_nanos().min(u64::MAX as u128) as u64
    }

    fn call(
        &mut self,
        operation: Operation,
        code: u32,
        input: &[u8],
        output: &mut [u8],
    ) -> CallSpan {
        let start_ns = self.elapsed();
        let mut returned = 0;
        // SAFETY: the file owns a valid handle; fixed bounded buffers are live
        // throughout synchronous I/O; bytes-returned is non-null. No overlapped I/O.
        let ok = unsafe {
            DeviceIoControl(
                self.file.as_raw_handle() as HANDLE,
                code,
                input.as_ptr().cast(),
                input.len() as u32,
                if output.is_empty() {
                    null_mut()
                } else {
                    output.as_mut_ptr().cast()
                },
                output.len() as u32,
                &mut returned,
                null_mut(),
            )
        };
        let outcome = if ok == 0 {
            Err(IoFailure::Os(
                io::Error::last_os_error().raw_os_error().unwrap_or(-1),
            ))
        } else if returned != output.len() as u32 {
            Err(IoFailure::ReplySize {
                expected: output.len() as u32,
                actual: returned,
            })
        } else {
            Ok(())
        };
        let span = CallSpan {
            operation,
            start_ns,
            end_ns: self.elapsed(),
            outcome,
        };
        self.spans.push(span);
        span
    }

    fn read_byte(&mut self, operation: Operation, status: bool) -> Result<u8, IoFailure> {
        let mut reply = [0u8; 8];
        let span = self.call(operation, EXECUTE, &wire::read_request(status), &mut reply);
        span.outcome?;
        let value = wire::decode_byte(reply);
        if let Err(error) = value {
            if let Some(span) = self.spans.last_mut() {
                span.outcome = Err(error);
            }
        }
        value
    }
}

// Existing signed PawnIO module ABI, as used by the accepted E490 diagnostic.
// These are private implementation details, not an arbitrary I/O interface.
const LOAD: u32 = (41394 << 16) | (0x821 << 2);
const EXECUTE: u32 = (41394 << 16) | (0x841 << 2);

impl ObservationPort for Port {
    type Error = IoFailure;
    fn now_ns(&mut self) -> u64 {
        self.elapsed()
    }
    fn status(&mut self) -> Result<u8, IoFailure> {
        self.read_byte(Operation::Status, true)
    }
    fn begin_read(&mut self) -> Result<(), IoFailure> {
        self.call(
            Operation::BeginRead,
            EXECUTE,
            &wire::begin_request(),
            &mut [],
        )
        .outcome
    }
    fn address(&mut self, offset: Offset) -> Result<(), IoFailure> {
        self.call(
            Operation::Address,
            EXECUTE,
            &wire::address_request(offset),
            &mut [],
        )
        .outcome
    }
    fn data(&mut self) -> Result<u8, IoFailure> {
        self.read_byte(Operation::Data, false)
    }
}

/// A prepared E490 profile. Preparation only reads the OS identity and hashes
/// a bounded module file; it does not open PawnIO or touch the EC.
pub struct PreparedObserver {
    module: Vec<u8>,
    state: SessionState,
}

/// Read live OS machine identity and pin the exact module bytes, not a path
/// checked earlier and then reopened. No installation or privilege escalation.
pub fn prepare(module_path: &Path) -> Result<PreparedObserver, AdapterError> {
    let manufacturer = bios_field("SystemManufacturer").map_err(AdapterError::Os)?;
    let product = bios_field("SystemProductName").map_err(AdapterError::Os)?;
    let family = bios_field("SystemFamily").map_err(AdapterError::Os)?;
    let bios = bios_field("BIOSVersion").map_err(AdapterError::Os)?;
    verify_profile(Identity {
        manufacturer: &manufacturer,
        product: &product,
        family: &family,
        bios: &bios,
    })
    .map_err(AdapterError::Profile)?;
    let mut module = Vec::new();
    File::open(module_path)
        .map_err(AdapterError::Os)?
        .take((MODULE_LEN + 1) as u64)
        .read_to_end(&mut module)
        .map_err(AdapterError::Os)?;
    verify_module(&module).map_err(AdapterError::Profile)?;
    Ok(PreparedObserver {
        module,
        state: SessionState::new(),
    })
}

#[derive(Debug)]
pub struct Receipt {
    pub clock_anchor: ClockAnchor,
    pub observation: Observation,
    pub module_load: CallSpan,
    pub spans: Vec<CallSpan>,
    pub lease_hold_ns: u64,
    pub lease_release: io::Result<()>,
}

impl PreparedObserver {
    /// One bounded diagnostic transaction. Successful calls may continue on
    /// this prepared instance; uncertainty quarantines it permanently.
    /// The named mutex is held only for module load + one read, not while idle,
    /// so the passive baseline can continue between independent observations.
    /// A synchronous DeviceIoControl can outlive the core's logical budget.
    pub fn observe_once(
        &mut self,
        offset: Offset,
        budget: Budget,
    ) -> Result<Receipt, AdapterError> {
        if !self.state.begin() {
            return Err(AdapterError::Quarantined);
        }
        let lease_started = Instant::now();
        let lease = match Lease::acquire(r"Global\Access_EC") {
            Ok(lease) => lease,
            Err(error @ AdapterError::Abandoned { .. }) => {
                self.state.finish(false);
                return Err(error);
            }
            Err(error @ AdapterError::Busy) => {
                // No mutex and no EC call: safe to try again after the other reader exits.
                self.state.finish(true);
                return Err(error);
            }
            Err(error) => {
                self.state.finish(true);
                return Err(error);
            }
        };
        let file = match OpenOptions::new()
            .read(true)
            .write(true)
            .share_mode(3)
            .open(r"\\.\GLOBALROOT\Device\PawnIO")
        {
            Ok(file) => file,
            Err(error) => {
                self.state.finish(false);
                return Err(AdapterError::Os(error));
            }
        };
        let (clock, clock_anchor) = anchored_clock().map_err(AdapterError::Os)?;
        let mut port = Port {
            file,
            clock,
            spans: Vec::new(),
        };
        let module_load = port.call(Operation::ModuleLoad, LOAD, &self.module, &mut []);
        if module_load.outcome.is_err() {
            self.state.finish(false);
            return Err(AdapterError::ModuleLoad(module_load));
        }
        // Keep module-load timing separate from the EC transaction trace.
        port.spans.clear();
        let observation = match ObservationSession::new(&mut port).observe(offset, budget) {
            Ok(observation) => observation,
            Err(_) => {
                self.state.finish(false);
                return Err(AdapterError::Quarantined);
            }
        };
        let spans = std::mem::take(&mut port.spans);
        drop(port);
        let lease_release = lease.release();
        let lease_hold_ns = lease_started.elapsed().as_nanos().min(u64::MAX as u128) as u64;
        let accepted = observation.error.is_none()
            && matches!(
                observation.verdict,
                theseus_thermal_core::Verdict::Candidate { .. }
            )
            && lease_release.is_ok();
        self.state.finish(accepted);
        Ok(Receipt {
            clock_anchor,
            observation,
            module_load,
            spans,
            lease_hold_ns,
            lease_release,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::thread;

    #[test]
    fn passive_clock_preflight_has_valid_identity() {
        let a = clock_preflight().expect("QPC available");
        assert!(a.to_string().starts_with("clock=qpc pid="));
    }

    #[test]
    fn local_mutex_is_exclusive_across_threads_and_released() {
        let name = format!(r"Local\TheseusThermalAdapterTest-{}", std::process::id());
        let lease = Lease::acquire(&name).expect("local mutex");
        let other = name.clone();
        let busy = thread::spawn(move || match Lease::acquire(&other) {
            Err(AdapterError::Busy) => true,
            Ok(lease) => {
                drop(lease);
                false
            }
            Err(_) => false,
        })
        .join()
        .unwrap();
        assert!(busy);
        lease.release().unwrap();
        let other = thread::spawn(move || Lease::acquire(&name).unwrap().release());
        other.join().unwrap().unwrap();
    }

    #[test]
    fn dropping_mutex_guard_releases_named_mutex() {
        let name = format!(r"Local\TheseusThermalDropTest-{}", std::process::id());
        {
            let _lease = Lease::acquire(&name).expect("local mutex");
        }
        Lease::acquire(&name)
            .expect("drop released mutex")
            .release()
            .unwrap();
    }
}
