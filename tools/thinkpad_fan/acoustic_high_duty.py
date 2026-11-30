"""High-duty local fan diagnostics; no PCM, speech recording or network."""

import argparse
import pathlib
import sys
import time

import numpy as np

ROOT = pathlib.Path("D:/theseus-hardware")
SECONDS = 20
CAP = 128 * 1024**2
BANDS = (25, 1000, 4000, 8000, 12000, 16000)


def low_peaks(block, rate, window):
    """One-second spectral candidates, not an estimate of rotor speed."""
    power = np.abs(np.fft.rfft(block * window)) ** 2 / rate**2
    db = 10 * np.log10(np.maximum(power, 1e-18))
    peaks = []
    for k in range(15, 1000):  # one second => 1 Hz/bin
        if power[k] < 1e-14 or not power[k - 1] < power[k] > power[k + 1]:
            continue
        side = np.r_[db[k - 8 : k - 2], db[k + 3 : k + 9]]
        prominence = float(db[k] - np.median(side))
        if prominence >= 8:
            peaks.append([float(k), round(float(db[k]), 1), round(prominence, 1)])
    return sorted(peaks, key=lambda p: (-p[1], p[0]))[:8]


def features(data, rate, first, *, cover_tail=False, rotor_peaks=False):
    x = np.asarray(data, dtype=np.float64)
    if x.ndim != 1 or not 32000 <= rate <= 192000 or not np.isfinite(x).all() or not rate <= len(x) <= 30 * rate:
        raise ValueError("invalid capture")
    n = 8192
    hz = np.fft.rfftfreq(n, 1 / rate)
    win = np.hanning(n)
    from acoustic_stream import window_starts

    starts = window_starts(rate, n, n // 2) if cover_tail else range(0, rate - n + 1, n // 2)
    rows = []
    low_window = np.hanning(rate) if rotor_peaks else None
    for sec in range(len(x) // rate):
        block = x[sec * rate : (sec + 1) * rate]
        spec = np.array([np.abs(np.fft.rfft(block[i : i + n] * win)) ** 2 / n**2 for i in starts])
        power = np.maximum(spec, 1e-18)
        energies = []
        tones = []
        for lo, hi in zip(BANDS, BANDS[1:]):
            idx = np.where((hz >= lo) & (hz < hi))[0]
            energies.append(round(float(10 * np.log10(np.max(np.sum(power[:, idx], axis=1)))), 1))
            if lo < 4000:
                continue
            j, k = np.unravel_index(np.argmax(power[:, idx]), (len(power), len(idx)))
            k = int(idx[k])
            side = np.r_[power[j, max(1, k - 12) : k - 3], power[j, k + 4 : k + 13]]
            prom = 10 * np.log10(power[j, k] / max(1e-18, float(np.median(side))))
            tones.append([round(float(hz[k]), 1), round(float(10 * np.log10(power[j, k])), 1), round(float(prom), 1)])
        if rotor_peaks:
            tones.extend(low_peaks(block, rate, low_window))
        rows.append([sec, energies, tones])
    return {
        "schema": 3 if rotor_peaks else 2,
        "first_utc_ns": first,
        "sample_rate": rate,
        "sample_count": len(x),
        "bands_hz": BANDS,
        "seconds": rows,
    }


def selftest():
    rate = 48000
    t = np.arange(rate * 2) / rate
    x = 0.01 * np.sin(2 * np.pi * 9574 * t) + 0.02 * np.sin(2 * np.pi * 170 * t)
    r = features(x, rate, 123)
    assert len(r["seconds"]) == 2
    for s, e, tones in r["seconds"]:
        assert abs(tones[1][0] - 9574) < 6 and tones[1][2] > 20
    assert "audio" not in r and "spectrum" not in r
    try:
        features(np.full(rate, np.nan), rate, 0)
    except ValueError:
        pass
    else:
        raise AssertionError("nonfinite accepted")
    print("PASS synthetic 9574Hz, two seconds, finite input and summary only")


def run(expires):
    from acoustic_periodic import atomic_json
    from acoustic_windows import capture
    from hardware_warehouse import check_room

    base = ROOT / "acoustic-high-duty"
    base.mkdir(exist_ok=True)
    endpoint = (ROOT / "acoustic-periodic/endpoint.txt").read_text().strip()
    last = 0
    while time.time() < expires:
        try:
            check_room(ROOT)
            if sum(p.stat().st_size for p in base.glob("trace-*.json")) + 65536 > CAP:
                atomic_json(base / "status.json", {"status": "storage_paused", "utc_ns": time.time_ns()})
                return
            atomic_json(base / "status.json", {"status": "capturing", "utc_ns": time.time_ns(), "last_end_ns": last})
            data, rate, t, clock = capture(SECONDS, raw=True, expected_endpoint=endpoint)
            if time.time() >= expires:
                break
            result = features(data, rate, t)
            del data
            result["gap_ns"] = None if not last else t - last
            result["clock"] = {k: clock[k] for k in ("before", "after", "first_qpc_ns")}
            result["capture_quality"] = {
                k: clock[k] for k in ("buffer_frames", "max_loop_ms", "processing", "format") if k in clock
            }
            dest = base / f"trace-{t}.json"
            if dest.exists():
                raise ValueError("duplicate capture")
            atomic_json(dest, result)
            last = t + round(result["sample_count"] * 1e9 / rate)
            atomic_json(
                base / "status.json",
                {"status": "captured", "utc_ns": time.time_ns(), "last_end_ns": last, "trace": dest.name},
            )
        except (RuntimeError, ValueError, OSError) as e:
            atomic_json(
                base / "status.json",
                {"status": "skipped", "utc_ns": time.time_ns(), "last_end_ns": last, "reason": str(e)[:200]},
            )
            time.sleep(2)
    atomic_json(base / "status.json", {"status": "expired", "utc_ns": time.time_ns(), "last_end_ns": last})


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--selftest", action="store_true")
    p.add_argument("--expires", type=int)
    a = p.parse_args()
    if a.selftest:
        selftest()
    elif a.expires:
        if sys.stdout is None or sys.stderr is None:
            # Bounded per-process sink; JSON status remains the durable health record.
            with open("NUL", "w", encoding="utf-8") as sink:
                sys.stdout = sys.stderr = sink
                run(a.expires)
        else:
            run(a.expires)
    else:
        p.error("explicit expiry required")
