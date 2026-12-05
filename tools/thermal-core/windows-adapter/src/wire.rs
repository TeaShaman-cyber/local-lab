use crate::IoFailure;
use theseus_thermal_core::Offset;

// Private, fixed diagnostic wire profile. Never exposed as an arbitrary port API.
pub(crate) fn read_request(status: bool) -> [u8; 40] {
    let mut request = [0; 40];
    request[..14].copy_from_slice(b"ioctl_pio_read");
    request[32..].copy_from_slice(&(if status { 0x66u64 } else { 0x62 }).to_le_bytes());
    request
}

pub(crate) fn begin_request() -> [u8; 48] {
    request(0x66, 0x80)
}

pub(crate) fn address_request(offset: Offset) -> [u8; 48] {
    let byte = match offset {
        Offset::FanMode => 0x2f,
        Offset::Temperature => 0x78,
        Offset::TachLow => 0x84,
        Offset::TachHigh => 0x85,
    };
    request(0x62, byte)
}

fn request(port: u64, byte: u8) -> [u8; 48] {
    let mut request = [0; 48];
    request[..15].copy_from_slice(b"ioctl_pio_write");
    request[32..40].copy_from_slice(&port.to_le_bytes());
    request[40..].copy_from_slice(&u64::from(byte).to_le_bytes());
    request
}

pub(crate) fn decode_byte(reply: [u8; 8]) -> Result<u8, IoFailure> {
    u8::try_from(u64::from_le_bytes(reply)).map_err(|_| IoFailure::ReplyValue)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn assert_wire(bytes: &[u8], name: &[u8], arguments: &[u64]) {
        assert_eq!(&bytes[..name.len()], name);
        assert!(bytes[name.len()..32].iter().all(|&b| b == 0));
        assert_eq!(bytes.len(), 32 + 8 * arguments.len());
        for (chunk, expected) in bytes[32..].chunks_exact(8).zip(arguments) {
            assert_eq!(u64::from_le_bytes(chunk.try_into().unwrap()), *expected);
        }
    }

    #[test]
    fn fixed_read_and_command_frames_match_existing_module_abi() {
        assert_wire(&read_request(true), b"ioctl_pio_read", &[0x66]);
        assert_wire(&read_request(false), b"ioctl_pio_read", &[0x62]);
        assert_wire(&begin_request(), b"ioctl_pio_write", &[0x66, 0x80]);
    }

    #[test]
    fn only_four_named_observation_addresses_are_encoded() {
        for (offset, value) in [
            (Offset::FanMode, 0x2f),
            (Offset::Temperature, 0x78),
            (Offset::TachLow, 0x84),
            (Offset::TachHigh, 0x85),
        ] {
            assert_wire(&address_request(offset), b"ioctl_pio_write", &[0x62, value]);
        }
    }

    #[test]
    fn unexpected_high_bits_are_not_silently_truncated() {
        assert_eq!(decode_byte(0u64.to_le_bytes()), Ok(0));
        assert_eq!(decode_byte(255u64.to_le_bytes()), Ok(255));
        assert_eq!(
            decode_byte(256u64.to_le_bytes()),
            Err(IoFailure::ReplyValue)
        );
        assert_eq!(
            decode_byte(u64::MAX.to_le_bytes()),
            Err(IoFailure::ReplyValue)
        );
    }
}
