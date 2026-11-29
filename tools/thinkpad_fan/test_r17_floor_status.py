import struct

import pytest
from r17_row import Observation
from r17_row_events import encode
from r17_row_windows import PawnPort, format_floor_record, validate_wait_ms

STATE = (1, 0, 6, 96)
ROW = struct.pack('<5H', 2550, 5280, 500, 500, 500)


def raw(obs, elapsed=406):
    return encode(obs, 1000, 1000 + elapsed, 1000000000,
                  1000000000 + elapsed * 1000000, 'fixture')


def test_floor_maximum_is_visible():
    msg = format_floor_record(raw(Observation('complete', STATE, STATE, ROW, ROW)))
    assert '500 / 500' in msg
    assert '5280' in msg and '2550' in msg
    assert 'MAXIMUM' in msg


def test_unavailable_never_displays_previous_floor_as_current():
    msg = format_floor_record(raw(Observation('lock_unavailable')))
    assert 'UNKNOWN' in msg and 'lock_unavailable' in msg
    assert '500 / 500' not in msg


def test_disagreeing_floor_is_unknown():
    other = struct.pack('<5H', 2550, 5280, 500, 500, 25)
    msg = format_floor_record(raw(Observation('complete', STATE, STATE, ROW, other)))
    assert 'UNKNOWN' in msg


def test_long_measurement_not_qualified():
    assert 'UNKNOWN' in format_floor_record(raw(Observation('complete', STATE, STATE, ROW, ROW), 2001))


@pytest.mark.parametrize('ms', [-1, 3001, 10000, True])
def test_wait_budget_rejects_other_values(ms):
    with pytest.raises(ValueError):
        validate_wait_ms(ms)


def test_mutex_timeout_never_opens_driver():
    port = PawnPort.__new__(PawnPort)
    port.wait_ms = validate_wait_ms(3000)
    port.m = port.h = None
    port.owned = False
    port.openmutex = lambda *_: 123
    observed = []
    port.wait = lambda handle, ms: observed.append((handle, ms)) or 0x102
    port.close = lambda _: True
    port.openfile = lambda *_: pytest.fail('driver accessed without mutex')
    assert port.acquire() is False
    assert observed == [(123, 3000)]
    assert port.m is None


def test_ui_receipt_is_numeric_and_boot_scoped():
    from r17_row_windows import SOURCE_ID, ui_record

    data = encode(Observation('complete', STATE, STATE, ROW, ROW),
                  1000, 1406, 1000000000, 1406000000, SOURCE_ID)
    assert ui_record(data) == 'R17F1 500 500 1000 1000\n'


def test_ui_receipt_rejects_unqualified_or_foreign_record():
    from r17_row_windows import ui_record

    assert ui_record(raw(Observation('complete', STATE, STATE, ROW, ROW))) == 'R17F1 unknown\n'
    assert ui_record(raw(Observation('lock_unavailable'))) == 'R17F1 unknown\n'


def test_partial_agreement_displays_unknown_not_none():
    other = struct.pack('<5H', 2550, 5274, 499, 500, 500)
    msg = format_floor_record(raw(Observation('complete', STATE, STATE, ROW, other)))
    assert '500 / 500' in msg
    assert 'Output PWM: UNKNOWN' in msg
    assert '2550 / UNKNOWN' in msg
    assert 'None' not in msg
