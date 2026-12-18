from django.contrib import admin
from news.models import Category, DailyDigestVideo, NewsArticle, SiteSetting, SyncLog, TrendingTopic
from news.services.article_generator import generate_or_update_article_for_topic


@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin):
    list_display = ("name", "name_fa", "slug", "order")
    prepopulated_fields = {"slug": ("name",)}


@admin.register(TrendingTopic)
class TrendingTopicAdmin(admin.ModelAdmin):
    list_display = ("rank", "keyword", "search_volume_display", "growth_rate", "category", "status", "last_synced_at")
    list_filter = ("status", "category", "is_active")
    search_fields = ("keyword",)
    actions = ["generate_news_action"]

    @admin.action(description="Seçili Google Trend başlıkları için SEO Haber Üret")
    def generate_news_action(self, request, queryset):
        count = 0
        for topic in queryset:
            generate_or_update_article_for_topic(topic, force_regenerate=True)
            count += 1
        self.message_user(request, f"{count} trend başlığı için haber üretildi.")


@admin.register(NewsArticle)
class NewsArticleAdmin(admin.ModelAdmin):
    list_display = ("title", "category", "focus_keyword", "seo_score", "youtube_short_duration", "youtube_uploaded", "views_count", "is_published", "published_at")
    list_filter = ("category", "youtube_uploaded", "is_breaking", "is_featured", "is_published")
    search_fields = ("title", "summary", "focus_keyword")
    actions = ["generate_youtube_short_action", "upload_youtube_short_action"]

    @admin.action(description="Seçili haberler için 9:16 YouTube Short (MP4) Üret")
    def generate_youtube_short_action(self, request, queryset):
        from news.services.youtube_shorts import generate_youtube_short_video
        count = 0
        for art in queryset:
            generate_youtube_short_video(art, force=True)
            count += 1
        self.message_user(request, f"{count} haber için 1080x1920 YouTube Short videosu üretildi.")

    @admin.action(description="Seçili haberleri YouTube Kanalına (Shorts) Yükle")
    def upload_youtube_short_action(self, request, queryset):
        from news.services.youtube_uploader import upload_short_to_youtube
        ok_cnt = 0
        for art in queryset:
            res = upload_short_to_youtube(art)
            if res.get("ok"):
                ok_cnt += 1
        self.message_user(request, f"{ok_cnt} haber YouTube Shorts'a yüklendi.")


@admin.register(SiteSetting)
class SiteSettingAdmin(admin.ModelAdmin):
    list_display = ("site_name", "ai_provider", "auto_pilot_enabled", "sync_interval_minutes", "last_sync_at")


@admin.register(DailyDigestVideo)
class DailyDigestVideoAdmin(admin.ModelAdmin):
    list_display = ("digest_date", "title", "duration_seconds", "youtube_uploaded", "youtube_video_id")
    list_filter = ("youtube_uploaded", "digest_date")
    search_fields = ("title", "youtube_video_id")


@admin.register(SyncLog)
class SyncLogAdmin(admin.ModelAdmin):
    list_display = ("started_at", "trigger_type", "trends_fetched", "articles_created", "status")
    readonly_fields = ("started_at", "completed_at")
