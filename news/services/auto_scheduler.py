import threading
import time
from datetime import timedelta
from django.utils import timezone

_scheduler_started = False
_scheduler_lock = threading.Lock()


def _background_loop():
    # Wait briefly after server startup before first check
    time.sleep(15)
    while True:
        try:
            from news.models import SiteSetting
            from news.services.article_generator import sync_google_trends_and_generate_news

            settings_obj = SiteSetting.get_solo()
            if settings_obj.auto_pilot_enabled:
                interval = max(5, settings_obj.sync_interval_minutes)
                should_run = (
                    settings_obj.last_sync_at is None
                    or timezone.now() - settings_obj.last_sync_at >= timedelta(minutes=interval)
                )
                if should_run:
                    sync_google_trends_and_generate_news(
                        generate_articles=True,
                        max_articles=settings_obj.max_articles_per_sync,
                        trigger_type="auto_pilot",
                    )

                # Smart Viral YouTube Shorts Paced Scheduler (checks every minute; uploads 1 top-viral Short per slot)
                if (
                    settings_obj.youtube_smart_viral_selector
                    and settings_obj.auto_upload_youtube_short
                    and settings_obj.youtube_refresh_token.strip()
                ):
                    from news.services.viral_selector import pick_and_upload_best_viral_short
                    pick_and_upload_best_viral_short(force_now=False)

                # Daily 16:9 Horizontal Evening News Bulletin ("Günün Özeti" — 3.5-5 min Long-Form for 4,000 Watch Hours)
                if settings_obj.auto_daily_digest_enabled:
                    from news.models import DailyDigestVideo
                    now_local = timezone.localtime(timezone.now())
                    target_hour = max(0, min(23, int(settings_obj.daily_digest_hour_tr or 20)))
                    if now_local.hour >= target_hour:
                        today_d = DailyDigestVideo.objects.filter(digest_date=now_local.date()).first()
                        in_cooldown = bool(
                            settings_obj.last_youtube_auto_upload_at
                            and settings_obj.last_youtube_auto_upload_at > timezone.now()
                        )
                        if not today_d or not today_d.video_url:
                            from news.services.daily_digest import generate_daily_digest_video
                            gen = generate_daily_digest_video(target_date=now_local.date(), force=False)
                            today_d = gen.get("digest")
                        if (
                            today_d
                            and not today_d.youtube_uploaded
                            and not in_cooldown
                            and settings_obj.daily_digest_auto_upload
                            and settings_obj.youtube_refresh_token.strip()
                            and not (today_d.youtube_upload_log or "").startswith("UPLOADING:")
                        ):
                            from news.services.youtube_uploader import upload_daily_digest_to_youtube
                            upload_daily_digest_to_youtube(today_d, force_reupload=False)
        except Exception:
            pass
        time.sleep(60)


def start_auto_pilot_daemon():
    global _scheduler_started
    with _scheduler_lock:
        if _scheduler_started:
            return
        _scheduler_started = True
        t = threading.Thread(target=_background_loop, name="GoogleTrendsAutoPilot", daemon=True)
        t.start()
