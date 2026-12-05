mod tests {
    use theseus_thermal_core::{parse_replay as parse, Reason, Verdict};

    #[test]
    fn valid_trace_and_unknown_result_are_parsed() {
        assert_eq!(parse("1 pre_ready:0:0 command_ibf_clear:1:8 address_ibf_clear:2:0 obf_wait:3:1 data_read:4:72 post_clear:5:0"), Some(Verdict::Candidate {raw:72}));
        assert_eq!(
            parse("0 pre_ready:0:0 command_ibf_clear:1:8 address_ibf_clear:2:0 obf_wait:3:0"),
            Some(Verdict::Unknown(Reason::ReadyNotObserved))
        );
    }

    #[test]
    fn malformed_projection_is_not_accepted() {
        for line in [
            "",
            "2",
            "1 unknown:0:0",
            "1 pre_ready:-1:0",
            "1 pre_ready:0:256",
            "1 pre_ready:0",
            "1 pre_ready:0:0:1",
        ] {
            assert_eq!(parse(line), None, "{line}");
        }
    }
}
