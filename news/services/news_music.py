from pathlib import Path
import subprocess
import numpy as np
from scipy.signal import butter, filtfilt
from django.conf import settings


def _lowpass(sig: np.ndarray, cutoff_hz: float, sr: int = 44100, order: int = 4) -> np.ndarray:
    nyq = 0.5 * sr
    b, a = butter(order, min(0.95, cutoff_hz / nyq), btype="low")
    return filtfilt(b, a, sig)


def _highpass(sig: np.ndarray, cutoff_hz: float, sr: int = 44100, order: int = 3) -> np.ndarray:
    nyq = 0.5 * sr
    b, a = butter(order, max(0.002, cutoff_hz / nyq), btype="high")
    return filtfilt(b, a, sig)


def _bandpass(sig: np.ndarray, low_hz: float, high_hz: float, sr: int = 44100, order: int = 3) -> np.ndarray:
    nyq = 0.5 * sr
    b, a = butter(order, [max(0.002, low_hz / nyq), min(0.95, high_hz / nyq)], btype="band")
    return filtfilt(b, a, sig)


def _add_at(buf_l: np.ndarray, buf_r: np.ndarray, sample: np.ndarray, start_idx: int, gain_l: float, gain_r: float):
    end_idx = min(len(buf_l), start_idx + len(sample))
    if start_idx >= len(buf_l) or end_idx <= start_idx:
        return
    n = end_idx - start_idx
    buf_l[start_idx:end_idx] += sample[:n] * gain_l
    buf_r[start_idx:end_idx] += sample[:n] * gain_r


def _synth_kick(sr: int = 44100) -> np.ndarray:
    dur = 0.28
    t = np.linspace(0, dur, int(sr * dur), endpoint=False)
    freq = 145.0 * np.exp(-t * 28.0) + 46.0
    phase = 2.0 * np.pi * np.cumsum(freq) / sr
    env = np.exp(-t * 14.0)
    click = np.exp(-t * 160.0) * np.sin(2.0 * np.pi * 1100.0 * t) * 0.25
    return np.tanh((np.sin(phase) * env + click) * 1.4)


def _synth_snare_rim(sr: int = 44100, rng=None) -> np.ndarray:
    dur = 0.16
    t = np.linspace(0, dur, int(sr * dur), endpoint=False)
    noise = rng.standard_normal(len(t))
    snare_noise = _bandpass(noise, 1400, 7500, sr) * np.exp(-t * 26.0)
    body = np.sin(2.0 * np.pi * 195.0 * t * np.exp(-t * 6.0)) * np.exp(-t * 32.0) * 0.65
    return (snare_noise * 0.55 + body) * 0.9


def _synth_news_tick(sr: int = 44100, accent: bool = False, rng=None) -> np.ndarray:
    dur = 0.045 if not accent else 0.075
    t = np.linspace(0, dur, int(sr * dur), endpoint=False)
    noise = rng.standard_normal(len(t))
    hat = _highpass(noise, 6800, sr) * np.exp(-t * (55.0 if accent else 90.0))
    tick_tone = np.sin(2.0 * np.pi * (2400.0 if accent else 1900.0) * t) * np.exp(-t * 110.0) * 0.25
    return (hat * (0.42 if accent else 0.20)) + tick_tone


def _synth_pluck(freq: float, dur: float = 0.22, sr: int = 44100) -> np.ndarray:
    t = np.linspace(0, dur, int(sr * dur), endpoint=False)
    # Warm harmonic marimba / news synth pluck
    wave = (
        0.55 * np.sin(2.0 * np.pi * freq * t)
        + 0.28 * np.sin(2.0 * np.pi * freq * 2.0 * t) * np.exp(-t * 18.0)
        + 0.14 * np.sin(2.0 * np.pi * freq * 3.0 * t) * np.exp(-t * 28.0)
        + 0.06 * np.sin(2.0 * np.pi * freq * 4.0 * t) * np.exp(-t * 36.0)
    )
    attack = np.minimum(1.0, t / 0.004)
    decay = np.exp(-t * 13.0)
    return wave * attack * decay


def _synth_news_chime(freq: float, dur: float = 0.85, sr: int = 44100) -> np.ndarray:
    t = np.linspace(0, dur, int(sr * dur), endpoint=False)
    bell = (
        0.60 * np.sin(2.0 * np.pi * freq * t)
        + 0.25 * np.sin(2.0 * np.pi * freq * 2.0 * t) * np.exp(-t * 4.5)
        + 0.12 * np.sin(2.0 * np.pi * freq * 3.01 * t) * np.exp(-t * 8.0)
    )
    attack = np.minimum(1.0, t / 0.008)
    decay = np.exp(-t * 3.8)
    return bell * attack * decay


def _synth_bass_note(freq: float, dur: float, sr: int = 44100) -> np.ndarray:
    t = np.linspace(0, dur, int(sr * dur), endpoint=False)
    # Rich analog sawtooth + sub-sine bass, low-pass filtered
    saw = 2.0 * ((t * freq) % 1.0) - 1.0
    sub = np.sin(2.0 * np.pi * freq * t)
    raw = _lowpass(saw * 0.45 + sub * 0.65, 360.0, sr)
    attack = np.minimum(1.0, t / 0.012)
    release = np.exp(-np.maximum(0.0, t - (dur - 0.05)) * 30.0)
    env = np.exp(-t * 2.4) * 0.7 + 0.3
    return raw * attack * release * env


def _synth_string_pad(freqs: list[float], dur: float, sr: int = 44100) -> tuple[np.ndarray, np.ndarray]:
    t = np.linspace(0, dur, int(sr * dur), endpoint=False)
    left = np.zeros_like(t)
    right = np.zeros_like(t)
    for f in freqs:
        left += np.sin(2.0 * np.pi * (f * 0.998) * t) + 0.3 * np.sin(2.0 * np.pi * (f * 2.001) * t)
        right += np.sin(2.0 * np.pi * (f * 1.002) * t) + 0.3 * np.sin(2.0 * np.pi * (f * 1.999) * t)
    left /= max(1, len(freqs))
    right /= max(1, len(freqs))
    fade_in = np.minimum(1.0, t / 0.35)
    fade_out = np.minimum(1.0, (dur - t) / 0.35)
    env = fade_in * fade_out
    return _lowpass(left * env, 1400.0, sr), _lowpass(right * env, 1400.0, sr)


def ensure_broadcast_news_music(ffmpeg_bin: str, theme: str = "breaking") -> str:
    """
    Composes and masters a 64-second stereo broadcast-quality TV Newsroom music track
    (124 BPM urgent news ticker pulse, punchy kick/snare groove, warm synth bass,
    newsroom arpeggio plucks, cinematic string pads, and Breaking News intro chime)
    and caches it at MEDIA_ROOT/audio/trendodak_news_theme_<theme>.mp3.
    """
    audio_dir = Path(settings.MEDIA_ROOT) / "audio"
    audio_dir.mkdir(parents=True, exist_ok=True)
    mp3_path = audio_dir / f"trendodak_news_theme_{theme}_v2.mp3"
    if mp3_path.exists() and mp3_path.stat().st_size > 100_000:
        return str(mp3_path)

    sr = 44100
    duration_sec = 64.0
    n_samples = int(sr * duration_sec)
    buf_l = np.zeros(n_samples, dtype=np.float64)
    buf_r = np.zeros(n_samples, dtype=np.float64)
    rng = np.random.default_rng(20261203)

    # Musical Parameters: Energetic TV Newsroom in D Minor (Dm - Bb - F - C)
    bpm = 124.0 if theme == "breaking" else (128.0 if theme == "sport" else 118.0)
    beat_sec = 60.0 / bpm
    step16_sec = beat_sec / 4.0
    bar_sec = beat_sec * 4.0

    # Chord progression frequencies (Bass root, Pad chord, Arpeggio notes)
    progression = [
        # Dm (D2, D3-F3-A3, Arp D4-F4-A4-D5)
        (73.42, [146.83, 174.61, 220.00], [293.66, 349.23, 440.00, 587.33]),
        # Bb (Bb1, Bb2-D3-F3, Arp Bb3-D4-F4-Bb4)
        (58.27, [116.54, 146.83, 174.61], [233.08, 293.66, 349.23, 466.16]),
        # F (F2, F3-A3-C4, Arp F4-A4-C5-F5)
        (87.31, [174.61, 220.00, 261.63], [349.23, 440.00, 523.25, 698.46]),
        # C (C2, C3-E3-G3, Arp C4-E4-G4-C5)
        (65.41, [130.81, 164.81, 196.00], [261.63, 329.63, 392.00, 523.25]),
    ]

    kick = _synth_kick(sr)
    snare = _synth_snare_rim(sr, rng=rng)
    tick_acc = _synth_news_tick(sr, accent=True, rng=rng)
    tick_soft = _synth_news_tick(sr, accent=False, rng=rng)

    # 1. Breaking News Opening Broadcast Stinger & Chime (0.0s - 1.6s)
    stinger_notes = [(0.00, 587.33), (0.14, 880.00), (0.28, 698.46), (0.44, 1174.66)]
    for t_off, freq in stinger_notes:
        ch = _synth_news_chime(freq, 0.95, sr)
        _add_at(buf_l, buf_r, ch, int(t_off * sr), 0.30, 0.28)

    # Cinematic low boom at 0.0s
    t_boom = np.linspace(0, 1.4, int(sr * 1.4), endpoint=False)
    boom = np.sin(2.0 * np.pi * (82.0 * np.exp(-t_boom * 2.5) + 38.0) * t_boom) * np.exp(-t_boom * 2.8)
    _add_at(buf_l, buf_r, boom, 0, 0.55, 0.55)

    # 2. Main Multi-Bar Newsroom Groove Loop
    total_bars = int(duration_sec / bar_sec) + 1
    arp_pattern = [0, 2, 1, 2, 3, 2, 1, 0, 0, 2, 1, 3, 2, 1, 2, 0]

    for bar_idx in range(total_bars):
        bar_start_sec = bar_idx * bar_sec
        if bar_start_sec >= duration_sec:
            break
        bass_freq, pad_freqs, arp_freqs = progression[bar_idx % len(progression)]

        # Warm Stereo Broadcast String Pad per bar
        pad_l, pad_r = _synth_string_pad(pad_freqs, bar_sec + 0.15, sr)
        st_bar = int(bar_start_sec * sr)
        _add_at(buf_l, buf_r, pad_l, st_bar, 0.14, 0.03)
        _add_at(buf_l, buf_r, pad_r, st_bar, 0.03, 0.14)

        # 16th-note grid per bar
        for step in range(16):
            step_t = bar_start_sec + step * step16_sec
            if step_t >= duration_sec:
                break
            idx = int(step_t * sr)

            # Iconic TV News Ticker 16th-note pulse (panned gently L/R for studio width)
            is_accent = step % 4 == 0
            tick_sig = tick_acc if is_accent else tick_soft
            pan_l = 0.65 if step % 2 == 0 else 0.35
            pan_r = 1.0 - pan_l
            _add_at(buf_l, buf_r, tick_sig, idx, 0.24 * pan_l, 0.24 * pan_r)

            # Punchy Kick pattern (beats 1, 2.75, 3, 4.5 for urgent energy)
            if step in (0, 6, 8, 14):
                k_gain = 0.44 if step in (0, 8) else 0.28
                _add_at(buf_l, buf_r, kick, idx, k_gain, k_gain)

            # Tight Studio Snare/Rim on beats 2 & 4
            if step in (4, 12):
                _add_at(buf_l, buf_r, snare, idx, 0.26, 0.26)

            # Driving Bassline on 8th-note groove
            if step in (0, 3, 6, 8, 11, 14):
                b_dur = step16_sec * 2.6
                b_note = _synth_bass_note(bass_freq * (2.0 if step == 14 else 1.0), b_dur, sr)
                _add_at(buf_l, buf_r, b_note, idx, 0.30, 0.30)

            # Crisp Newsroom Arpeggio Pluck (subtle & energetic)
            if step in (0, 2, 4, 6, 8, 10, 12, 14):
                note_f = arp_freqs[arp_pattern[step]]
                plk = _synth_pluck(note_f, step16_sec * 1.9, sr)
                p_l = 0.20 if (step // 2) % 2 == 0 else 0.11
                p_r = 0.11 if (step // 2) % 2 == 0 else 0.20
                _add_at(buf_l, buf_r, plk, idx, p_l, p_r)

    # Master Limiting & Speech-Friendly Mid-Carve Normalization
    stereo = np.stack([buf_l, buf_r], axis=1)
    peak = np.max(np.abs(stereo)) or 1.0
    stereo = np.tanh((stereo / peak) * 1.15) * 0.88
    pcm16 = (stereo * 32767.0).astype(np.int16)

    wav_tmp = audio_dir / f"trendodak_news_theme_{theme}_v2.wav"
    import wave
    with wave.open(str(wav_tmp), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm16.tobytes())

    # Convert WAV -> high-quality MP3 with slight voice-pocket EQ cut around 1.8kHz so voiceover cuts through effortlessly
    subprocess.run(
        [
            ffmpeg_bin,
            "-y",
            "-i",
            str(wav_tmp),
            "-af",
            "equalizer=f=1800:t=q:w=1.2:g=-3.5,loudnorm=I=-16:TP=-1.5",
            "-c:a",
            "libmp3lame",
            "-b:a",
            "192k",
            str(mp3_path),
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=25,
        check=True,
    )
    if wav_tmp.exists():
        wav_tmp.unlink()

    return str(mp3_path)
