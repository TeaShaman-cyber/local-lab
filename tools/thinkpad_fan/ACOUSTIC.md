# Optional acoustic exporter (#289)

The microphone task is independent of the hardware warehouse. It writes bounded
local JSON summaries atomically; the hardware warehouse is the only regular
DuckDB writer. No waveform, full spectrogram, speech transcription or network
upload. The diagnostic trial still expires at its explicit UTC deadline; the
high-duty task yields to other capture sessions. It is not gapless audio.
The high-duty producer requires NumPy (Windows pilot tested with 2.5.5).
The importer requires no NumPy, microphone, or native audio backend.

Install a new trial with the existing acoustic_task.py --install --high-duty
command; it refuses to overwrite an existing task. To migrate an existing
trial, retain the endpoint and expiry and replace its task XML with task_xml
(..., high_duty=True). Stop the previous task first; do not run two collectors.
Only enable the microphone task with the operator's explicit consent.
Stop and disable 'Theseus Fan Acoustic Diagnostics' in Task Scheduler to stop
capture. Keep old JSON records for provenance.

Opt in to ingestion by creating D:/theseus-hardware/acoustic-import.enabled.
Removing this marker disables ingestion on the next warehouse run; it does not
drop historical tables, stop the microphone, or affect the other exporters.
If the optional module fails, the warehouse logs ACOUSTIC_DEGRADED and
checkpoints the already-committed core telemetry. No second scheduled DB writer.

acoustic_captures keys (schema_version, first_utc_ns), with SHA-256, sample
rate/count, band edges, gap and stable peaks. acoustic_seconds stores UTC
second start, levels_dbfs and high-frequency peak triples (Hz, dBFS,
prominence dB). Schema 1 is the old 15s/5min median-band report (up to 8kHz);
schema 2 is the high-duty maximum-window band power and peak report (up to
16kHz). Do not compare the two estimators as if interchangeable. UTC wall-time
joins to poll_wall_times are coarse, not proof of physical simultaneity.
Only numeric diagnostic fields are ingested. Immutable file replay is
idempotent (unchanged size/mtime is the fast path); changed content for an
existing key is rejected and never replaces evidence. At most 512 new captures
per cycle. Malformed files stay on disk. Old and new source folders remain
available for independent validation. Database schema is additive.

Example:
    select timestamp_ns, tones[2][1] as peak_hz, tones[2][2] as dbfs
    from acoustic_seconds where schema_version=2 order by timestamp_ns desc limit 20;

Rollback: remove opt-in marker; stop/disable task if desired; keep database
history and restore previous task XML only when appropriate. The source-only
change does not itself activate recording or ingestion.

## Continuous stream

`acoustic_task.py --install --continuous` selects one WASAPI stream instead
of reopening the endpoint every 20 seconds. Existing trials can migrate via
`task_xml(..., continuous=True)`, retaining their expiry and endpoint. Stop
the old task before switching. Each complete 20-second block is split into
one-second features; the tail FFT window also covers the end of each second.
Schema 2 remains readable; capture_quality records continuous and fft_tail_covered.
The FFT geometry change can slightly affect maximum-band comparisons.

Position, QPC and wall/tick clock checks reject discontinuities. The next
capture explicitly records the gap. Disk/FFT processing is off the capture
loop; at most one block queued/processing and one being assembled. Backlog,
contention, or device/clock interruption causes stream restart, not invented
samples. A partial block at shutdown is discarded. No permanent PCM; only
compact local feature summaries. The 128 MiB spool cap and warehouse storage
guard pause acquisition rather than erase evidence. Exact-key import is
idempotent. Equal feature values at distinct times are not duplicates.
Do not remove source summaries solely because imported: clock metadata is
not fully represented in the DB. Stop and disable the microphone task to
end the trial, independently of the import marker.

### Interruption receipts

The continuous collector appends a bounded local `interruptions.jsonl`
record after an observed stream failure or storage pause. UTC observation
time, last committed sample end, categorical reason and (when available)
numeric HRESULT are recorded. This is not the physical onset of a gap;
an incomplete block may already have been discarded. Status remains a
latest-state snapshot. No raw exception text is retained in the journal.
The journal is capped at 2 MiB; receipt failure is indicated in the
interruption status and does not stop the existing diagnostic trial.
A missing receipt is not proof of uninterrupted recording (process kill,
sleep, journal cap or disk failure may prevent writing). Do not erase
or replace historical gaps based on these records. The optional warehouse
import is unchanged; this journal is a local sidecar.

### Low-frequency spectral candidates (schema 3)

The continuous collector adds up to eight 15–999 Hz local spectral maxima
per complete second, using a one-second Hann window (1 Hz bin spacing), a
minimum bin power of 1e-14 and local prominence of at least 8 dB. These are
candidate lines, not RPM estimates; mains hum, speech, structural resonances
and harmonic ambiguity are possible. No signal is represented by an empty
low-peak list, not by zero RPM. The first three `tones` triples and all five
band levels retain schema 2 semantics; additional triples are the low peaks
in descending level order. Schema 2/3 share the same bounded spool directory;
a timestamp cannot be reimported with a different version/content. Existing
schema 1/2 records are unchanged. Importer must be updated before collector;
rollback preserves schema 3 files for later ingestion. No extra microphone,
raw waveform, full spectrum or separate database writer. The prior expiry,
endpoint, contention and storage boundaries are unchanged.
