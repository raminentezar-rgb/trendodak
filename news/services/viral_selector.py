from datetime import timedelta
import re
import threading
from django.db.models import Q
from django.utils import timezone

from news.models import NewsArticle, SiteSetting
from news.services.process_lock import cross_process_lock
from news.services.turkish_guard import has_non_latin_script, is_strictly_turkish

_SELECTOR_LOCK = threading.Lock()

# Category base retention weights calibrated directly from @trendodaktr's live 77-Short YouTube analytics:
#   - Defense/Foreign Policy: 950 avg views (50% >= 1K)
#   - Süper Lig Football & Arda Güler: 853 avg views (47% >= 1K, highest total views)
#   - Earthquake / Severe Weather / Disasters: 728 avg views (33% >= 1K)
#   - Pocketbook Economy (Emekli Maaşı / Zam): #1 video of all time (3,774 views!)
#   - Generic General News (329 avg, 0% >= 1K) & Tech/Games (249 avg, 0% >= 1K) deprioritized!
CATEGORY_VIRAL_WEIGHTS = {
    "spor": 12,             # Süper Lig, Galatasaray, Fenerbahçe, Trabzonspor, Arda Güler -> 853 avg, 47% >=1K
    "ekonomi-finans": 11,   # Emekli maaşı, asgari ücret, zam, altın, dolar -> 3,774 max views!
    "dunya-avrupa": 11,     # F-35, S-400, Trump, İsrail, Rusya, Zengezur -> 950 avg, 50% >=1K!
    "gundem": 9,            # Deprem, kar/sel uyarısı, şok asayiş olayları
    "siyaset-hukuk": 7,     # Only high-impact decisions; routine party news gets lower median
    "egitim-kariyer": 6,    # MEB / ÖSYM / KPSS
    "magazin-dizi": 6,      # Ünlüler / diziler
    "saglik-yasam": 5,      # Genel sağlık
    "teknoloji-oyun": 4,    # Proven lowest CTR on @trendodaktr (249 avg, 0% >=1K)
}

# Proven Tier-1 Super-Viral Turkish Shorts Triggers (derived from @trendodaktr's top 1K–4.3K winners!)
PROVEN_SUPER_VIRAL_TRIGGERS = {
    # 1) Turkish Defense & Strategic Geopolitics (F-35 / S-400 / Bayraktar / Zengezur -> 1K-1.8K!)
    "f-35", "s-400", "kaan", "bayraktar", "savunma", "trump",
    "rusya", "putin", "zengezur", "azerbaycan", "aliyev", "atina",
    "yunanistan", "nato", "füze", "savaş",
    # 2) Legitimate Turkish Football & Arda Güler News (NO fake live-stream clickbait!)
    "galatasaray", "fenerbahçe", "beşiktaş", "trabzonspor", "arda güler", "osimhen",
    "mertens", "derbi", "süper lig", "şampiyonlar ligi", "uefa",
    "real madrid", "transfer", "milli takım",
    # 3) Pocketbook Economy — Pensions & Salaries (#1, #2, #3 ALL-TIME videos: 4.3K, 3.7K, 2.4K!)
    "emekli maaşı", "emekli", "asgari ücret", "maaş zammı", "memur maaşı", "zam",
    "kabine", "altın", "gram altın", "dolar", "enflasyon", "kira", "faiz", "tüik", "vergi", "toki",
    # 4) Earthquakes, Extreme Weather & Urgent Breaking Incidents (728 avg, max 1,862)
    "deprem", "kandilli", "afad", "kar tatili", "okullar tatil", "akom", "meteoroloji",
    "sağanak", "fırtına", "sel", "dereye düş", "bina çöktü",
    # 5) High-Impact Scandal / Crime / Shock (max 1,515)
    "diplomat", "kurye", "vurgun", "skandal", "dolandırıcı", "operasyon", "gözaltı", "tutuklandı",
}

# Standard news hooks (smaller boost)
VIRAL_POWER_TRIGGERS = {
    "son dakika", "flaş", "açıklandı", "belli oldu", "uyarı", "rekor", "çöküş",
    "istifa", "genel af", "yargı paketi", "kpss", "ösym", "işkur", "kura",
}

# STRICT BLOCK: Fake Live-Stream / Pirate Broadcast Clickbait!
# Protects @trendodaktr from YouTube 'Misleading Metadata' strikes & beIN Sports copyright complaints,
# AND stops fake stream titles from stealing daily 16:9 Özel Analiz slots from Emekli Maaşı / F-35!
LIVESTREAM_CLICKBAIT_RE = re.compile(
    r"(canlı\s+izle|şifresiz\s+(izle|yayın|canlı)|be[iı]n\s*sports|selçuk\s*sports|"
    r"kesintisiz\s+izle|full\s*hd\s*(izle|canlı)|canlı\s+yayın\s+izle|s\s*sport\s*izle|"
    r"exxen\s+izle|maçı\s+nereden\s+izlenir|maçı\s+hangi|hangi\s+kanalda|şifresiz\s+maç)",
    re.IGNORECASE,
)


def is_livestream_clickbait(text: str) -> bool:
    """Returns True if headline/keyword is fake live-match streaming bait (beIN Sports / Şifresiz / Canlı İzle)."""
    if not text:
        return False
    low = text.replace("İ", "i").replace("I", "ı").lower()
    return bool(LIVESTREAM_CLICKBAIT_RE.search(low))


# STRICT BLOCK: Empty Turkish SEO Question-Spam Wrapper Pages (NOT real breaking news -> 3-85 views!)
# Examples caught:
#   - "DEPREM SON DAKİKA 23 ARALIK! Bugün deprem mi oldu, nerede, kaç şiddetinde? ... AFAD"
#   - "Asgari ücrete yüzde kaç zam geldi? Asgariye yüzde kaç zam geldi?"
SEO_QUESTION_SPAM_RE = re.compile(
    r"(bugün\s+deprem\s+mi\s+oldu|az\s+önce\s+deprem\s+mi\s+oldu|nerede\s*,?\s*kaç\s+şiddetinde|"
    r"son\s+depremler\s+listesi|haberleri\s+araştırılıyor|merakla\s+araştırılıyor|"
    r"ne\s+zaman\s*,?\s*saat\s+kaçta\s*,?\s*nerede)",
    re.IGNORECASE,
)


def is_seo_question_spam(title: str, summary: str = "") -> bool:
    """
    Detects hollow Turkish SEO clickbait/listicle pages (repeated keyword-stuffed questions or
    daily boilerplate 'Bugün deprem mi oldu, nerede, kaç şiddetinde?' wrappers with no real event).
    """
    t_low = (title or "").replace("İ", "i").replace("I", "ı").lower().strip()
    s_low = (summary or "").replace("İ", "i").replace("I", "ı").lower().strip()
    if SEO_QUESTION_SPAM_RE.search(t_low) or SEO_QUESTION_SPAM_RE.search(s_low[:220]):
        return True
    # Catch repeated/duplicate SEO question stuffing in the same title (e.g. "Asgari ücrete yüzde kaç zam geldi? Asgariye yüzde kaç zam geldi?")
    if t_low.count("?") >= 2:
        parts = [p.strip() for p in t_low.split("?") if len(p.strip()) >= 10]
        if len(parts) >= 2:
            w1 = set(re.findall(r"[a-zğüşöçı]{3,}", parts[0]))
            w2 = set(re.findall(r"[a-zğüşöçı]{3,}", parts[1]))
            if w1 and w2:
                shared = len(w1 & w2)
                if shared >= 2 and (shared / max(1, min(len(w1), len(w2)))) >= 0.45:
                    return True
    return False


# YouTube Shorts Feed Trust & Safety suppression triggers (gambling/drugs/graphic violence -> 1-20 views!)
SHORTS_SENSITIVE_SUPPRESSION_TRIGGERS = (
    "yasa dışı bahis", "kumar", "bahis operasyonu", "uyuşturucu", "zehir tacir",
    "intihar", "katliam", "vahşet", "tecavüz", "cinsel", "ceset", "kanlı", "iç savaş",
)

# Israel / Netanyahu domestic politics & non-Turkey Middle East stories (proven 1-14 views on @trendodaktr
# due to YouTube Shorts political sensitivity + low TR audience interest unless directly tied to Turkey/F-35/S-400!)
ISRAEL_SUPPRESSION_TRIGGERS = (
    "netanyahu", "israil", "gazze", "hamas", "tel aviv", "ben-gvir", "batı şeria", "ellison",
)
TURKEY_DEFENSE_EXEMPTION_TRIGGERS = (
    "f-35", "s-400", "bayraktar", "kaan", "türkiye", "ankara", "erdoğan",
)

# Proven Low-CTR / Routine Filler Triggers (avg < 330 views, 0% >= 1K on @trendodaktr)
LOW_CTR_PENALTY_TRIGGERS = (
    "harita bilgi bankası", "ziyaret etti", "ziyarette bulundu", "toplantı yaptı",
    "bir araya geldi", "kongre", "sempozyum", "fuar", "yolcu sayısı", "ödül töreni",
    "yapay zeka", "gta 6", "cyberangriff", "oyun", "iphone", "samsung", "konferans",
    "protokol imzalandı", "açılışını yaptı", "robotu", "boston dynamics",
    "siber saldırı", "siber güvenlik", "ingiltere'de haftada", "hayvanat bahçesi",
)

# Dead Turkish viewing hours proven by @trendodaktr live analytics:
#   13:00-15:59 TR -> avoids pushing fresh Shorts into the 14:00-16:00 afternoon lull (339 avg views!)
#   22:00-23:59 TR -> late night drop-off (369 avg views vs 1,029 at 18:00-20:00 TR!)
DEAD_HOURS_TR = {13, 14, 15, 22, 23}

TRUSTED_TR_AGENCIES = ("trt", "ntv", "cnn", "anadolu", "aa", "habertürk", "haberturk", "sabah", "hürriyet", "milliyet", "sözcü")


def _stem_turkish_token(word: str) -> str:
    """Lightweight Turkish root stemmer so inflected forms (ücret/ücrete/ücreti, maaş/maaşı/maaşlarına) match as ONE topic."""
    w = (word or "").strip()
    if len(w) <= 5:
        return w
    for prefix, canonical in (
        ("asgar", "asgari"),
        ("ücret", "ücret"),
        ("emekl", "emekli"),
        ("maaş", "maaş"),
        ("deprem", "deprem"),
        ("altın", "altın"),
        ("dolar", "dolar"),
        ("galatasaray", "galatasaray"),
        ("fenerbahç", "fenerbahçe"),
        ("beşiktaş", "beşiktaş"),
        ("trabzonspor", "trabzonspor"),
        ("erdoğan", "erdoğan"),
        ("kabine", "kabine"),
        ("zamm", "zam"),
    ):
        if w.startswith(prefix):
            return canonical
    # Trim common Turkish inflectional length for 7+ char words so same-day duplicate topics collide cleanly
    return w[:6] if len(w) >= 7 else w


# Core 2-word topic signatures that should NEVER repeat twice on the same day
SAME_DAY_CORE_TOPIC_PAIRS = (
    {"asgari", "ücret"},
    {"emekli", "maaş"},
    {"gram", "altın"},
    {"dolar", "kuru"},
)


def _extract_topic_tokens(text: str) -> set[str]:
    if not text:
        return set()
    low = text.replace("İ", "i").replace("I", "ı").lower()
    raw = re.findall(r"[a-zğüşöçı0-9]{3,}", low)
    stop = {"son", "dakika", "gündemde", "haber", "yeni", "için", "ile", "olan", "göre", "neden", "nedir", "detaylar", "türkiye", "işte", "hakkında", "açıklaması", "geldi", "oldu"}
    return {_stem_turkish_token(w) for w in raw if w not in stop}


def calculate_viral_shorts_score(
    article: NewsArticle,
    last_uploaded_category_id: int | None = None,
    recent_uploaded_token_sets: list[set[str]] | None = None,
) -> tuple[int, dict]:
    """
    Scores a NewsArticle on a 0..100 scale for YouTube Shorts viral potential in Turkey:
      1) Google Trends Real Search Volume (0..35)
      2) Explosive Growth Velocity & Live Rank (0..25)
      3) High-CTR Shorts Category & Power Hook Triggers (0..15)
      4) Real Media Quality & Multi-Source Agency Credibility (0..15)
      5) Freshness + Category/Topic Diversity Adjustment (0..10, penalties for duplicates)
    Always returns 0 for non-Turkish articles.
    """
    title = (article.title or "").strip()
    if not title or has_non_latin_script(title) or not is_strictly_turkish(title):
        return 0, {"reason": "Türkçe olmayan içerik engellendi", "total": 0}
    if is_livestream_clickbait(f"{title} {article.focus_keyword or ''}"):
        return 0, {"reason": "Canlı İzle / Şifresiz yayın clickbait engellendi", "total": 0}
    if is_seo_question_spam(title, article.summary or ""):
        return 0, {"reason": "Boş SEO soru-spam şablonu engellendi", "total": 0}

    topic = article.trending_topic
    vol = int(getattr(topic, "search_volume", 0) or 0)
    growth = int(getattr(topic, "growth_rate", 0) or 0)
    rank = int(getattr(topic, "rank", 999) or 999)
    is_active_trend = bool(getattr(topic, "is_active", False))

    # 1) Search Volume Score (0..35)
    if vol >= 500_000:
        vol_pts = 35
    elif vol >= 200_000:
        vol_pts = 32
    elif vol >= 100_000:
        vol_pts = 28
    elif vol >= 50_000:
        vol_pts = 24
    elif vol >= 20_000:
        vol_pts = 19
    elif vol >= 10_000:
        vol_pts = 14
    elif vol >= 2_000:
        vol_pts = 9
    else:
        vol_pts = 5

    # 2) Trend Velocity & Live Rank Score (0..25)
    rank_pts = 0
    if is_active_trend and rank > 0:
        if rank == 1:
            rank_pts = 14
        elif rank <= 3:
            rank_pts = 12
        elif rank <= 5:
            rank_pts = 10
        elif rank <= 10:
            rank_pts = 7
        elif rank <= 20:
            rank_pts = 4
    elif article.is_featured:
        rank_pts = 5

    if growth >= 1000:
        growth_pts = 11
    elif growth >= 700:
        growth_pts = 9
    elif growth >= 400:
        growth_pts = 7
    elif growth >= 200:
        growth_pts = 5
    else:
        growth_pts = 2

    velocity_pts = min(25, rank_pts + growth_pts)
    if article.is_breaking:
        velocity_pts = max(velocity_pts, 16)

    # 3) Category + Proven Turkish Viral Theme Triggers (0..18, minus penalty for low-CTR filler!)
    cat_slug = article.category.slug if article.category else "gundem"
    cat_base = CATEGORY_VIRAL_WEIGHTS.get(cat_slug, 6)
    title_kw_low = f"{title} {article.focus_keyword or ''}".replace("İ", "i").replace("I", "ı").lower()
    super_hits = sum(1 for trig in PROVEN_SUPER_VIRAL_TRIGGERS if trig in title_kw_low)
    std_hits = sum(1 for trig in VIRAL_POWER_TRIGGERS if trig in title_kw_low)
    low_ctr_hit = any(bad in title_kw_low for bad in LOW_CTR_PENALTY_TRIGGERS)

    category_pts = cat_base + min(6, super_hits * 3) + min(2, std_hits)
    if low_ctr_hit and super_hits == 0:
        category_pts -= 12
    elif cat_slug in ("teknoloji-oyun", "saglik-yasam") and super_hits == 0:
        category_pts -= 5
    # Heavy penalty for YouTube Shorts gambling/drugs/graphic-violence suppression words (1-17 views trap!)
    if any(sens in title_kw_low for sens in SHORTS_SENSITIVE_SUPPRESSION_TRIGGERS):
        category_pts -= 30
    # Heavy penalty for Israel/Netanyahu domestic politics stories unless directly about Turkey/F-35/S-400!
    has_israel_topic = any(iw in title_kw_low for iw in ISRAEL_SUPPRESSION_TRIGGERS)
    has_tr_defense_angle = any(tw in title_kw_low for tw in TURKEY_DEFENSE_EXEMPTION_TRIGGERS)
    if has_israel_topic and ("netanyahu" in title_kw_low or not has_tr_defense_angle):
        category_pts -= 32
    # Penalize vague cryptic short headlines without clear entity/topic (e.g. "Savunma pozisyonu yeter...")
    if len(title) < 42 and super_hits == 0:
        category_pts -= 8
    category_pts = max(-38, min(18, category_pts))

    # 4) Real Visual Quality & Multi-Source Credibility (0..15; strong penalty if only generic stock photo!)
    media_pts = 0
    feat_img = (article.featured_image_url or "").lower()
    has_real_agency_photo = feat_img.startswith("http") and "images.unsplash.com" not in feat_img
    if has_real_agency_photo:
        media_pts += 8
    else:
        media_pts -= 16  # Strongly deprioritize stock-fallback articles for YouTube Shorts / Digests!

    refs = article.source_references or []
    src_str = f"{article.image_source or ''} " + " ".join(str(r.get("name", "")) for r in refs if isinstance(r, dict))
    src_low = src_str.lower()
    if len(refs) >= 3:
        media_pts += 5
    elif len(refs) >= 1:
        media_pts += 3
    if any(ag in src_low for ag in TRUSTED_TR_AGENCIES):
        media_pts += 2
    media_pts = min(15, media_pts)

    # 5) Freshness + Diversity Score (0..10, minus penalties for consecutive same-category or duplicate topic)
    now = timezone.now()
    age_hours = max(0.0, (now - (article.published_at or now)).total_seconds() / 3600.0)
    if age_hours <= 2.5:
        fresh_pts = 10
    elif age_hours <= 6.0:
        fresh_pts = 8
    elif age_hours <= 12.0:
        fresh_pts = 5
    elif age_hours <= 24.0:
        fresh_pts = 2
    else:
        fresh_pts = 0

    diversity_adj = 0
    diversity_note = "Uygun"
    if last_uploaded_category_id and article.category_id == last_uploaded_category_id:
        diversity_adj -= 8
        diversity_note = "Son yüklenenle aynı kategori (-8)"

    if recent_uploaded_token_sets:
        art_tokens = _extract_topic_tokens(f"{title} {article.focus_keyword or ''}")
        if len(art_tokens) >= 2:
            for prev_tokens in recent_uploaded_token_sets:
                if not prev_tokens:
                    continue
                norm_prev = {_stem_turkish_token(t) for t in prev_tokens}
                shared_tokens = art_tokens & norm_prev
                overlap = len(shared_tokens)
                union = len(art_tokens | norm_prev)
                jaccard = overlap / max(1, union)
                same_core_pair = any(pair.issubset(shared_tokens) for pair in SAME_DAY_CORE_TOPIC_PAIRS)
                if same_core_pair or overlap >= 3 or jaccard >= 0.40:
                    diversity_adj -= 32
                    diversity_note = "Bugün aynı konuda video yüklendi (-32)"
                    break

    raw_total = vol_pts + velocity_pts + category_pts + media_pts + fresh_pts + diversity_adj
    final_score = max(0, min(100, int(round(raw_total))))

    breakdown = {
        "volume": vol_pts,
        "velocity": velocity_pts,
        "category": category_pts,
        "media_sources": media_pts,
        "freshness": fresh_pts,
        "diversity_adj": diversity_adj,
        "diversity_note": diversity_note,
        "total": final_score,
    }
    return final_score, breakdown


def update_article_viral_score(article: NewsArticle) -> int:
    score, breakdown = calculate_viral_shorts_score(article)
    article.viral_score = score
    article.viral_score_breakdown = breakdown
    article.save(update_fields=["viral_score", "viral_score_breakdown"])
    return score


def _get_today_upload_context() -> tuple[list[NewsArticle], int | None, list[set[str]]]:
    now_local = timezone.localtime(timezone.now())
    day_start = now_local.replace(hour=0, minute=0, second=0, microsecond=0)
    recent_cutoff = timezone.now() - timedelta(hours=18)

    today_uploads = list(
        NewsArticle.objects.filter(youtube_uploaded=True)
        .filter(
            Q(youtube_uploaded_at__gte=day_start)
            | Q(youtube_uploaded_at__isnull=True, social_shared_at__gte=day_start)
        )
        .order_by("-youtube_uploaded_at", "-social_shared_at", "-id")
    )

    recent_uploads = list(
        NewsArticle.objects.filter(youtube_uploaded=True)
        .filter(
            Q(youtube_uploaded_at__gte=recent_cutoff)
            | Q(youtube_uploaded_at__isnull=True, social_shared_at__gte=recent_cutoff)
        )
        .order_by("-youtube_uploaded_at", "-social_shared_at", "-id")[:12]
    )

    last_cat_id = recent_uploads[0].category_id if recent_uploads else None
    recent_token_sets = [
        _extract_topic_tokens(f"{a.title or ''} {a.focus_keyword or ''}")
        for a in recent_uploads
    ]
    return today_uploads, last_cat_id, recent_token_sets


def get_youtube_shorts_queue_status(limit_candidates: int = 5) -> dict:
    """
    Computes live daily quota usage, pacing countdown, peak-hours check, and the
    ranked top viral Turkish article candidates waiting for YouTube Shorts upload.
    """
    settings_obj = SiteSetting.get_solo()
    now = timezone.now()
    now_local = timezone.localtime(now)
    local_hour = now_local.hour

    daily_limit = max(1, int(settings_obj.youtube_daily_upload_limit or 6))
    min_interval = max(5, int(settings_obj.youtube_min_upload_interval_minutes or 120))
    start_h = max(0, min(23, int(settings_obj.youtube_active_hours_start or 8)))
    end_h = max(1, min(24, int(settings_obj.youtube_active_hours_end or 24)))

    if start_h < end_h:
        in_active_hours = start_h <= local_hour < end_h
    else:
        in_active_hours = local_hour >= start_h or local_hour < end_h

    # Skip proven dead TR hours (14:00-15:59 & 22:00-23:59 -> avg 339-369v vs 1,029v at 18:00-20:00!)
    in_dead_hour = bool(
        settings_obj.youtube_smart_viral_selector
        and in_active_hours
        and local_hour in DEAD_HOURS_TR
    )
    if in_dead_hour:
        in_active_hours = False

    today_uploads, last_cat_id, recent_token_sets = _get_today_upload_context()
    uploaded_today = len(today_uploads)
    remaining_today = max(0, daily_limit - uploaded_today)

    # Determine most recent upload timestamp OR active quota/limit cooldown (future timestamp)
    last_upload_ts = settings_obj.last_youtube_auto_upload_at
    if today_uploads:
        latest_art_ts = today_uploads[0].youtube_uploaded_at or today_uploads[0].social_shared_at
        if latest_art_ts and (last_upload_ts is None or latest_art_ts > last_upload_ts):
            last_upload_ts = latest_art_ts

    cooldown_active = False
    if last_upload_ts:
        if last_upload_ts > now:
            cooldown_active = True
            minutes_since_last = 0
            next_slot_in = max(1, int((last_upload_ts - now).total_seconds() // 60) + 1)
        else:
            minutes_since_last = max(0, int((now - last_upload_ts).total_seconds() // 60))
            next_slot_in = max(0, min_interval - minutes_since_last)
    else:
        minutes_since_last = 9999
        next_slot_in = 0

    is_connected = bool(
        settings_obj.youtube_client_id.strip()
        and settings_obj.youtube_client_secret.strip()
        and settings_obj.youtube_refresh_token.strip()
    )

    # Auto-release any stale UPLOADING: locks older than 15 minutes (e.g. after server restart)
    stale_upload_cutoff = now - timedelta(minutes=15)
    NewsArticle.objects.filter(
        youtube_uploaded=False,
        youtube_upload_log__startswith="UPLOADING:",
        updated_at__lt=stale_upload_cutoff,
    ).update(youtube_upload_log="")

    # Detect if latest upload failed due to Google Cloud Testing-mode 7-day OAuth token expiration
    latest_logged = (
        NewsArticle.objects.exclude(youtube_upload_log="")
        .exclude(youtube_upload_log__startswith="UPLOADING:")
        .order_by("-updated_at")
        .first()
    )
    token_expired = bool(
        is_connected
        and latest_logged
        and not latest_logged.youtube_uploaded
        and (
            "expired" in (latest_logged.youtube_upload_log or "").lower()
            or "revoked" in (latest_logged.youtube_upload_log or "").lower()
        )
        and (
            not settings_obj.last_youtube_auto_upload_at
            or latest_logged.updated_at >= settings_obj.last_youtube_auto_upload_at - timedelta(hours=5)
        )
    )

    # Rank un-uploaded Turkish articles from last 24h (excluding any currently in-flight upload)
    cutoff_24h = now - timedelta(hours=24)
    pool = list(
        NewsArticle.objects.filter(
            is_published=True,
            youtube_uploaded=False,
            published_at__gte=cutoff_24h,
        )
        .exclude(youtube_upload_log__startswith="UPLOADING:")
        .select_related("category", "trending_topic")
        .order_by("-published_at")[:60]
    )
    if len(pool) < 5:
        cutoff_72h = now - timedelta(hours=72)
        pool = list(
            NewsArticle.objects.filter(
                is_published=True,
                youtube_uploaded=False,
                published_at__gte=cutoff_72h,
            )
            .exclude(youtube_upload_log__startswith="UPLOADING:")
            .select_related("category", "trending_topic")
            .order_by("-published_at")[:60]
        )

    scored_candidates = []
    for art in pool:
        live_score, breakdown = calculate_viral_shorts_score(
            art,
            last_uploaded_category_id=last_cat_id,
            recent_uploaded_token_sets=recent_token_sets,
        )
        if live_score > 0:
            scored_candidates.append(
                {
                    "article": art,
                    "score": live_score,
                    "breakdown": breakdown,
                }
            )

    scored_candidates.sort(key=lambda x: (x["score"], x["article"].published_at), reverse=True)

    # Determine status message
    can_auto_now = False
    if not is_connected:
        reason = "YouTube kanalı bağlı değil"
    elif token_expired:
        reason = "⚠️ YouTube OAuth token süresi doldu — Yenile'ye tıklayın!"
    elif not settings_obj.auto_upload_youtube_short:
        reason = "Otomatik yükleme kapalı"
    elif uploaded_today >= daily_limit:
        reason = f"Günlük limit doldu ({uploaded_today}/{daily_limit})"
    elif in_dead_hour:
        reason = "Ölü saat molası (13-16 / 22-24 TR atlanıyor — zirve saat bekleniyor)"
    elif not in_active_hours:
        reason = f"Aktif saatler dışında ({start_h:02d}:00–{end_h:02d}:00 TR)"
    elif cooldown_active:
        reason = f"YouTube kota/limit molası ({next_slot_in} dk kaldı)"
    elif next_slot_in > 0:
        reason = f"Sonraki yüklemeye {next_slot_in} dk kaldı"
    elif not scored_candidates:
        reason = "Yüklenmeyi bekleyen uygun Türkçe haber yok"
    else:
        can_auto_now = True
        reason = "Sıradaki en viral haber yüklenmeye hazır!"

    return {
        "is_connected": is_connected,
        "token_expired": token_expired,
        "smart_selector_enabled": settings_obj.youtube_smart_viral_selector,
        "uploaded_today": uploaded_today,
        "daily_limit": daily_limit,
        "remaining_today": remaining_today,
        "min_interval_minutes": min_interval,
        "minutes_since_last": minutes_since_last,
        "next_slot_in_minutes": next_slot_in,
        "in_active_hours": in_active_hours,
        "active_window_label": f"{start_h:02d}:00 – {end_h:02d}:00",
        "can_auto_upload_now": can_auto_now,
        "status_reason": reason,
        "top_candidates": scored_candidates[:limit_candidates],
    }


def pick_and_upload_best_viral_short(force_now: bool = False) -> dict:
    """
    Core Smart Viral Shorts Scheduler:
    - Protected by OS-level cross-process lock so two processes can NEVER pick/upload simultaneously!
    - Evaluates all un-uploaded Turkish articles from the last 24h using the 0-100 Viral Score.
    - Respects daily upload quota, minimum pacing interval (e.g. 1 Short every 2 hours),
      peak Turkish viewing hours, error backoff cooldowns, and category/topic diversity.
    - Generates & uploads ONLY the #1 highest-scoring viral winner!
    """
    with cross_process_lock("youtube_viral_selector") as proc_acquired:
        if not proc_acquired:
            return {"ok": False, "skipped": True, "detail": "Viral Short seçici başka bir işlemde çalışıyor."}
        if not _SELECTOR_LOCK.acquire(blocking=False):
            return {"ok": False, "skipped": True, "detail": "Viral Short seçici şu anda çalışıyor."}

        try:
            return _pick_and_upload_best_viral_short_locked(force_now=force_now)
        finally:
            _SELECTOR_LOCK.release()


def _pick_and_upload_best_viral_short_locked(force_now: bool = False) -> dict:
    settings_obj = SiteSetting.get_solo()
    status = get_youtube_shorts_queue_status(limit_candidates=5)

    if not status["is_connected"]:
        return {"ok": False, "skipped": True, "detail": "YouTube kanalı bağlı değil (Bölüm 4B)."}

    if not force_now:
        if not settings_obj.auto_upload_youtube_short:
            return {"ok": False, "skipped": True, "detail": "Otomatik YouTube yüklemesi kapalı."}
        if status["uploaded_today"] >= status["daily_limit"]:
            return {
                "ok": False,
                "skipped": True,
                "detail": f"Günlük YouTube Short limiti doldu ({status['uploaded_today']}/{status['daily_limit']}).",
            }
        if not status["in_active_hours"]:
            return {
                "ok": False,
                "skipped": True,
                "detail": f"Aktif yayın saatleri dışında ({status['active_window_label']} TR).",
            }
        if status["next_slot_in_minutes"] > 0:
            return {
                "ok": False,
                "skipped": True,
                "detail": f"Zamanlama aralığı bekleniyor ({status['next_slot_in_minutes']} dk kaldı).",
            }

    candidates = status["top_candidates"]
    if not candidates:
        return {"ok": False, "skipped": True, "detail": "Yüklenmeyi bekleyen uygun Türkçe haber bulunamadı."}

    winner_entry = candidates[0]
    winner = winner_entry["article"]
    win_score = winner_entry["score"]

    # In auto mode, wait for a genuinely strong viral story (score >= 42)
    if not force_now and win_score < 42:
        return {
            "ok": False,
            "skipped": True,
            "detail": f"En yüksek aday skoru ({win_score}/100) viral eşiğin altında; daha güçlü haber bekleniyor.",
        }

    # Save the latest live score on the winner before rendering/uploading
    winner.viral_score = win_score
    winner.viral_score_breakdown = winner_entry["breakdown"]
    winner.save(update_fields=["viral_score", "viral_score_breakdown"])

    from news.services.youtube_uploader import upload_short_to_youtube

    # upload_short_to_youtube handles atomic MP4 generation, FFmpeg integrity check, and cooldown backoff!
    up_res = upload_short_to_youtube(winner, force_reupload=False)

    if up_res.get("ok"):
        settings_obj.last_youtube_auto_upload_at = timezone.now()
        settings_obj.save(update_fields=["last_youtube_auto_upload_at"])
        return {
            "ok": True,
            "article_id": winner.id,
            "article_title": winner.title,
            "viral_score": win_score,
            "short_url": up_res.get("short_url", ""),
            "detail": (
                f"🔥 En viral haber seçildi ({win_score}/100) ve YouTube Shorts'a yüklendi: "
                f"{winner.title[:65]} ({up_res.get('short_url', '')})"
            ),
        }

    return {
        "ok": False,
        "article_id": winner.id,
        "viral_score": win_score,
        "detail": up_res.get("detail", "YouTube yüklemesi tamamlanamadı."),
    }
