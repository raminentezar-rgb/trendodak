import base64
import hashlib
import hmac
import json
import os
from pathlib import Path
import time
import urllib.parse
import uuid
import requests
from django.conf import settings
from django.utils import timezone
from news.models import SiteSetting


def _format_telegram_caption(article, full_url: str) -> str:
    trend_badge = ""
    if article.trending_topic:
        t = article.trending_topic
        trend_badge = f"🔥 <b>Google Trends Türkiye #{t.rank}</b> ({t.search_volume_display} Arama • +%{t.growth_rate})\n\n"

    hashtags = " ".join(
        [f"#{tag.replace(' ', '_').replace('-', '_')}" for tag in (article.tags or [article.focus_keyword])[:5]]
    )

    caption = (
        f"🚨 <b>SON DAKİKA | {article.title}</b>\n\n"
        f"{trend_badge}"
        f"📌 {article.summary[:350]}\n\n"
        f"🔗 <a href=\"{full_url}\">Haberin Devamını Oku</a>\n\n"
        f"{hashtags}"
    )
    return caption[:1020]


def publish_to_telegram(article, bot_token: str, chat_id: str, full_url: str) -> dict:
    """
    Publishes the article with its branded watermarked news card image (or featured image)
    and an inline 'Haberi Oku' button directly to a Telegram Channel or Group.
    """
    if not bot_token or not chat_id:
        return {"ok": False, "detail": "Telegram Bot Token veya Chat ID ayarlanmadı"}

    caption = _format_telegram_caption(article, full_url)
    reply_markup = json.dumps(
        {
            "inline_keyboard": [
                [{"text": "📰 Haberin Tamamını Oku", "url": full_url}]
            ]
        }
    )

    # Check if local watermarked news card exists on disk
    local_card_path = None
    if article.watermarked_image_url:
        rel_name = article.watermarked_image_url.replace("/media/", "").lstrip("/")
        candidate = Path(settings.MEDIA_ROOT) / rel_name
        if candidate.exists():
            local_card_path = candidate

    try:
        if local_card_path:
            api_url = f"https://api.telegram.org/bot{bot_token}/sendPhoto"
            with open(local_card_path, "rb") as photo_file:
                resp = requests.post(
                    api_url,
                    data={
                        "chat_id": chat_id,
                        "caption": caption,
                        "parse_mode": "HTML",
                        "reply_markup": reply_markup,
                    },
                    files={"photo": photo_file},
                    timeout=12,
                )
        elif article.featured_image_url:
            api_url = f"https://api.telegram.org/bot{bot_token}/sendPhoto"
            resp = requests.post(
                api_url,
                data={
                    "chat_id": chat_id,
                    "photo": article.featured_image_url,
                    "caption": caption,
                    "parse_mode": "HTML",
                    "reply_markup": reply_markup,
                },
                timeout=12,
            )
        else:
            api_url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
            resp = requests.post(
                api_url,
                data={
                    "chat_id": chat_id,
                    "text": caption,
                    "parse_mode": "HTML",
                    "reply_markup": reply_markup,
                },
                timeout=12,
            )

        data = resp.json()
        if data.get("ok"):
            return {"ok": True, "detail": "Telegram'da paylaşıldı"}
        return {"ok": False, "detail": data.get("description", "Telegram API hatası")[:100]}
    except Exception as e:
        return {"ok": False, "detail": str(e)[:100]}


def _build_oauth1_header(method: str, url: str, consumer_key: str, consumer_secret: str, access_token: str, access_secret: str) -> str:
    oauth_params = {
        "oauth_consumer_key": consumer_key,
        "oauth_nonce": uuid.uuid4().hex,
        "oauth_signature_method": "HMAC-SHA1",
        "oauth_timestamp": str(int(time.time())),
        "oauth_token": access_token,
        "oauth_version": "1.0",
    }
    param_str = "&".join(
        f"{urllib.parse.quote(k, safe='')}={urllib.parse.quote(v, safe='')}"
        for k, v in sorted(oauth_params.items())
    )
    base_str = "&".join(
        [
            method.upper(),
            urllib.parse.quote(url, safe=""),
            urllib.parse.quote(param_str, safe=""),
        ]
    )
    signing_key = f"{urllib.parse.quote(consumer_secret, safe='')}&{urllib.parse.quote(access_secret, safe='')}"
    hashed = hmac.new(signing_key.encode("utf-8"), base_str.encode("utf-8"), hashlib.sha1)
    oauth_params["oauth_signature"] = base64.b64encode(hashed.digest()).decode("utf-8")

    header_parts = [
        f'{urllib.parse.quote(k, safe="")}="{urllib.parse.quote(v, safe="")}"'
        for k, v in sorted(oauth_params.items())
    ]
    return "OAuth " + ", ".join(header_parts)


def publish_to_twitter_x(
    article,
    api_key: str,
    api_secret: str,
    access_token: str,
    access_secret: str,
    full_url: str,
) -> dict:
    """
    Publishes a tweet to Twitter / X API v2 (POST https://api.twitter.com/2/tweets) using OAuth 1.0a.
    """
    if not all([api_key, api_secret, access_token, access_secret]):
        return {"ok": False, "detail": "Twitter/X API anahtarları girilmedi"}

    hashtags = " ".join(
        [f"#{tag.replace(' ', '')}" for tag in (article.tags or [article.focus_keyword])[:3]]
    )
    vol_info = (
        f"🔥 Google Trends: {article.trending_topic.search_volume_display} Arama\n"
        if article.trending_topic
        else ""
    )
    tweet_text = f"🚨 {article.title[:160]}\n\n{vol_info}{hashtags}\n{full_url}"[:275]

    endpoint = "https://api.twitter.com/2/tweets"
    auth_header = _build_oauth1_header("POST", endpoint, api_key, api_secret, access_token, access_secret)

    try:
        resp = requests.post(
            endpoint,
            json={"text": tweet_text},
            headers={
                "Authorization": auth_header,
                "Content-Type": "application/json",
            },
            timeout=10,
        )
        if resp.status_code in (200, 201):
            return {"ok": True, "detail": "Twitter/X'te paylaşıldı"}
        return {"ok": False, "detail": f"Twitter HTTP {resp.status_code}"}
    except Exception as e:
        return {"ok": False, "detail": str(e)[:80]}


def format_instagram_caption(article, full_url: str) -> str:
    """
    Generates a high-engagement Turkish Instagram post caption with summary,
    bullet highlights, comment hook, bio link CTA, and 15+ Turkish hashtags.
    """
    trend_line = ""
    if article.trending_topic:
        t = article.trending_topic
        trend_line = f"🔥 {t.source_info['label']}: #{article.focus_keyword} ({t.search_volume_display} Arama • +%{t.growth_rate})\n\n"

    bullets = ""
    if article.key_points:
        b_lines = [f"🔸 {kp}" for kp in article.key_points[:3]]
        bullets = "\n".join(b_lines) + "\n\n"

    raw_tags = [article.focus_keyword] + (article.tags or [])[:8]
    clean_hashtags = []
    for rt in raw_tags:
        ht = "#" + "".join(ch for ch in rt.lower().replace(" ", "") if ch.isalnum() or ch in "ğüşöçı")
        if len(ht) > 2 and ht not in clean_hashtags:
            clean_hashtags.append(ht)
    base_hashtags = ["#sondakika", "#gündem", "#haber", "#türkiye", "#trendodak", "#haberler", "#keşfet"]
    all_hashtags = " ".join(list(dict.fromkeys(clean_hashtags + base_hashtags))[:16])

    caption = (
        f"🚨 SON DAKİKA | {article.title}\n\n"
        f"{trend_line}"
        f"📌 {article.summary}\n\n"
        f"{bullets}"
        f"💬 Siz bu gelişme hakkında ne düşünüyorsunuz? Yorumlarda buluşalım! 👇\n\n"
        f"🔗 Haberin tüm detayları profildeki (Bio) bağlantıda: {full_url}\n"
        f"📲 Anlık gündem için takip edin: @trendodak\n\n"
        f"{all_hashtags}"
    )
    return caption[:2150]


def publish_to_instagram(article, ig_account_id: str, access_token: str, full_url: str) -> dict:
    """
    Publishes the 1080x1080 Instagram Post Card and caption directly to an Instagram Business Account
    via the official Meta Instagram Graph API (v21.0):
    1) POST https://graph.facebook.com/v21.0/{ig_account_id}/media (image_url + caption)
    2) POST https://graph.facebook.com/v21.0/{ig_account_id}/media_publish (creation_id)
    """
    if not ig_account_id or not access_token:
        return {"ok": False, "detail": "Instagram Account ID veya Access Token girilmedi"}

    settings_obj = SiteSetting.get_solo()
    base_domain = (settings_obj.site_domain or "https://trendodak.com").rstrip("/")
    if article.instagram_image_url:
        image_public_url = f"{base_domain}{article.instagram_image_url}"
    else:
        image_public_url = article.featured_image_url

    caption = format_instagram_caption(article, full_url)

    try:
        create_url = f"https://graph.facebook.com/v21.0/{ig_account_id}/media"
        r1 = requests.post(
            create_url,
            data={
                "image_url": image_public_url,
                "caption": caption,
                "access_token": access_token,
            },
            timeout=15,
        ).json()

        creation_id = r1.get("id")
        if not creation_id:
            err_msg = r1.get("error", {}).get("message", "Container oluşturulamadı")
            return {"ok": False, "detail": f"IG API: {err_msg[:90]}"}

        pub_url = f"https://graph.facebook.com/v21.0/{ig_account_id}/media_publish"
        r2 = requests.post(
            pub_url,
            data={
                "creation_id": creation_id,
                "access_token": access_token,
            },
            timeout=15,
        ).json()

        if r2.get("id"):
            return {"ok": True, "detail": f"Instagram'da paylaşıldı (ID: {r2['id']})"}
        err_msg2 = r2.get("error", {}).get("message", "Yayınlanamadı")
        return {"ok": False, "detail": f"IG Publish: {err_msg2[:90]}"}
    except Exception as e:
        return {"ok": False, "detail": str(e)[:90]}


def publish_to_custom_webhook(article, webhook_url: str, full_url: str) -> dict:
    if not webhook_url:
        return {"ok": False, "detail": "No webhook"}
    try:
        payload = {
            "event": "new_trend_article",
            "title": article.title,
            "summary": article.summary,
            "keyword": article.focus_keyword,
            "url": full_url,
            "image_url": article.display_image,
            "instagram_post_image_url": article.instagram_image_url,
            "instagram_caption": format_instagram_caption(article, full_url),
            "youtube_short_video_url": article.youtube_short_video_url,
            "youtube_short_url": article.youtube_short_url,
            "youtube_short_duration": article.youtube_short_duration,
            "seo_score": article.seo_score,
            "published_at": article.published_at.isoformat(),
        }
        resp = requests.post(webhook_url, json=payload, timeout=8)
        return {"ok": resp.status_code < 400, "detail": f"Webhook HTTP {resp.status_code}"}
    except Exception as e:
        return {"ok": False, "detail": str(e)[:80]}


def auto_publish_article_to_social(article) -> dict:
    """
    Publishes an article to all configured social channels (Telegram, Instagram, Twitter/X, Custom Webhook)
    and logs the status on the article.
    """
    settings_obj = SiteSetting.get_solo()
    base_domain = (settings_obj.site_domain or "https://trendodak.com").rstrip("/")
    full_url = f"{base_domain}{article.get_absolute_url()}"

    logs = []
    tg_ok = False
    tw_ok = False
    ig_ok = False

    if settings_obj.telegram_bot_token.strip() and settings_obj.telegram_chat_id.strip():
        res_tg = publish_to_telegram(
            article,
            settings_obj.telegram_bot_token.strip(),
            settings_obj.telegram_chat_id.strip(),
            full_url,
        )
        tg_ok = res_tg["ok"]
        logs.append(f"Telegram: {res_tg['detail']}")

    if settings_obj.instagram_account_id.strip() and settings_obj.instagram_access_token.strip():
        res_ig = publish_to_instagram(
            article,
            settings_obj.instagram_account_id.strip(),
            settings_obj.instagram_access_token.strip(),
            full_url,
        )
        ig_ok = res_ig["ok"]
        logs.append(f"Instagram: {res_ig['detail']}")

    if settings_obj.twitter_api_key.strip() and settings_obj.twitter_access_token.strip():
        res_tw = publish_to_twitter_x(
            article,
            settings_obj.twitter_api_key.strip(),
            settings_obj.twitter_api_secret.strip(),
            settings_obj.twitter_access_token.strip(),
            settings_obj.twitter_access_secret.strip(),
            full_url,
        )
        tw_ok = res_tw["ok"]
        logs.append(f"X/Twitter: {res_tw['detail']}")

    if settings_obj.custom_webhook_url.strip():
        res_wh = publish_to_custom_webhook(article, settings_obj.custom_webhook_url.strip(), full_url)
        logs.append(f"Webhook: {res_wh['detail']}")

    if not logs:
        logs.append("Sosyal medya API anahtarı girilmedi (1080x1080 Instagram Postu Hazır)")

    article.telegram_sent = tg_ok or article.telegram_sent
    article.twitter_sent = tw_ok or article.twitter_sent
    article.instagram_sent = ig_ok or article.instagram_sent
    if tg_ok or tw_ok or ig_ok:
        article.social_shared_at = timezone.now()
    article.social_share_log = " | ".join(logs)[:250]
    article.save(update_fields=["telegram_sent", "twitter_sent", "instagram_sent", "social_shared_at", "social_share_log"])

    return {
        "ok": tg_ok or tw_ok or ig_ok,
        "telegram_ok": tg_ok,
        "twitter_ok": tw_ok,
        "instagram_ok": ig_ok,
        "log": article.social_share_log,
    }
