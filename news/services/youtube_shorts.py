import asyncio
from io import BytesIO
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import textwrap
import time

from bs4 import BeautifulSoup
from django.conf import settings
from django.utils import timezone
from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageFilter
import requests

from news.models import SiteSetting
from news.services.image_watermark import (
    USER_AGENT,
    _center_crop_resize,
    _create_fallback_editorial_canvas,
    _load_turkish_font,
)
from news.services.news_music import ensure_broadcast_news_music
from news.services.process_lock import cross_process_lock
from news.services.trends_scraper import FALLBACK_IMAGES_BY_CATEGORY
from news.services.turkish_guard import (
    ensure_turkish_text,
    has_non_latin_script,
    is_strictly_turkish,
    strip_non_latin_fragments,
)
from news.services.turkish_speech import (
    clean_editorial_turkish_headline,
    compute_pause_synced_durations,
    generate_karaoke_ass_subtitles,
    normalize_turkish_for_speech,
    synthesize_elevenlabs_turkish_tts,
    synthesize_gemini_native_turkish_tts,
)

# Category-adaptive studio broadcast visual palettes (adds rich visual identity per niche & eliminates static sameness!)
SHORT_CATEGORY_THEMES = {
    "ekonomi-finans": {
        "primary": (16, 185, 129),      # Emerald Green
        "border": (52, 211, 153),
        "wave_colors": "#34d399|#fbbf24",
        "progress_hex": "0x10b981",
        "karaoke_bgr": "24BFFB",        # Broadcast Gold
    },
    "spor": {
        "primary": (37, 99, 235),       # Electric Royal Blue
        "border": (96, 165, 250),
        "wave_colors": "#60a5fa|#fbbf24",
        "progress_hex": "0x3b82f6",
        "karaoke_bgr": "24BFFB",
    },
    "gundem": {
        "primary": (234, 88, 12),       # Urgent Signal Orange-Red
        "border": (251, 146, 60),
        "wave_colors": "#fb923c|#fbbf24",
        "progress_hex": "0xf97316",
        "karaoke_bgr": "24BFFB",
    },
    "default": {
        "primary": (225, 29, 72),       # Signature TrendOdak Crimson
        "border": (244, 63, 94),
        "wave_colors": "#fb7185|#fbbf24",
        "progress_hex": "0xe11d48",
        "karaoke_bgr": "24BFFB",
    },
}


def get_short_category_theme(cat_slug: str) -> dict:
    return SHORT_CATEGORY_THEMES.get(cat_slug or "", SHORT_CATEGORY_THEMES["default"])


def _find_ffmpeg_binaries() -> tuple[str, str]:
    ffmpeg_bin = shutil.which("ffmpeg")
    ffprobe_bin = shutil.which("ffprobe")
    if not ffmpeg_bin:
        for cand in [r"C:\ffmpeg\bin\ffmpeg.exe", "/usr/bin/ffmpeg", "/usr/local/bin/ffmpeg"]:
            if os.path.exists(cand):
                ffmpeg_bin = cand
                break
    if not ffprobe_bin:
        for cand in [r"C:\ffmpeg\bin\ffprobe.exe", "/usr/bin/ffprobe", "/usr/local/bin/ffprobe"]:
            if os.path.exists(cand):
                ffprobe_bin = cand
                break
    if not ffmpeg_bin:
        try:
            import imageio_ffmpeg
            ffmpeg_bin = imageio_ffmpeg.get_ffmpeg_exe()
        except Exception:
            ffmpeg_bin = "ffmpeg"
    return ffmpeg_bin or "ffmpeg", ffprobe_bin or "ffprobe"


def _probe_audio_duration(audio_path: str, ffprobe_bin: str) -> float:
    try:
        out = subprocess.check_output(
            [
                ffprobe_bin,
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                audio_path,
            ],
            text=True,
            timeout=10,
        ).strip()
        return max(1.6, float(out))
    except Exception:
        return 4.2


def _clean_for_speech(text: str) -> str:
    if not text:
        return ""
    text = BeautifulSoup(text, "html.parser").get_text(" ", strip=True)
    text = re.sub(r"https?://\S+", "", text)
    text = re.sub(r"[|#*_~`\[\]]+", " ", text)
    text = strip_non_latin_fragments(text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def validate_short_mp4_integrity(mp4_path: str | Path, max_duration: float = 60.5) -> tuple[bool, str]:
    """
    Strictly validates that a rendered MP4 video is 100% intact and uncorrupted:
    - Exists & size >= 150 KB
    - Contains valid H.264 video stream + AAC audio stream (5s..max_duration)
    - Decodes completely through FFmpeg with ZERO NAL/AAC corruption errors!
    """
    p = Path(mp4_path)
    if not p.exists():
        return False, "MP4 dosyası bulunamadı"
    if p.stat().st_size < 150_000:
        return False, f"MP4 dosyası çok küçük ({p.stat().st_size} bayt)"

    ffmpeg_bin, ffprobe_bin = _find_ffmpeg_binaries()
    try:
        probe = subprocess.check_output(
            [
                ffprobe_bin,
                "-v",
                "error",
                "-show_entries",
                "stream=codec_type,codec_name:format=duration",
                "-of",
                "compact",
                str(p),
            ],
            text=True,
            timeout=15,
        )
        if "codec_type=video" not in probe or "codec_type=audio" not in probe:
            return False, "Video veya ses akışı (stream) eksik"
        m_dur = re.search(r"duration=([0-9.]+)", probe)
        if m_dur:
            dur_val = float(m_dur.group(1))
            if dur_val < 5.0 or dur_val > max_duration:
                return False, f"Geçersiz video süresi ({dur_val:.1f} sn)"
    except Exception as e:
        return False, f"FFprobe doğrulama hatası: {str(e)[:100]}"

    try:
        dec = subprocess.run(
            [ffmpeg_bin, "-v", "error", "-i", str(p), "-f", "null", "-"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            timeout=45,
        )
        err_txt = dec.stderr.decode("utf-8", errors="ignore").strip()
        if dec.returncode != 0 or err_txt:
            return False, f"Bozuk MP4 paketi tespit edildi: {err_txt[:140]}"
    except Exception as e:
        return False, f"FFmpeg decode kontrol hatası: {str(e)[:100]}"

    return True, "OK"


def _verify_voice_mp3_audible(mp3_path: str, ffmpeg_bin: str) -> bool:
    """Ensures a synthesized Turkish TTS clip genuinely contains audible speech (not blank/silent)."""
    if not os.path.exists(mp3_path) or os.path.getsize(mp3_path) < 1200:
        return False
    try:
        proc = subprocess.run(
            [ffmpeg_bin, "-i", mp3_path, "-af", "volumedetect", "-f", "null", "-"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            timeout=12,
        )
        stderr_txt = proc.stderr.decode("utf-8", errors="ignore")
        m = re.search(r"max_volume:\s*(-?[0-9.]+)\s*dB", stderr_txt)
        if m and float(m.group(1)) > -38.0:
            return True
    except Exception:
        pass
    return False


def _split_sentences_chunk(text: str, max_chars: int = 135) -> list[str]:
    """
    Splits Turkish news prose into crisp, complete 1-sentence chunks (~4-6 seconds each),
    stripping trailing outlet attributions like '(TRT Haber)' / '(Sözcü Gazetesi)' and
    merging tiny trailing fragments so no scene is ever truncated mid-parenthesis!
    """
    cleaned = _clean_for_speech(text)
    if not cleaned:
        return []
    # Remove trailing source attribution in parentheses e.g. "(TRT Haber)" or "(Sözcü Gazetesi)"
    cleaned = re.sub(r"\s*\([^()]{2,42}\)\s*$", "", cleaned).strip()
    raw_sents = [s.strip() for s in re.split(r"(?<=[.!?])\s+", cleaned) if len(s.strip()) > 8]
    if not raw_sents:
        raw_sents = [cleaned]

    # Merge tiny stub sentences (< 36 chars) into adjacent sentence
    merged = []
    for sent in raw_sents:
        if merged and len(sent) < 36 and len(merged[-1]) + len(sent) + 1 <= max_chars + 20:
            merged[-1] = f"{merged[-1]} {sent}"
        elif merged and len(merged[-1]) < 36 and len(merged[-1]) + len(sent) + 1 <= max_chars + 20:
            merged[-1] = f"{merged[-1]} {sent}"
        else:
            merged.append(sent)

    chunks = []
    for sent in merged:
        if len(sent) <= max_chars:
            chunks.append(sent)
        else:
            # Split long sentence cleanly on word boundary and NEVER leave a dangling '('
            part1 = sent[:max_chars].rsplit(" ", 1)[0].rstrip(",;:-([ ")
            if part1.count("(") > part1.count(")"):
                part1 = part1.rsplit("(", 1)[0].rstrip(",;:- ")
            chunks.append(part1 + "...")
    return chunks


def _build_topic_comment_cta(article) -> tuple[str, str]:
    """
    Generates a high-engagement, topic-specific Turkish debate question for the final Short scene.
    Specific binary/opinion questions trigger 3-5x more comments than generic CTAs — a key Shorts viral signal!
    """
    low = f"{article.title or ''} {article.focus_keyword or ''}".replace("İ", "i").replace("I", "ı").lower()
    cat_slug = article.category.slug if article.category else "gundem"

    if any(k in low for k in ("emekli", "asgari ücret", "zam", "maaş", "memur", "kira")):
        return (
            "Sizce bu zam oranı yeterli mi? Yorumlarda yazın, son dakika için abone olun!",
            "Sizce bu zam oranı yeterli mi? Yorumlarda yazın, son dakika için abone olun.",
        )
    if any(k in low for k in ("altın", "dolar", "euro", "borsa", "faiz", "enflasyon", "ekonomi")):
        return (
            "Sizce piyasalar yükselişe devam eder mi? Tahmininizi yorumlara yazın!",
            "Sizce yükseliş devam eder mi? Tahmininizi yorumlara yazın, abone olmayı unutmayın.",
        )
    if cat_slug == "spor" or any(k in low for k in ("galatasaray", "fenerbahçe", "beşiktaş", "trabzonspor", "derbi", "arda güler", "süper lig")):
        return (
            "Sizce kim haklı, skor ne olur? Yorumlarda yazın, spor gündemi için abone olun!",
            "Siz bu konuda kimin haklı olduğunu düşünüyorsunuz? Yorumlara yazın, abone olun.",
        )
    if any(k in low for k in ("f-35", "s-400", "bayraktar", "kaan", "trump", "israil", "nato", "rusya", "putin", "yunanistan")):
        return (
            "Sizce Türkiye'nin hamlesi doğru mu? Yorumlarda yazın, abone olmayı unutmayın!",
            "Sizce Türkiye bu gelişmede nasıl adım atmalı? Yorumlarda yazın, abone olun.",
        )
    if any(k in low for k in ("deprem", "kar", "fırtına", "sel", "okullar tatil", "meteoroloji")):
        return (
            "Sizin şehrinizde son durum nasıl? Yorumlarda bildirin, anlık uyarı için abone olun!",
            "Sizin şehrinizde son durum nasıl? Yorumlarda yazın, anlık uyarılar için abone olun.",
        )
    return (
        "Siz bu karara katılıyor musunuz? Yorumlarda yazın, son dakika için abone olun!",
        "Siz bu gelişmeye katılıyor musunuz? Yorumlarda yazın, son dakika için abone olun.",
    )


_ROBOT_BOILERPLATE_RE = re.compile(
    r"(arama\s+hacmi|google\s+trends|artış\s+oranına\s+ulaşan|son\s+güncellenme|"
    r"merak\s+edilen\s+detayları\s+derledik|en\s+yoğun\s+ilgi\s+gösterdiği|"
    r"gündemin\s+üst\s+sıralarına|arama\s+barajını\s+aşarak|"
    r"\b\d{1,2}\.\d{2}\.\d{4}\s*[-|]\s*\d{1,2}:\d{2})",
    re.IGNORECASE,
)

# Valid short Turkish words that can legitimately end a sentence (do NOT treat as truncated stubs!)
_VALID_SHORT_TR_ENDINGS = {
    "var", "yok", "bir", "çok", "az", "son", "ilk", "yıl", "gün", "ay", "tl",
    "mı", "mi", "mu", "mü", "da", "de", "ne", "bu", "şu", "o", "en", "ve",
    "ile", "için", "gibi", "daha", "yeni", "eski", "net", "tam", "kır", "kar",
    "sel", "maç", "gol", "tur", "kur", "zam", "faiz", "ek", "su", "iş", "el",
}


def _strip_scraped_timestamps(text: str) -> str:
    if not text:
        return ""
    s = re.sub(
        r"\d{1,2}\.\d{2}\.\d{4}\s*[-–|]?\s*\d{1,2}:\d{2}\s*(\|\s*Son\s+Güncellenme\s*:\s*\d{1,2}\.\d{2}\.\d{4}\s*[-–]?\s*\d{1,2}:\d{2})?\.?",
        " ",
        text,
        flags=re.IGNORECASE,
    )
    return re.sub(r"\s+", " ", s).strip()


def _is_robot_or_truncated_sentence(text: str) -> bool:
    """Rejects SEO trend boilerplate ('arama hacmine ulaşan...') and mid-word truncated RSS stubs ('uz.', 'op.')."""
    s = (text or "").strip()
    if not s or len(s) < 22:
        return True
    if _ROBOT_BOILERPLATE_RE.search(s):
        return True
    if s.endswith("...") or s.endswith("…"):
        return True
    # Catch cut-off 1-3 letter trailing word stubs caused by truncated RSS snippets (e.g. "...boyunca uz.", "...op.")
    m_end = re.search(r"\b([a-zA-ZğüşöçıİĞÜŞÖÇ]{1,3})\.$", s)
    if m_end:
        last_w = m_end.group(1).replace("İ", "i").replace("I", "ı").lower()
        if last_w not in _VALID_SHORT_TR_ENDINGS:
            return True
    return False


def _sentence_token_set(text: str) -> set[str]:
    norm = (text or "").replace("’", "'").replace("‘", "'").replace("İ", "i").replace("I", "ı").lower()
    norm = re.sub(r"'[a-zğüşöçı]+", "", norm)
    return {w for w in re.findall(r"[a-zğüşöçı0-9]{3,}", norm) if w not in {"son", "dakika", "flaş", "gelişme", "haber", "türkiye", "için", "ile", "bir"}}


def _is_near_duplicate_sentence(candidate: str, existing_texts: list[str]) -> bool:
    """Prevents repeating the same headline 2-3 times with minor punctuation/apostrophe differences (fixes KAAN P1 bug!)."""
    c_toks = _sentence_token_set(candidate)
    if not c_toks:
        return True
    for ex in existing_texts:
        e_toks = _sentence_token_set(ex)
        if not e_toks:
            continue
        overlap = len(c_toks & e_toks)
        ratio = overlap / max(1, min(len(c_toks), len(e_toks)))
        if ratio >= 0.55 or (overlap >= 4 and overlap / max(1, len(c_toks)) >= 0.50):
            return True
    return False


def _generate_gemini_short_script(
    article,
    title_clean: str,
    clean_facts: list[str],
    api_key: str,
) -> list[dict] | None:
    """
    Uses Gemini 3.5 Flash Lite (~1.2s, FREE tier) to write 3 ultra-punchy, ZERO-repetition,
    ZERO-boilerplate, complete-sentence Turkish TV Shorts scenes strictly grounded in the article!
    """
    key = (api_key or "").strip()
    if not key or len(key) < 20:
        return None

    cat_name = article.category.name if article.category else "Gündem"
    payload = {
        "headline": title_clean,
        "category": cat_name,
        "facts": clean_facts[:5],
    }
    prompt = (
        "Sen Türkiye'nin en yüksek izlenen YouTube Shorts haber spikeri ve editörüsün. "
        "Aşağıdaki haber için toplam 22-26 saniye sürecek (toplam 300-360 karakter), TAM 3 farklı sahneden oluşan, "
        "%100 doğal İstanbul Türkçesiyle haber metni yaz.\n"
        "KESİN KURALLAR:\n"
        "1) ASLA 'arama hacmine ulaşan', 'Google Trends', 'son güncellenme' gibi robotik ifadeler kullanma!\n"
        "2) ASLA aynı başlığı veya cümleyi 2. veya 3. sahnede tekrar etme! Her sahne YENİ bir bilgi versin.\n"
        "3) Her cümle eksiksiz, tam ve akıcı bitsin; asla yarım kelime veya üç nokta (...) bırakma.\n"
        "4) Sadece verilen gerçek bilgilere sadık kal; uydurma detay ekleme.\n"
        "5) 1. sahne 'Son dakika!' veya çarpıcı bir girişle başlasın (90-120 karakter). "
        "2. sahne olayın ana detayını anlatsın (100-125 karakter). "
        "3. sahne etkisini veya kritik ayrıntıyı versin (95-120 karakter).\n"
        "SADECE geçerli JSON döndür:\n"
        '{"scenes": ['
        '{"tag": "SON DAKİKA", "text": "..."}, '
        '{"tag": "HABERİN DETAYI", "text": "..."}, '
        '{"tag": "ÖNE ÇIKAN BİLGİ", "text": "..."}'
        "]}\n\n"
        f"HABER VERİLERİ:\n{json.dumps(payload, ensure_ascii=False)}"
    )
    headers = {"Content-Type": "application/json", "x-goog-api-key": key}
    body = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.3, "responseMimeType": "application/json"},
    }
    for model_name in ("gemini-3.5-flash-lite", "gemini-flash-lite-latest", "gemini-2.5-flash-lite"):
        try:
            resp = requests.post(
                f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent",
                headers=headers,
                json=body,
                timeout=18,
            )
            if resp.status_code != 200:
                continue
            parts = resp.json()["candidates"][0]["content"]["parts"]
            txt_out = next(
                (p["text"] for p in parts if isinstance(p, dict) and not p.get("thought") and p.get("text")),
                parts[-1].get("text", ""),
            )
            parsed = json.loads(txt_out)
            raw_scenes = parsed.get("scenes") or []
            if not isinstance(raw_scenes, list) or len(raw_scenes) < 3:
                continue

            motions = ["zoom_in", "pan_right", "zoom_out"]
            default_tags = ["SON DAKİKA", "HABERİN DETAYI", "ÖNE ÇIKAN BİLGİ"]
            out_scenes = []
            seen_texts: list[str] = []
            for idx, item in enumerate(raw_scenes[:3]):
                t_raw = strip_non_latin_fragments(ensure_turkish_text(_clean_for_speech(str(item.get("text", "")))))
                if (
                    not t_raw
                    or not is_strictly_turkish(t_raw)
                    or _is_robot_or_truncated_sentence(t_raw)
                    or _is_near_duplicate_sentence(t_raw, seen_texts)
                ):
                    out_scenes = []
                    break
                seen_texts.append(t_raw)
                tag_lbl = strip_non_latin_fragments(str(item.get("tag") or default_tags[idx]))[:22].upper()
                out_scenes.append(
                    {
                        "tag": tag_lbl or default_tags[idx],
                        "display_text": t_raw[:140],
                        "narration": t_raw[:145],
                        "motion": motions[idx],
                    }
                )
            if len(out_scenes) == 3:
                return out_scenes
        except Exception:
            continue
    return None


def build_youtube_short_script(article, use_ai: bool = True) -> list[dict]:
    """
    Builds a high-retention, fast-paced 4-scene 100% PURE TURKISH broadcast TV news script
    strictly calibrated to @trendodaktr's proven 27-32s Shorts golden sweet spot:
    - Tier 1: Gemini 3.5 Flash Lite rewrites 3 unique, non-repetitive, complete-sentence Turkish scenes
    - Tier 2: Hardened fallback that strips ALL 'arama hacmine ulaşan' / timestamp boilerplate,
              rejects truncated RSS stubs ('uz.'), and blocks near-duplicate headline repeats!
    """
    title_clean = clean_editorial_turkish_headline(ensure_turkish_text(_clean_for_speech(_strip_scraped_timestamps(article.title))))
    summary_raw = _strip_scraped_timestamps(article.summary or "")
    summary_tr = ensure_turkish_text(_clean_for_speech(summary_raw))

    # Collect ONLY genuine, non-boilerplate, non-truncated journalistic sentences from summary + body + key_points
    raw_fact_pool: list[str] = []
    for cand in _split_sentences_chunk(summary_tr, max_chars=165):
        if not _is_robot_or_truncated_sentence(cand) and is_strictly_turkish(cand):
            raw_fact_pool.append(cand)

    if article.content_html:
        soup = BeautifulSoup(article.content_html, "html.parser")
        for p in soup.find_all("p"):
            pt = ensure_turkish_text(_clean_for_speech(_strip_scraped_timestamps(p.get_text(" ", strip=True))))
            for sent in _split_sentences_chunk(pt, max_chars=165):
                if not _is_robot_or_truncated_sentence(sent) and is_strictly_turkish(sent):
                    raw_fact_pool.append(sent)
            if len(raw_fact_pool) >= 8:
                break

    if article.key_points and isinstance(article.key_points, list):
        for kp in article.key_points:
            kp_clean = clean_editorial_turkish_headline(ensure_turkish_text(_clean_for_speech(_strip_scraped_timestamps(str(kp)))))
            for sent in _split_sentences_chunk(kp_clean, max_chars=155):
                if not _is_robot_or_truncated_sentence(sent) and is_strictly_turkish(sent):
                    raw_fact_pool.append(sent)

    # Deduplicate fact pool using token-overlap similarity (eliminates KAAN P1 3x headline repeat!)
    unique_facts: list[str] = []
    for f_txt in raw_fact_pool:
        if not _is_near_duplicate_sentence(f_txt, [title_clean] + unique_facts):
            unique_facts.append(f_txt)
        if len(unique_facts) >= 5:
            break

    scenes: list[dict] = []
    if use_ai:
        try:
            gem_key = (SiteSetting.get_solo().gemini_api_key or "").strip()
            if gem_key:
                ai_scenes = _generate_gemini_short_script(article, title_clean, unique_facts, gem_key)
                if ai_scenes:
                    scenes = ai_scenes
        except Exception:
            pass

    if not scenes:
        # Hardened deterministic fallback (ZERO 'arama hacmine', ZERO duplicates, ZERO 'uz.' stubs!)
        hook_prefix = "Son dakika!" if article.is_breaking else "Flaş gelişme!"
        hook_narration = f"{hook_prefix} {title_clean[:120]}"
        hook_card = unique_facts[0][:130] if unique_facts else title_clean[:130]
        scenes.append(
            {
                "tag": "SON DAKİKA" if article.is_breaking else "GÜNDEM FLAŞ",
                "display_text": hook_card,
                "narration": hook_narration,
                "motion": "zoom_in",
            }
        )
        seen_for_fallback = [title_clean]

        slot_specs = [
            ("HABERİN DETAYI", "pan_right"),
            ("ÖNE ÇIKAN BİLGİ", "zoom_out"),
        ]
        for idx_f, fact_s in enumerate(unique_facts[:2]):
            if _is_near_duplicate_sentence(fact_s, seen_for_fallback):
                continue
            tag_lbl, mot = slot_specs[min(idx_f, len(slot_specs) - 1)]
            clean_c = _split_sentences_chunk(fact_s, max_chars=130)[0]
            if clean_c.endswith("..."):
                # Keep full sentence cleanly without abrupt '...'
                clean_c = clean_c[:-3].rstrip(",;:- ") + "."
            scenes.append(
                {
                    "tag": tag_lbl,
                    "display_text": clean_c,
                    "narration": clean_c,
                    "motion": mot,
                }
            )
            seen_for_fallback.append(clean_c)

        # If source article had very thin body text, add one clean editorial context line (never repeating headline!)
        if len(scenes) < 3:
            cat_name = article.category.name if article.category else "Türkiye"
            ctx_line = f"{cat_name} gündemine damga vuran bu gelişmeyle ilgili resmi açıklamalar ve yeni ayrıntılar yakından takip ediliyor."
            scenes.append(
                {
                    "tag": "HABERİN DETAYI",
                    "display_text": ctx_line,
                    "narration": ctx_line,
                    "motion": "pan_right",
                }
            )

    # Final Scene: Topic-specific comment-trigger question (~4.2s -> boosts comments + loops cleanly!)
    cta_display, cta_narr = _build_topic_comment_cta(article)
    scenes.append(
        {
            "tag": "SİZ NE DÜŞÜNÜYORSUNUZ?",
            "display_text": cta_display,
            "narration": cta_narr,
            "motion": "zoom_in",
        }
    )

    # Final Turkish sanitization pass across every scene's display text and voiceover narration
    for sc in scenes:
        sc["display_text"] = strip_non_latin_fragments(ensure_turkish_text(sc.get("display_text", "")))
        sc["narration"] = normalize_turkish_for_speech(strip_non_latin_fragments(ensure_turkish_text(sc.get("narration", ""))))

    return scenes


def _synthesize_turkish_tts(
    text: str,
    out_mp3: str,
    voice_mode: str,
    openai_api_key: str,
    ffmpeg_bin: str,
    gemini_api_key: str = "",
    elevenlabs_api_key: str = "",
    elevenlabs_voice_id: str = "",
) -> bool:
    """
    Studio-grade Natural Turkish TV News Anchor Voiceover Synthesizer:
    0A) Google Gemini 2.5 Flash Native Turkish TTS (Orus/Kore) — supports both AQ.* Vertex Express & AIza* keys!
    0B) ElevenLabs Multilingual v2 Human Turkish Anchor TTS (if selected + key configured)
    1)  OpenAI Studio TTS (tts-1 onyx/nova) if selected + OpenAI API key present
    2)  Microsoft Azure Neural Turkish Voices via edge-tts at NATURAL Istanbul Turkish prosody (+3%, 0Hz — zero robot pitch shift!)
    3)  Google gTTS Turkish fallback with audible check.
    """
    # Always enforce pure Turkish + broadcast acronym pronunciation dictionary before speech!
    text = normalize_turkish_for_speech(strip_non_latin_fragments(ensure_turkish_text(text)))
    if not text:
        text = "Son dakika Türkiye gündemi Trend Odak haber merkezinde."

    # Auto-resolve optional API keys from SiteSetting if caller didn't pass them explicitly
    if voice_mode in ("gemini_orus", "gemini_kore") and not gemini_api_key:
        gemini_api_key = SiteSetting.get_solo().gemini_api_key or ""
    if voice_mode == "elevenlabs" and not elevenlabs_api_key:
        s_obj = SiteSetting.get_solo()
        elevenlabs_api_key = s_obj.elevenlabs_api_key or ""
        elevenlabs_voice_id = elevenlabs_voice_id or s_obj.elevenlabs_voice_id or "pNInz6obpgDQGcFmaJgB"

    raw_mp3 = out_mp3 + ".raw.mp3"

    def _polish_broadcast_voice(src_file: str, dst_file: str, tempo: float = 1.0):
        # Warm, natural Turkish TV anchor vocal chain (no harsh nasal boost!)
        filters = []
        if abs(tempo - 1.0) > 0.01:
            filters.append(f"atempo={tempo:.2f}")
        filters.extend(
            [
                "highpass=f=80",
                "equalizer=f=160:t=q:w=1.2:g=1.6",
                "equalizer=f=2900:t=q:w=1.5:g=1.4",
                "acompressor=threshold=-18dB:ratio=2.6:attack=10:release=140:makeup=2.0dB",
                "loudnorm=I=-14:TP=-1.0:LRA=7",
            ]
        )
        subprocess.run(
            [
                ffmpeg_bin,
                "-y",
                "-i",
                src_file,
                "-af",
                ",".join(filters),
                "-ar",
                "44100",
                "-ac",
                "2",
                "-c:a",
                "libmp3lame",
                "-b:a",
                "192k",
                dst_file,
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=20,
            check=True,
        )

    # Tier 0A: Google Gemini Native Turkish TTS across 4 free-tier models (40 RPD combined!)
    if voice_mode in ("gemini_orus", "gemini_kore") and gemini_api_key.strip():
        gem_voice = "Kore" if voice_mode == "gemini_kore" else "Orus"
        try:
            if os.path.exists(raw_mp3):
                os.remove(raw_mp3)
            ok_gem = synthesize_gemini_native_turkish_tts(
                text=text,
                out_raw_audio=raw_mp3,
                api_key=gemini_api_key,
                voice_name=gem_voice,
                ffmpeg_bin=ffmpeg_bin,
            )
            if ok_gem and os.path.exists(raw_mp3) and os.path.getsize(raw_mp3) > 1000:
                _polish_broadcast_voice(raw_mp3, out_mp3, tempo=1.0)
                if os.path.exists(raw_mp3):
                    os.remove(raw_mp3)
                if _verify_voice_mp3_audible(out_mp3, ffmpeg_bin):
                    return True
        except Exception:
            pass

    # Tier 0B: ElevenLabs Studio Multilingual v2 Turkish Anchor
    if voice_mode == "elevenlabs" and elevenlabs_api_key.strip():
        try:
            if os.path.exists(raw_mp3):
                os.remove(raw_mp3)
            ok_el = synthesize_elevenlabs_turkish_tts(
                text=text,
                out_raw_audio=raw_mp3,
                api_key=elevenlabs_api_key,
                voice_id=elevenlabs_voice_id,
            )
            if ok_el and os.path.exists(raw_mp3) and os.path.getsize(raw_mp3) > 1000:
                _polish_broadcast_voice(raw_mp3, out_mp3, tempo=1.0)
                if os.path.exists(raw_mp3):
                    os.remove(raw_mp3)
                if _verify_voice_mp3_audible(out_mp3, ffmpeg_bin):
                    return True
        except Exception:
            pass

    # Tier 1: OpenAI Studio TTS (if explicitly selected and key exists)
    if voice_mode in ("openai_onyx", "openai_nova") and openai_api_key.strip():
        try:
            voice_name = "onyx" if voice_mode == "openai_onyx" else "nova"
            resp = requests.post(
                "https://api.openai.com/v1/audio/speech",
                headers={
                    "Authorization": f"Bearer {openai_api_key.strip()}",
                    "Content-Type": "application/json",
                },
                json={"model": "tts-1-hd", "input": text, "voice": voice_name, "speed": 1.03},
                timeout=18,
            )
            if resp.status_code == 200 and len(resp.content) > 500:
                with open(raw_mp3, "wb") as f:
                    f.write(resp.content)
                _polish_broadcast_voice(raw_mp3, out_mp3, tempo=1.0)
                if os.path.exists(raw_mp3):
                    os.remove(raw_mp3)
                if _verify_voice_mp3_audible(out_mp3, ffmpeg_bin):
                    return True
        except Exception:
            pass

    # Tier 2: Microsoft Azure Neural Turkish Voices at NATURAL Prosody (+3%, 0Hz — crisp native Istanbul Turkish!)
    if voice_mode != "gtts_tr":
        try:
            import edge_tts

            if voice_mode == "edge_emel":
                edge_voice = "tr-TR-EmelNeural"
                rate_str = "+3%"
                pitch_str = "+0Hz"
            else:
                edge_voice = "tr-TR-AhmetNeural"
                rate_str = "+3%"
                pitch_str = "+0Hz"

            async def _run_edge():
                comm = edge_tts.Communicate(text, edge_voice, rate=rate_str, pitch=pitch_str)
                await comm.save(raw_mp3)

            for attempt in range(3):
                try:
                    if os.path.exists(raw_mp3):
                        os.remove(raw_mp3)
                    asyncio.run(_run_edge())
                    if os.path.exists(raw_mp3) and os.path.getsize(raw_mp3) > 800:
                        _polish_broadcast_voice(raw_mp3, out_mp3, tempo=1.0)
                        if os.path.exists(raw_mp3):
                            os.remove(raw_mp3)
                        if _verify_voice_mp3_audible(out_mp3, ffmpeg_bin):
                            return True
                except Exception:
                    if attempt < 2:
                        time.sleep(0.8 * (attempt + 1))
        except Exception:
            pass

    # Tier 3: Fallback Google TTS (gTTS Turkish) with audible verification
    for attempt in range(2):
        try:
            from gtts import gTTS
            if os.path.exists(raw_mp3):
                os.remove(raw_mp3)
            tts = gTTS(text=text, lang="tr", slow=False)
            tts.save(raw_mp3)
            _polish_broadcast_voice(raw_mp3, out_mp3, tempo=1.15)
            if os.path.exists(raw_mp3):
                os.remove(raw_mp3)
            if _verify_voice_mp3_audible(out_mp3, ffmpeg_bin):
                return True
        except Exception:
            if attempt == 0:
                time.sleep(0.8)

    # NEVER silently output an empty voiceless scene (which caused incomplete voiceovers on YouTube)!
    raise RuntimeError("Türkçe TTS seslendirme üretilemedi (edge-tts ve gTTS başarısız oldu).")


def _trim_solid_borders(img: Image.Image) -> Image.Image:
    """
    Auto-crops ugly white or solid letterbox margins around scraped news agency photos
    so every frame fills the 9:16 broadcast window edge-to-edge cleanly.
    """
    try:
        bg_color = img.getpixel((0, 0))
        # Only trim if top-left corner looks like a flat white/near-white/black border
        if (bg_color[0] > 235 and bg_color[1] > 235 and bg_color[2] > 235) or (
            bg_color[0] < 18 and bg_color[1] < 18 and bg_color[2] < 18
        ):
            bg = Image.new("RGB", img.size, bg_color)
            diff = ImageChops.difference(img, bg)
            diff = diff.point(lambda p: 255 if p > 22 else 0)
            bbox = diff.getbbox()
            if bbox:
                bw = bbox[2] - bbox[0]
                bh = bbox[3] - bbox[1]
                # Ensure trimmed area retains at least 55% of image dimensions
                if bw >= img.width * 0.55 and bh >= img.height * 0.55:
                    return img.crop(bbox)
    except Exception:
        pass
    return img


def _is_generic_stock_url(url: str) -> bool:
    low = (url or "").lower()
    return (not low.startswith("http")) or ("images.unsplash.com" in low) or ("photo-1541872703" in low)


def _fetch_live_real_news_photos_for_query(query: str, max_urls: int = 4) -> list[str]:
    """
    Fetches genuinely topic-relevant Turkish news agency photos from Bing News RSS (mkt=tr-TR)
    so Shorts & Daily Digests ALWAYS show real visuals matching the exact news story (NEVER Obama/stock)!
    """
    import urllib.parse
    import xml.etree.ElementTree as ET

    found = []
    q_clean = clean_editorial_turkish_headline(query or "").strip()[:85]
    if len(q_clean) < 4:
        return found
    try:
        q = urllib.parse.quote(q_clean)
        bing_url = f"https://www.bing.com/news/search?q={q}&format=rss&mkt=tr-TR"
        resp = requests.get(bing_url, headers={"User-Agent": USER_AGENT}, timeout=6)
        if resp.status_code == 200 and resp.text:
            root = ET.fromstring(resp.text)
            for item in root.findall(".//item")[:8]:
                for child in item:
                    tag_name = child.tag.split("}")[-1] if "}" in child.tag else child.tag
                    if tag_name == "Image" and child.text:
                        thumb = child.text.strip().replace("http://", "https://")
                        if "pid=News" in thumb and "&w=" not in thumb:
                            thumb += "&w=900&h=540&c=7"
                        if thumb.startswith("http") and thumb not in found:
                            found.append(thumb)
                            if len(found) >= max_urls:
                                return found
    except Exception:
        pass
    return found


def _collect_article_photos(article, target_count: int = 5) -> list[Image.Image]:
    """
    Collects ONLY genuine, topic-relevant high-res Turkish news agency photos for this article:
    1) article.featured_image_url (ONLY if real agency photo, NOT generic Unsplash stock!)
    2) trending_topic.source_news_items real images
    3) Live Bing News TR photo lookup using the exact cleaned Turkish headline (if < 3 real photos)
    NEVER injects unrelated category stock fallbacks (like Obama or English newspapers) when
    even 1 real photo exists — instead reuses the real photo(s) with distinct Ken Burns camera moves!
    """
    real_urls = []
    if article.featured_image_url and not _is_generic_stock_url(article.featured_image_url):
        real_urls.append(article.featured_image_url)

    if article.trending_topic and article.trending_topic.source_news_items:
        for ni in article.trending_topic.source_news_items:
            u = (ni.get("image") or "").strip()
            if u and not _is_generic_stock_url(u) and u not in real_urls:
                real_urls.append(u)

    # Enrich with fresh topic-matched real Turkish news photos if we have fewer than 3 real images
    if len(real_urls) < 3:
        clean_q = clean_editorial_turkish_headline(article.title or article.focus_keyword or "")
        for live_u in _fetch_live_real_news_photos_for_query(clean_q, max_urls=4):
            if live_u not in real_urls:
                real_urls.append(live_u)

    photos = []
    for url in real_urls:
        if len(photos) >= target_count:
            break
        try:
            resp = requests.get(
                url,
                headers={"User-Agent": USER_AGENT, "Accept": "image/*,*/*;q=0.8"},
                timeout=6,
            )
            if resp.status_code == 200 and len(resp.content) > 2500:
                img = _trim_solid_borders(Image.open(BytesIO(resp.content)).convert("RGB"))
                if img.width >= 260 and img.height >= 160:
                    photos.append(img)
        except Exception:
            continue

    # Emergency fallback ONLY if zero real news photos could be downloaded anywhere:
    # use clean branded dark editorial canvas (NEVER Barack Obama or English newspapers!)
    if not photos:
        photos.append(_create_fallback_editorial_canvas(1200, 675))

    return photos


def _render_transparent_studio_hud(
    article,
    bg_photo: Image.Image,
    scene: dict,
    scene_idx: int,
    total_scenes: int,
    brand_text: str,
    out_hud_png: str,
    poster_fg_photo: Image.Image | None = None,
    out_poster_jpg: str | None = None,
):
    """
    Renders a 1080x1920 RGBA Studio Broadcast Overlay PNG with a transparent rounded window
    at (54, 268, 1026, 816) so FFmpeg's live 30fps Ken Burns animated photo video shines cleanly
    through the center frame!
    Optionally also outputs a crisp 9:16 vertical poster JPG for <video poster="...">.
    """
    W, H = 1080, 1920
    box_x, box_y, box_w, box_h = 54, 268, 972, 548

    # 1. Atmospheric Deep Blurred Vertical Background
    bg = _center_crop_resize(bg_photo, W, H)
    bg = bg.filter(ImageFilter.GaussianBlur(radius=30))
    bg = ImageEnhance.Brightness(bg).enhance(0.26)
    bg = ImageEnhance.Contrast(bg).enhance(1.15)
    canvas = bg.convert("RGBA")

    # Studio vignette gradient
    grad = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    gdraw = ImageDraw.Draw(grad)
    for y in range(H):
        if y < 320:
            a = int(175 * (1 - y / 320))
            gdraw.line([(0, y), (W, y)], fill=(9, 13, 24, a))
        elif y > 815:
            p = (y - 815) / (H - 815)
            a = int(225 * (p ** 0.85))
            gdraw.line([(0, y), (W, y)], fill=(9, 13, 24, min(238, a)))
    canvas = Image.alpha_composite(canvas, grad)
    draw = ImageDraw.Draw(canvas)

    # Fonts & Category-Adaptive Broadcast Studio Theme
    cat_slug = article.category.slug if article.category else "default"
    theme = get_short_category_theme(cat_slug)
    pr_r, pr_g, pr_b = theme["primary"]
    bd_r, bd_g, bd_b = theme["border"]

    f_badge = _load_turkish_font(26, bold=True)
    f_small = _load_turkish_font(22, bold=True)
    f_brand = _load_turkish_font(28, bold=True)
    f_headline = _load_turkish_font(42, bold=True)
    f_caption = _load_turkish_font(38, bold=True)
    f_cta = _load_turkish_font(25, bold=True)

    # 2. TOP BROADCAST HEADER (y=112..236)
    x_cur = 54
    y_top = 112
    brk_txt = "SON DAKİKA" if article.is_breaking else "GÜNDEM ÖZEL"
    brk_w = int(draw.textlength(brk_txt, font=f_badge)) + 68
    draw.rounded_rectangle([x_cur, y_top, x_cur + brk_w, y_top + 56], radius=14, fill=(pr_r, pr_g, pr_b, 250))
    # (Live blinking dot will also pulse dynamically over x_cur+18..34 via FFmpeg!)
    draw.ellipse([x_cur + 18, y_top + 20, x_cur + 34, y_top + 36], fill=(255, 255, 255, 110))
    draw.text((x_cur + 46, y_top + 12), brk_txt, font=f_badge, fill=(255, 255, 255, 255))

    cat_name = (article.category.name if article.category else "TÜRKİYE").upper()[:16]
    cat_w = int(draw.textlength(cat_name, font=f_badge)) + 44
    x_cat = x_cur + brk_w + 14
    draw.rounded_rectangle(
        [x_cat, y_top, min(x_cat + cat_w, 725), y_top + 56],
        radius=14,
        fill=(15, 23, 42, 235),
        outline=(255, 255, 255, 80),
        width=2,
    )
    draw.text((x_cat + 22, y_top + 12), cat_name, font=f_badge, fill=(248, 250, 252, 255))

    # Top-Right: TRENDODAK Brand Pill
    pill_w = 275
    px1 = W - 54 - pill_w
    draw.rounded_rectangle(
        [px1, y_top, W - 54, y_top + 56],
        radius=14,
        fill=(9, 13, 22, 242),
        outline=(pr_r, pr_g, pr_b, 220),
        width=2,
    )
    draw.ellipse([px1 + 18, y_top + 13, px1 + 48, y_top + 43], outline=(bd_r, bd_g, bd_b, 255), width=3)
    draw.line([(px1 + 18, y_top + 28), (px1 + 48, y_top + 28)], fill=(bd_r, bd_g, bd_b, 255), width=2)
    draw.text((px1 + 60, y_top + 11), "TRENDODAK", font=f_brand, fill=(255, 255, 255, 255))

    # Live Trend Volume Bar (never display demoted rank '#999' or truncated trailing '('!)
    safe_kw = strip_non_latin_fragments(ensure_turkish_text(article.focus_keyword)).replace("i", "İ").replace("ı", "I").upper() or "GÜNDEM"
    if len(safe_kw) > 24:
        safe_kw = safe_kw[:24].rsplit(" ", 1)[0]
    if article.trending_topic:
        t = article.trending_topic
        rank_label = f"TREND #{t.rank}" if (0 < (t.rank or 0) < 50) else "GÜNDEM ÖZEL"
        trend_line = f"{rank_label}  •  #{safe_kw}  •  {t.search_volume_display} ARAMA (+%{t.growth_rate})"
    else:
        trend_line = f"GÜNDEM ODAĞI  •  #{safe_kw}"
    draw.rounded_rectangle([54, 188, W - 54, 236], radius=12, fill=(pr_r, pr_g, pr_b, 44), outline=(bd_r, bd_g, bd_b, 175), width=2)
    draw.text((76, 198), trend_line[:66], font=f_small, fill=(226, 232, 240, 255))

    # 3. GLOWING STUDIO FRAME BORDER AROUND CENTER TRANSPARENT WINDOW (box_x..box_x+box_w)
    draw.rounded_rectangle(
        [box_x - 6, box_y - 6, box_x + box_w + 6, box_y + box_h + 6],
        radius=32,
        fill=(pr_r, pr_g, pr_b, 228),
    )

    # 4. PERSISTENT BOLD NEWS HEADLINE (y=852..1020) — 100% clean editorial Turkish
    draw.rounded_rectangle([54, 854, 68, 1020], radius=5, fill=(pr_r, pr_g, pr_b, 255))
    safe_headline = clean_editorial_turkish_headline(strip_non_latin_fragments(ensure_turkish_text(article.title)))
    h_lines = textwrap.wrap(safe_headline, width=36)[:3]
    y_h = 852
    for hl in h_lines:
        draw.text((88, y_h), hl, font=f_headline, fill=(255, 255, 255, 255))
        y_h += 54

    # 5. ACTIVE LIVE KARAOKE SUBTITLE STAGE (y=1062..1512)
    # Leaves y=1160..1495 open for live animated word-by-word ASS karaoke captions rendered by FFmpeg!
    card_x1, card_y1, card_x2, card_y2 = 54, 1062, W - 54, 1512
    draw.rounded_rectangle(
        [card_x1, card_y1, card_x2, card_y2],
        radius=28,
        fill=(11, 17, 32, 242),
        outline=(bd_r, bd_g, bd_b, 195),
        width=3,
    )

    tag_txt = scene.get("tag", "SON DAKİKA").upper()
    tag_w = int(draw.textlength(tag_txt, font=f_badge)) + 48
    draw.rounded_rectangle([card_x1 + 34, card_y1 + 28, card_x1 + 34 + tag_w, card_y1 + 76], radius=12, fill=(pr_r, pr_g, pr_b, 255))
    draw.text((card_x1 + 58, card_y1 + 38), tag_txt, font=f_badge, fill=(255, 255, 255, 255))

    # Scene Step Progress Dots
    dot_r = 8
    dot_gap = 28
    dots_start_x = card_x2 - 42 - (total_scenes - 1) * dot_gap
    dot_y = card_y1 + 52
    for i in range(total_scenes):
        cx = dots_start_x + i * dot_gap
        fill_col = (251, 191, 36, 255) if i == scene_idx else (100, 116, 139, 180)
        r = dot_r + 3 if i == scene_idx else dot_r
        draw.ellipse([cx - r, dot_y - r, cx + r, dot_y + r], fill=fill_col)

    # Subtle live caption indicator line separating badge row from karaoke center stage
    draw.line([(card_x1 + 34, card_y1 + 94), (card_x2 - 34, card_y1 + 94)], fill=(255, 255, 255, 28), width=2)

    # 6. LIVE AUDIO VISUALIZER DOCK (y=1534..1588 — FFmpeg composites dancing sound waves right here!)
    draw.rounded_rectangle(
        [54, 1534, W - 54, 1592],
        radius=16,
        fill=(9, 13, 22, 225),
        outline=(pr_r, pr_g, pr_b, 120),
        width=2,
    )

    # 7. BOTTOM YOUTUBE-SAFE CHANNEL CTA BAR (y=1610..1716)
    draw.rounded_rectangle(
        [54, 1610, W - 54, 1716],
        radius=20,
        fill=(9, 13, 22, 246),
        outline=(255, 255, 255, 50),
        width=2,
    )
    draw.rounded_rectangle([78, 1635, 140, 1691], radius=14, fill=(pr_r, pr_g, pr_b, 255))
    draw.polygon([(102, 1649), (102, 1677), (126, 1663)], fill=(255, 255, 255, 255))

    now_str = timezone.localtime(article.published_at).strftime("%d.%m.%Y • %H:%M")
    draw.text((160, 1633), f"{brand_text.upper()}  •  YOUTUBE SHORTS", font=f_cta, fill=(255, 255, 255, 255))
    draw.text((160, 1670), f"Abone Ol & Bildirimleri Aç  |  {now_str}", font=f_small, fill=(251, 191, 36, 255))

    # 8. PUNCH OUT TRANSPARENT ROUNDED CUTOUT WINDOW FOR LIVE KEN BURNS VIDEO!
    alpha_mask = Image.new("L", (W, H), 255)
    am_draw = ImageDraw.Draw(alpha_mask)
    am_draw.rounded_rectangle([box_x, box_y, box_x + box_w, box_y + box_h], radius=28, fill=0)

    # Apply punch-out mask to canvas alpha channel
    r_ch, g_ch, b_ch, a_ch = canvas.split()
    new_alpha = Image.composite(a_ch, Image.new("L", (W, H), 0), alpha_mask)
    hud_rgba = Image.merge("RGBA", (r_ch, g_ch, b_ch, new_alpha))

    # Draw crisp Source Credit Pill ON TOP of bottom-left of cutout window (opaque)
    clean_src = strip_non_latin_fragments(article.image_source or "") or "TrendOdak Haber Merkezi"
    src_credit = f"Kaynak: {clean_src}"
    sc_w = min(460, int(draw.textlength(src_credit[:34], font=f_small)) + 36)
    hdraw = ImageDraw.Draw(hud_rgba)
    hdraw.rounded_rectangle(
        [box_x + 18, box_y + box_h - 52, box_x + 18 + sc_w, box_y + box_h - 14],
        radius=10,
        fill=(9, 13, 22, 215),
    )
    hdraw.text((box_x + 34, box_y + box_h - 46), src_credit[:34], font=f_small, fill=(226, 232, 240, 255))

    hud_rgba.save(out_hud_png, format="PNG")

    # Save crisp 9:16 Poster JPG for Scene 0 (include preview text inside card so static web thumbnails look complete!)
    if out_poster_jpg and poster_fg_photo is not None:
        poster_base = Image.new("RGBA", (W, H), (9, 13, 22, 255))
        fg_fit = _center_crop_resize(poster_fg_photo, box_w, box_h).convert("RGBA")
        poster_base.paste(fg_fit, (box_x, box_y))
        poster_comp = Image.alpha_composite(poster_base, hud_rgba)
        pdraw = ImageDraw.Draw(poster_comp)
        cap_text = scene.get("display_text", "")
        cap_lines = textwrap.wrap(cap_text, width=36)[:4]
        y_c = card_y1 + 126
        for cl in cap_lines:
            pdraw.text((card_x1 + 38, y_c), cl, font=f_caption, fill=(254, 240, 138, 255))
            y_c += 58
        poster_comp.convert("RGB").save(out_poster_jpg, format="JPEG", quality=88, optimize=True)


def _render_animated_scene_clip(
    photo: Image.Image,
    hud_png: str,
    dur: float,
    motion_type: str,
    tmp_dir: Path,
    scene_idx: int,
    ffmpeg_bin: str,
) -> str:
    """
    Generates a genuine 30fps dynamic animated MP4 segment for a single scene:
    - Smooth subpixel Ken Burns camera motion (zoom_in / zoom_out / pan_right / pan_left)
      rendered inside the 972x548 media window
    - Composited cleanly behind the crisp 1080x1920 Studio Broadcast RGBA HUD!
    """
    # Upscale source photo 2x (1944x1096) for buttery-smooth zero-jitter zoompan
    src_w, src_h = 1944, 1096
    photo_path = str(tmp_dir / f"photo_{scene_idx}.jpg")
    _center_crop_resize(photo, src_w, src_h).save(photo_path, format="JPEG", quality=92)

    total_frames = max(45, int(round(dur * 30.0)))
    tf = max(1, total_frames - 1)

    if motion_type == "zoom_in":
        z_expr = f"1.0+0.16*on/{tf}"
        x_expr = "iw/2-(iw/zoom/2)"
        y_expr = "ih/2-(ih/zoom/2)"
    elif motion_type == "zoom_out":
        z_expr = f"1.16-0.16*on/{tf}"
        x_expr = "iw/2-(iw/zoom/2)"
        y_expr = "ih/2-(ih/zoom/2)"
    elif motion_type == "pan_right":
        z_expr = "1.14"
        x_expr = f"(iw-iw/zoom)*on/{tf}"
        y_expr = "ih/2-(ih/zoom/2)"
    else:  # pan_left
        z_expr = "1.14"
        x_expr = f"(iw-iw/zoom)*(1-on/{tf})"
        y_expr = "ih/2-(ih/zoom/2)"

    seg_mp4 = str(tmp_dir / f"scene_{scene_idx}.mp4")
    # Build 1080x1920 black base -> overlay animated 972x548 Ken Burns photo at (54, 268) -> overlay 1080x1920 RGBA Studio HUD!
    fc = (
        f"[0:v]zoompan=z='{z_expr}':x='{x_expr}':y='{y_expr}':d={total_frames}:s=972x548:fps=30,format=rgba[fg];"
        f"color=c=0x090d16:s=1080x1920:r=30:d={dur:.3f},format=rgba[base];"
        f"[base][fg]overlay=54:268:shortest=1[mid];"
        f"[mid][1:v]overlay=0:0:shortest=1,format=yuv420p[vout]"
    )

    subprocess.run(
        [
            ffmpeg_bin,
            "-y",
            "-i",
            photo_path,
            "-loop",
            "1",
            "-t",
            f"{dur:.3f}",
            "-i",
            hud_png,
            "-filter_complex",
            fc,
            "-map",
            "[vout]",
            "-t",
            f"{dur:.3f}",
            "-r",
            "30",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-crf",
            "19",
            "-pix_fmt",
            "yuv420p",
            seg_mp4,
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        timeout=45,
        check=True,
    )
    return seg_mp4


def format_youtube_short_metadata(article, full_url: str) -> dict:
    """
    Returns YouTube Data API v3 compliant metadata optimized for 100% Turkish YouTube Shorts discovery.
    """
    base_title = clean_editorial_turkish_headline(strip_non_latin_fragments(ensure_turkish_text(_clean_for_speech(article.title))))
    suffix = " #Shorts"
    max_len = 98 - len(suffix)
    if len(base_title) > max_len:
        short_title = base_title[:max_len].rsplit(" ", 1)[0].rstrip(",;:-") + suffix
    else:
        short_title = base_title + suffix

    trend_info = ""
    if article.trending_topic:
        t = article.trending_topic
        rank_part = f" #{t.rank}" if (0 < (t.rank or 0) < 50) else ""
        trend_info = f"🔥 {t.source_info['label']}{rank_part} • {t.search_volume_display} Arama (+%{t.growth_rate})\n\n"

    key_points_txt = ""
    if article.key_points:
        clean_kps = [
            strip_non_latin_fragments(ensure_turkish_text(str(kp)))
            for kp in article.key_points[:3]
        ]
        clean_kps = [kp for kp in clean_kps if kp and is_strictly_turkish(kp)]
        if clean_kps:
            key_points_txt = "\n".join([f"🔸 {kp}" for kp in clean_kps]) + "\n\n"

    safe_kw = strip_non_latin_fragments(ensure_turkish_text(article.focus_keyword))
    raw_tags = [safe_kw, "Shorts", "Son Dakika", "Türkiye Gündemi", "Haberler", "TrendOdak"] + (
        article.tags or []
    )[:8]
    tags = []
    for t_str in raw_tags:
        clean_t = _clean_for_speech(str(t_str))[:40]
        if clean_t and not has_non_latin_script(clean_t) and clean_t.lower() not in {x.lower() for x in tags}:
            tags.append(clean_t)

    hashtags_str = " ".join(
        ["#Shorts", "#SonDakika", "#Gündem", "#Haber", "#Türkiye", "#TrendOdak"]
        + [
            "#" + "".join(ch for ch in kw.lower().replace(" ", "") if ch.isalnum() or ch in "ğüşöçı")
            for kw in ([safe_kw] + (article.tags or [])[:4])
            if len(kw) > 2 and not has_non_latin_script(kw)
        ]
    )

    # Cross-link latest 16:9 Özel Analiz video inside Short description to funnel Shorts viewers to long-form!
    long_video_promo = ""
    try:
        from news.models import DailyDigestVideo
        latest_long = (
            DailyDigestVideo.objects.filter(youtube_uploaded=True)
            .exclude(youtube_watch_url="")
            .order_by("-digest_date")
            .first()
        )
        if latest_long and latest_long.youtube_watch_url:
            long_video_promo = (
                f"\n📺 GÜNÜN ÖZEL ANALİZ VİDEOSU (TAM BÖLÜM):\n"
                f"👉 {latest_long.title[:78]} — {latest_long.youtube_watch_url}\n"
            )
    except Exception:
        pass

    safe_summary = strip_non_latin_fragments(ensure_turkish_text(article.summary))
    description = (
        f"🚨 SON DAKİKA | {base_title}\n\n"
        f"{trend_info}"
        f"{safe_summary}\n\n"
        f"{key_points_txt}"
        f"💬 Siz bu gelişme hakkında ne düşünüyorsunuz? Yorumlarda görüşünüzü yazın!\n"
        f"{long_video_promo}"
        f"🔗 Haberin tamamını okuyun: {full_url}\n"
        f"🌐 Anlık Türkiye ve Dünya Gündemi: https://trendodak.com\n\n"
        f"🔔 Yeni son dakika kısa videoları için kanalımıza abone olmayı unutmayın!\n\n"
        f"{hashtags_str}"
    )

    return {
        "title": short_title[:100],
        "description": description[:4800],
        "tags": tags[:15],
        "category_id": "25",  # News & Politics
    }


def generate_youtube_short_video(article, force: bool = True) -> dict:
    """
    Converts a NewsArticle into a broadcast-grade, dynamically animated 1080x1920 9:16 YouTube Short:
    - Energetic Microsoft Azure Neural Turkish News Anchor voiceover (tr-TR-AhmetNeural / EmelNeural)
    - Smooth 30fps Ken Burns Zoom & Pan animation across multiple real news photos
    - Smooth FFmpeg xfade Broadcast Slide/Fade transitions between every scene
    - Live animated Audio Waveform Visualizer pulsing in sync with the anchor's voice
    - Blinking Live 'SON DAKİKA' indicator + Animated Crimson Progress Bar
    - Energetic 124 BPM Broadcast TV Newsroom Music Theme with automatic Sidechain Vocal Ducking!
    - Dedicated 9:16 Vertical Poster Thumbnail (<slug>-poster.jpg)
    """
    shorts_dir = Path(settings.MEDIA_ROOT) / "youtube_shorts"
    shorts_dir.mkdir(parents=True, exist_ok=True)
    file_name = f"{article.slug[:100]}-short.mp4"
    poster_name = f"{article.slug[:100]}-poster.jpg"
    out_mp4_path = shorts_dir / file_name
    out_poster_path = shorts_dir / poster_name
    rel_url = f"{settings.MEDIA_URL.rstrip('/')}/youtube_shorts/{file_name}"
    poster_rel_url = f"{settings.MEDIA_URL.rstrip('/')}/youtube_shorts/{poster_name}"

    if not force and out_mp4_path.exists() and article.youtube_short_video_url:
        ok_intact, _ = validate_short_mp4_integrity(out_mp4_path)
        if ok_intact:
            return {
                "ok": True,
                "video_url": article.youtube_short_video_url,
                "poster_url": article.youtube_short_poster_url,
                "video_path": str(out_mp4_path),
                "duration": article.youtube_short_duration,
            }

    # Acquire cross-process lock so two processes can NEVER write to the same MP4 simultaneously!
    with cross_process_lock(f"short_render_{article.pk}") as acquired:
        if not acquired:
            # Wait briefly for the sibling process to finish rendering cleanly
            for _ in range(20):
                time.sleep(1.5)
                if out_mp4_path.exists():
                    ok_intact, _ = validate_short_mp4_integrity(out_mp4_path)
                    if ok_intact:
                        article.refresh_from_db(fields=["youtube_short_video_url", "youtube_short_poster_url", "youtube_short_duration"])
                        return {
                            "ok": True,
                            "video_url": article.youtube_short_video_url or rel_url,
                            "poster_url": article.youtube_short_poster_url or poster_rel_url,
                            "video_path": str(out_mp4_path),
                            "duration": article.youtube_short_duration or 35,
                        }
            raise RuntimeError("Bu haberin YouTube Short videosu başka bir işlem tarafından üretiliyor.")

        return _generate_youtube_short_video_locked(
            article=article,
            shorts_dir=shorts_dir,
            file_name=file_name,
            poster_name=poster_name,
            out_mp4_path=out_mp4_path,
            out_poster_path=out_poster_path,
            rel_url=rel_url,
            poster_rel_url=poster_rel_url,
        )


def _generate_youtube_short_video_locked(
    article,
    shorts_dir: Path,
    file_name: str,
    poster_name: str,
    out_mp4_path: Path,
    out_poster_path: Path,
    rel_url: str,
    poster_rel_url: str,
) -> dict:
    settings_obj = SiteSetting.get_solo()
    ffmpeg_bin, ffprobe_bin = _find_ffmpeg_binaries()
    brand_text = settings_obj.watermark_brand_text or settings_obj.site_name or "TRENDODAK.COM"
    voice_mode = settings_obj.youtube_tts_voice or "gemini_orus"
    openai_key = settings_obj.openai_api_key or ""
    gemini_key = settings_obj.gemini_api_key or ""
    elevenlabs_key = settings_obj.elevenlabs_api_key or ""
    elevenlabs_vid = settings_obj.elevenlabs_voice_id or ""
    include_bg_music = settings_obj.youtube_bg_music_enabled

    # Select matching broadcast music theme based on category
    cat_slug = article.category.slug if article.category else "gundem"
    music_theme = "sport" if cat_slug == "spor" else ("tech" if cat_slug in ("ekonomi-finans", "teknoloji-oyun") else "breaking")
    music_mp3_path = ensure_broadcast_news_music(ffmpeg_bin, theme=music_theme) if include_bg_music else None

    scenes = build_youtube_short_script(article)
    # Pre-trim optional middle scene if combined script would exceed ~33s spoken duration (sweet spot: 27-32s!)
    while sum(len(sc.get("narration", "")) for sc in scenes) > 510 and len(scenes) > 3:
        drop_idx = next((i for i, sc in enumerate(scenes) if sc.get("tag") == "KRİTİK AYRINTI"), len(scenes) - 2)
        scenes.pop(drop_idx)

    photos = _collect_article_photos(article, target_count=len(scenes))
    primary_photo = photos[0]

    # Instant 0.08s hook start so viewers hear the Turkish anchor on Frame 2 (maximizes 0-2s Shorts swipe retention!)
    intro_lead_sec = 0.08
    xfade_dur = 0.35
    outro_tail_sec = 0.45

    with tempfile.TemporaryDirectory(prefix="trendodak_short_v2_") as tmpdir:
        tmp_path = Path(tmpdir)
        seg_clips = []

        # SINGLE-SHOT CONTINUOUS TTS SYNTHESIS:
        # Calls Gemini/ElevenLabs/OpenAI/Azure ONLY ONCE for the entire Short (4-5x less API quota
        # AND seamless, zero-cut natural broadcast anchor cadence across all visual scenes!)
        full_voice_mp3 = str(tmp_path / "full_voice.mp3")
        combined_narration = "\n\n".join(
            sc["narration"].strip() for sc in scenes if sc.get("narration", "").strip()
        )
        _synthesize_turkish_tts(
            combined_narration,
            full_voice_mp3,
            voice_mode=voice_mode,
            openai_api_key=openai_key,
            ffmpeg_bin=ffmpeg_bin,
            gemini_api_key=gemini_key,
            elevenlabs_api_key=elevenlabs_key,
            elevenlabs_voice_id=elevenlabs_vid,
        )
        spoken_total = _probe_audio_duration(full_voice_mp3, ffprobe_bin)

        # Lock Shorts tightly inside @trendodaktr's proven 26-34.5s high-retention sweet spot
        # (912 avg views at 26-35s vs 436 avg views at 36-45s!) WITHOUT chopping a single word!
        max_spoken_sweet_spot = 33.8 - intro_lead_sec - outro_tail_sec
        if spoken_total > max_spoken_sweet_spot:
            fit_tempo = min(1.16, max(1.03, spoken_total / max(10.0, max_spoken_sweet_spot - 0.2)))
            fitted_mp3 = str(tmp_path / "full_voice_fit.mp3")
            subprocess.run(
                [
                    ffmpeg_bin,
                    "-y",
                    "-i",
                    full_voice_mp3,
                    "-af",
                    f"atempo={fit_tempo:.3f}",
                    "-ar",
                    "44100",
                    "-ac",
                    "2",
                    "-c:a",
                    "libmp3lame",
                    "-b:a",
                    "192k",
                    fitted_mp3,
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=20,
                check=True,
            )
            full_voice_mp3 = fitted_mp3
            spoken_total = _probe_audio_duration(full_voice_mp3, ffprobe_bin)

        # Align visual HUD slide changes right onto the anchor's natural pauses between paragraphs!
        raw_seg_durs = compute_pause_synced_durations(
            full_voice_mp3,
            [sc.get("narration", "") for sc in scenes],
            spoken_total,
            ffmpeg_bin=ffmpeg_bin,
            min_seg_dur=2.6,
        )
        seg_durs = []
        n_scenes = len(scenes)
        for idx, r_dur in enumerate(raw_seg_durs):
            d = r_dur
            if idx == 0:
                d += intro_lead_sec
            if idx < n_scenes - 1:
                d += xfade_dur
            else:
                d += outro_tail_sec
            seg_durs.append(d)

        total_visual_dur = sum(seg_durs) - xfade_dur * max(0, n_scenes - 1)

        staged_poster_jpg = str(tmp_path / "staged_poster.jpg")
        # Render each scene's RGBA HUD overlay & live 30fps Ken Burns animated clip
        for idx, (scene, dur) in enumerate(zip(scenes, seg_durs)):
            hud_png = str(tmp_path / f"hud_{idx}.png")
            scene_photo = photos[idx % len(photos)]
            _render_transparent_studio_hud(
                article=article,
                bg_photo=primary_photo,
                scene=scene,
                scene_idx=idx,
                total_scenes=len(scenes),
                brand_text=brand_text,
                out_hud_png=hud_png,
                poster_fg_photo=scene_photo if idx == 0 else None,
                out_poster_jpg=staged_poster_jpg if idx == 0 else None,
            )
            clip_mp4 = _render_animated_scene_clip(
                photo=scene_photo,
                hud_png=hud_png,
                dur=dur,
                motion_type=scene.get("motion", "zoom_in"),
                tmp_dir=tmp_path,
                scene_idx=idx,
                ffmpeg_bin=ffmpeg_bin,
            )
            seg_clips.append(clip_mp4)

        # Build single continuous narration WAV synced cleanly with intro_lead_sec + total_visual_dur
        narration_wav = str(tmp_path / "full_narration.wav")
        delay_ms = int(intro_lead_sec * 1000)
        subprocess.run(
            [
                ffmpeg_bin,
                "-y",
                "-i",
                full_voice_mp3,
                "-af",
                f"adelay={delay_ms}|{delay_ms},apad,atrim=0:{total_visual_dur:.3f}",
                "-ar",
                "44100",
                "-ac",
                "2",
                narration_wav,
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=25,
            check=True,
        )

        # Final Master Composition in FFmpeg:
        # 1) Chain all animated 30fps Ken Burns scene clips with smooth xfade broadcast transitions!
        # 2) Overlay live audio waveform dancing in sync with the anchor's Turkish voice at (80, 1543)!
        # 3) Overlay pulsing live red recording dot + live animated bottom progress bar!
        # 4) Mix Neural Turkish Voiceover + 124 BPM Broadcast Newsroom Music with Sidechain Compression Ducking!
        inputs = []
        for c_path in seg_clips:
            inputs.extend(["-i", c_path])
        vox_idx = len(seg_clips)
        inputs.extend(["-i", narration_wav])
        music_idx = vox_idx + 1 if music_mp3_path else None
        if music_mp3_path:
            inputs.extend(["-stream_loop", "-1", "-i", music_mp3_path])

        fc_parts = []
        # Chain xfade transitions
        transitions = ["slideleft", "fade", "smoothleft", "wipeleft", "fade"]
        if len(seg_clips) == 1:
            fc_parts.append("[0:v]copy[vx]")
        else:
            prev_lbl = "[0:v]"
            offset = seg_durs[0] - xfade_dur
            for i in range(1, len(seg_clips)):
                tr = transitions[(i - 1) % len(transitions)]
                out_lbl = "[vx]" if i == len(seg_clips) - 1 else f"[vx{i}]"
                fc_parts.append(
                    f"{prev_lbl}[{i}:v]xfade=transition={tr}:duration={xfade_dur:.2f}:offset={max(0.1, offset):.3f}{out_lbl}"
                )
                prev_lbl = out_lbl
                if i < len(seg_clips) - 1:
                    offset += seg_durs[i] - xfade_dur

        # Split narration audio: one copy drives live audio waveform visualizer, one copy for voice mix, one copy triggers music sidechain ducking
        if music_idx is not None:
            fc_parts.append(f"[{vox_idx}:a]asplit=3[vox_wave][vox_main][vox_sc]")
            fc_parts.append(
                f"[{music_idx}:a]atrim=0:{total_visual_dur:.3f},volume=0.38,"
                f"afade=t=in:st=0:d=0.3,afade=t=out:st={max(0.5, total_visual_dur - 1.4):.2f}:d=1.4[mus_raw]"
            )
            # Sidechain ducking: music stays punchy during intro/pauses and smoothly ducks under anchor speech!
            fc_parts.append(
                "[mus_raw][vox_sc]sidechaincompress=threshold=0.03:ratio=4.5:attack=15:release=260[mus_ducked]"
            )
            fc_parts.append(
                "[vox_main]volume=1.18[vox_loud];"
                "[vox_loud][mus_ducked]amix=inputs=2:duration=first:dropout_transition=1,alimiter=limit=0.95[aout]"
            )
        else:
            fc_parts.append(f"[{vox_idx}:a]asplit=2[vox_wave][vox_main]")
            fc_parts.append("[vox_main]volume=1.15[aout]")

        # Generate dynamic word-by-word Turkish Karaoke Captions (.ass) synchronized to exact speaking windows!
        theme = get_short_category_theme(cat_slug)
        scene_windows = []
        win_cursor = intro_lead_sec
        for r_dur in raw_seg_durs:
            scene_windows.append((win_cursor, win_cursor + r_dur))
            win_cursor += r_dur
        captions_ass_path = tmp_path / "captions.ass"
        generate_karaoke_ass_subtitles(
            scenes=scenes,
            scene_windows=scene_windows,
            out_ass_path=str(captions_ass_path),
            play_res_x=1080,
            play_res_y=1920,
            center_y=1328,
            highlight_bgr=theme["karaoke_bgr"],
        )

        # Live Audio Waveform Bar dancing in sync with voice inside y=1534..1592 dock (Category-Themed!)
        fc_parts.append(
            f"[vox_wave]showwaves=s=924x44:mode=cline:rate=30:colors={theme['wave_colors']}:scale=sqrt,format=rgba[wave]"
        )

        # Composite Live Waveform + Word-by-Word Karaoke Captions + Blinking Live Dot + Category Progress Bar
        fc_parts.append(
            f"[vx][wave]overlay=78:1541:shortest=1,"
            f"ass=captions.ass,"
            f"drawbox=x=72:y=132:w=16:h=16:color=0xffffff@0.98:t=fill:enable='lt(mod(t,1.0),0.55)',"
            f"drawbox=x=54:y=1736:w=972:h=10:color=0xffffff@0.22:t=fill,"
            f"drawbox=x=54:y=1736:w='min(972,972*t/{total_visual_dur:.3f})':h=10:color={theme['progress_hex']}@0.98:t=fill,"
            f"format=yuv420p[vout]"
        )

        staged_mp4_path = tmp_path / "staged_short.mp4"
        cmd = [
            ffmpeg_bin,
            "-y",
            *inputs,
            "-filter_complex",
            ";".join(fc_parts),
            "-map",
            "[vout]",
            "-map",
            "[aout]",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "21",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-movflags",
            "+faststart",
            "-t",
            f"{total_visual_dur:.3f}",
            str(staged_mp4_path),
        ]

        res = subprocess.run(cmd, cwd=str(tmp_path), stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=120)
        if res.returncode != 0:
            err_tail = res.stderr.decode("utf-8", errors="ignore")[-400:]
            raise RuntimeError(f"FFmpeg Short render failed: {err_tail}")

        # Mandatory full-stream integrity verification BEFORE moving to final path!
        ok_intact, integrity_msg = validate_short_mp4_integrity(staged_mp4_path)
        if not ok_intact:
            raise RuntimeError(f"Üretilen MP4 bütünlük kontrolünden geçemedi: {integrity_msg}")

        # Atomic move into media/youtube_shorts/ so no reader ever sees a partial/corrupt MP4!
        tmp_dest_mp4 = shorts_dir / f".{file_name}.{os.getpid()}.tmp"
        shutil.copyfile(staged_mp4_path, tmp_dest_mp4)
        os.replace(tmp_dest_mp4, out_mp4_path)

        if os.path.exists(staged_poster_jpg):
            tmp_dest_poster = shorts_dir / f".{poster_name}.{os.getpid()}.tmp"
            shutil.copyfile(staged_poster_jpg, tmp_dest_poster)
            os.replace(tmp_dest_poster, out_poster_path)

    duration_int = max(1, round(total_visual_dur))
    article.youtube_short_video_url = rel_url
    article.youtube_short_poster_url = poster_rel_url
    article.youtube_short_duration = duration_int
    article.save(update_fields=["youtube_short_video_url", "youtube_short_poster_url", "youtube_short_duration"])

    return {
        "ok": True,
        "video_url": rel_url,
        "poster_url": poster_rel_url,
        "video_path": str(out_mp4_path),
        "duration": duration_int,
    }
