from django.urls import path
from news import views
from news.feeds import LatestNewsFeed

app_name = "news"

urlpatterns = [
    path("", views.home_view, name="home"),
    path("haber/<slug:slug>/", views.article_detail_view, name="article_detail"),
    path("kategori/<slug:slug>/", views.category_detail_view, name="category_detail"),
    path("canli-trendler/", views.trends_live_view, name="trends_live"),
    path("shorts/", views.shorts_gallery_view, name="shorts_gallery"),
    path("arama/", views.search_view, name="search"),
    path("trend/<int:topic_id>/git/", views.trend_go_or_generate_view, name="trend_go_or_generate"),
    # Corporate & Turkish Legal Compliance Pages (5651, KVKK, Uyar-Kaldır & AdSense)
    path("kunye/", views.kunye_view, name="kunye"),
    path("gizlilik-politikasi/", views.gizlilik_view, name="gizlilik"),
    path("iletisim/", views.iletisim_view, name="iletisim"),
    # Admin-Only Control Panel & Automation APIs
    path("panel/login/", views.panel_login_view, name="panel_login"),
    path("panel/logout/", views.panel_logout_view, name="panel_logout"),
    path("panel/", views.panel_dashboard_view, name="panel_dashboard"),
    path("panel/api/sync/", views.api_sync_trends_view, name="api_sync_trends"),
    path("panel/api/generate/<int:topic_id>/", views.api_generate_single_topic_view, name="api_generate_single_topic"),
    path("panel/api/custom-trend/", views.api_custom_keyword_generate_view, name="api_custom_keyword_generate"),
    path("panel/api/article/<int:article_id>/watermark/", views.api_article_watermark_view, name="api_article_watermark"),
    path("panel/api/article/<int:article_id>/instagram/", views.api_article_instagram_view, name="api_article_instagram"),
    path("panel/api/article/<int:article_id>/youtube-short/", views.api_article_youtube_short_view, name="api_article_youtube_short"),
    path("panel/api/article/<int:article_id>/index/", views.api_article_index_view, name="api_article_index"),
    path("panel/api/article/<int:article_id>/social/", views.api_article_social_view, name="api_article_social"),
    path("panel/api/batch-enhance/", views.api_batch_enhance_all_view, name="api_batch_enhance_all"),
    path("panel/api/batch-shorts/", views.api_batch_generate_shorts_view, name="api_batch_generate_shorts"),
    path("panel/api/youtube/upload-top-viral/", views.api_upload_top_viral_short_view, name="api_upload_top_viral_short"),
    path("panel/api/daily-digest/generate/", views.api_generate_daily_digest_view, name="api_generate_daily_digest"),
    path("panel/api/daily-digest/upload/", views.api_upload_daily_digest_view, name="api_upload_daily_digest"),
    path("panel/youtube/oauth/start/", views.youtube_oauth_start_view, name="youtube_oauth_start"),
    path("panel/youtube/oauth/callback/", views.youtube_oauth_callback_view, name="youtube_oauth_callback"),
    path("panel/settings/save/", views.panel_update_settings_view, name="panel_update_settings"),
    path("panel/article/<int:article_id>/delete/", views.panel_delete_article_view, name="panel_delete_article"),
    # Technical SEO & Feeds
    path("manifest.json", views.pwa_manifest_view, name="pwa_manifest"),
    path("ads.txt", views.ads_txt_view, name="ads_txt"),
    path("sitemap-news.xml", views.google_news_sitemap_view, name="google_news_sitemap"),
    path("rss.xml", LatestNewsFeed(), name="rss_feed"),
    path("robots.txt", views.robots_txt_view, name="robots_txt"),
    path("<str:key_name>.txt", views.indexnow_key_txt_view, name="indexnow_key_txt"),
]
