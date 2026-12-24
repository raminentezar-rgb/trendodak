from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import textwrap

from bs4 import BeautifulSoup
from django.conf import settings
from django.utils import timezone
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter
import requests

from news.models import DailyDigestVideo, NewsArticle, SiteSetting
from news.services.image_watermark import _center_crop_resize, _load_turkish_font
from news.services.news_music import ensure_broadcast_news_music
from news.services.process_lock import cross_process_lock
from news.services.turkish_guard import (
    ensure_turkish_text,
    has_non_latin_script,
    is_strictly_turkish,
    strip_non_latin_fragments,
)
from news.services.turkish_speech import (
    clean_editorial_turkish_headline,
    compute_pause_synced_durations,
    normalize_turkish_for_speech,
)
from news.services.viral_selector import (
    _extract_topic_tokens,
    calculate_viral_shorts_score,
    is_livestream_clickbait,
    is_seo_question_spam,
)
from news.services.youtube_shorts import (
    _clean_for_speech,
    _collect_article_photos,
    _find_ffmpeg_binaries,
    _probe_audio_duration,
    _synthesize_turkish_tts,
    validate_short_mp4_integrity,
)

TURKISH_MONTHS = {
    1: "Ocak",
    2: "Şubat",
    3: "Mart",
    4: "Nisan",
    5: "Mayıs",
    6: "Haziran",
    7: "Temmuz",
    8: "Ağustos",
    9: "Eylül",
    10: "Ekim",
    11: "Kasım",
    12: "Aralık",
}

STORY_TRANSITION_INTROS = [
    "İlk haberimiz {cat} gündeminden.",
    "İkinci önemli başlığımıza geçiyoruz.",
    "Günün üçüncü kritik gelişmesi {cat} alanından.",
    "Dördüncü sırada dikkat çeken bir haber var.",
    "Beşinci ve önemli bir diğer gelişmeye bakalım.",
    "Altıncı başlığımızla devam ediyoruz.",
    "Ve günün son kritik gelişmesi.",
]


def format_turkish_date(d: date) -> str:
    return f"{d.day} {TURKISH_MONTHS.get(d.month, '')} {d.year}"


def _format_chapter_ts(seconds: float) -> str:
    sec = max(0, int(round(seconds)))
    return f"{sec // 60:02d}:{sec % 60:02d}"


def _draw_broadcast_globe(draw: ImageDraw.ImageDraw, cx: float, cy: float, r: float, color=(244, 63, 94, 255)):
    w_out = max(2, int(round(r * 0.17)))
    w_in = max(2, int(round(r * 0.12)))
    draw.ellipse([cx - r, cy - r, cx + r, cy + r], outline=color, width=w_out)
    rx = r * 0.48
    draw.ellipse([cx - rx, cy - r, cx + rx, cy + r], outline=color, width=w_in)
    draw.line([(cx - r + 2, cy), (cx + r - 2, cy)], fill=color, width=w_in)


def _draw_bold_t(draw: ImageDraw.ImageDraw, x: float, y: float, w: float, h: float, color=(255, 255, 255, 255)):
    bar_h = h * 0.24
    stem_w = w * 0.37
    sx0 = x + (w - stem_w) / 2.0
    poly = [
        (x, y), (x + w, y), (x + w, y + bar_h), (sx0 + stem_w, y + bar_h),
        (sx0 + stem_w, y + h), (sx0, y + h), (sx0, y + bar_h), (x, y + bar_h),
    ]
    draw.polygon(poly, fill=color)


def _extract_article_detail_sentences(article: NewsArticle) -> tuple[str, str]:
    """
    Extracts two distinct, crisp, 100% pure Turkish broadcast narration blocks for a story:
      - part_a: Clean headline + lead summary (~15-20s spoken)
      - part_b: Deeper factual details from key_points & body paragraphs (~16-22s spoken)
    """
    title_tr = clean_editorial_turkish_headline(strip_non_latin_fragments(ensure_turkish_text(_clean_for_speech(article.title))))
    summary_tr = strip_non_latin_fragments(ensure_turkish_text(_clean_for_speech(article.summary)))

    # Split summary into clean sentences
    sum_sents = [s.strip() for s in re.split(r"(?<=[.!?])\s+", summary_tr) if len(s.strip()) >= 25]
    lead_block = ""
    if sum_sents:
        lead_block = sum_sents[0]
        if len(lead_block) < 110 and len(sum_sents) >= 2:
            lead_block = f"{lead_block} {sum_sents[1]}"
    lead_block = lead_block[:240].strip()

    # Collect deeper factual detail sentences from body paragraphs & key_points
    detail_candidates = []
    if article.content_html:
        soup = BeautifulSoup(article.content_html, "html.parser")
        for p in soup.find_all("p"):
            txt = strip_non_latin_fragments(ensure_turkish_text(_clean_for_speech(p.get_text(" ", strip=True))))
            if (
                len(txt) >= 65
                and is_strictly_turkish(txt)
                and "google trends" not in txt.lower()
                and "arama hacmine" not in txt.lower()
                and txt[:30].lower() not in lead_block.lower()
                and txt[:30].lower() not in title_tr.lower()
            ):
                detail_candidates.append(txt)
            if len(detail_candidates) >= 4:
                break

    if not detail_candidates and article.key_points:
        for kp in article.key_points:
            txt = strip_non_latin_fragments(ensure_turkish_text(_clean_for_speech(str(kp))))
            if len(txt) >= 35 and is_strictly_turkish(txt) and txt[:25].lower() not in title_tr.lower():
                detail_candidates.append(txt)

    detail_block = ""
    for cand in detail_candidates:
        sents = [s.strip() for s in re.split(r"(?<=[.!?])\s+", cand) if len(s.strip()) >= 30]
        for s in sents:
            if not detail_block:
                detail_block = s
            elif len(detail_block) + len(s) + 1 <= 260:
                detail_block = f"{detail_block} {s}"
            else:
                break
        if len(detail_block) >= 135:
            break

    if not detail_block:
        cat_name = article.category.name if article.category else "Türkiye"
        detail_block = (
            f"{cat_name} gündeminde geniş yankı uyandıran gelişmeyle ilgili yeni açıklamalar ve resmi detaylar "
            f"Trend Odak haber merkezinden anlık olarak aktarılmaya devam ediyor."
        )

    return lead_block[:250], detail_block[:270]


def select_top_stories_for_daily_digest(count: int = 5) -> list[NewsArticle]:
    """
    Selects the top `count` (3..7) highest-viral, 100% pure Turkish, topic-diverse stories
    from the last 30 hours (expanding to 72h if needed) for tonight's 16:9 Evening News Bulletin.
    """
    count = max(3, min(7, int(count or 5)))
    now = timezone.now()
    pool = list(
        NewsArticle.objects.filter(is_published=True, published_at__gte=now - timedelta(hours=30))
        .select_related("category", "trending_topic")
        .order_by("-published_at")[:80]
    )
    if len(pool) < count * 2:
        pool = list(
            NewsArticle.objects.filter(is_published=True, published_at__gte=now - timedelta(hours=72))
            .select_related("category", "trending_topic")
            .order_by("-published_at")[:80]
        )

    # Proven high-search deep-dive themes for 16:9 Özel Analiz (prioritizes Emekli Maaşı, F-35/S-400, Süper Lig analysis!)
    deep_dive_gold_keywords = (
        "emekli maaşı", "asgari ücret", "kabine", "maaş zammı", "f-35", "s-400",
        "bayraktar", "kaan", "trump", "erdoğan", "deprem", "altın", "dolar",
        "galatasaray", "fenerbahçe", "beşiktaş", "trabzonspor", "arda güler",
    )
    scored = []
    for art in pool:
        title_s = art.title or ""
        if has_non_latin_script(title_s) or not is_strictly_turkish(title_s):
            continue
        if is_livestream_clickbait(f"{title_s} {art.focus_keyword or ''}"):
            continue
        if is_seo_question_spam(title_s, art.summary or ""):
            continue
        sc, _ = calculate_viral_shorts_score(art)
        if sc > 0:
            low_t = title_s.replace("İ", "i").replace("I", "ı").lower()
            if any(k in low_t for k in deep_dive_gold_keywords):
                sc = min(108, sc + 8)
            scored.append((sc, art))

    scored.sort(key=lambda x: (x[0], x[1].published_at), reverse=True)

    selected: list[NewsArticle] = []
    chosen_token_sets: list[set[str]] = []
    cat_counts: dict[int | None, int] = {}

    for _, art in scored:
        if len(selected) >= count:
            break
        tokens = _extract_topic_tokens(f"{art.title} {art.focus_keyword}")
        # Skip duplicate / overlapping story topics
        is_dup = False
        for prev in chosen_token_sets:
            overlap = len(tokens & prev)
            jaccard = overlap / max(1, len(tokens | prev))
            if overlap >= 3 or jaccard >= 0.40:
                is_dup = True
                break
        if is_dup:
            continue

        # Enforce category diversity (max 2 per category when plenty of stories exist)
        if cat_counts.get(art.category_id, 0) >= 2 and len(scored) > count * 2:
            continue

        selected.append(art)
        chosen_token_sets.append(tokens)
        cat_counts[art.category_id] = cat_counts.get(art.category_id, 0) + 1

    # Fallback fill if strict diversity left fewer than `count`
    if len(selected) < count:
        sel_ids = {a.id for a in selected}
        for _, art in scored:
            if len(selected) >= count:
                break
            if art.id not in sel_ids:
                selected.append(art)
                sel_ids.add(art.id)

    return selected


def _render_digest_intro_outro_slate(
    mode: str,
    date_tr: str,
    stories: list[NewsArticle],
    hero_photo: Image.Image,
    out_png: str,
):
    """Renders crisp 1920x1080 Full HD TV Studio Intro Rundown or Outro Sign-Off frame."""
    W, H = 1920, 1080
    bg = _center_crop_resize(hero_photo, W, H).filter(ImageFilter.GaussianBlur(radius=28))
    bg = ImageEnhance.Brightness(bg).enhance(0.20)
    canvas = bg.convert("RGBA")

    # Rich obsidian-crimson studio wash
    wash = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    wdraw = ImageDraw.Draw(wash)
    wdraw.rectangle([0, 0, W, H], fill=(7, 11, 22, 185))
    wdraw.polygon([(1200, 0), (W, 0), (W, H), (900, H)], fill=(225, 29, 72, 26))
    # Subtle wireframe globe watermark
    _draw_broadcast_globe(wdraw, 1680, 540, 340, color=(244, 63, 94, 34))
    # Top & bottom crimson broadcast bars
    wdraw.rectangle([0, 0, W, 10], fill=(225, 29, 72, 255))
    wdraw.rectangle([0, H - 10, W, H], fill=(225, 29, 72, 255))
    canvas = Image.alpha_composite(canvas, wash)
    draw = ImageDraw.Draw(canvas)

    f_title_xl = _load_turkish_font(84, bold=True)
    f_title_lg = _load_turkish_font(52, bold=True)
    f_sub = _load_turkish_font(32, bold=True)
    f_item = _load_turkish_font(28, bold=True)
    f_badge = _load_turkish_font(24, bold=True)

    # Top-left Style #4 T🌐 emblem + TRENDODAK brand header
    bx, by, bs = 88, 72, 86
    draw.rounded_rectangle([bx, by, bx + bs, by + bs], radius=20, fill=(225, 29, 72, 255))
    draw.rounded_rectangle([bx, by, bx + bs, by + int(bs * 0.90)], radius=18, fill=(9, 13, 22, 255))
    _draw_bold_t(draw, bx + 13, by + 22, 26, 36, (255, 255, 255, 255))
    _draw_broadcast_globe(draw, bx + 58, by + 40, 17, (244, 63, 94, 255))
    draw.text((bx + 106, by + 6), "TRENDODAK", font=_load_turkish_font(46, bold=True), fill=(255, 255, 255, 255))
    draw.text((bx + 108, by + 56), "ANA HABER BÜLTENİ  •  TÜRKİYE & DÜNYA", font=_load_turkish_font(20, bold=True), fill=(251, 113, 133, 255))

    # Date pill top-right
    date_pill = f"  {date_tr.upper()}  •  GÜNÜN ÖZETİ  "
    dp_w = int(draw.textlength(date_pill, font=f_badge)) + 48
    draw.rounded_rectangle([W - 88 - dp_w, 86, W - 88, 138], radius=26, fill=(225, 29, 72, 240))
    draw.text((W - 88 - dp_w + 24, 98), date_pill, font=f_badge, fill=(255, 255, 255, 255))

    if mode == "intro":
        # Left Studio Hero Column
        draw.rounded_rectangle([88, 240, 390, 292], radius=26, fill=(225, 29, 72, 55), outline=(244, 63, 94, 220), width=2)
        draw.ellipse([110, 258, 126, 274], fill=(244, 63, 94, 255))
        draw.text((140, 252), "7/24 CANLI BÜLTEN", font=f_badge, fill=(255, 228, 230, 255))

        draw.text((88, 322), "GÜNÜN", font=f_title_xl, fill=(255, 255, 255, 255))
        draw.text((88, 412), "ÖZETİ.", font=f_title_xl, fill=(244, 63, 94, 255))
        draw.text((88, 530), f"{date_tr} Türkiye Gündemine", font=f_sub, fill=(226, 232, 240, 255))
        draw.text((88, 574), f"Damga Vuran {len(stories)} Kritik Gelişme", font=f_sub, fill=(251, 191, 36, 255))

        # Featured mini hero preview card bottom-left
        preview_w, preview_h = 640, 310
        pf = _center_crop_resize(hero_photo, preview_w, preview_h).convert("RGBA")
        draw.rounded_rectangle([84, 650, 84 + preview_w + 8, 650 + preview_h + 8], radius=22, fill=(225, 29, 72, 230))
        canvas.paste(pf, (88, 654))
        draw = ImageDraw.Draw(canvas)

        # Right Half: Numbered 5-Story Headline Rundown Cards
        rx0, rx1 = 800, W - 88
        draw.text((rx0, 220), "BÜLTEN BAŞLIKLARI", font=_load_turkish_font(26, bold=True), fill=(251, 191, 36, 255))
        card_y = 270
        card_gap = 18
        avail_h = 700
        card_h = min(124, int((avail_h - card_gap * (len(stories) - 1)) / max(1, len(stories))))

        for idx, art in enumerate(stories, start=1):
            draw.rounded_rectangle(
                [rx0, card_y, rx1, card_y + card_h],
                radius=18,
                fill=(15, 23, 42, 228),
                outline=(244, 63, 94, 150) if idx == 1 else (148, 163, 184, 72),
                width=2,
            )
            # Number badge
            draw.rounded_rectangle([rx0 + 18, card_y + 18, rx0 + 82, card_y + card_h - 18], radius=14, fill=(225, 29, 72, 255))
            draw.text((rx0 + 32, card_y + (card_h - 36) // 2), f"{idx:02d}", font=_load_turkish_font(30, bold=True), fill=(255, 255, 255, 255))

            cat_lbl = (art.category.name if art.category else "GÜNDEM").upper()
            draw.text((rx0 + 102, card_y + 14), cat_lbl, font=_load_turkish_font(18, bold=True), fill=(251, 113, 133, 255))
            clean_t = clean_editorial_turkish_headline(strip_non_latin_fragments(ensure_turkish_text(art.title)))
            lines = textwrap.wrap(clean_t, width=54)[:2]
            ty = card_y + 42
            for ln in lines:
                draw.text((rx0 + 102, ty), ln, font=f_item, fill=(248, 250, 252, 255))
                ty += 34
            card_y += card_h + card_gap
    else:
        # Clean Broadcast Outro Sign-Off Card
        cx = W // 2
        t1 = "İZLEDİĞİNİZ İÇİN TEŞEKKÜRLER"
        t2 = "ABONE OLUN • BİLDİRİMLERİ AÇIN"
        t3 = "Anlık Son Dakika Haberleri:  TRENDODAK.COM"
        w1 = draw.textlength(t1, font=f_title_lg)
        w2 = draw.textlength(t2, font=_load_turkish_font(62, bold=True))
        w3 = draw.textlength(t3, font=f_sub)

        draw.rounded_rectangle([cx - 560, 320, cx + 560, 740], radius=32, fill=(15, 23, 42, 235), outline=(244, 63, 94, 210), width=3)
        draw.text((cx - w1 / 2, 380), t1, font=f_title_lg, fill=(255, 255, 255, 255))
        draw.rounded_rectangle([cx - 220, 464, cx + 220, 472], radius=4, fill=(225, 29, 72, 255))
        draw.text((cx - w2 / 2, 505), t2, font=_load_turkish_font(62, bold=True), fill=(251, 191, 36, 255))
        draw.text((cx - w3 / 2, 620), t3, font=f_sub, fill=(226, 232, 240, 255))

    canvas.convert("RGB").save(out_png, format="PNG")


def build_focused_deep_dive_chapters(hero_article: NewsArticle, api_key: str = "") -> dict:
    """
    Transforms the #1 highest-viral Turkish story of the day into a cohesive, deeply informative,
    searchable 5-chapter 16:9 YouTube TV Special Report ('Özel Analiz', ~2.5-3.5 minutes)
    strictly focused on ONE single high-CTR topic (e.g. Emekli Maaşı, F-35/S-400, Süper Lig, Deprem).
    Returns:
      {
        "thumb_hook": "PUNCHY 3-5 WORD HOOK",
        "yt_title_core": "Searchable clean Turkish title matching thumbnail 100%",
        "chapters": [
          {"tag": "...", "sidebar_title": "...", "subtitle": "...", "narration": "...", "chapter_title": "..."},
          ... (5 chapters)
        ],
      }
    """
    clean_title = clean_editorial_turkish_headline(
        strip_non_latin_fragments(ensure_turkish_text(_clean_for_speech(hero_article.title)))
    )
    summary_tr = strip_non_latin_fragments(ensure_turkish_text(_clean_for_speech(hero_article.summary)))
    cat_name = hero_article.category.name if hero_article.category else "Türkiye Gündemi"

    # Extract clean source paragraphs, key points & FAQs for grounding
    body_paras = []
    if hero_article.content_html:
        soup = BeautifulSoup(hero_article.content_html, "html.parser")
        for p in soup.find_all("p"):
            txt = strip_non_latin_fragments(ensure_turkish_text(_clean_for_speech(p.get_text(" ", strip=True))))
            if (
                len(txt) >= 50
                and is_strictly_turkish(txt)
                and "google trends" not in txt.lower()
                and "arama hacmi" not in txt.lower()
            ):
                body_paras.append(txt)
            if len(body_paras) >= 8:
                break

    kps = []
    if isinstance(hero_article.key_points, list):
        for kp in hero_article.key_points[:5]:
            t = strip_non_latin_fragments(ensure_turkish_text(_clean_for_speech(str(kp))))
            if len(t) >= 25 and is_strictly_turkish(t) and "google trends" not in t.lower():
                kps.append(t)

    faqs = []
    if isinstance(hero_article.faq_items, list):
        for fq in hero_article.faq_items[:3]:
            if isinstance(fq, dict) and fq.get("answer"):
                ans = strip_non_latin_fragments(ensure_turkish_text(_clean_for_speech(str(fq["answer"]))))
                if len(ans) >= 35 and is_strictly_turkish(ans) and "google trends" not in ans.lower():
                    faqs.append(ans)

    # Tier 1: Gemini 3.5 Flash Lite structured 5-chapter Turkish TV analysis script (2.5-3.2 min)
    key = (api_key or "").strip()
    if key and len(key) >= 20:
        grounding = {
            "headline": clean_title,
            "category": cat_name,
            "summary": summary_tr[:500],
            "key_points": kps[:4],
            "paragraphs": body_paras[:5],
            "faqs": faqs[:2],
        }
        prompt = (
            "Sen Türkiye'nin en yüksek izlenen YouTube haber kanalının baş editörü ve TV ana haber spikerisin. "
            "SADECE aşağıdaki TEK haber dosyası üzerine, YouTube'da arama (Search) ve yüksek izlenme süresi (Watch Time) "
            "getirecek 5 bölümlük, toplam 2.5-3.2 dakikalık (%100 akıcı İstanbul Türkçesi) özel haber analiz senaryosu yaz.\n"
            "KURALLAR:\n"
            "1) Kesinlikle 'İyi akşamlar, günün özetine hoş geldiniz' gibi yavaş giriş yapma! 1. bölüm ilk saniyede çarpıcı bilgiyle başlasın.\n"
            "2) Sadece verilen gerçek bilgilere ve bağlama sadık kal, uydurma rakam veya sahte açıklama ekleme.\n"
            "3) Her bölümün 'narration' metni yaklaşık 70-95 kelime (35-42 saniye konuşma) olsun; toplam 5 bölüm ~380-450 kelime.\n"
            "4) 5. bölümün sonunda izleyicilere konuyla ilgili yorum sorusu sor ve kanala abone olmalarını iste.\n"
            "5) Yanıtı SADECE geçerli JSON olarak döndür:\n"
            "{\n"
            '  "thumb_hook": "KAVRAMI ANINDA ANLATAN 3-5 KELİMELİK DEV KAPAK BAŞLIĞI (BÜYÜK HARF)",\n'
            '  "yt_title_core": "YouTube aramalarında çıkacak, kapakla %100 uyumlu 55-72 karakterlik çarpıcı Türkçe başlık",\n'
            '  "chapters": [\n'
            '    {"tag": "SON DAKİKA", "sidebar_title": "Son Dakika Gelişmesi", "subtitle": "Ekranda alt bantta görünecek 1-2 cümlelik net özet (max 150 karakter)", "narration": "Spikerin okuyacağı 70-95 kelimelik akıcı metin", "chapter_title": "Son Dakika Gelişmesi"},\n'
            '    {"tag": "PERDE ARKASI", "sidebar_title": "Olayın Perde Arkası", "subtitle": "...", "narration": "...", "chapter_title": "Olayın Perde Arkası"},\n'
            '    {"tag": "KRİTİK DETAYLAR", "sidebar_title": "Kritik Detaylar ve Açıklamalar", "subtitle": "...", "narration": "...", "chapter_title": "Kritik Detaylar ve Açıklamalar"},\n'
            '    {"tag": "GÜNDEME ETKİSİ", "sidebar_title": "Türkiye ve Gündeme Etkisi", "subtitle": "...", "narration": "...", "chapter_title": "Türkiye ve Gündeme Etkisi"},\n'
            '    {"tag": "SIRADA NE VAR?", "sidebar_title": "Sırada Ne Var? Değerlendirme", "subtitle": "...", "narration": "...", "chapter_title": "Sırada Ne Var?"}\n'
            "  ]\n"
            "}\n\n"
            f"HABER VERİLERİ:\n{json.dumps(grounding, ensure_ascii=False)}"
        )
        headers = {"Content-Type": "application/json", "x-goog-api-key": key}
        body = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0.35, "responseMimeType": "application/json"},
        }
        for model_name in ("gemini-3.5-flash-lite", "gemini-flash-lite-latest", "gemini-2.5-flash-lite"):
            try:
                resp = requests.post(
                    f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent",
                    headers=headers,
                    json=body,
                    timeout=28,
                )
                if resp.status_code != 200:
                    continue
                parts = resp.json()["candidates"][0]["content"]["parts"]
                txt_out = next(
                    (p["text"] for p in parts if isinstance(p, dict) and not p.get("thought") and p.get("text")),
                    parts[-1].get("text", ""),
                )
                parsed = json.loads(txt_out)
                chaps = parsed.get("chapters") or []
                if isinstance(chaps, list) and len(chaps) >= 4:
                    clean_chaps = []
                    for c in chaps[:5]:
                        narr = normalize_turkish_for_speech(
                            strip_non_latin_fragments(ensure_turkish_text(_clean_for_speech(str(c.get("narration", "")))))
                        )
                        if len(narr) < 60 or not is_strictly_turkish(narr):
                            continue
                        clean_chaps.append(
                            {
                                "tag": strip_non_latin_fragments(str(c.get("tag", "ÖZEL ANALİZ")))[:24].upper(),
                                "sidebar_title": strip_non_latin_fragments(str(c.get("sidebar_title", "Analiz")))[:48],
                                "subtitle": strip_non_latin_fragments(ensure_turkish_text(str(c.get("subtitle", ""))))[:165],
                                "narration": narr[:780],
                                "chapter_title": strip_non_latin_fragments(str(c.get("chapter_title", "Bölüm")))[:68],
                            }
                        )
                    if len(clean_chaps) >= 4:
                        yt_core = clean_editorial_turkish_headline(
                            strip_non_latin_fragments(ensure_turkish_text(str(parsed.get("yt_title_core") or clean_title)))
                        )
                        thumb_hk = strip_non_latin_fragments(
                            ensure_turkish_text(str(parsed.get("thumb_hook") or yt_core))
                        )
                        if len(yt_core) > 76:
                            yt_core = yt_core[:76].rsplit(" ", 1)[0].rstrip(",;:-")
                        fallback_core = clean_title[:76].rsplit(" ", 1)[0].rstrip(",;:-") if len(clean_title) > 76 else clean_title
                        return {
                            "thumb_hook": thumb_hk[:64],
                            "yt_title_core": yt_core if is_strictly_turkish(yt_core) else fallback_core,
                            "chapters": clean_chaps,
                        }
            except Exception:
                continue

    # Tier 2: Deterministic Pure-Turkish 5-Chapter Fallback from Article Body & FAQs
    lead_txt, detail_txt = _extract_article_detail_sentences(hero_article)
    p1 = body_paras[0] if len(body_paras) > 0 else summary_tr
    p2 = body_paras[1] if len(body_paras) > 1 else detail_txt
    p3 = body_paras[2] if len(body_paras) > 2 else (kps[0] if kps else detail_txt)
    p4 = body_paras[3] if len(body_paras) > 3 else (faqs[0] if faqs else f"{cat_name} gündemindeki bu kritik gelişme kamuoyunda geniş yankı uyandırdı.")

    fallback_chaps = [
        {
            "tag": "SON DAKİKA",
            "sidebar_title": "Son Dakika Gelişmesi",
            "subtitle": lead_txt[:165],
            "narration": normalize_turkish_for_speech(f"Son dakika gelişmesi! {clean_title}. {lead_txt}"),
            "chapter_title": "Son Dakika Gelişmesi",
        },
        {
            "tag": "PERDE ARKASI",
            "sidebar_title": "Olayın Perde Arkası",
            "subtitle": p1[:165],
            "narration": normalize_turkish_for_speech(f"Gelişmenin perde arkasında neler yaşanıyor? {p1}"),
            "chapter_title": "Olayın Perde Arkası",
        },
        {
            "tag": "KRİTİK DETAYLAR",
            "sidebar_title": "Kritik Detaylar ve Açıklamalar",
            "subtitle": p2[:165],
            "narration": normalize_turkish_for_speech(f"Resmi kaynaklara yansıyan en kritik ayrıntılar şöyle: {p2}"),
            "chapter_title": "Kritik Detaylar ve Açıklamalar",
        },
        {
            "tag": "GÜNDEME ETKİSİ",
            "sidebar_title": "Türkiye ve Gündeme Etkisi",
            "subtitle": p3[:165],
            "narration": normalize_turkish_for_speech(f"Peki bu karar ve gelişme Türkiye gündemini nasıl etkileyecek? {p3}"),
            "chapter_title": "Türkiye ve Gündeme Etkisi",
        },
        {
            "tag": "SIRADA NE VAR?",
            "sidebar_title": "Sırada Ne Var? Değerlendirme",
            "subtitle": "Siz bu gelişme hakkında ne düşünüyorsunuz? Yorumlarda paylaşın!",
            "narration": normalize_turkish_for_speech(
                f"{p4} Siz bu gelişme hakkında ne düşünüyorsunuz? Görüşlerinizi yorumlarda yazmayı, "
                f"anlık son dakika analizlerini kaçırmamak için Trend Odak kanalına abone olmayı unutmayın."
            ),
            "chapter_title": "Sırada Ne Var?",
        },
    ]
    return {
        "thumb_hook": clean_title[:56],
        "yt_title_core": clean_title[:78],
        "chapters": fallback_chaps,
    }


def _render_story_widescreen_hud(
    story_idx: int,
    stories: list[NewsArticle],
    article: NewsArticle,
    subtitle_text: str,
    sub_tag: str,
    date_tr: str,
    bg_photo: Image.Image,
    out_hud_png: str,
    sidebar_items: list[str] | None = None,
    header_badge_text: str = "ÖZEL ANALİZ",
):
    """
    Renders a 1920x1080 RGBA Turkish TV Broadcast Studio Overlay with a transparent
    1420x674 widescreen cinema window at (56, 112, 1476, 786) so FFmpeg's live Ken Burns
    animated photo shines through cleanly!
    """
    W, H = 1920, 1080
    box_x, box_y, box_w, box_h = 56, 112, 1420, 674

    bg = _center_crop_resize(bg_photo, W, H).filter(ImageFilter.GaussianBlur(radius=30))
    bg = ImageEnhance.Brightness(bg).enhance(0.22)
    canvas = bg.convert("RGBA")

    wash = Image.new("RGBA", (W, H), (8, 12, 24, 192))
    canvas = Image.alpha_composite(canvas, wash)
    draw = ImageDraw.Draw(canvas)

    f_badge = _load_turkish_font(22, bold=True)
    f_small = _load_turkish_font(19, bold=True)
    f_head = _load_turkish_font(36, bold=True)
    f_sub = _load_turkish_font(26, bold=True)
    f_side = _load_turkish_font(19, bold=True)

    total_items = len(sidebar_items) if sidebar_items else len(stories)

    # 1. TOP BROADCAST HEADER BAR (y=24..88)
    draw.rounded_rectangle([56, 26, 285, 82], radius=12, fill=(225, 29, 72, 250))
    draw.ellipse([76, 46, 92, 62], fill=(255, 255, 255, 130))
    draw.text((104, 40), header_badge_text[:15], font=f_badge, fill=(255, 255, 255, 255))

    step_txt = f"BÖLÜM {story_idx + 1} / {total_items}" if sidebar_items else f"HABER {story_idx + 1} / {total_items}"
    step_w = int(draw.textlength(step_txt, font=f_badge)) + 40
    draw.rounded_rectangle([299, 26, 299 + step_w, 82], radius=12, fill=(15, 23, 42, 240), outline=(251, 191, 36, 210), width=2)
    draw.text((319, 40), step_txt, font=f_badge, fill=(251, 191, 36, 255))

    cat_name = (article.category.name if article.category else "GÜNDEM").upper()[:18]
    cat_w = int(draw.textlength(cat_name, font=f_badge)) + 40
    cx0 = 299 + step_w + 14
    draw.rounded_rectangle([cx0, 26, cx0 + cat_w, 82], radius=12, fill=(15, 23, 42, 235), outline=(148, 163, 184, 110), width=2)
    draw.text((cx0 + 20, 40), cat_name, font=f_badge, fill=(248, 250, 252, 255))

    # Top-right TRENDODAK + Date Pill
    brand_txt = f"TRENDODAK  •  ÖZEL DOSYA  •  {date_tr.upper()}"
    bw = int(draw.textlength(brand_txt, font=f_badge)) + 74
    bx1 = W - 56
    bx0 = bx1 - bw
    draw.rounded_rectangle([bx0, 26, bx1, 82], radius=12, fill=(9, 13, 22, 245), outline=(225, 29, 72, 220), width=2)
    _draw_broadcast_globe(draw, bx0 + 30, 54, 14, (244, 63, 94, 255))
    draw.text((bx0 + 54, 40), brand_txt, font=f_badge, fill=(255, 255, 255, 255))

    # 2. CRIMSON FRAME AROUND WIDESCREEN VIDEO WINDOW
    draw.rounded_rectangle([box_x - 5, box_y - 5, box_x + box_w + 5, box_y + box_h + 5], radius=24, fill=(225, 29, 72, 225))

    # 3. RIGHT BROADCAST RUNDOWN SIDEBAR (x=1500..1864, y=112..786)
    sx0, sx1 = 1500, 1864
    draw.rounded_rectangle([sx0, 112, sx1, 786], radius=20, fill=(10, 15, 28, 238), outline=(148, 163, 184, 72), width=2)
    draw.text((sx0 + 20, 128), "DOSYA AKIŞI" if sidebar_items else "BÜLTEN AKIŞI", font=_load_turkish_font(20, bold=True), fill=(251, 191, 36, 255))
    draw.line([(sx0 + 20, 160), (sx1 - 20, 160)], fill=(255, 255, 255, 35), width=2)

    ry = 176
    r_gap = 14
    labels_list = (
        sidebar_items
        if sidebar_items
        else [clean_editorial_turkish_headline(strip_non_latin_fragments(ensure_turkish_text(st_art.title))) for st_art in stories]
    )
    r_h = min(108, int((590 - r_gap * (len(labels_list) - 1)) / max(1, len(labels_list))))
    for i, item_title in enumerate(labels_list):
        is_active = i == story_idx
        is_done = i < story_idx
        fill_c = (225, 29, 72, 55) if is_active else (15, 23, 42, 200)
        out_c = (244, 63, 94, 240) if is_active else ((16, 185, 129, 130) if is_done else (100, 116, 139, 65))
        draw.rounded_rectangle([sx0 + 16, ry, sx1 - 16, ry + r_h], radius=12, fill=fill_c, outline=out_c, width=2)

        num_bg = (225, 29, 72, 255) if is_active else ((16, 185, 129, 220) if is_done else (51, 65, 85, 220))
        draw.rounded_rectangle([sx0 + 26, ry + 14, sx0 + 62, ry + 50], radius=8, fill=num_bg)
        draw.text((sx0 + 35, ry + 20), f"{i + 1}", font=_load_turkish_font(21, bold=True), fill=(255, 255, 255, 255))

        wrapped = textwrap.wrap(item_title, width=24)[:3]
        ty = ry + 16
        t_col = (255, 255, 255, 255) if is_active else (148, 163, 184, 235)
        for wl in wrapped:
            draw.text((sx0 + 74, ty), wl, font=f_side, fill=t_col)
            ty += 25
        ry += r_h + r_gap

    # 4. BOTTOM TV BROADCAST LOWER-THIRD CHYRON (y=808..1034)
    draw.rounded_rectangle([56, 808, 1476, 1034], radius=20, fill=(10, 15, 28, 244), outline=(244, 63, 94, 185), width=2)
    draw.rounded_rectangle([56, 808, 70, 1034], radius=6, fill=(225, 29, 72, 255))

    tag_w = int(draw.textlength(sub_tag, font=f_small)) + 32
    draw.rounded_rectangle([88, 822, 88 + tag_w, 854], radius=8, fill=(225, 29, 72, 255))
    draw.text((104, 826), sub_tag, font=f_small, fill=(255, 255, 255, 255))

    clean_head = clean_editorial_turkish_headline(strip_non_latin_fragments(ensure_turkish_text(article.title)))
    head_lines = textwrap.wrap(clean_head, width=64)[:2]
    hy = 862
    for hl in head_lines:
        draw.text((88, hy), hl, font=f_head, fill=(255, 255, 255, 255))
        hy += 42

    clean_sub = strip_non_latin_fragments(ensure_turkish_text(subtitle_text))
    sub_lines = textwrap.wrap(clean_sub, width=88)[:2]
    sy = hy + 6
    for sl in sub_lines:
        draw.text((88, sy), sl, font=f_sub, fill=(254, 240, 138, 255))
        sy += 32

    # Right Bottom Audio Waveform + CTA Box (x=1500..1864, y=808..1034)
    draw.rounded_rectangle([1500, 808, 1864, 1034], radius=20, fill=(9, 13, 22, 246), outline=(255, 255, 255, 55), width=2)
    draw.text((1522, 824), "CANLI SES ANALİZİ", font=_load_turkish_font(17, bold=True), fill=(251, 113, 133, 255))
    draw.rounded_rectangle([1518, 854, 1846, 930], radius=12, fill=(15, 23, 42, 235), outline=(225, 29, 72, 120), width=2)
    draw.rounded_rectangle([1518, 948, 1846, 1014], radius=14, fill=(225, 29, 72, 245))
    draw.text((1554, 960), "ABONE OL & TAKİP ET", font=_load_turkish_font(22, bold=True), fill=(255, 255, 255, 255))
    draw.text((1598, 988), "TRENDODAK.COM", font=_load_turkish_font(16, bold=True), fill=(254, 240, 138, 255))

    # 5. PUNCH OUT TRANSPARENT ROUNDED CUTOUT WINDOW FOR LIVE KEN BURNS VIDEO!
    alpha_mask = Image.new("L", (W, H), 255)
    ImageDraw.Draw(alpha_mask).rounded_rectangle([box_x, box_y, box_x + box_w, box_y + box_h], radius=20, fill=0)
    r_ch, g_ch, b_ch, a_ch = canvas.split()
    new_alpha = Image.composite(a_ch, Image.new("L", (W, H), 0), alpha_mask)
    hud_rgba = Image.merge("RGBA", (r_ch, g_ch, b_ch, new_alpha))

    # Source credit pill on bottom-left inside window
    src_txt = f"Kaynak: {strip_non_latin_fragments(article.image_source or '') or 'TrendOdak Haber Merkezi'}"[:42]
    sc_w = int(draw.textlength(src_txt, font=f_small)) + 34
    hdraw = ImageDraw.Draw(hud_rgba)
    hdraw.rounded_rectangle([box_x + 18, box_y + box_h - 48, box_x + 18 + sc_w, box_y + box_h - 14], radius=8, fill=(9, 13, 22, 215))
    hdraw.text((box_x + 34, box_y + box_h - 43), src_txt, font=f_small, fill=(226, 232, 240, 255))

    hud_rgba.save(out_hud_png, format="PNG")


def generate_digest_thumbnail(
    stories: list[NewsArticle],
    photos_by_story: list[list[Image.Image]],
    date_tr: str,
    out_thumb_jpg: Path,
    hook_override: str = "",
):
    """
    Generates an ultra-high-CTR 1280x720 YouTube Custom Thumbnail strictly matched 100% to the
    video's single hero topic & YouTube Title:
    - Dramatic full-bleed real agency photo of the #1 story (NO confusing unrelated 2-topic splits!)
    - Giant high-contrast Turkish hook safely positioned above YouTube's bottom duration badge
    - Top-left 'SON DAKİKA • ÖZEL ANALİZ' crimson badge + Top-right Category badge + T🌐 TRENDODAK mark!
    """
    W, H = 1280, 720
    hero_article = stories[0]
    p1 = photos_by_story[0][0] if photos_by_story and photos_by_story[0] else Image.new("RGB", (W, H), (15, 23, 42))

    # Full-bleed dramatic hero photo (crisp contrast & punchy color for mobile CTR)
    base = _center_crop_resize(p1, W, H).convert("RGBA")
    base = ImageEnhance.Contrast(base).enhance(1.16)
    base = ImageEnhance.Color(base).enhance(1.14)

    # Dark cinematic vignette top & bottom for razor-sharp typography legibility
    grad = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    gdraw = ImageDraw.Draw(grad)
    for y in range(H):
        if y < 160:
            a = int(190 * (1.0 - y / 160.0))
            gdraw.line([(0, y), (W, y)], fill=(7, 10, 20, a))
        elif y > 290:
            p = (y - 290) / (H - 290)
            a = int(250 * (p ** 0.72))
            gdraw.line([(0, y), (W, y)], fill=(7, 10, 20, min(250, a)))
    # Bold broadcast crimson border frame
    gdraw.rectangle([0, 0, W - 1, H - 1], outline=(225, 29, 72, 255), width=10)
    base = Image.alpha_composite(base, grad)
    draw = ImageDraw.Draw(base)

    f_top = _load_turkish_font(30, bold=True)
    f_hook = _load_turkish_font(72, bold=True)
    f_sub = _load_turkish_font(28, bold=True)

    # Top-Left: SON DAKİKA • ÖZEL ANALİZ badge
    top_txt = "  SON DAKİKA  •  ÖZEL ANALİZ  "
    tw = int(draw.textlength(top_txt, font=f_top)) + 44
    draw.rounded_rectangle([38, 34, 38 + tw, 92], radius=14, fill=(225, 29, 72, 252))
    draw.ellipse([58, 54, 74, 70], fill=(255, 255, 255, 255))
    draw.text((84, 44), top_txt.strip(), font=f_top, fill=(255, 255, 255, 255))

    # Top-Right: Category badge in high-contrast broadcast gold
    cat_txt = (hero_article.category.name if hero_article.category else "TÜRKİYE GÜNDEMİ").replace("i", "İ").replace("ı", "I").upper()[:20]
    cw = int(draw.textlength(cat_txt, font=f_top)) + 44
    draw.rounded_rectangle([W - 38 - cw, 34, W - 38, 92], radius=14, fill=(251, 191, 36, 252))
    draw.text((W - 38 - cw + 22, 44), cat_txt, font=f_top, fill=(9, 13, 22, 255))

    # Giant High-CTR 2-Line Hook matched 100% to the Hero Story & YouTube Title!
    # Positioned at y=425..590 so bottom-left & bottom-right YouTube time stamps NEVER cover text!
    raw_hero = hook_override or clean_editorial_turkish_headline(
        strip_non_latin_fragments(ensure_turkish_text(hero_article.title))
    )
    hero_upper = raw_hero.replace("i", "İ").replace("ı", "I").upper()
    hook_lines = textwrap.wrap(hero_upper, width=23)[:2]
    hy = 428
    for idx, hl in enumerate(hook_lines):
        col = (254, 240, 138, 255) if idx == 0 else (255, 255, 255, 255)
        draw.text((46, hy + 5), hl, font=f_hook, fill=(0, 0, 0, 225))
        draw.text((42, hy), hl, font=f_hook, fill=col)
        hy += 82

    # Clean bottom-center-left date & brand subtitle (safely away from extreme corners)
    draw.text((44, 628), f"{date_tr.upper()}  •  DETAYLI ANALİZ", font=f_sub, fill=(226, 232, 240, 245))

    # Bottom-Right T🌐 TRENDODAK brand pill (placed slightly left of corner or crisp badge)
    bw = 248
    draw.rounded_rectangle([W - 38 - bw, 616, W - 38, 676], radius=14, fill=(9, 13, 22, 248), outline=(244, 63, 94, 235), width=3)
    _draw_bold_t(draw, W - 38 - bw + 16, 630, 22, 32, (255, 255, 255, 255))
    _draw_broadcast_globe(draw, W - 38 - bw + 56, 646, 14, (244, 63, 94, 255))
    draw.text((W - 38 - bw + 80, 631), "TRENDODAK", font=_load_turkish_font(26, bold=True), fill=(255, 255, 255, 255))

    tmp_thumb = out_thumb_jpg.parent / f".{out_thumb_jpg.name}.{os.getpid()}.tmp"
    base.convert("RGB").save(tmp_thumb, format="JPEG", quality=92, optimize=True)
    os.replace(tmp_thumb, out_thumb_jpg)


def _render_widescreen_clip(
    clip_type: str,
    photo_or_slate: Image.Image | str,
    hud_png: str | None,
    dur: float,
    motion: str,
    tmp_dir: Path,
    clip_idx: int,
    ffmpeg_bin: str,
) -> str:
    """
    Renders a single 1920x1080 25fps H.264 scene clip:
    - For intro/outro slates: subtle smooth Ken Burns zoom across full 1920x1080 frame
    - For news stories: smooth Ken Burns zoom/pan inside the 1420x674 cinema window,
      composited behind the crisp 1920x1080 RGBA Turkish TV Broadcast Studio HUD!
    """
    out_clip = str(tmp_dir / f"clip_{clip_idx:02d}.mp4")
    fps = 25
    total_frames = max(35, int(round(dur * fps)))
    tf = max(1, total_frames - 1)

    if clip_type == "slate":
        # Static/gently breathing 1920x1080 studio slate (ultra-fast & razor sharp)
        cmd = [
            ffmpeg_bin,
            "-y",
            "-loop", "1",
            "-i", str(photo_or_slate),
            "-t", f"{dur:.3f}",
            "-vf", f"scale=1920:1080,fps={fps},format=yuv420p",
            "-c:v", "libx264",
            "-preset", "ultrafast",
            "-crf", "18",
            "-an",
            out_clip,
        ]
    else:
        # 1420x674 cinema photo window oversampled 1.2x (1704x808) for smooth zero-jitter Ken Burns
        src_w, src_h = 1704, 808
        p_jpg = str(tmp_dir / f"story_photo_{clip_idx:02d}.jpg")
        _center_crop_resize(photo_or_slate, src_w, src_h).save(p_jpg, format="JPEG", quality=90)

        if motion == "zoom_in":
            z_expr = f"1.0+0.14*on/{tf}"
            x_expr = "iw/2-(iw/zoom/2)"
            y_expr = "ih/2-(ih/zoom/2)"
        elif motion == "zoom_out":
            z_expr = f"1.14-0.14*on/{tf}"
            x_expr = "iw/2-(iw/zoom/2)"
            y_expr = "ih/2-(ih/zoom/2)"
        elif motion == "pan_right":
            z_expr = "1.12"
            x_expr = f"(iw-iw/zoom)*on/{tf}"
            y_expr = "ih/2-(ih/zoom/2)"
        else:
            z_expr = "1.12"
            x_expr = f"(iw-iw/zoom)*(1-on/{tf})"
            y_expr = "ih/2-(ih/zoom/2)"

        fc = (
            f"[0:v]zoompan=z='{z_expr}':x='{x_expr}':y='{y_expr}':d={total_frames}:s=1420x674:fps={fps},"
            f"pad=1920:1080:56:112:color=#090d16[bg];"
            f"[bg][1:v]overlay=0:0:shortest=1,format=yuv420p[v]"
        )
        cmd = [
            ffmpeg_bin,
            "-y",
            "-i", p_jpg,
            "-loop", "1", "-t", f"{dur:.3f}", "-i", hud_png,
            "-filter_complex", fc,
            "-map", "[v]",
            "-c:v", "libx264",
            "-preset", "ultrafast",
            "-crf", "19",
            "-t", f"{dur:.3f}",
            "-an",
            out_clip,
        ]

    res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=90)
    if res.returncode != 0:
        raise RuntimeError(f"Digest clip {clip_idx} render failed: {res.stderr.decode('utf-8', 'ignore')[-250:]}")
    return out_clip


def format_daily_digest_youtube_metadata(digest: DailyDigestVideo, base_domain: str = "https://trendodak.com") -> dict:
    """
    Formats high-CTR, search-optimized YouTube Long-Form (16:9) metadata with automatic clickable Chapters!
    ALWAYS derives the title directly from `digest.title` (saved from the #1 hero story during rendering)
    so the YouTube Title and the Custom Thumbnail are GUARANTEED 100% matched — never scrambled by M2M ordering!
    Does NOT include #Shorts so YouTube places it in the main Videos tab (4,000 Watch Hours + 10-20x RPM).
    """
    date_tr = format_turkish_date(digest.digest_date)
    stories = list(digest.articles.all())

    # CRITICAL FIX: Extract the exact hero headline stored in `digest.title` at generation time
    # so thumbnail & YouTube title NEVER mismatch due to NewsArticle.Meta.ordering!
    saved_title = (digest.title or "").strip()
    saved_core = re.sub(r"^🚨\s*", "", saved_title)
    saved_core = re.sub(r"\s*\|\s*(Günün Özeti|Son Dakika Analiz|Özel Analiz).*$", "", saved_core, flags=re.IGNORECASE).strip()
    saved_core = re.sub(r"^GÜNÜN ÖZETİ\s*\([^)]*\)\s*\|\s*", "", saved_core, flags=re.IGNORECASE).strip()
    if saved_core and len(saved_core) >= 12 and is_strictly_turkish(saved_core):
        hero_kw = clean_editorial_turkish_headline(strip_non_latin_fragments(ensure_turkish_text(saved_core)))
    elif stories:
        hero_kw = clean_editorial_turkish_headline(strip_non_latin_fragments(ensure_turkish_text(stories[0].title)))
    else:
        hero_kw = "Türkiye Son Dakika Gelişmeleri"

    # Search-first, click-worthy YouTube 16:9 title (NO dead "Günün Özeti (17 Aralık)" killing Search CTR!)
    suffix = " | Son Dakika Analiz"
    remain = 96 - len(suffix)
    short_hero = hero_kw[:remain].rsplit(" ", 1)[0].rstrip(",;:-") if len(hero_kw) > remain else hero_kw
    yt_title = f"🚨 {short_hero}{suffix}"

    chapters = digest.chapters_json or []
    chapters_lines = "\n".join([f"{c['time']} {c['title']}" for c in chapters])

    links_lines = ""
    if stories:
        base = base_domain.rstrip("/")
        links_lines = "\n".join(
            [f"🔹 {a.title}\n   👉 {base}{a.get_absolute_url()}" for a in stories[:3]]
        )

    tags = [
        "son dakika",
        "son dakika haberleri",
        "özel analiz",
        "türkiye gündemi",
        "detaylı analiz",
        "haberler",
        "trendodak",
    ]
    for a in stories[:5]:
        kw = strip_non_latin_fragments(ensure_turkish_text(a.focus_keyword))[:35]
        if kw and kw.lower() not in {t.lower() for t in tags}:
            tags.append(kw)
    for tok in sorted(_extract_topic_tokens(hero_kw), key=len, reverse=True)[:5]:
        if tok not in {t.lower() for t in tags}:
            tags.append(tok)

    description = (
        f"📺 TRENDODAK ÖZEL ANALİZ — {hero_kw} ({date_tr})\n"
        f"Türkiye gündeminin en çok konuşulan son dakika gelişmesini tüm perde arkası, resmi açıklamalar ve detaylarıyla inceledik.\n\n"
        f"⏱️ BÖLÜMLER (CHAPTERS):\n"
        f"{chapters_lines}\n\n"
        f"📰 HABERİN TAMAMI VE KAYNAKLAR:\n"
        f"{links_lines}\n\n"
        f"💬 Siz bu gelişme hakkında ne düşünüyorsunuz? Görüşlerinizi yorumlarda paylaşın!\n"
        f"🌐 7/24 Canlı Haber ve Google Trends Gündemi: {base_domain.rstrip('/')}\n"
        f"🔔 Anlık son dakika analizlerini kaçırmamak için kanalımıza abone olmayı ve bildirimleri açmayı unutmayın!\n\n"
        f"#SonDakika #ÖzelAnaliz #TürkiyeGündemi #Haberler #TrendOdak"
    )

    return {
        "title": yt_title[:100],
        "description": description[:4800],
        "tags": tags[:15],
        "category_id": "25",  # News & Politics
    }


def generate_daily_digest_video(target_date: date | None = None, force: bool = True) -> dict:
    """
    Generates today's complete 16:9 Full HD (1920x1080) Turkish Evening News Bulletin ("Günün Özeti"):
    - 3.5 to 5 minutes runtime (~40-50s per story x 5 top diverse Turkish stories + intro/outro)
    - Microsoft Azure Neural Turkish Anchor (tr-TR-AhmetNeural) with 3-retry audible validation
    - Widescreen TV Newsroom Broadcast HUD + Live Rundown Sidebar + Dancing Audio Waveform
    - 124 BPM Broadcast News Music with Sidechain Vocal Ducking
    - Custom 1280x720 High-CTR YouTube Thumbnail
    - Exact Clickable YouTube Chapters (`00:00`, `00:12`, ...)
    - Protected by OS cross-process lock + atomic staging + full FFmpeg integrity verification!
    """
    settings_obj = SiteSetting.get_solo()
    now_local = timezone.localtime(timezone.now())
    digest_date = target_date or now_local.date()
    date_tr = format_turkish_date(digest_date)
    story_count = max(3, min(7, int(settings_obj.daily_digest_story_count or 5)))

    out_dir = Path(settings.MEDIA_ROOT) / "daily_digests"
    out_dir.mkdir(parents=True, exist_ok=True)
    slug_date = digest_date.strftime("%Y-%m-%d")
    mp4_name = f"gunun-ozeti-{slug_date}.mp4"
    thumb_name = f"gunun-ozeti-{slug_date}-thumb.jpg"
    out_mp4 = out_dir / mp4_name
    out_thumb = out_dir / thumb_name
    rel_mp4_url = f"{settings.MEDIA_URL.rstrip('/')}/daily_digests/{mp4_name}"
    rel_thumb_url = f"{settings.MEDIA_URL.rstrip('/')}/daily_digests/{thumb_name}"

    existing = DailyDigestVideo.objects.filter(digest_date=digest_date).first()
    if existing and not force and out_mp4.exists() and existing.video_url:
        ok_intact, _ = validate_short_mp4_integrity(out_mp4, max_duration=600.0)
        if ok_intact:
            return {
                "ok": True,
                "digest": existing,
                "video_url": existing.video_url,
                "thumbnail_url": existing.thumbnail_url,
                "duration": existing.duration_seconds,
            }

    with cross_process_lock(f"daily_digest_render_{slug_date}") as acquired:
        if not acquired:
            raise RuntimeError("Bugünün Günün Özeti videosu şu anda başka bir işlem tarafından üretiliyor.")

        stories = select_top_stories_for_daily_digest(count=story_count)
        if not stories:
            raise RuntimeError("Özel analiz videosu üretmek için yeterli Türkçe haber bulunamadı.")

        # SINGLE-TOPIC HIGH-CTR DEEP DIVE:
        # Focus the entire 2.5-3.5 min 16:9 YouTube broadcast on the #1 highest-viral, search-rich
        # Turkish story of the day so Search CTR, Thumbnail Match, and Watch Time all skyrocket!
        hero_article = stories[0]

        ffmpeg_bin, ffprobe_bin = _find_ffmpeg_binaries()
        voice_mode = settings_obj.youtube_tts_voice or "gemini_orus"
        openai_key = settings_obj.openai_api_key or ""
        gemini_key = settings_obj.gemini_api_key or ""
        elevenlabs_key = settings_obj.elevenlabs_api_key or ""
        elevenlabs_vid = settings_obj.elevenlabs_voice_id or ""
        cat_slug = hero_article.category.slug if hero_article.category else "gundem"
        mus_theme = "sport" if cat_slug == "spor" else ("tech" if cat_slug == "ekonomi-finans" else "breaking")
        music_mp3 = ensure_broadcast_news_music(ffmpeg_bin, theme=mus_theme) if settings_obj.youtube_bg_music_enabled else None

        deep_dive = build_focused_deep_dive_chapters(hero_article, api_key=gemini_key)
        chap_specs = deep_dive["chapters"]
        sidebar_titles = [c["sidebar_title"] for c in chap_specs]

        # Collect 5 real, topic-matched news photos specifically for the hero story!
        hero_photos = _collect_article_photos(hero_article, target_count=len(chap_specs))

        # Generate custom 1280x720 high-CTR YouTube thumbnail 100% MATCHED to the Hero Story & Title!
        generate_digest_thumbnail(
            [hero_article],
            [hero_photos],
            date_tr,
            out_thumb,
            hook_override=deep_dive["thumb_hook"],
        )

        # Build 5 tight, zero-fluff broadcast chapters (starts IMMEDIATELY at 00:00 with breaking hook!)
        motions = ["zoom_in", "pan_right", "zoom_out", "pan_left", "zoom_in"]
        segments = []
        for c_idx, c_spec in enumerate(chap_specs):
            segments.append(
                {
                    "kind": "story",
                    "story_idx": c_idx,
                    "article": hero_article,
                    "sub_tag": f"BÖLÜM {c_idx + 1} • {c_spec['tag']}",
                    "subtitle": c_spec["subtitle"][:170],
                    "narration": c_spec["narration"],
                    "photo": hero_photos[c_idx % len(hero_photos)],
                    "motion": motions[c_idx % len(motions)],
                    "chapter_title": f"{c_idx + 1}. {c_spec['chapter_title'][:65]}",
                }
            )

        xfade_dur = 0.40
        intro_lead = 0.25

        with tempfile.TemporaryDirectory(prefix="trendodak_digest_") as tmpdir:
            tmp_path = Path(tmpdir)
            seg_durs = [0.0] * len(segments)
            group_audio_jobs = []

            # Batch 5 chapters into ONLY 3 Gemini TTS calls ([0,1], [2,3], [4]) ->
            # Cuts daily long-video quota from 12 calls down to ONLY 3 calls (total daily = 9 / 40 FREE!)
            groups: list[list[int]] = []
            for start_i in range(0, len(segments), 2):
                groups.append(list(range(start_i, min(start_i + 2, len(segments)))))

            # 1) Synthesize verified audible Turkish Neural Voiceover (ONLY 3 API calls total!)
            for g_idx, idx_list in enumerate(groups):
                g_mp3 = str(tmp_path / f"group_{g_idx:02d}.mp3")
                g_texts = [segments[i]["narration"].strip() for i in idx_list]
                combined_txt = "\n\n".join(t for t in g_texts if t)
                _synthesize_turkish_tts(
                    combined_txt,
                    g_mp3,
                    voice_mode=voice_mode,
                    openai_api_key=openai_key,
                    ffmpeg_bin=ffmpeg_bin,
                    gemini_api_key=gemini_key,
                    elevenlabs_api_key=elevenlabs_key,
                    elevenlabs_voice_id=elevenlabs_vid,
                )
                spoken_g = _probe_audio_duration(g_mp3, ffprobe_bin)
                raw_durs = compute_pause_synced_durations(
                    g_mp3,
                    g_texts,
                    spoken_g,
                    ffmpeg_bin=ffmpeg_bin,
                    min_seg_dur=5.0,
                )

                # Assign visual duration per chapter (accounting for intro_lead, tail pause & xfade overlap)
                g_slot_total = 0.0
                for seg_pos, (seg_idx, r_dur) in enumerate(zip(idx_list, raw_durs)):
                    slot = r_dur
                    if seg_idx == 0:
                        slot += intro_lead
                    if seg_pos == len(idx_list) - 1:
                        slot += 0.90 if seg_idx == len(segments) - 1 else 0.35
                    vis_dur = slot + (xfade_dur if seg_idx < len(segments) - 1 else 0.0)
                    seg_durs[seg_idx] = vis_dur
                    g_slot_total += slot

                group_audio_jobs.append((g_idx, g_mp3, g_slot_total, idx_list[0] == 0))

            # Calculate exact chapter timestamps accounting for xfade overlaps
            chapters = []
            cur_time = 0.0
            for idx, (seg, dur) in enumerate(zip(segments, seg_durs)):
                if seg.get("chapter_title"):
                    chapters.append({"time": _format_chapter_ts(cur_time), "title": seg["chapter_title"]})
                cur_time += dur - (xfade_dur if idx < len(segments) - 1 else 0.0)

            total_dur = sum(seg_durs) - xfade_dur * max(0, len(segments) - 1)

            # 2) Prepare all 1920x1080 Widescreen Deep-Dive Studio HUD overlays
            clip_jobs = []
            for idx, (seg, dur) in enumerate(zip(segments, seg_durs)):
                hud_png = str(tmp_path / f"hud_{idx:02d}.png")
                _render_story_widescreen_hud(
                    story_idx=seg["story_idx"],
                    stories=[hero_article],
                    article=seg["article"],
                    subtitle_text=seg["subtitle"],
                    sub_tag=seg["sub_tag"],
                    date_tr=date_tr,
                    bg_photo=seg["photo"],
                    out_hud_png=hud_png,
                    sidebar_items=sidebar_titles,
                    header_badge_text="ÖZEL ANALİZ",
                )
                clip_jobs.append(("story", seg["photo"], hud_png, dur, seg["motion"], idx))

            # 3) Render 1920x1080 25fps clips in parallel (3 workers -> ~3x faster!)
            def _run_clip(job):
                ctype, p_or_s, h_png, d_sec, mot, c_i = job
                return c_i, _render_widescreen_clip(ctype, p_or_s, h_png, d_sec, mot, tmp_path, c_i, ffmpeg_bin)

            with ThreadPoolExecutor(max_workers=3) as ex:
                clip_results = sorted(list(ex.map(_run_clip, clip_jobs)), key=lambda x: x[0])
            seg_clips = [c[1] for c in clip_results]

            # 4) Assemble perfectly synchronized narration WAV from the grouped studio voice tracks
            padded_wavs = []
            for g_idx, g_mp3, g_slot_total, is_first in group_audio_jobs:
                pad_wav = str(tmp_path / f"pad_g{g_idx:02d}.wav")
                delay_ms = int(intro_lead * 1000) if is_first else 0
                af = f"adelay={delay_ms}|{delay_ms},apad,atrim=0:{g_slot_total:.3f}" if delay_ms > 0 else f"apad,atrim=0:{g_slot_total:.3f}"
                subprocess.run(
                    [ffmpeg_bin, "-y", "-i", g_mp3, "-af", af, "-ar", "44100", "-ac", "2", pad_wav],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=30,
                    check=True,
                )
                padded_wavs.append(pad_wav)

            concat_txt = tmp_path / "audio_concat.txt"
            with open(concat_txt, "w", encoding="utf-8") as cf:
                for pw in padded_wavs:
                    safe_p = pw.replace("\\", "/").replace("'", "'\\''")
                    cf.write(f"file '{safe_p}'\n")

            full_vox_wav = str(tmp_path / "full_vox.wav")
            subprocess.run(
                [ffmpeg_bin, "-y", "-f", "concat", "-safe", "0", "-i", str(concat_txt), "-c", "copy", full_vox_wav],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=30,
                check=True,
            )

            # 5) Final Full HD 1920x1080 Master Composition (xfade + live waveform + progress bar + ducked news music)
            inputs = []
            for cp in seg_clips:
                inputs.extend(["-i", cp])
            vox_idx = len(seg_clips)
            inputs.extend(["-i", full_vox_wav])
            mus_idx = vox_idx + 1 if music_mp3 else None
            if music_mp3:
                inputs.extend(["-stream_loop", "-1", "-i", music_mp3])

            fc_parts = []
            transitions = ["fade", "slideleft", "smoothleft", "fade", "wipeleft"]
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

            if mus_idx is not None:
                fc_parts.append(f"[{vox_idx}:a]asplit=3[vox_wave][vox_main][vox_sc]")
                fc_parts.append(
                    f"[{mus_idx}:a]atrim=0:{total_dur:.3f},volume=0.30,"
                    f"afade=t=in:st=0:d=0.4,afade=t=out:st={max(1.0, total_dur - 1.8):.2f}:d=1.8[mus_raw]"
                )
                fc_parts.append(
                    "[mus_raw][vox_sc]sidechaincompress=threshold=0.025:ratio=5.0:attack=15:release=280[mus_ducked]"
                )
                fc_parts.append(
                    "[vox_main]volume=1.18[vox_loud];"
                    "[vox_loud][mus_ducked]amix=inputs=2:duration=first:dropout_transition=1,alimiter=limit=0.95[aout]"
                )
            else:
                fc_parts.append(f"[{vox_idx}:a]asplit=2[vox_wave][vox_main]")
                fc_parts.append("[vox_main]volume=1.15[aout]")

            # Live audio waveform inside the bottom-right dock (1526, 864, size 312x54) from second 0 to end!
            fc_parts.append(
                "[vox_wave]showwaves=s=312x54:mode=cline:rate=25:colors=#fb7185|#fbbf24:scale=sqrt,format=rgba[wave]"
            )
            fc_parts.append(
                f"[vx][wave]overlay=1526:864:shortest=1,"
                f"drawbox=x=76:y=46:w=16:h=16:color=0xffffff@0.95:t=fill:enable='lt(mod(t,1.0),0.55)',"
                f"drawbox=x=0:y=1070:w=1920:h=10:color=0xffffff@0.20:t=fill,"
                f"drawbox=x=0:y=1070:w='min(1920,1920*t/{total_dur:.3f})':h=10:color=0xe11d48@0.98:t=fill,"
                f"format=yuv420p[vout]"
            )

            staged_mp4 = tmp_path / "staged_digest.mp4"
            cmd = [
                ffmpeg_bin,
                "-y",
                *inputs,
                "-filter_complex", ";".join(fc_parts),
                "-map", "[vout]",
                "-map", "[aout]",
                "-c:v", "libx264",
                "-preset", "veryfast",
                "-crf", "22",
                "-pix_fmt", "yuv420p",
                "-c:a", "aac",
                "-b:a", "192k",
                "-movflags", "+faststart",
                "-t", f"{total_dur:.3f}",
                str(staged_mp4),
            ]
            res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=300)
            if res.returncode != 0:
                raise RuntimeError(f"Digest master FFmpeg failed: {res.stderr.decode('utf-8', 'ignore')[-400:]}")

            ok_intact, integrity_msg = validate_short_mp4_integrity(staged_mp4, max_duration=600.0)
            if not ok_intact:
                raise RuntimeError(f"Üretilen Günün Özeti MP4 doğrulamasından geçemedi: {integrity_msg}")

            tmp_dest = out_dir / f".{mp4_name}.{os.getpid()}.tmp"
            shutil.copyfile(staged_mp4, tmp_dest)
            os.replace(tmp_dest, out_mp4)

        dur_int = max(1, round(total_dur))
        digest_title = f"🚨 {deep_dive['yt_title_core'][:120]} | Son Dakika Analiz"
        digest, _ = DailyDigestVideo.objects.update_or_create(
            digest_date=digest_date,
            defaults={
                "title": digest_title[:255],
                "chapters_json": chapters,
                "video_url": rel_mp4_url,
                "thumbnail_url": rel_thumb_url,
                "duration_seconds": dur_int,
            },
        )
        digest.articles.set([hero_article])

        return {
            "ok": True,
            "digest": digest,
            "video_url": rel_mp4_url,
            "thumbnail_url": rel_thumb_url,
            "video_path": str(out_mp4),
            "thumbnail_path": str(out_thumb),
            "duration": dur_int,
            "chapters": chapters,
        }
