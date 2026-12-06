use theseus_thermal_windows::{
    lease_outcome, verify_module, verify_profile, Identity, LeaseOutcome, ProfileError, MODULE_LEN,
};

const E490: Identity<'static> = Identity {
    manufacturer: "LENOVO",
    product: "20N8000SRT",
    family: "ThinkPad E490",
    bios: "R0YET55W (1.38 )",
};

#[test]
fn exact_verified_machine_profile_is_recognized() {
    assert_eq!(verify_profile(E490), Ok(()));
}

#[test]
fn other_models_and_firmware_are_not_assumed_equivalent() {
    for id in [
        Identity {
            manufacturer: "OTHER",
            ..E490
        },
        Identity {
            product: "20U10000",
            ..E490
        },
        Identity {
            family: "ThinkPad L14",
            ..E490
        },
        Identity {
            bios: "UNKNOWN",
            ..E490
        },
    ] {
        assert_eq!(verify_profile(id), Err(ProfileError::Machine));
    }
}

#[test]
fn wrong_module_rejected_even_with_exact_length() {
    for size in [0, MODULE_LEN - 1, MODULE_LEN, MODULE_LEN + 1] {
        assert_eq!(verify_module(&vec![0; size]), Err(ProfileError::Module));
    }
}

#[test]
fn abandoned_mutex_is_not_clean_ownership() {
    assert_eq!(lease_outcome(0), LeaseOutcome::Acquired);
    assert_eq!(lease_outcome(128), LeaseOutcome::Abandoned);
    assert_eq!(lease_outcome(258), LeaseOutcome::Busy);
    assert_eq!(lease_outcome(u32::MAX), LeaseOutcome::Failed);
    assert_eq!(lease_outcome(1), LeaseOutcome::Failed);
}
