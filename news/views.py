from functools import wraps
import json
from django.contrib import messages
from django.contrib.auth import authenticate, login, logout
from django.db.models import Avg, Count, F, Q, Sum
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from news.models import Category, DailyDigestVideo, NewsArticle, SiteSetting, SyncLog, TrendingTopic, turkish_slugify
from news.services.article_generator import (
    generate_or_update_article_for_topic,
    sync_google_trends_and_generate_news,
)
from news.services.google_indexer import notify_search_engines_for_article
from news.services.image_watermark import generate_branded_news_card, generate_instagram_post_card
from news.services.social_publisher import (
    auto_publish_article_to_social,
    format_instagram_caption,
    publish_to_instagram,
)
from news.services.trends_scraper import ensure_default_categories, resolve_category_for_trend
from news.services.youtube_shorts import format_youtube_short_metadata, generate_youtube_short_video
from news.services.youtube_uploader import (
    build_youtube_oauth_url,
    exchange_youtube_oauth_code,
    upload_short_to_youtube,
)


def staff_required(view_func):
    """
    Ensures only authenticated staff/admin users can access the Control Panel (/panel/)
    and its automation APIs. Normal site visitors cannot access it.
    """
    @wraps(view_func)
    def _wrapped(request, *args, **kwargs):
        if not request.user.is_authenticated or not request.user.is_staff:
            if request.path.startswith("/panel/api/"):
                return JsonResponse({"ok": False, "error": "Yetkisiz erişim (Admin girişi gerekli)."}, status=403)
            return redirect("news:panel_login")
        return view_func(request, *args, **kwargs)
    return _wrapped


def home_view(request):
    from datetime import timedelta
    from django.utils import timezone

    settings_obj = SiteSetting.get_solo()
    should_auto_sync = (
        not TrendingTopic.objects.filter(is_active=True, geo_code="TR").exists()
        or settings_obj.last_sync_at is None
        or (timezone.now() - settings_obj.last_sync_at > timedelta(minutes=max(5, settings_obj.sync_interval_minutes)))
    )
    if should_auto_sync:
        try:
            sync_google_trends_and_generate_news(
                generate_articles=True,
                max_articles=8,
                trigger_type="auto_page_refresh",
            )
        except Exception:
            ensure_default_categories()

    published_qs = NewsArticle.objects.filter(is_published=True).select_related("category", "trending_topic")

    # Prioritize currently active Turkey (TR) trends ordered by live Google Trends rank (#1, #2, #3, #4...)
    active_tr_articles = list(
        published_qs.filter(trending_topic__is_active=True, trending_topic__geo_code="TR")
        .order_by("trending_topic__rank", "-published_at")[:16]
    )
    if len(active_tr_articles) < 16:
        used_ids = [a.id for a in active_tr_articles]
        extra_articles = list(published_qs.exclude(id__in=used_ids).order_by("-published_at")[: 16 - len(active_tr_articles)])
        ordered_feed = active_tr_articles + extra_articles
    else:
        ordered_feed = active_tr_articles

    hero_article = ordered_feed[0] if ordered_feed else None
    sub_hero_articles = ordered_feed[1:4]
    latest_articles = ordered_feed[4:16]
    most_read_articles = published_qs.order_by("-views_count", "-published_at")[:6]

    live_trends = (
        TrendingTopic.objects.filter(is_active=True, geo_code="TR", source_platform="google_trends")
        .select_related("category", "article")
        .order_by("rank")[:20]
    )
    viral_multi_trends = (
        TrendingTopic.objects.filter(
            is_active=True,
            source_platform__in=["son_dakika", "google_news", "x_twitter"],
        )
        .select_related("category", "article")
        .order_by("rank", "-last_synced_at")[:12]
    )
    categories = Category.objects.all()

    category_sections = []
    for cat in categories[:4]:
        cat_articles = published_qs.filter(category=cat).order_by("-published_at")[:4]
        if cat_articles:
            category_sections.append({"category": cat, "articles": cat_articles})

    from news.services.market_data import get_sidebar_live_widgets

    live_widgets = get_sidebar_live_widgets()

    context = {
        "hero_article": hero_article,
        "sub_hero_articles": sub_hero_articles,
        "latest_articles": latest_articles,
        "most_read_articles": most_read_articles,
        "live_trends": live_trends,
        "viral_multi_trends": viral_multi_trends,
        "category_sections": category_sections,
        "total_trends_count": TrendingTopic.objects.filter(is_active=True).count(),
        "total_articles_count": published_qs.count(),
        **live_widgets,
    }
    response = render(request, "news/home.html", context)
    response["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    return response


def article_detail_view(request, slug):
    article = get_object_or_404(
        NewsArticle.objects.select_related("category", "trending_topic"),
        slug=slug,
        is_published=True,
    )
    NewsArticle.objects.filter(pk=article.pk).update(views_count=F("views_count") + 1)
    article.views_count += 1

    related_articles = (
        NewsArticle.objects.filter(is_published=True)
        .exclude(pk=article.pk)
        .select_related("category", "trending_topic")
    )
    if article.category:
        cat_related = list(related_articles.filter(category=article.category)[:4])
        if len(cat_related) < 4:
            extra = list(
                related_articles.exclude(pk__in=[a.pk for a in cat_related])[: 4 - len(cat_related)]
            )
            cat_related.extend(extra)
        related_articles = cat_related
    else:
        related_articles = list(related_articles[:4])

    sidebar_trends = (
        TrendingTopic.objects.filter(is_active=True, geo_code="TR")
        .select_related("article", "category")
        .order_by("rank")[:12]
    )

    article_url = request.build_absolute_uri(article.get_absolute_url())
    primary_img = (
        request.build_absolute_uri(article.watermarked_image_url)
        if article.watermarked_image_url
        else article.featured_image_url
    )
    news_schema = {
        "@context": "https://schema.org",
        "@type": "NewsArticle",
        "mainEntityOfPage": {"@type": "WebPage", "@id": article_url},
        "headline": article.seo_title or article.title,
        "description": article.seo_description or article.summary,
        "image": [primary_img] if primary_img else [],
        "datePublished": article.published_at.isoformat(),
        "dateModified": article.updated_at.isoformat(),
        "author": {
            "@type": "Organization",
            "name": "TRENDODAK Haber Merkezi",
        },
        "publisher": {
            "@type": "Organization",
            "name": "TRENDODAK",
        },
        "keywords": ", ".join(article.tags or [article.focus_keyword]),
        "articleSection": article.category.name if article.category else "Gündem",
        "inLanguage": "tr-TR",
    }

    faq_schema = None
    if article.faq_items:
        faq_schema = {
            "@context": "https://schema.org",
            "@type": "FAQPage",
            "mainEntity": [
                {
                    "@type": "Question",
                    "name": item.get("question", ""),
                    "acceptedAnswer": {
                        "@type": "Answer",
                        "text": item.get("answer", ""),
                    },
                }
                for item in article.faq_items
                if item.get("question") and item.get("answer")
            ],
        }

    context = {
        "article": article,
        "related_articles": related_articles,
        "sidebar_trends": sidebar_trends,
        "news_schema_json": json.dumps(news_schema, ensure_ascii=False),
        "faq_schema_json": json.dumps(faq_schema, ensure_ascii=False) if faq_schema else None,
    }
    return render(request, "news/article_detail.html", context)


def category_detail_view(request, slug):
    category = get_object_or_404(Category, slug=slug)
    articles = (
        NewsArticle.objects.filter(is_published=True, category=category)
        .select_related("category", "trending_topic")
        .order_by("-published_at")
    )
    category_trends = (
        TrendingTopic.objects.filter(category=category)
        .select_related("article")
        .order_by("rank")[:15]
    )
    return render(
        request,
        "news/category.html",
        {
            "category": category,
            "articles": articles,
            "category_trends": category_trends,
        },
    )


def trends_live_view(request):
    from django.db.models import Case, IntegerField, Value, When

    trends = (
        TrendingTopic.objects.filter(is_active=True)
        .annotate(
            is_tr_first=Case(
                When(geo_code="TR", then=Value(0)),
                default=Value(1),
                output_field=IntegerField(),
            )
        )
        .select_related("category", "article")
        .order_by("is_tr_first", "rank", "-last_synced_at")
    )
    cat_slug = request.GET.get("kategori")
    geo_code = (request.GET.get("ulke") or "").strip().upper()
    source_code = (request.GET.get("kaynak") or "").strip().lower()
    if source_code in ("google_trends", "son_dakika", "google_news", "x_twitter"):
        trends = trends.filter(source_platform=source_code)
    else:
        source_code = None
    if geo_code in ("TR", "US", "DE", "GB", "AZ"):
        trends = trends.filter(geo_code=geo_code)
    else:
        geo_code = None
    if cat_slug:
        trends = trends.filter(category__slug=cat_slug)
    return render(
        request,
        "news/trends_live.html",
        {
            "trends": trends,
            "selected_category": cat_slug,
            "selected_geo": geo_code,
            "selected_source": source_code,
        },
    )


def search_view(request):
    q = (request.GET.get("q") or "").strip()
    articles = NewsArticle.objects.filter(is_published=True).select_related("category", "trending_topic")
    matching_trends = TrendingTopic.objects.none()
    if q:
        articles = articles.filter(
            Q(title__icontains=q)
            | Q(summary__icontains=q)
            | Q(focus_keyword__icontains=q)
            | Q(content_html__icontains=q)
        )
        matching_trends = TrendingTopic.objects.filter(keyword__icontains=q).select_related("article", "category")[:10]
    else:
        articles = articles[:20]

    return render(
        request,
        "news/search.html",
        {
            "query": q,
            "articles": articles,
            "matching_trends": matching_trends,
        },
    )


def trend_go_or_generate_view(request, topic_id):
    topic = get_object_or_404(TrendingTopic, pk=topic_id)
    if hasattr(topic, "article") and topic.article:
        return redirect(topic.article.get_absolute_url())
    article = generate_or_update_article_for_topic(topic, force_regenerate=False)
    return redirect(article.get_absolute_url())


def shorts_gallery_view(request):
    short_articles = (
        NewsArticle.objects.filter(is_published=True)
        .exclude(youtube_short_video_url="")
        .select_related("category", "trending_topic")
        .order_by("-published_at")[:40]
    )
    latest_digest = DailyDigestVideo.objects.exclude(video_url="").order_by("-digest_date").first()
    return render(
        request,
        "news/shorts_gallery.html",
        {
            "short_articles": short_articles,
            "latest_digest": latest_digest,
        },
    )


# ==============================================================================
# ADMIN-ONLY EDITORIAL & GOOGLE TRENDS AUTOMATION CONTROL PANEL (/panel/)
# ==============================================================================
def panel_login_view(request):
    if request.user.is_authenticated and request.user.is_staff:
        return redirect("news:panel_dashboard")

    error_msg = None
    if request.method == "POST":
        username = (request.POST.get("username") or "").strip()
        password = request.POST.get("password") or ""
        user = authenticate(request, username=username, password=password)
        if user is not None and user.is_staff:
            login(request, user)
            return redirect("news:panel_dashboard")
        else:
            error_msg = "Geçersiz kullanıcı adı veya şifre! (نام کاربری یا رمز عبور اشتباه است)"

    return render(request, "news/panel_login.html", {"error_msg": error_msg})


def panel_logout_view(request):
    logout(request)
    return redirect("news:home")


@staff_required
def panel_dashboard_view(request):
    from django.db.models import Case, IntegerField, Value, When

    settings_obj = SiteSetting.get_solo()
    trends = (
        TrendingTopic.objects.filter(is_active=True)
        .annotate(
            is_tr_first=Case(
                When(geo_code="TR", then=Value(0)),
                default=Value(1),
                output_field=IntegerField(),
            )
        )
        .select_related("category", "article")
        .order_by("is_tr_first", "rank", "-last_synced_at")[:50]
    )
    articles = NewsArticle.objects.select_related("category", "trending_topic").order_by("-published_at")[:30]
    logs = SyncLog.objects.all()[:12]

    agg = NewsArticle.objects.aggregate(
        avg_seo=Avg("seo_score"),
        total_views=Sum("views_count"),
        total_count=Count("id"),
    )

    panel_lang = request.GET.get("lang") or request.session.get("panel_lang", "tr")
    if panel_lang in ("tr", "fa"):
        request.session["panel_lang"] = panel_lang

    youtube_redirect_uri = request.build_absolute_uri("/panel/youtube/oauth/callback/")

    from news.services.viral_selector import get_youtube_shorts_queue_status
    yt_queue_status = get_youtube_shorts_queue_status(limit_candidates=3)
    today_date = timezone.localtime(timezone.now()).date()
    today_digest = (
        DailyDigestVideo.objects.filter(digest_date=today_date).first()
        or DailyDigestVideo.objects.order_by("-digest_date").first()
    )

    context = {
        "settings_obj": settings_obj,
        "trends": trends,
        "articles": articles,
        "logs": logs,
        "panel_lang": panel_lang,
        "youtube_redirect_uri": youtube_redirect_uri,
        "yt_queue_status": yt_queue_status,
        "today_digest": today_digest,
        "stats": {
            "total_trends": TrendingTopic.objects.count(),
            "active_trends": TrendingTopic.objects.filter(is_active=True).count(),
            "total_articles": agg["total_count"] or 0,
            "watermarked_count": NewsArticle.objects.exclude(watermarked_image_url="").count(),
            "shorts_count": NewsArticle.objects.exclude(youtube_short_video_url="").count(),
            "youtube_uploaded_count": NewsArticle.objects.filter(youtube_uploaded=True).count(),
            "indexed_count": NewsArticle.objects.filter(is_indexed_pinged=True).count(),
            "avg_seo_score": round(agg["avg_seo"] or 94),
            "total_views": agg["total_views"] or 0,
        },
    }
    response = render(request, "news/panel.html", context)
    response["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    response["Clear-Site-Data"] = '"cache"'
    return response


@staff_required
@require_POST
def api_sync_trends_view(request):
    trends_only = request.POST.get("trends_only") == "true"
    geo_filter = (request.POST.get("geo") or "").strip().upper() or None
    source_filter = (request.POST.get("source") or "").strip().lower() or None
    max_articles_raw = request.POST.get("max_articles")
    try:
        max_articles = int(max_articles_raw) if max_articles_raw else None
    except ValueError:
        max_articles = None

    result = sync_google_trends_and_generate_news(
        generate_articles=not trends_only,
        max_articles=max_articles,
        trigger_type="panel_manual",
        geo_filter=geo_filter,
        source_filter=source_filter,
    )
    return JsonResponse(
        {
            "ok": True,
            "trends_fetched": result["trends_fetched"],
            "articles_created": result["articles_created"],
            "message": (
                f"Çoklu Gündem Motoru üzerinden {result['trends_fetched']} aktif gündem/trend çekildi ve "
                f"{result['articles_created']} yeni Türkçe SEO haber makalesi üretildi."
            ),
        }
    )


@staff_required
@require_POST
def api_generate_single_topic_view(request, topic_id):
    topic = get_object_or_404(TrendingTopic, pk=topic_id)
    force = request.POST.get("force", "true") == "true"
    article = generate_or_update_article_for_topic(topic, force_regenerate=force)
    return JsonResponse(
        {
            "ok": True,
            "article_id": article.id,
            "title": article.title,
            "url": article.get_absolute_url(),
            "seo_score": article.seo_score,
            "watermarked_image_url": article.watermarked_image_url,
            "engine": article.generation_engine,
            "message": f"'{article.title}' haberi {article.seo_score}/100 SEO puanıyla üretildi ve yayınlandı!",
        }
    )


@staff_required
@require_POST
def api_custom_keyword_generate_view(request):
    keyword = (request.POST.get("keyword") or "").strip()
    if not keyword:
        return JsonResponse({"ok": False, "error": "Lütfen bir trend veya anahtar kelime girin."}, status=400)

    categories_by_slug = ensure_default_categories()
    cat = resolve_category_for_trend(keyword, [keyword], [], categories_by_slug)
    topic, _ = TrendingTopic.objects.update_or_create(
        keyword=keyword,
        defaults={
            "slug": turkish_slugify(keyword),
            "rank": 50,
            "search_volume": 50000,
            "search_volume_display": "50B+",
            "growth_rate": 500,
            "is_active": False,
            "category": cat,
            "related_queries": [keyword],
        },
    )
    article = generate_or_update_article_for_topic(topic, force_regenerate=True)
    return JsonResponse(
        {
            "ok": True,
            "article_id": article.id,
            "title": article.title,
            "url": article.get_absolute_url(),
            "seo_score": article.seo_score,
            "message": f"'{keyword}' için özel SEO haber makalesi başarıyla üretildi!",
        }
    )


@staff_required
@require_POST
def api_article_watermark_view(request, article_id):
    article = get_object_or_404(NewsArticle, pk=article_id)
    settings_obj = SiteSetting.get_solo()
    card_url = generate_branded_news_card(
        article,
        brand_text=settings_obj.watermark_brand_text or settings_obj.site_name,
    )
    return JsonResponse(
        {
            "ok": True,
            "card_url": card_url,
            "message": f"'{article.focus_keyword}' için 1200x675 özel filigranlı haber kartı oluşturuldu!",
        }
    )


@staff_required
@require_POST
def api_article_index_view(request, article_id):
    article = get_object_or_404(NewsArticle, pk=article_id)
    res = notify_search_engines_for_article(article)
    return JsonResponse(
        {
            "ok": res["ok"],
            "status": res["status"],
            "message": f"'{article.focus_keyword}' haberi arama motorlarına bildirildi ({res['status']}).",
        }
    )


@staff_required
@require_POST
def api_article_social_view(request, article_id):
    article = get_object_or_404(NewsArticle, pk=article_id)
    res = auto_publish_article_to_social(article)
    return JsonResponse(
        {
            "ok": True,
            "social_ok": res["ok"],
            "log": res["log"],
            "message": f"Sosyal Medya Paylaşım Durumu: {res['log']}",
        }
    )


@staff_required
@require_POST
def api_article_instagram_view(request, article_id):
    article = get_object_or_404(NewsArticle, pk=article_id)
    settings_obj = SiteSetting.get_solo()
    brand = settings_obj.watermark_brand_text or "TRENDODAK.COM"
    ig_url = generate_instagram_post_card(article, brand_text=brand)

    base_domain = (settings_obj.site_domain or "https://trendodak.com").rstrip("/")
    full_url = f"{base_domain}{article.get_absolute_url()}"
    caption = format_instagram_caption(article, full_url)

    api_status = "1080x1080 Instagram Post Görseli ve Türkçe Açıklama/Hashtag Metni Hazır!"
    published = False
    if settings_obj.instagram_account_id.strip() and settings_obj.instagram_access_token.strip():
        ig_res = publish_to_instagram(
            article,
            settings_obj.instagram_account_id.strip(),
            settings_obj.instagram_access_token.strip(),
            full_url,
        )
        published = ig_res["ok"]
        api_status = f"Instagram API: {ig_res['detail']}"
        if published:
            article.instagram_sent = True
            article.save(update_fields=["instagram_sent"])

    return JsonResponse(
        {
            "ok": True,
            "published": published,
            "instagram_image_url": ig_url,
            "caption": caption,
            "title": article.title,
            "message": api_status,
        }
    )


@staff_required
@require_POST
def api_article_youtube_short_view(request, article_id):
    article = get_object_or_404(NewsArticle, pk=article_id)
    action = (request.POST.get("action") or "generate").strip().lower()
    force_regen = request.POST.get("force") == "true"

    settings_obj = SiteSetting.get_solo()
    base_domain = (settings_obj.site_domain or "https://trendodak.com").rstrip("/")
    full_url = f"{base_domain}{article.get_absolute_url()}"

    gen_res = generate_youtube_short_video(article, force=(force_regen or not article.youtube_short_video_url))
    meta = format_youtube_short_metadata(article, full_url)

    upload_status = article.youtube_upload_log or (
        f"1080x1920 HD YouTube Short videosu (0:{gen_res['duration']:02d}) hazır!"
    )
    uploaded = article.youtube_uploaded

    if action == "upload":
        up_res = upload_short_to_youtube(article, force_reupload=False)
        uploaded = up_res.get("ok", False)
        upload_status = up_res.get("detail", upload_status)

    return JsonResponse(
        {
            "ok": True,
            "video_url": article.youtube_short_video_url,
            "duration": article.youtube_short_duration,
            "yt_title": meta["title"],
            "yt_description": meta["description"],
            "yt_tags": ", ".join(meta["tags"]),
            "youtube_uploaded": uploaded,
            "youtube_short_url": article.youtube_short_url,
            "youtube_connected": bool(
                settings_obj.youtube_client_id.strip()
                and settings_obj.youtube_client_secret.strip()
                and settings_obj.youtube_refresh_token.strip()
            ),
            "message": upload_status,
        }
    )


@staff_required
@require_POST
def api_batch_generate_shorts_view(request):
    from news.services.viral_selector import get_youtube_shorts_queue_status

    settings_obj = SiteSetting.get_solo()
    q_status = get_youtube_shorts_queue_status(limit_candidates=5)
    pending_articles = [c["article"] for c in q_status["top_candidates"]]
    remaining_quota = q_status["remaining_today"]

    created = 0
    uploaded = 0
    for art in pending_articles:
        try:
            generate_youtube_short_video(art, force=True)
            created += 1
            if (
                settings_obj.auto_upload_youtube_short
                and settings_obj.youtube_refresh_token.strip()
                and uploaded < remaining_quota
            ):
                up = upload_short_to_youtube(art, force_reupload=False)
                if up.get("ok") and not up.get("already_uploaded"):
                    uploaded += 1
        except Exception:
            continue

    msg = f"En viral {created} Türkçe haber için 9:16 HD sesli YouTube Short videosu üretildi!"
    if uploaded:
        msg += f" ({uploaded} video günlük limit dahilinde YouTube kanalına yüklendi)"
    return JsonResponse({"ok": True, "created": created, "uploaded": uploaded, "message": msg})


@staff_required
@require_POST
def api_upload_top_viral_short_view(request):
    from news.services.viral_selector import pick_and_upload_best_viral_short

    res = pick_and_upload_best_viral_short(force_now=True)
    return JsonResponse(
        {
            "ok": bool(res.get("ok")),
            "article_title": res.get("article_title", ""),
            "viral_score": res.get("viral_score", 0),
            "short_url": res.get("short_url", ""),
            "message": res.get("detail", "İşlem tamamlandı."),
        }
    )


@staff_required
@require_POST
def api_generate_daily_digest_view(request):
    from news.services.daily_digest import generate_daily_digest_video

    force_regen = request.POST.get("force", "true") == "true"
    try:
        res = generate_daily_digest_video(force=force_regen)
        digest = res["digest"]
        return JsonResponse(
            {
                "ok": True,
                "digest_id": digest.id,
                "title": digest.title,
                "video_url": digest.video_url,
                "thumbnail_url": digest.thumbnail_url,
                "duration": digest.duration_seconds,
                "chapters": digest.chapters_json,
                "message": f"🎬 16:9 Full HD Günün Özeti ({digest.duration_seconds // 60}:{digest.duration_seconds % 60:02d}) ve 1280x720 kapak görseli başarıyla üretildi!",
            }
        )
    except Exception as e:
        return JsonResponse({"ok": False, "message": f"Bülten üretim hatası: {str(e)[:200]}"}, status=500)


@staff_required
@require_POST
def api_upload_daily_digest_view(request):
    from news.services.daily_digest import generate_daily_digest_video
    from news.services.youtube_uploader import upload_daily_digest_to_youtube

    today_date = timezone.localtime(timezone.now()).date()
    digest = DailyDigestVideo.objects.filter(digest_date=today_date).first()
    try:
        if not digest or not digest.video_url:
            gen = generate_daily_digest_video(target_date=today_date, force=True)
            digest = gen["digest"]
        up = upload_daily_digest_to_youtube(digest, force_reupload=False)
        return JsonResponse(
            {
                "ok": bool(up.get("ok")),
                "watch_url": up.get("watch_url", digest.youtube_watch_url),
                "message": up.get("detail", "Yükleme tamamlandı."),
            }
        )
    except Exception as e:
        return JsonResponse({"ok": False, "message": f"YouTube bülten yükleme hatası: {str(e)[:200]}"}, status=500)


@staff_required
def youtube_oauth_start_view(request):
    settings_obj = SiteSetting.get_solo()
    if not settings_obj.youtube_client_id.strip() or not settings_obj.youtube_client_secret.strip():
        messages.warning(
            request,
            "Önce Bölüm 4B'de YouTube OAuth Client ID ve Client Secret alanlarını girip Kaydet butonuna basın.",
        )
        return redirect("news:panel_dashboard")

    redirect_uri = request.build_absolute_uri("/panel/youtube/oauth/callback/")
    auth_url = build_youtube_oauth_url(settings_obj.youtube_client_id, redirect_uri)
    return redirect(auth_url)


@staff_required
def youtube_oauth_callback_view(request):
    error = request.GET.get("error")
    code = request.GET.get("code")
    if error or not code:
        messages.warning(request, f"YouTube kanal bağlantısı iptal edildi veya hata oluştu: {error or 'kod yok'}")
        return redirect("news:panel_dashboard")

    settings_obj = SiteSetting.get_solo()
    redirect_uri = request.build_absolute_uri("/panel/youtube/oauth/callback/")
    res = exchange_youtube_oauth_code(
        code=code,
        client_id=settings_obj.youtube_client_id,
        client_secret=settings_obj.youtube_client_secret,
        redirect_uri=redirect_uri,
    )
    if res.get("ok"):
        if res.get("refresh_token"):
            settings_obj.youtube_refresh_token = res["refresh_token"]
        settings_obj.youtube_channel_name = res.get("channel_name", "YouTube Kanalı")
        if settings_obj.last_youtube_auto_upload_at and settings_obj.last_youtube_auto_upload_at > timezone.now():
            settings_obj.last_youtube_auto_upload_at = None
        settings_obj.save(
            update_fields=["youtube_refresh_token", "youtube_channel_name", "last_youtube_auto_upload_at"]
        )
        NewsArticle.objects.filter(youtube_uploaded=False, youtube_upload_log__icontains="Token Hatası").update(
            youtube_upload_log=""
        )
        messages.success(
            request,
            f"YouTube kanalı başarıyla bağlandı: {settings_obj.youtube_channel_name}! Artık her yeni haber otomatik Shorts olarak yüklenebilir.",
        )
    else:
        messages.warning(request, f"YouTube OAuth Hatası: {res.get('error')}")
    return redirect("news:panel_dashboard")


@staff_required
@require_POST
def api_batch_enhance_all_view(request):
    settings_obj = SiteSetting.get_solo()
    brand = settings_obj.watermark_brand_text or settings_obj.site_name
    articles = NewsArticle.objects.filter(is_published=True)
    cards_done = 0
    indexed_done = 0

    for art in articles:
        try:
            generate_branded_news_card(art, brand_text=brand)
            cards_done += 1
        except Exception:
            pass
        try:
            notify_search_engines_for_article(art)
            indexed_done += 1
        except Exception:
            pass

    return JsonResponse(
        {
            "ok": True,
            "cards_done": cards_done,
            "indexed_done": indexed_done,
            "message": f"{cards_done} haber için 1200x675 özel haber kartı üretildi ve {indexed_done} URL anlık indekslemeye gönderildi!",
        }
    )


@staff_required
@require_POST
def panel_update_settings_view(request):
    settings_obj = SiteSetting.get_solo()
    settings_obj.site_name = (request.POST.get("site_name") or settings_obj.site_name).strip()
    settings_obj.site_domain = (request.POST.get("site_domain") or settings_obj.site_domain).strip()
    settings_obj.enabled_geos = (request.POST.get("enabled_geos") or "TR").strip()
    settings_obj.enable_son_dakika_rss = request.POST.get("enable_son_dakika_rss") == "on"
    settings_obj.enable_google_news_top = request.POST.get("enable_google_news_top") == "on"
    settings_obj.enable_x_twitter_trends = request.POST.get("enable_x_twitter_trends") == "on"
    settings_obj.auto_internal_linking = request.POST.get("auto_internal_linking") == "on"
    settings_obj.ai_provider = request.POST.get("ai_provider", "hybrid")
    settings_obj.gemini_api_key = (request.POST.get("gemini_api_key") or "").strip()
    settings_obj.openai_api_key = (request.POST.get("openai_api_key") or "").strip()
    settings_obj.auto_pilot_enabled = request.POST.get("auto_pilot_enabled") == "on"

    settings_obj.auto_generate_watermark = request.POST.get("auto_generate_watermark") == "on"
    settings_obj.use_watermark_as_main_image = request.POST.get("use_watermark_as_main_image") == "on"
    settings_obj.watermark_brand_text = (request.POST.get("watermark_brand_text") or "TRENDHABER TÜRKİYE").strip()

    settings_obj.auto_index_on_publish = request.POST.get("auto_index_on_publish") == "on"
    settings_obj.indexnow_api_key = (request.POST.get("indexnow_api_key") or "trendhaber2026indexnowkey998877").strip()
    settings_obj.google_service_account_json = (request.POST.get("google_service_account_json") or "").strip()

    settings_obj.auto_publish_social = request.POST.get("auto_publish_social") == "on"
    settings_obj.telegram_bot_token = (request.POST.get("telegram_bot_token") or "").strip()
    settings_obj.telegram_chat_id = (request.POST.get("telegram_chat_id") or "").strip()
    settings_obj.instagram_account_id = (request.POST.get("instagram_account_id") or "").strip()
    settings_obj.instagram_access_token = (request.POST.get("instagram_access_token") or "").strip()
    settings_obj.twitter_api_key = (request.POST.get("twitter_api_key") or "").strip()
    settings_obj.twitter_api_secret = (request.POST.get("twitter_api_secret") or "").strip()
    settings_obj.twitter_access_token = (request.POST.get("twitter_access_token") or "").strip()
    settings_obj.twitter_access_secret = (request.POST.get("twitter_access_secret") or "").strip()
    settings_obj.custom_webhook_url = (request.POST.get("custom_webhook_url") or "").strip()

    # YouTube Shorts Generator & YouTube Data API v3 Settings
    settings_obj.auto_generate_youtube_short = request.POST.get("auto_generate_youtube_short") == "on"
    settings_obj.auto_upload_youtube_short = request.POST.get("auto_upload_youtube_short") == "on"
    settings_obj.youtube_tts_voice = (request.POST.get("youtube_tts_voice") or "edge_ahmet").strip()
    settings_obj.elevenlabs_api_key = (request.POST.get("elevenlabs_api_key") or "").strip()
    settings_obj.elevenlabs_voice_id = (
        request.POST.get("elevenlabs_voice_id") or settings_obj.elevenlabs_voice_id or "pNInz6obpgDQGcFmaJgB"
    ).strip()
    settings_obj.youtube_bg_music_enabled = request.POST.get("youtube_bg_music_enabled") == "on"
    settings_obj.youtube_client_id = (request.POST.get("youtube_client_id") or "").strip()
    settings_obj.youtube_client_secret = (request.POST.get("youtube_client_secret") or "").strip()
    if request.POST.get("youtube_refresh_token") is not None:
        settings_obj.youtube_refresh_token = (request.POST.get("youtube_refresh_token") or "").strip()
    settings_obj.youtube_privacy_status = (request.POST.get("youtube_privacy_status") or "public").strip()
    settings_obj.youtube_smart_viral_selector = request.POST.get("youtube_smart_viral_selector") == "on"
    try:
        settings_obj.youtube_daily_upload_limit = max(1, min(30, int(request.POST.get("youtube_daily_upload_limit", 6))))
    except ValueError:
        pass
    try:
        settings_obj.youtube_min_upload_interval_minutes = max(
            5, min(720, int(request.POST.get("youtube_min_upload_interval_minutes", 120)))
        )
    except ValueError:
        pass
    try:
        settings_obj.youtube_active_hours_start = max(0, min(23, int(request.POST.get("youtube_active_hours_start", 8))))
    except ValueError:
        pass
    try:
        settings_obj.youtube_active_hours_end = max(1, min(24, int(request.POST.get("youtube_active_hours_end", 24))))
    except ValueError:
        pass

    # Daily 16:9 Horizontal Evening News Bulletin ("Günün Özeti") settings
    settings_obj.auto_daily_digest_enabled = request.POST.get("auto_daily_digest_enabled") == "on"
    settings_obj.daily_digest_auto_upload = request.POST.get("daily_digest_auto_upload") == "on"
    try:
        settings_obj.daily_digest_hour_tr = max(0, min(23, int(request.POST.get("daily_digest_hour_tr", 20))))
    except ValueError:
        pass
    try:
        settings_obj.daily_digest_story_count = max(3, min(7, int(request.POST.get("daily_digest_story_count", 5))))
    except ValueError:
        pass

    # Monetization, AdSense & Affiliate settings
    settings_obj.ads_enabled = request.POST.get("ads_enabled") == "on"
    settings_obj.show_demo_ads = request.POST.get("show_demo_ads") == "on"
    settings_obj.adsense_client_id = (request.POST.get("adsense_client_id") or "").strip()
    settings_obj.ads_txt_content = (request.POST.get("ads_txt_content") or "").strip()
    settings_obj.header_ad_code = (request.POST.get("header_ad_code") or "").strip()
    settings_obj.sidebar_ad_code = (request.POST.get("sidebar_ad_code") or "").strip()
    settings_obj.in_article_ad_code = (request.POST.get("in_article_ad_code") or "").strip()
    settings_obj.footer_native_ad_code = (request.POST.get("footer_native_ad_code") or "").strip()
    settings_obj.affiliate_cta_enabled = request.POST.get("affiliate_cta_enabled") == "on"
    settings_obj.affiliate_cta_title = (
        request.POST.get("affiliate_cta_title") or settings_obj.affiliate_cta_title
    ).strip()
    settings_obj.affiliate_cta_url = (
        request.POST.get("affiliate_cta_url") or settings_obj.affiliate_cta_url
    ).strip()

    try:
        settings_obj.sync_interval_minutes = max(5, int(request.POST.get("sync_interval_minutes", 15)))
    except ValueError:
        pass

    try:
        settings_obj.max_articles_per_sync = max(1, min(30, int(request.POST.get("max_articles_per_sync", 10))))
    except ValueError:
        pass

    settings_obj.save()
    messages.success(request, "Tüm sistem, yapay zeka, filigran, indeksleme ve sosyal medya ayarları kaydedildi.")
    return redirect("news:panel_dashboard")


@staff_required
@require_POST
def panel_delete_article_view(request, article_id):
    article = get_object_or_404(NewsArticle, pk=article_id)
    topic = article.trending_topic
    title = article.title
    article.delete()
    if topic:
        topic.status = "pending"
        topic.save(update_fields=["status"])
    messages.warning(request, f"'{title}' haberi silindi.")
    return redirect("news:panel_dashboard")


# ==============================================================================
# TECHNICAL SEO ENDPOINTS (Google News XML Sitemap, IndexNow Key & robots.txt)
# ==============================================================================
def google_news_sitemap_view(request):
    articles = NewsArticle.objects.filter(is_published=True).order_by("-published_at")[:200]
    xml_lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9" '
        'xmlns:news="http://www.google.com/schemas/sitemap-news/0.9">',
    ]
    for art in articles:
        loc = request.build_absolute_uri(art.get_absolute_url())
        pub_iso = art.published_at.isoformat()
        kw_str = ", ".join((art.tags or [art.focus_keyword])[:8])
        xml_lines.append(
            f"""  <url>
    <loc>{loc}</loc>
    <news:news>
      <news:publication>
        <news:name>TRENDODAK</news:name>
        <news:language>tr</news:language>
      </news:publication>
      <news:publication_date>{pub_iso}</news:publication_date>
      <news:title>{art.title.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')}</news:title>
      <news:keywords>{kw_str.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')}</news:keywords>
    </news:news>
  </url>"""
        )
    xml_lines.append("</urlset>")
    return HttpResponse("\n".join(xml_lines), content_type="application/xml")


def indexnow_key_txt_view(request, key_name: str):
    settings_obj = SiteSetting.get_solo()
    if key_name == settings_obj.indexnow_api_key:
        return HttpResponse(settings_obj.indexnow_api_key, content_type="text/plain")
    raise Http404("IndexNow key not found")


def robots_txt_view(request):
    sitemap_url = request.build_absolute_uri("/sitemap.xml")
    news_sitemap_url = request.build_absolute_uri("/sitemap-news.xml")
    content = (
        "User-agent: *\n"
        "Allow: /\n"
        "Disallow: /panel/\n"
        "Disallow: /admin/\n\n"
        f"Sitemap: {sitemap_url}\n"
        f"Sitemap: {news_sitemap_url}\n"
    )
    return HttpResponse(content, content_type="text/plain")


def pwa_manifest_view(request):
    settings_obj = SiteSetting.get_solo()
    manifest = {
        "name": settings_obj.site_name or "TRENDODAK",
        "short_name": "TrendOdak",
        "description": settings_obj.site_tagline,
        "start_url": "/",
        "display": "standalone",
        "background_color": "#0f172a",
        "theme_color": "#e11d48",
        "lang": "tr-TR",
    }
    return JsonResponse(manifest)


def ads_txt_view(request):
    settings_obj = SiteSetting.get_solo()
    content = (
        settings_obj.ads_txt_content.strip()
        or "google.com, pub-0000000000000000, DIRECT, f08c47fec0942fa0"
    )
    return HttpResponse(content + "\n", content_type="text/plain")


def kunye_view(request):
    return render(request, "news/kunye.html")


def gizlilik_view(request):
    return render(request, "news/gizlilik.html")


def iletisim_view(request):
    submitted = request.method == "POST"
    return render(request, "news/iletisim.html", {"submitted": submitted})
