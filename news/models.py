from django.db import models
from django.utils import timezone
from django.utils.text import slugify
from django.urls import reverse
import uuid


def turkish_slugify(text: str) -> str:
    if not text:
        return ""
    tr_map = str.maketrans(
        "ğĞüÜşŞıİöÖçÇəƏ",
        "gGuUsSiIoOcCeE",
    )
    cleaned = text.translate(tr_map)
    slug = slugify(cleaned)
    return slug or f"haber-{uuid.uuid4().hex[:8]}"


class Category(models.Model):
    name = models.CharField("Kategori Adı (TR)", max_length=100)
    name_fa = models.CharField("نام دسته‌بندی (FA)", max_length=100, blank=True)
    slug = models.SlugField(max_length=120, unique=True)
    description = models.CharField(max_length=255, blank=True)
    icon = models.CharField(max_length=50, default="fa-bolt")
    color = models.CharField(max_length=30, default="red")
    trends_category_ids = models.JSONField(default=list, blank=True)
    order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["order", "name"]
        verbose_name = "Kategori"
        verbose_name_plural = "Kategoriler"

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = turkish_slugify(self.name)
        super().save(*args, **kwargs)

    def get_absolute_url(self):
        return reverse("news:category_detail", kwargs={"slug": self.slug})


class TrendingTopic(models.Model):
    STATUS_CHOICES = [
        ("pending", "Beklemede"),
        ("generated", "Haber Üretildi"),
        ("ignored", "Atlandı"),
    ]

    GEO_CHOICES = [
        ("TR", "🇹🇷 Türkiye"),
        ("US", "🇺🇸 ABD & Dünya"),
        ("DE", "🇩🇪 Almanya & Avrupa"),
        ("GB", "🇬🇧 İngiltere"),
        ("AZ", "🇦🇿 Azerbaycan"),
    ]

    GEO_FLAGS = {
        "TR": "🇹🇷 Türkiye",
        "US": "🇺🇸 ABD / Dünya",
        "DE": "🇩🇪 Almanya / Avrupa",
        "GB": "🇬🇧 İngiltere",
        "AZ": "🇦🇿 Azerbaycan",
    }

    SOURCE_CHOICES = [
        ("google_trends", "🔥 Google Trends"),
        ("son_dakika", "⚡ Son Dakika Ajans (TRT/NTV/CNN/AA/HT)"),
        ("google_news", "🌐 Google News Manşet"),
        ("x_twitter", "🐦 X (Twitter) Gündemi"),
    ]

    SOURCE_META = {
        "google_trends": {"label": "Google Trends", "icon": "fa-brands fa-google", "badge_cls": "bg-rose-600 text-white"},
        "son_dakika": {"label": "Son Dakika Ajans", "icon": "fa-solid fa-bolt", "badge_cls": "bg-amber-500 text-slate-950"},
        "google_news": {"label": "Google News Manşet", "icon": "fa-solid fa-newspaper", "badge_cls": "bg-indigo-600 text-white"},
        "x_twitter": {"label": "X (Twitter) Trend", "icon": "fa-brands fa-x-twitter", "badge_cls": "bg-slate-900 text-sky-400"},
    }

    keyword = models.CharField("Trend Başlığı", max_length=255, unique=True)
    slug = models.SlugField(max_length=255, db_index=True)
    source_platform = models.CharField(
        "Kaynak Platform",
        max_length=30,
        choices=SOURCE_CHOICES,
        default="google_trends",
        db_index=True,
    )
    geo_code = models.CharField("Ülke / Bölge", max_length=10, choices=GEO_CHOICES, default="TR", db_index=True)
    rank = models.PositiveIntegerField("Sıralama", default=999)
    search_volume = models.PositiveIntegerField("Arama Hacmi (Sayısal)", default=1000)
    search_volume_display = models.CharField("Arama Hacmi", max_length=50, default="1B+")
    growth_rate = models.PositiveIntegerField("Artış Oranı (%)", default=100)
    is_active = models.BooleanField("Aktif Trend", default=True)
    trend_started_at = models.DateTimeField("Trend Başlangıç Zamanı", null=True, blank=True)
    related_queries = models.JSONField("İlgili Aramalar", default=list, blank=True)
    trends_category_ids = models.JSONField("Google Kategori ID", default=list, blank=True)
    source_news_items = models.JSONField("Kaynak Haberler", default=list, blank=True)
    thumbnail_url = models.URLField("Görsel URL", max_length=1000, blank=True)
    category = models.ForeignKey(
        Category,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="trends",
    )
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="pending")
    first_seen_at = models.DateTimeField(auto_now_add=True)
    last_synced_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["rank", "-search_volume", "-last_synced_at"]
        verbose_name = "Google Trend Başlığı"
        verbose_name_plural = "Google Trend Başlıkları"

    def __str__(self):
        return f"[{self.geo_code}] #{self.rank} {self.keyword} ({self.search_volume_display})"

    @property
    def geo_display_badge(self):
        return self.GEO_FLAGS.get(self.geo_code, f"🌍 {self.geo_code}")

    @property
    def source_info(self):
        return self.SOURCE_META.get(self.source_platform, self.SOURCE_META["google_trends"])

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = turkish_slugify(self.keyword)
        super().save(*args, **kwargs)


class NewsArticle(models.Model):
    trending_topic = models.OneToOneField(
        TrendingTopic,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="article",
    )
    category = models.ForeignKey(
        Category,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="articles",
    )
    title = models.CharField("Haber Başlığı", max_length=320)
    slug = models.SlugField(max_length=340, unique=True, db_index=True)
    summary = models.TextField("Haber Özeti (Spot)")
    content_html = models.TextField("Haber İçeriği (HTML)")
    key_points = models.JSONField("Öne Çıkan Noktalar", default=list, blank=True)
    faq_items = models.JSONField("Sıkça Sorulan Sorular (FAQ)", default=list, blank=True)
    source_references = models.JSONField("Kaynaklar", default=list, blank=True)

    featured_image_url = models.URLField("Ana Görsel URL", max_length=1000, blank=True)
    watermarked_image_url = models.CharField("Filigranlı Özel Haber Kartı URL", max_length=500, blank=True)
    instagram_image_url = models.CharField("Instagram Özel Post Görseli (1080x1080) URL", max_length=500, blank=True)
    youtube_short_video_url = models.CharField("YouTube Shorts Video (9:16 MP4) URL", max_length=500, blank=True)
    youtube_short_poster_url = models.CharField("YouTube Shorts 9:16 Kapak Görseli URL", max_length=500, blank=True)
    youtube_short_duration = models.PositiveIntegerField("Short Video Süresi (Sn)", default=0)
    image_alt = models.CharField("Görsel Alt Metni (SEO)", max_length=320, blank=True)
    image_source = models.CharField("Görsel Kaynağı", max_length=150, blank=True)

    focus_keyword = models.CharField("Odak Anahtar Kelime", max_length=150, db_index=True)
    seo_title = models.CharField("SEO Meta Başlık", max_length=250)
    seo_description = models.CharField("SEO Meta Açıklama", max_length=350)
    tags = models.JSONField("Etiketler & Trend Sorgular", default=list, blank=True)
    seo_score = models.PositiveIntegerField("SEO Puanı", default=94)
    viral_score = models.PositiveIntegerField("YouTube Shorts Viral Skoru", default=0, db_index=True)
    viral_score_breakdown = models.JSONField("Viral Skor Detayları", default=dict, blank=True)
    generation_engine = models.CharField("Üretim Motoru", max_length=50, default="Smart Hybrid SEO Engine")

    # Instant Indexing Tracking (Google Indexing API & IndexNow)
    is_indexed_pinged = models.BooleanField("İndeks Ping Gönderildi", default=False)
    indexed_at = models.DateTimeField("İndeks Gönderim Zamanı", null=True, blank=True)
    indexing_status = models.CharField("İndeks Durumu", max_length=255, blank=True)

    # Social Media Auto-Publish Tracking (Telegram, Twitter/X, Instagram & YouTube Shorts)
    telegram_sent = models.BooleanField("Telegram'a Gönderildi", default=False)
    twitter_sent = models.BooleanField("Twitter/X'e Gönderildi", default=False)
    instagram_sent = models.BooleanField("Instagram'a Gönderildi", default=False)
    youtube_uploaded = models.BooleanField("YouTube Shorts'a Yüklendi", default=False)
    youtube_uploaded_at = models.DateTimeField("YouTube Yükleme Zamanı", null=True, blank=True, db_index=True)
    youtube_video_id = models.CharField("YouTube Video ID", max_length=60, blank=True)
    youtube_short_url = models.URLField("YouTube Shorts Linki", max_length=300, blank=True)
    youtube_upload_log = models.CharField("YouTube Yükleme Durumu", max_length=255, blank=True)
    social_shared_at = models.DateTimeField("Sosyal Medya Paylaşım Zamanı", null=True, blank=True)
    social_share_log = models.CharField("Sosyal Medya Kaydı", max_length=255, blank=True)

    reading_time = models.PositiveIntegerField("Okuma Süresi (Dk)", default=3)
    views_count = models.PositiveIntegerField("Görüntülenme", default=0)
    is_breaking = models.BooleanField("Son Dakika", default=False)
    is_featured = models.BooleanField("Manşet / Öne Çıkan", default=False)
    is_published = models.BooleanField("Yayında", default=True)

    published_at = models.DateTimeField(default=timezone.now, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-published_at"]
        verbose_name = "Haber Makalesi"
        verbose_name_plural = "Haber Makaleleri"

    def __str__(self):
        return self.title

    def save(self, *args, **kwargs):
        if not self.slug:
            base_slug = turkish_slugify(self.title)[:280]
            slug = base_slug
            counter = 1
            while NewsArticle.objects.filter(slug=slug).exclude(pk=self.pk).exists():
                slug = f"{base_slug}-{counter}"
                counter += 1
            self.slug = slug
        super().save(*args, **kwargs)

    def get_absolute_url(self):
        return reverse("news:article_detail", kwargs={"slug": self.slug})

    @property
    def display_image(self):
        if self.watermarked_image_url:
            return self.watermarked_image_url
        return self.featured_image_url


class SiteSetting(models.Model):
    AI_PROVIDER_CHOICES = [
        ("hybrid", "Smart Hybrid SEO Engine (Ücretsiz - Gerçek Haber + SEO Sentezi)"),
        ("gemini", "Google Gemini 2.0 Flash AI"),
        ("openai", "OpenAI GPT-4o AI"),
    ]

    TTS_VOICE_CHOICES = [
        ("gemini_orus", "🌟 Gemini 2.5 AI — Orus (Ultra Doğal İnsan Kalitesinde Erkek TV Spikeri • Gemini Key)"),
        ("gemini_kore", "🌟 Gemini 2.5 AI — Kore (Ultra Doğal İnsan Kalitesinde Kadın TV Spikeri • Gemini Key)"),
        ("elevenlabs", "🎙️ ElevenLabs Studio — Gerçek İnsan Türkçe Haber Spikeri (ElevenLabs Key)"),
        ("edge_ahmet", "⭐ Ahmet Neural — Doğal Erkek TV Haber Spikeri (Ücretsiz)"),
        ("edge_emel", "⭐ Emel Neural — Doğal Kadın TV Haber Spikeri (Ücretsiz)"),
        ("openai_onyx", "OpenAI Studio Erkek Spiker (Onyx - OpenAI Key ile)"),
        ("openai_nova", "OpenAI Studio Kadın Spiker (Nova - OpenAI Key ile)"),
        ("gtts_tr", "Google Yedek Türkçe Spiker (Basit)"),
    ]

    YOUTUBE_PRIVACY_CHOICES = [
        ("public", "Herkese Açık (Public)"),
        ("unlisted", "Liste Dışı (Unlisted)"),
        ("private", "Gizli / Taslak (Private)"),
    ]

    site_name = models.CharField(max_length=120, default="TRENDODAK")
    site_tagline = models.CharField(
        max_length=255,
        default="Google Trends Tabanlı Türkiye, Avrupa ve Dünya Son Dakika Haber Odağı",
    )
    site_domain = models.CharField(max_length=255, default="https://trendodak.com")

    # Multi-Country & Multi-Source Viral Hunter Settings
    enabled_geos = models.CharField(
        "Aktif Google Trends Ülkeleri",
        max_length=100,
        default="TR",
    )
    enable_son_dakika_rss = models.BooleanField(
        "Son Dakika Ajans RSS (TRT, NTV, CNN Türk, AA, Habertürk)",
        default=True,
    )
    enable_google_news_top = models.BooleanField(
        "Google News Türkiye Manşetler",
        default=True,
    )
    enable_x_twitter_trends = models.BooleanField(
        "X (Twitter) Türkiye Trendleri",
        default=True,
    )
    auto_internal_linking = models.BooleanField("Otomatik SEO İç Linkleme", default=True)

    # AI Content Generation Settings
    ai_provider = models.CharField(max_length=30, choices=AI_PROVIDER_CHOICES, default="hybrid")
    gemini_api_key = models.CharField(max_length=255, blank=True)
    openai_api_key = models.CharField(max_length=255, blank=True)

    # Auto-Pilot Scheduler Settings
    auto_pilot_enabled = models.BooleanField(default=True)
    sync_interval_minutes = models.PositiveIntegerField(default=15)
    max_articles_per_sync = models.PositiveIntegerField(default=10)
    min_search_volume = models.PositiveIntegerField(default=1000)
    last_sync_at = models.DateTimeField(null=True, blank=True)

    # 1. Watermark & Branded News Card Generator Settings
    auto_generate_watermark = models.BooleanField(default=True)
    use_watermark_as_main_image = models.BooleanField(default=True)
    watermark_brand_text = models.CharField(max_length=80, default="TRENDODAK.COM")

    # 2. Google Indexing API & IndexNow Settings
    auto_index_on_publish = models.BooleanField(default=True)
    indexnow_api_key = models.CharField(max_length=100, default="trendhaber2026indexnowkey998877")
    google_service_account_json = models.TextField(blank=True)

    # 3. Telegram, Instagram, Twitter (X) & YouTube Shorts Auto-Publisher Settings
    auto_publish_social = models.BooleanField(default=True)
    telegram_bot_token = models.CharField(max_length=200, blank=True)
    telegram_chat_id = models.CharField(max_length=100, blank=True)
    instagram_account_id = models.CharField("Instagram Business Account ID", max_length=120, blank=True)
    instagram_access_token = models.CharField("Instagram Graph API Access Token", max_length=500, blank=True)
    twitter_api_key = models.CharField(max_length=150, blank=True)
    twitter_api_secret = models.CharField(max_length=150, blank=True)
    twitter_access_token = models.CharField(max_length=150, blank=True)
    twitter_access_secret = models.CharField(max_length=150, blank=True)
    custom_webhook_url = models.URLField(max_length=500, blank=True)

    # 3B. YouTube Shorts Automated Video Generator & Uploader Settings
    auto_generate_youtube_short = models.BooleanField("Her Yeni Haber İçin YouTube Short (9:16 Video) Üret", default=True)
    auto_upload_youtube_short = models.BooleanField("Üretilen Short'u YouTube Kanalına Otomatik Yükle", default=True)
    youtube_tts_voice = models.CharField("Türkçe Seslendirme Spikeri", max_length=30, choices=TTS_VOICE_CHOICES, default="edge_ahmet")
    elevenlabs_api_key = models.CharField("ElevenLabs API Key (Opsiyonel)", max_length=255, blank=True)
    elevenlabs_voice_id = models.CharField("ElevenLabs Voice ID", max_length=120, blank=True, default="pNInz6obpgDQGcFmaJgB")
    youtube_bg_music_enabled = models.BooleanField("Haber Stüdyosu Arka Plan Müziği", default=True)
    youtube_client_id = models.CharField("YouTube OAuth Client ID", max_length=255, blank=True)
    youtube_client_secret = models.CharField("YouTube OAuth Client Secret", max_length=255, blank=True)
    youtube_refresh_token = models.TextField("YouTube OAuth Refresh Token", blank=True)
    youtube_channel_name = models.CharField("Bağlı YouTube Kanalı", max_length=150, blank=True)
    youtube_privacy_status = models.CharField("YouTube Gizlilik Durumu", max_length=20, choices=YOUTUBE_PRIVACY_CHOICES, default="public")
    youtube_smart_viral_selector = models.BooleanField(
        "Akıllı Viral Seçici (Sadece En Popüler Haberleri Zamanlayarak Yükle)",
        default=True,
    )
    youtube_daily_upload_limit = models.PositiveIntegerField(
        "Günlük Maksimum YouTube Short Limiti",
        default=6,
    )
    youtube_min_upload_interval_minutes = models.PositiveIntegerField(
        "İki YouTube Short Yüklemesi Arası Minimum Süre (Dk)",
        default=120,
    )
    youtube_active_hours_start = models.PositiveIntegerField(
        "Otomatik Yükleme Başlangıç Saati (TR)",
        default=8,
    )
    youtube_active_hours_end = models.PositiveIntegerField(
        "Otomatik Yükleme Bitiş Saati (TR)",
        default=24,
    )
    last_youtube_auto_upload_at = models.DateTimeField(
        "Son Otomatik YouTube Short Yükleme Zamanı",
        null=True,
        blank=True,
    )

    # 3C. Daily 16:9 Horizontal News Bulletin ("Günün Özeti" — 3.5-5 min Long-Form for 4,000 Watch Hours & High RPM)
    auto_daily_digest_enabled = models.BooleanField(
        "Her Akşam Otomatik 16:9 'Günün Özeti' Haber Bülteni Üret",
        default=True,
    )
    daily_digest_auto_upload = models.BooleanField(
        "Üretilen 'Günün Özeti' Videosunu YouTube'a Otomatik Yükle",
        default=True,
    )
    daily_digest_hour_tr = models.PositiveIntegerField(
        "Günlük Bülten Yayın Saati (TR, 0-23)",
        default=20,
    )
    daily_digest_story_count = models.PositiveIntegerField(
        "Bültendeki Haber Sayısı (3-7)",
        default=5,
    )

    # 4. Monetization, Google AdSense, Ad Slots & Affiliate Settings
    ads_enabled = models.BooleanField("Reklamları Aktifleştir", default=True)
    show_demo_ads = models.BooleanField("Örnek (Demo) Reklam Alanlarını Göster", default=True)
    adsense_client_id = models.CharField("Google AdSense Publisher ID", max_length=100, blank=True, default="")
    ads_txt_content = models.TextField(
        "ads.txt İçeriği",
        blank=True,
        default="google.com, pub-0000000000000000, DIRECT, f08c47fec0942fa0",
    )
    header_ad_code = models.TextField("Üst Manşet (Header 728x90) Reklam Kodu", blank=True)
    sidebar_ad_code = models.TextField("Yan Menü (Sidebar 300x250) Reklam Kodu", blank=True)
    in_article_ad_code = models.TextField("Haber İçi (In-Article) Reklam Kodu", blank=True)
    footer_native_ad_code = models.TextField("Haber Sonu (Taboola/MGID/Admatic) Reklam Kodu", blank=True)

    affiliate_cta_enabled = models.BooleanField("Finans Tablosu Affiliate Butonu Aktif", default=True)
    affiliate_cta_title = models.CharField(
        max_length=160,
        default=" Sıfır Komisyonla Anında Altın, Dolar & Kripto Al-Sat (Kayıt Bonusu)",
    )
    affiliate_cta_url = models.URLField(max_length=500, default="https://www.trbinance.com")

    class Meta:
        verbose_name = "Site & Otomasyon Ayarı"
        verbose_name_plural = "Site & Otomasyon Ayarları"

    def __str__(self):
        return self.site_name

    @classmethod
    def get_solo(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj


class DailyDigestVideo(models.Model):
    """
    Daily 16:9 Full HD (1920x1080) Turkish Evening News Bulletin ("Günün Özeti")
    combining the top 5 diverse viral Turkish news stories of the day (3.5-5 min)
    with custom 1280x720 thumbnail and automatic clickable YouTube timeline chapters.
    """
    digest_date = models.DateField("Bülten Tarihi", unique=True, db_index=True)
    title = models.CharField("Bülten Başlığı", max_length=260)
    articles = models.ManyToManyField(NewsArticle, blank=True, related_name="daily_digests")
    chapters_json = models.JSONField("YouTube Bölüm Zamanları (Chapters)", default=list, blank=True)
    video_url = models.CharField("16:9 Bülten Video URL", max_length=500, blank=True)
    thumbnail_url = models.CharField("1280x720 YouTube Kapak Görseli URL", max_length=500, blank=True)
    duration_seconds = models.PositiveIntegerField("Toplam Süre (Sn)", default=0)
    youtube_uploaded = models.BooleanField("YouTube'a Yüklendi", default=False)
    youtube_uploaded_at = models.DateTimeField("YouTube Yükleme Zamanı", null=True, blank=True)
    youtube_video_id = models.CharField("YouTube Video ID", max_length=60, blank=True)
    youtube_watch_url = models.URLField("YouTube Video Linki", max_length=300, blank=True)
    youtube_upload_log = models.CharField("YouTube Yükleme Durumu", max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-digest_date"]
        verbose_name = "Günlük 16:9 Günün Özeti Bülteni"
        verbose_name_plural = "Günlük 16:9 Günün Özeti Bültenleri"

    def __str__(self):
        return f"[{self.digest_date}] {self.title[:60]}"


class SyncLog(models.Model):
    started_at = models.DateTimeField(auto_now_add=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    trigger_type = models.CharField(max_length=30, default="manual")
    trends_fetched = models.PositiveIntegerField(default=0)
    articles_created = models.PositiveIntegerField(default=0)
    articles_updated = models.PositiveIntegerField(default=0)
    status = models.CharField(max_length=20, default="success")
    details = models.TextField(blank=True)

    class Meta:
        ordering = ["-started_at"]
        verbose_name = "Senkronizasyon Kaydı"
        verbose_name_plural = "Senkronizasyon Kayıtları"

    def __str__(self):
        return f"[{self.started_at:%Y-%m-%d %H:%M}] {self.status} ({self.articles_created} yeni haber)"
