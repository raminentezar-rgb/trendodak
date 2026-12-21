import base64
import json
import os
import re
import subprocess
import time
import urllib.request
import requests

# Per-model 429 cooldown cache (monotonic epoch seconds) so exhausted free-tier TTS models
# are skipped in 0ms and we immediately rotate to the next model with remaining daily quota!
_GEMINI_TTS_COOLDOWN_UNTIL: dict[str, float] = {}


# Matches ugly legacy auto-prefixed headlines like:
#   "Erdoğan Dan Kabine Gündemde: Başkan Erdoğan'dan muhalefete sert sözler"
#   "Kocaeli Nde Eğitime Gündemde: Kocaeli'nde eğitime kar molası"
#   "Sabah Başlıyor İstanbul Gündemde: Bu sabah başlıyor. İstanbul'un 14 ilçesinde..."
# and keeps the clean native Turkish agency headline!
GARBLED_GUNDEMDE_PREFIX_RE = re.compile(
    r"^[^:]{3,75}\s+Gündemde\s*:\s*(.{18,})$",
    re.IGNORECASE,
)


def clean_editorial_turkish_headline(title: str) -> str:
    """
    Removes redundant/garbled '<keyword> Gündemde: ' prefixes from Turkish news headlines
    so titles, thumbnails, and anchor voiceovers sound like authentic Turkish journalism.
    """
    if not title:
        return ""
    s = re.sub(r"\s+", " ", title).strip()
    m = GARBLED_GUNDEMDE_PREFIX_RE.match(s)
    if m:
        inner = m.group(1).strip()
        if len(inner) >= 18:
            s = inner
    # Remove leading redundant "Son Dakika:" repetitions like "Son dakika... Son dakika:"
    s = re.sub(r"^(?:Son\s+dakika\s*[.!:,-]*\s*){2,}", "Son Dakika: ", s, flags=re.IGNORECASE)
    return s.strip()


# Broadcast Turkish TTS pronunciation dictionary (word-boundary & suffix aware)
_TR_SPEECH_REPLACEMENTS = [
    # Sports club abbreviations
    (r"\bGS\s*[-–/]\s*([A-ZÇĞİÖŞÜa-zçğıöşü]+)", r"Galatasaray \1"),
    (r"\bFB\s*[-–/]\s*([A-ZÇĞİÖŞÜa-zçğıöşü]+)", r"Fenerbahçe \1"),
    (r"\bBJK\s*[-–/]\s*([A-ZÇĞİÖŞÜa-zçğıöşü]+)", r"Beşiktaş \1"),
    (r"\bTS\s*[-–/]\s*([A-ZÇĞİÖŞÜa-zçğıöşü]+)", r"Trabzonspor \1"),
    (r"\bGS\b", "Galatasaray"),
    (r"\bFB\b", "Fenerbahçe"),
    (r"\bBJK\b", "Beşiktaş"),
    # Political & Institutional Turkish acronyms (read naturally like TRT / NTV TV anchors!)
    (r"\bAKP['’]ye\b", "AK Parti'ye"),
    (r"\bAKP['’]yi\b", "AK Parti'yi"),
    (r"\bAKP['’]de\b", "AK Parti'de"),
    (r"\bAKP['’]den\b", "AK Parti'den"),
    (r"\bAKP['’]li\b", "AK Partili"),
    (r"\bAKP['’]nin\b", "AK Parti'nin"),
    (r"\bAKP\b", "AK Parti"),
    (r"\bİBB['’]", "İstanbul Büyükşehir Belediyesi'"),
    (r"\bİBB\b", "İstanbul Büyükşehir Belediyesi"),
    (r"\bTBMM['’]", "Meclis'"),
    (r"\bTBMM\b", "Türkiye Büyük Millet Meclisi"),
    (r"\bTÜİK\b", "Tüik"),
    (r"\bAKOM\b", "Akom"),
    (r"\bAFAD\b", "Afad"),
    (r"\bBEDAŞ\b", "Bedaş"),
    (r"\bÖSYM\b", "Ösym"),
    (r"\bİŞKUR\b", "İşkur"),
    (r"\bMEB\b", "Milli Eğitim Bakanlığı"),
    (r"\bSGK\b", "S G K"),
    (r"\bSSK\b", "S S K"),
    (r"\bGSS\b", "Genel Sağlık Sigortası"),
    (r"\bTOKİ\b", "Toki"),
    (r"\bTCMB\b", "Merkez Bankası"),
    (r"\bBIST\b", "Borsa İstanbul"),
    (r"\bİETT\b", "İ E T T"),
    (r"\bABD['’]li\b", "Amerikalı"),
    (r"\bABD['’]", "Amerika Birleşik Devletleri'"),
    (r"\bABD\b", "Amerika Birleşik Devletleri"),
    (r"\bBM\b", "Birleşmiş Milletler"),
    (r"\bAB\b", "Avrupa Birliği"),
    (r"\bNATO\b", "Nato"),
    (r"\bUNESCO\b", "Yunesko"),
    (r"\bUEFA\b", "Uefa"),
    (r"\bFIFA\b", "Fifa"),
    (r"\bNBA\b", "En Bi Ey"),
    # Tech / Media / Defense pronunciation fixes
    (r"\bbeIN\s+Sports\b", "Bein Sports"),
    (r"\bWhatsApp\b", "Vatsap"),
    (r"\bYouTube\b", "Yutub"),
    (r"\biPhone\b", "Ayfon"),
    (r"\bOpenAI\b", "Open Ey Ay"),
    (r"\bChatGPT\b", "Çet Ci Pi Ti"),
    (r"\bF-35\b", "Ef 35"),
    (r"\bF-16\b", "Ef 16"),
    (r"\bS-400\b", "Es 400"),
    (r"\bWSJ\b", "Wall Street Journal"),
    (r"\bTrendOdak\.com\b", "Trend Odak nokta kom"),
    (r"\bTRENDODAK\.COM\b", "Trend Odak nokta kom"),
    (r"\bTrendOdak\b", "Trend Odak"),
    # Turkish currency, percentages & trend counters
    (r"\+%\s*(\d+)", r"yüzde \1"),
    (r"%\s*(\d+)", r"yüzde \1"),
    (r"\b(\d+)\s*TL\b", r"\1 Türk lirası"),
    (r"\bTL\b", "Türk lirası"),
    (r"\b(\d+)\s*B\+", r"\1 binden fazla"),
    (r"\b(\d+)\s*M\+", r"\1 milyondan fazla"),
    (r"\bvs\.?\b", "karşısında"),
]


def normalize_turkish_for_speech(text: str) -> str:
    """
    Prepares Turkish news copy for crystal-clear, natural native Turkish TV news anchor speech:
    - Strips broken '<kw> Gündemde:' prefixes
    - Expands acronyms, sports abbreviations, currency & percentages to spoken Istanbul Turkish
    - Normalizes punctuation pauses for fluid rhythm
    """
    if not text:
        return ""
    s = clean_editorial_turkish_headline(text)
    # Remove raw hashtags & editorial bullets before speaking
    s = re.sub(r"#([A-Za-zÇĞİÖŞÜçğıöşü0-9_]+)", r"\1", s)
    s = s.replace("•", ", ").replace("|", ", ").replace("—", ", ").replace("–", ", ")
    s = s.replace("...", ". ").replace("…", ". ")
    # Convert ALL-CAPS headline words (> 4 chars, excluding acronyms) to sentence-friendly case
    # so Turkish TTS applies natural Turkish stress instead of spelling out uppercase words!
    def _soften_allcaps(match):
        word = match.group(0)
        if word in {"TÜİK", "TBMM", "AKOM", "AFAD", "BEDAŞ", "ÖSYM", "İŞKUR", "BIST", "İETT", "NATO", "UEFA", "FIFA", "TOKİ", "UNESCO"}:
            return word
        return word[0] + word[1:].replace("İ", "i").replace("I", "ı").lower()

    s = re.sub(r"\b[A-ZÇĞİÖŞÜ]{5,}\b", _soften_allcaps, s)

    for pattern, repl in _TR_SPEECH_REPLACEMENTS:
        s = re.sub(pattern, repl, s, flags=re.IGNORECASE if pattern.startswith(r"\bbeIN") or "TrendOdak" in pattern else 0)

    s = re.sub(r"\s*,\s*,+", ", ", s)
    s = re.sub(r"\s{2,}", " ", s).strip()
    return s


def _parse_gemini_retry_cooldown(err_text: str) -> float:
    """Returns cooldown duration (seconds) from a Gemini 429 error payload."""
    low = (err_text or "").lower()
    if "per day" in low or "rpd" in low:
        m_h = re.search(r"retry in\s+(\d+)h", low)
        m_m = re.search(r"(\d+)m", low)
        secs = 0
        if m_h:
            secs += int(m_h.group(1)) * 3600
        if m_m:
            secs += int(m_m.group(1)) * 60
        if secs > 0:
            # Cap at 45 min so we naturally re-check soon after midnight PT reset
            return float(min(max(secs, 300), 2700))
        return 1800.0
    # Per-minute (RPM) rate limit -> brief 65s pause on this model
    return 65.0


def compute_pause_synced_durations(
    audio_path: str,
    segment_texts: list[str],
    total_dur: float,
    ffmpeg_bin: str = "ffmpeg",
    min_seg_dur: float = 2.6,
) -> list[float]:
    """
    Divides `total_dur` (seconds of a single continuous narration MP3) across `len(segment_texts)`
    visual scenes by snapping proportional character-length boundaries to the nearest natural
    inter-sentence pause detected via FFmpeg `silencedetect`.
    """
    n = len(segment_texts)
    if n <= 1:
        return [max(min_seg_dur, float(total_dur))]

    weights = [max(20, len(re.sub(r"\s+", " ", (t or "").strip()))) for t in segment_texts]
    total_w = float(sum(weights))
    # Proportional ideal cut timestamps
    ideal_cuts = []
    acc = 0.0
    for w in weights[:-1]:
        acc += w
        ideal_cuts.append((acc / total_w) * total_dur)

    # Detect natural speech pauses (midpoints of silences >= 0.18s)
    pause_midpoints: list[float] = []
    try:
        proc = subprocess.run(
            [
                ffmpeg_bin,
                "-i",
                str(audio_path),
                "-af",
                "silencedetect=noise=-30dB:d=0.18",
                "-f",
                "null",
                "-",
            ],
            capture_output=True,
            text=True,
            timeout=15,
        )
        for end_s, dur_s in re.findall(r"silence_end:\s*([\d.]+)\s*\|\s*silence_duration:\s*([\d.]+)", proc.stderr or ""):
            try:
                end_f = float(end_s)
                dur_f = float(dur_s)
                mid_f = max(0.0, end_f - dur_f * 0.45)
                if 0.8 < mid_f < total_dur - 0.8:
                    pause_midpoints.append(mid_f)
            except Exception:
                pass
    except Exception:
        pass

    # Snap each boundary to the closest natural pause within ±2.2s while preserving min_seg_dur
    cuts: list[float] = []
    prev = 0.0
    for idx, ideal in enumerate(ideal_cuts):
        remaining_after = (n - 1 - idx) * min_seg_dur
        lo = prev + min_seg_dur
        hi = max(lo, total_dur - remaining_after)
        target = min(max(ideal, lo), hi)

        best_p = None
        best_dist = 2.2
        for pm in pause_midpoints:
            if lo <= pm <= hi:
                d = abs(pm - target)
                if d < best_dist:
                    best_dist = d
                    best_p = pm
        chosen = best_p if best_p is not None else target
        cuts.append(chosen)
        prev = chosen

    durations: list[float] = []
    last_t = 0.0
    for c in cuts:
        durations.append(max(0.5, c - last_t))
        last_t = c
    durations.append(max(0.5, total_dur - last_t))
    return durations


def synthesize_gemini_native_turkish_tts(
    text: str,
    out_raw_audio: str,
    api_key: str,
    voice_name: str = "Orus",
    ffmpeg_bin: str = "ffmpeg",
) -> bool:
    """
    Synthesizes ultra-natural, human-indistinguishable Turkish TV anchor voiceover using
    Google Gemini Native TTS across all 4 free-tier TTS models (40 RPD combined!):
      1) `gemini-3.8-flash-lite-tts`  (10 RPD, ~2.1s)
      2) `gemini-3.8-flash-tts`       (10 RPD, ~4.5s)
      3) `gemini-3.1-flash-tts-preview` (10 RPD, ~3.8s)
      4) `gemini-2.5-flash-preview-tts` (10 RPD, ~14s)
    Supports BOTH `AQ.` and `AIza` Gemini API keys via `x-goog-api-key` header on
    `generativelanguage.googleapis.com` (with Vertex AI `aiplatform.googleapis.com` fallback).
    Caches per-model 429 cooldowns so exhausted models are rotated instantly with zero wasted calls.
    """
    key = (api_key or "").strip()
    if not key or len(key) < 20:
        return False

    clean_narration = (text or "").strip()
    if not clean_narration:
        return False

    out_path_str = str(out_raw_audio)
    headers = {"Content-Type": "application/json", "x-goog-api-key": key}

    # Priority order across all 4 independent Free Tier RPD buckets (= 40 requests/day!)
    endpoints = [
        ("https://generativelanguage.googleapis.com/v1beta/models/gemini-3.8-flash-lite-tts:generateContent", 50),
        ("https://generativelanguage.googleapis.com/v1beta/models/gemini-3.8-flash-tts:generateContent", 55),
        ("https://generativelanguage.googleapis.com/v1beta/models/gemini-3.1-flash-tts-preview:generateContent", 55),
        ("https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash-preview-tts:generateContent", 60),
    ]
    if key.startswith("AQ."):
        endpoints.append(
            ("https://aiplatform.googleapis.com/v1beta1/publishers/google/models/gemini-2.5-flash-preview-tts:generateContent", 45)
        )

    body = {
        "contents": [{"role": "user", "parts": [{"text": clean_narration}]}],
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {
                "voiceConfig": {
                    "prebuiltVoiceConfig": {
                        "voiceName": voice_name or "Orus",
                    }
                }
            },
        },
    }

    now_mono = time.monotonic()
    for url, req_timeout in endpoints:
        if _GEMINI_TTS_COOLDOWN_UNTIL.get(url, 0.0) > now_mono:
            continue
        try:
            resp = requests.post(url, headers=headers, json=body, timeout=req_timeout)
            if resp.status_code == 429:
                _GEMINI_TTS_COOLDOWN_UNTIL[url] = now_mono + _parse_gemini_retry_cooldown(resp.text)
                continue
            if resp.status_code == 403 and "aiplatform.googleapis.com" in url:
                _GEMINI_TTS_COOLDOWN_UNTIL[url] = now_mono + 3600.0
                continue
            if resp.status_code != 200:
                continue
            data = resp.json()
            candidates = data.get("candidates") or []
            if not candidates:
                continue
            parts = candidates[0].get("content", {}).get("parts") or []
            inline = None
            for p in parts:
                if isinstance(p, dict) and p.get("inlineData", {}).get("data"):
                    inline = p["inlineData"]
                    break
            if not inline:
                continue

            raw_bytes = base64.b64decode(inline["data"])
            if len(raw_bytes) < 2000:
                continue

            mime = (inline.get("mimeType") or "").lower()
            # Handle raw PCM ("audio/L16;codec=pcm;rate=24000") AND WAV ("audio/wav") cleanly -> MP3
            if "l16" in mime or "pcm" in mime or not mime:
                m_rate = re.search(r"rate=(\d+)", mime)
                sr = m_rate.group(1) if m_rate else "24000"
                pcm_tmp = out_path_str + ".pcm"
                with open(pcm_tmp, "wb") as pf:
                    pf.write(raw_bytes)
                try:
                    subprocess.run(
                        [
                            ffmpeg_bin,
                            "-y",
                            "-f", "s16le",
                            "-ar", sr,
                            "-ac", "1",
                            "-i", pcm_tmp,
                            "-c:a", "libmp3lame",
                            "-b:a", "192k",
                            out_path_str,
                        ],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=30,
                        check=True,
                    )
                finally:
                    if os.path.exists(pcm_tmp):
                        os.remove(pcm_tmp)
            elif "wav" in mime or raw_bytes[:4] == b"RIFF":
                wav_tmp = out_path_str + ".wav"
                with open(wav_tmp, "wb") as wf:
                    wf.write(raw_bytes)
                try:
                    subprocess.run(
                        [
                            ffmpeg_bin,
                            "-y",
                            "-i", wav_tmp,
                            "-c:a", "libmp3lame",
                            "-b:a", "192k",
                            out_path_str,
                        ],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=30,
                        check=True,
                    )
                finally:
                    if os.path.exists(wav_tmp):
                        os.remove(wav_tmp)
            else:
                with open(out_path_str, "wb") as af:
                    af.write(raw_bytes)

            if os.path.exists(out_path_str) and os.path.getsize(out_path_str) > 1000:
                return True
        except Exception:
            continue

    return False


def synthesize_elevenlabs_turkish_tts(
    text: str,
    out_raw_audio: str,
    api_key: str,
    voice_id: str = "pNInz6obpgDQGcFmaJgB",
) -> bool:
    """
    Synthesizes studio-grade human Turkish anchor speech via ElevenLabs Multilingual v2 API.
    """
    key = (api_key or "").strip()
    vid = (voice_id or "pNInz6obpgDQGcFmaJgB").strip()
    if not key or len(key) < 16:
        return False
    try:
        url = f"https://api.elevenlabs.io/v1/text-to-speech/{vid}"
        resp = requests.post(
            url,
            headers={
                "xi-api-key": key,
                "Content-Type": "application/json",
                "Accept": "audio/mpeg",
            },
            json={
                "text": text,
                "model_id": "eleven_multilingual_v2",
                "voice_settings": {
                    "stability": 0.50,
                    "similarity_boost": 0.78,
                    "style": 0.28,
                    "use_speaker_boost": True,
                },
            },
            timeout=25,
        )
        if resp.status_code == 200 and len(resp.content) > 1500:
            with open(out_raw_audio, "wb") as f:
                f.write(resp.content)
            return True
    except Exception:
        pass
    return False


_TURKISH_VOWELS_RE = re.compile(r"[aeıioöuüAEIİOÖUÜ]")


def _format_ass_ts(sec: float) -> str:
    """Formats seconds into ASS timestamp `H:MM:SS.cc`."""
    s = max(0.0, float(sec))
    h = int(s // 3600)
    m = int((s % 3600) // 60)
    rem = s % 60
    return f"{h}:{m:02d}:{rem:05.2f}"


def _escape_ass_word(word: str) -> str:
    return (word or "").replace("\\", "").replace("{", "(").replace("}", ")").strip()


def _turkish_word_speech_weight(word: str) -> float:
    """Estimates relative spoken duration of a Turkish word using phonetic syllable count + punctuation breath."""
    w = (word or "").strip()
    if not w:
        return 0.5
    syllables = len(_TURKISH_VOWELS_RE.findall(w))
    digits = sum(1 for ch in w if ch.isdigit())
    weight = max(1.0, float(syllables) + digits * 1.15)
    if w.endswith((".", "!", "?")):
        weight += 2.0
    elif w.endswith((",", ";", ":")):
        weight += 1.0
    return weight


def generate_karaoke_ass_subtitles(
    scenes: list[dict],
    scene_windows: list[tuple[float, float]],
    out_ass_path: str,
    play_res_x: int = 1080,
    play_res_y: int = 1920,
    center_y: int = 1325,
    highlight_bgr: str = "24BFFB",
) -> str:
    """
    Generates a broadcast-grade ASS subtitle file with dynamic word-by-word karaoke highlighting
    (Hormozi / TV Breaking Shorts style) synchronized to the anchor's exact Turkish narration windows:
      - Groups spoken words into punchy 3-4 word chunks (1-2 centered lines, huge 58px bold mobile typography)
      - Highlights each active spoken word in glowing Broadcast Gold (`highlight_bgr`) with subtle pop (`108%` scale)
      - Uses UTF-8 with BOM (`utf-8-sig`) so Windows/Linux FFmpeg `libass` renders all Turkish letters cleanly!
    """
    header = (
        "[Script Info]\n"
        "Title: TrendOdak Karaoke Captions\n"
        "ScriptType: v4.00+\n"
        "WrapStyle: 2\n"
        "ScaledBorderAndShadow: yes\n"
        f"PlayResX: {play_res_x}\n"
        f"PlayResY: {play_res_y}\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
        "Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"Style: Karaoke,Arial,66,&H00FFFFFF,&H00{highlight_bgr},&H000A0F1C,&H96000000,"
        "-1,0,0,0,100,100,0.5,0,1,5.0,3.0,5,86,86,20,162\n\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )

    dialogues: list[str] = []
    pos_x = play_res_x // 2

    for scene, (win_start, win_end) in zip(scenes, scene_windows):
        span = max(0.3, float(win_end) - float(win_start))
        raw_text = (scene.get("narration") or scene.get("display_text") or "").strip()
        # Attach stray space-before-punctuation (e.g. "sürükleniyor , Ergin" -> "sürükleniyor, Ergin")
        raw_text = re.sub(r"\s+([,.;:!?])", r"\1", raw_text)
        words = [_escape_ass_word(w) for w in re.split(r"\s+", raw_text) if _escape_ass_word(w)]
        if not words:
            continue

        # Compute per-word start/end timestamps weighted by Turkish syllable count & punctuation pauses
        weights = [_turkish_word_speech_weight(w) for w in words]
        total_w = sum(weights) or 1.0
        word_spans: list[tuple[str, float, float]] = []
        cursor = float(win_start)
        for idx_w, (w, wt) in enumerate(zip(words, weights)):
            w_dur = (wt / total_w) * span
            w_end = float(win_end) if idx_w == len(words) - 1 else min(float(win_end), cursor + w_dur)
            word_spans.append((w, cursor, max(cursor + 0.05, w_end)))
            cursor = w_end

        # Group words into punchy 3-4 word display chunks (flush at sentence punctuation or ~28 chars)
        chunks: list[list[tuple[str, float, float]]] = []
        cur_chunk: list[tuple[str, float, float]] = []
        cur_len = 0
        for item in word_spans:
            w_txt = item[0]
            would_exceed = cur_chunk and (len(cur_chunk) >= 4 or (cur_len + len(w_txt) + 1 > 29 and len(cur_chunk) >= 2))
            if would_exceed:
                chunks.append(cur_chunk)
                cur_chunk = []
                cur_len = 0
            cur_chunk.append(item)
            cur_len += len(w_txt) + 1
            if w_txt.endswith((".", "!", "?")) and len(cur_chunk) >= 2:
                chunks.append(cur_chunk)
                cur_chunk = []
                cur_len = 0
        if cur_chunk:
            # Merge single orphan trailing word into previous chunk if compact
            if chunks and len(cur_chunk) == 1 and len(chunks[-1]) <= 3:
                chunks[-1].extend(cur_chunk)
            else:
                chunks.append(cur_chunk)

        # Emit one crisp zero-flicker ASS Dialogue line per active word in each chunk!
        for ch in chunks:
            ch_words = [x[0] for x in ch]
            total_ch_chars = sum(len(cw) for cw in ch_words) + max(0, len(ch_words) - 1)
            # Split into 2 balanced lines if chunk > 17 chars and >= 3 words
            break_after = -1
            if total_ch_chars > 17 and len(ch_words) >= 3:
                break_after = (len(ch_words) // 2) - 1

            for active_i, (_, t_s, t_e) in enumerate(ch):
                rendered_tokens = []
                for j, cw in enumerate(ch_words):
                    if j == active_i:
                        tok = f"{{\\c&H00{highlight_bgr}&\\fscx108\\fscy108}}{cw}{{\\r}}"
                    else:
                        tok = cw
                    rendered_tokens.append(tok)
                    if j == break_after:
                        rendered_tokens.append("\\N")
                    elif j < len(ch_words) - 1:
                        rendered_tokens.append(" ")
                line_body = "".join(rendered_tokens)
                dialogues.append(
                    f"Dialogue: 0,{_format_ass_ts(t_s)},{_format_ass_ts(t_e)},Karaoke,,0,0,0,,"
                    f"{{\\an5\\pos({pos_x},{center_y})}}{line_body}\n"
                )

    with open(str(out_ass_path), "w", encoding="utf-8-sig") as f:
        f.write(header)
        f.writelines(dialogues)
    return str(out_ass_path)
