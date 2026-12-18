from datetime import timedelta
import json
from pathlib import Path
import threading
import urllib.parse
import requests
from django.conf import settings
from django.utils import timezone

from news.models import DailyDigestVideo, NewsArticle, SiteSetting
from news.services.process_lock import cross_process_lock
from news.services.turkish_guard import has_non_latin_script, is_strictly_turkish
from news.services.youtube_shorts import (
    format_youtube_short_metadata,
    generate_youtube_short_video,
    validate_short_mp4_integrity,
)

_UPLOAD_LOCK_GUARD = threading.Lock()
_IN_FLIGHT_ARTICLE_IDS: set[int] = set()

YOUTUBE_OAUTH_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
YOUTUBE_OAUTH_TOKEN_URL = "https://oauth2.googleapis.com/token"
YOUTUBE_UPLOAD_URL = "https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&part=snippet,status"
YOUTUBE_THUMBNAIL_URL = "https://www.googleapis.com/upload/youtube/v3/thumbnails/set"
YOUTUBE_CHANNELS_URL = "https://www.googleapis.com/youtube/v3/channels?part=snippet&mine=true"
YOUTUBE_SCOPES = "https://www.googleapis.com/auth/youtube.upload https://www.googleapis.com/auth/youtube.readonly"


def build_youtube_oauth_url(client_id: str, redirect_uri: str, state: str = "trendodak_yt") -> str:
    """
    Constructs the official Google OAuth 2.0 consent URL for connecting a YouTube Channel
    with permanent offline refresh_token access.
    """
    params = {
        "client_id": client_id.strip(),
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": YOUTUBE_SCOPES,
        "access_type": "offline",
        "prompt": "consent",
        "include_granted_scopes": "true",
        "state": state,
    }
    return f"{YOUTUBE_OAUTH_AUTH_URL}?{urllib.parse.urlencode(params)}"


def exchange_youtube_oauth_code(code: str, client_id: str, client_secret: str, redirect_uri: str) -> dict:
    """
    Exchanges the OAuth authorization code for an access_token + permanent refresh_token,
    and queries the authenticated YouTube channel's display name.
    """
    resp = requests.post(
        YOUTUBE_OAUTH_TOKEN_URL,
        data={
            "code": code,
            "client_id": client_id.strip(),
            "client_secret": client_secret.strip(),
            "redirect_uri": redirect_uri,
            "grant_type": "authorization_code",
        },
        timeout=15,
    )
    data = resp.json()
    if "error" in data:
        return {"ok": False, "error": data.get("error_description") or data.get("error")}

    access_token = data.get("access_token", "")
    refresh_token = data.get("refresh_token", "")
    channel_name = "YouTube Kanalı"

    if access_token:
        try:
            ch_resp = requests.get(
                YOUTUBE_CHANNELS_URL,
                headers={"Authorization": f"Bearer {access_token}"},
                timeout=10,
            ).json()
            items = ch_resp.get("items", [])
            if items:
                channel_name = items[0].get("snippet", {}).get("title") or channel_name
        except Exception:
            pass

    return {
        "ok": True,
        "access_token": access_token,
        "refresh_token": refresh_token,
        "channel_name": channel_name,
    }


def refresh_youtube_access_token(client_id: str, client_secret: str, refresh_token: str) -> dict:
    """
    Refreshes a short-lived YouTube OAuth2 access_token using the stored refresh_token.
    """
    if not all([client_id.strip(), client_secret.strip(), refresh_token.strip()]):
        return {"ok": False, "error": "YouTube OAuth bilgileri eksik (Client ID, Secret veya Refresh Token)."}

    try:
        resp = requests.post(
            YOUTUBE_OAUTH_TOKEN_URL,
            data={
                "client_id": client_id.strip(),
                "client_secret": client_secret.strip(),
                "refresh_token": refresh_token.strip(),
                "grant_type": "refresh_token",
            },
            timeout=15,
        )
        data = resp.json()
        if data.get("access_token"):
            return {"ok": True, "access_token": data["access_token"]}
        return {"ok": False, "error": data.get("error_description") or data.get("error") or "Token yenilenemedi"}
    except Exception as e:
        return {"ok": False, "error": str(e)[:120]}


def upload_short_to_youtube(article, force_reupload: bool = False) -> dict:
    """
    Generates & validates the 1080x1920 YouTube Short MP4 if needed, then uploads it directly to
    the connected YouTube Channel via official YouTube Data API v3 Resumable Upload.
    Cross-process safe & idempotent: uses OS file lock + Atomic DB Claim to prevent duplicate uploads!
    """
    with cross_process_lock(f"youtube_upload_{article.pk}") as proc_acquired:
        if not proc_acquired:
            return {
                "ok": False,
                "detail": "Bu haberin YouTube Short yüklemesi başka bir işlem tarafından yürütülüyor.",
            }

        article.refresh_from_db(
            fields=["youtube_uploaded", "youtube_video_id", "youtube_short_url", "youtube_short_video_url", "youtube_upload_log"]
        )
        if article.youtube_uploaded and article.youtube_video_id and not force_reupload:
            return {
                "ok": True,
                "already_uploaded": True,
                "video_id": article.youtube_video_id,
                "short_url": article.youtube_short_url,
                "detail": f"Zaten YouTube Shorts'ta yayında (Tekrar yükleme engellendi): {article.youtube_short_url}",
            }

        with _UPLOAD_LOCK_GUARD:
            if article.pk in _IN_FLIGHT_ARTICLE_IDS:
                return {
                    "ok": False,
                    "detail": "Bu haberin YouTube Short yüklemesi şu anda devam ediyor, lütfen bekleyin.",
                }
            _IN_FLIGHT_ARTICLE_IDS.add(article.pk)

        try:
            # Atomic DB claim prevents any second worker/process from grabbing the same article
            if not force_reupload:
                claimed = (
                    NewsArticle.objects.filter(pk=article.pk, youtube_uploaded=False)
                    .exclude(youtube_upload_log__startswith="UPLOADING:")
                    .update(youtube_upload_log=f"UPLOADING:{timezone.now().isoformat()[:19]}")
                )
                if claimed == 0:
                    return {
                        "ok": False,
                        "detail": "Bu haber zaten başka bir süreç tarafından yükleniyor veya yüklendi.",
                    }
            return _upload_short_to_youtube_locked(article, force_reupload=force_reupload)
        finally:
            with _UPLOAD_LOCK_GUARD:
                _IN_FLIGHT_ARTICLE_IDS.discard(article.pk)


def _apply_youtube_error_cooldown(settings_obj: SiteSetting, status_code: int, err_text: str):
    """Prevents Auto-Pilot from hammering YouTube API every 60s after Quota (429/403) or Daily Limit (400) errors."""
    low = (err_text or "").lower()
    now_ts = timezone.now()
    if (
        status_code in (401, 403, 429)
        or "quota" in low
        or "expired" in low
        or "revoked" in low
        or "exceeded the number of videos" in low
        or "uploadlimitexceeded" in low
    ):
        # Back off 4 hours cleanly!
        settings_obj.last_youtube_auto_upload_at = now_ts + timedelta(hours=4)
        settings_obj.save(update_fields=["last_youtube_auto_upload_at"])
    else:
        # Gentle 15-minute cooldown on transient errors
        min_int = max(15, int(settings_obj.youtube_min_upload_interval_minutes or 120))
        cooldown_ts = now_ts - timedelta(minutes=max(0, min_int - 15))
        if not settings_obj.last_youtube_auto_upload_at or cooldown_ts > settings_obj.last_youtube_auto_upload_at:
            settings_obj.last_youtube_auto_upload_at = cooldown_ts
            settings_obj.save(update_fields=["last_youtube_auto_upload_at"])


def _upload_short_to_youtube_locked(article, force_reupload: bool = False) -> dict:
    # Strict 100% Turkish Gate: NEVER upload non-Turkish (Russian/Hebrew/German/Arabic/English) videos to @trendodaktr!
    if has_non_latin_script(article.title or "") or not is_strictly_turkish(article.title or ""):
        msg = "Sadece %100 Türkçe haberler YouTube Shorts kanalına yüklenebilir (Yabancı dil engellendi)."
        article.youtube_upload_log = msg[:250]
        article.save(update_fields=["youtube_upload_log"])
        return {"ok": False, "detail": msg}

    settings_obj = SiteSetting.get_solo()

    # Ensure MP4 video exists AND passes full FFmpeg H.264/AAC integrity verification before upload!
    local_mp4 = None
    if article.youtube_short_video_url:
        rel_name = article.youtube_short_video_url.replace("/media/", "").lstrip("/")
        cand = Path(settings.MEDIA_ROOT) / rel_name
        if cand.exists():
            ok_intact, _ = validate_short_mp4_integrity(cand)
            if ok_intact:
                local_mp4 = cand

    if not local_mp4:
        try:
            gen_res = generate_youtube_short_video(article, force=True)
            local_mp4 = Path(gen_res["video_path"])
        except Exception as e:
            err = f"MP4 video/ses oluşturma doğrulaması başarısız: {str(e)[:150]}"
            article.youtube_upload_log = err[:250]
            article.save(update_fields=["youtube_upload_log"])
            _apply_youtube_error_cooldown(settings_obj, 500, err)
            return {"ok": False, "detail": err}

    ok_final, integrity_msg = validate_short_mp4_integrity(local_mp4)
    if not ok_final:
        err = f"Bozuk MP4 YouTube'a yüklenmedi: {integrity_msg}"
        article.youtube_upload_log = err[:250]
        article.save(update_fields=["youtube_upload_log"])
        _apply_youtube_error_cooldown(settings_obj, 500, err)
        return {"ok": False, "detail": err}

    # Check if YouTube OAuth credentials are configured
    if not (
        settings_obj.youtube_client_id.strip()
        and settings_obj.youtube_client_secret.strip()
        and settings_obj.youtube_refresh_token.strip()
    ):
        msg = "9:16 HD YouTube Short MP4 hazır! Otomatik yükleme için Panel > Bölüm 4B'den YouTube Kanalınızı bağlayın."
        article.youtube_upload_log = msg[:250]
        article.save(update_fields=["youtube_upload_log"])
        return {
            "ok": False,
            "not_connected": True,
            "detail": msg,
        }

    token_res = refresh_youtube_access_token(
        settings_obj.youtube_client_id,
        settings_obj.youtube_client_secret,
        settings_obj.youtube_refresh_token,
    )
    if not token_res["ok"]:
        err = f"YouTube Token Hatası: {token_res['error']}"
        article.youtube_upload_log = err[:250]
        article.save(update_fields=["youtube_upload_log"])
        _apply_youtube_error_cooldown(settings_obj, 401, err)
        return {"ok": False, "detail": err}

    access_token = token_res["access_token"]
    base_domain = (settings_obj.site_domain or "https://trendodak.com").rstrip("/")
    full_url = f"{base_domain}{article.get_absolute_url()}"
    meta = format_youtube_short_metadata(article, full_url)
    privacy = settings_obj.youtube_privacy_status or "public"

    video_bytes = local_mp4.read_bytes()
    file_size = len(video_bytes)

    snippet_body = {
        "snippet": {
            "title": meta["title"],
            "description": meta["description"],
            "tags": meta["tags"],
            "categoryId": meta["category_id"],
            "defaultLanguage": "tr",
            "defaultAudioLanguage": "tr",
        },
        "status": {
            "privacyStatus": privacy,
            "selfDeclaredMadeForKids": False,
            "embeddable": True,
        },
    }

    try:
        # Step 1: Initiate YouTube Data API v3 Resumable Upload Session
        init_resp = requests.post(
            YOUTUBE_UPLOAD_URL,
            headers={
                "Authorization": f"Bearer {access_token}",
                "Content-Type": "application/json; charset=UTF-8",
                "X-Upload-Content-Length": str(file_size),
                "X-Upload-Content-Type": "video/mp4",
            },
            data=json.dumps(snippet_body).encode("utf-8"),
            timeout=20,
        )
        if init_resp.status_code not in (200, 201):
            err_msg = init_resp.text[:160]
            article.youtube_upload_log = f"YouTube Init HTTP {init_resp.status_code}: {err_msg}"[:250]
            article.save(update_fields=["youtube_upload_log"])
            _apply_youtube_error_cooldown(settings_obj, init_resp.status_code, err_msg)
            return {"ok": False, "detail": article.youtube_upload_log}

        upload_session_url = init_resp.headers.get("Location")
        if not upload_session_url:
            article.youtube_upload_log = "YouTube Resumable Location header alınamadı."
            article.save(update_fields=["youtube_upload_log"])
            _apply_youtube_error_cooldown(settings_obj, 500, article.youtube_upload_log)
            return {"ok": False, "detail": article.youtube_upload_log}

        # Step 2: Upload MP4 Video Bytes
        put_resp = requests.put(
            upload_session_url,
            headers={
                "Authorization": f"Bearer {access_token}",
                "Content-Type": "video/mp4",
                "Content-Length": str(file_size),
            },
            data=video_bytes,
            timeout=120,
        )
        if put_resp.status_code not in (200, 201):
            err_msg = put_resp.text[:160]
            article.youtube_upload_log = f"YouTube Upload HTTP {put_resp.status_code}: {err_msg}"[:250]
            article.save(update_fields=["youtube_upload_log"])
            _apply_youtube_error_cooldown(settings_obj, put_resp.status_code, err_msg)
            return {"ok": False, "detail": article.youtube_upload_log}

        video_data = put_resp.json()
        video_id = video_data.get("id", "")
        short_url = f"https://www.youtube.com/shorts/{video_id}" if video_id else ""

        now_ts = timezone.now()
        article.youtube_video_id = video_id
        article.youtube_short_url = short_url
        article.youtube_uploaded = bool(video_id)
        article.youtube_uploaded_at = now_ts if video_id else article.youtube_uploaded_at
        article.social_shared_at = now_ts
        article.youtube_upload_log = f"YouTube Shorts'ta yayınlandı! ({short_url})"[:250]
        article.save(
            update_fields=[
                "youtube_video_id",
                "youtube_short_url",
                "youtube_uploaded",
                "youtube_uploaded_at",
                "social_shared_at",
                "youtube_upload_log",
            ]
        )
        if video_id:
            settings_obj.last_youtube_auto_upload_at = now_ts
            settings_obj.save(update_fields=["last_youtube_auto_upload_at"])

        return {
            "ok": True,
            "video_id": video_id,
            "short_url": short_url,
            "detail": article.youtube_upload_log,
        }
    except Exception as e:
        err = f"YouTube Yükleme Hatası: {str(e)[:120]}"
        article.youtube_upload_log = err[:250]
        article.save(update_fields=["youtube_upload_log"])
        _apply_youtube_error_cooldown(settings_obj, 500, err)
        return {"ok": False, "detail": err}


def upload_daily_digest_to_youtube(digest: DailyDigestVideo, force_reupload: bool = False) -> dict:
    """
    Uploads a 16:9 Full HD 'Günün Özeti' Evening News Bulletin (3.5-5 min horizontal video)
    to the connected YouTube Channel's main Videos tab (counts toward 4,000 Watch Hours & 10-20x RPM!)
    and automatically sets the custom 1280x720 high-CTR YouTube thumbnail via thumbnails.set API!
    """
    from news.services.daily_digest import format_daily_digest_youtube_metadata

    with cross_process_lock(f"youtube_digest_upload_{digest.pk}") as proc_acquired:
        if not proc_acquired:
            return {"ok": False, "detail": "Bu Günün Özeti bülteni başka bir işlemde yükleniyor."}

        digest.refresh_from_db()
        if digest.youtube_uploaded and digest.youtube_video_id and not force_reupload:
            return {
                "ok": True,
                "already_uploaded": True,
                "video_id": digest.youtube_video_id,
                "watch_url": digest.youtube_watch_url,
                "detail": f"Bu bülten zaten YouTube'da yayında: {digest.youtube_watch_url}",
            }

        if not force_reupload:
            claimed = (
                DailyDigestVideo.objects.filter(pk=digest.pk, youtube_uploaded=False)
                .exclude(youtube_upload_log__startswith="UPLOADING:")
                .update(youtube_upload_log=f"UPLOADING:{timezone.now().isoformat()[:19]}")
            )
            if claimed == 0:
                return {"ok": False, "detail": "Bu bülten zaten başka bir süreç tarafından yükleniyor."}

        settings_obj = SiteSetting.get_solo()
        if not (
            settings_obj.youtube_client_id.strip()
            and settings_obj.youtube_client_secret.strip()
            and settings_obj.youtube_refresh_token.strip()
        ):
            msg = "16:9 Günün Özeti videosu hazır! Otomatik yükleme için Bölüm 4B'den YouTube kanalınızı bağlayın."
            digest.youtube_upload_log = msg[:250]
            digest.save(update_fields=["youtube_upload_log"])
            return {"ok": False, "not_connected": True, "detail": msg}

        rel_mp4 = (digest.video_url or "").replace("/media/", "").lstrip("/")
        local_mp4 = Path(settings.MEDIA_ROOT) / rel_mp4
        ok_intact, integrity_msg = validate_short_mp4_integrity(local_mp4, max_duration=600.0)
        if not ok_intact:
            err = f"Günün Özeti MP4 doğrulama hatası: {integrity_msg}"
            digest.youtube_upload_log = err[:250]
            digest.save(update_fields=["youtube_upload_log"])
            return {"ok": False, "detail": err}

        token_res = refresh_youtube_access_token(
            settings_obj.youtube_client_id,
            settings_obj.youtube_client_secret,
            settings_obj.youtube_refresh_token,
        )
        if not token_res["ok"]:
            err = f"YouTube Token Hatası: {token_res['error']}"
            digest.youtube_upload_log = err[:250]
            digest.save(update_fields=["youtube_upload_log"])
            return {"ok": False, "detail": err}

        access_token = token_res["access_token"]
        base_domain = (settings_obj.site_domain or "https://trendodak.com").rstrip("/")
        meta = format_daily_digest_youtube_metadata(digest, base_domain=base_domain)
        privacy = settings_obj.youtube_privacy_status or "public"
        video_bytes = local_mp4.read_bytes()
        file_size = len(video_bytes)

        snippet_body = {
            "snippet": {
                "title": meta["title"],
                "description": meta["description"],
                "tags": meta["tags"],
                "categoryId": meta["category_id"],
                "defaultLanguage": "tr",
                "defaultAudioLanguage": "tr",
            },
            "status": {
                "privacyStatus": privacy,
                "selfDeclaredMadeForKids": False,
                "embeddable": True,
            },
        }

        try:
            init_resp = requests.post(
                YOUTUBE_UPLOAD_URL,
                headers={
                    "Authorization": f"Bearer {access_token}",
                    "Content-Type": "application/json; charset=UTF-8",
                    "X-Upload-Content-Length": str(file_size),
                    "X-Upload-Content-Type": "video/mp4",
                },
                data=json.dumps(snippet_body).encode("utf-8"),
                timeout=25,
            )
            if init_resp.status_code not in (200, 201):
                err_msg = init_resp.text[:160]
                digest.youtube_upload_log = f"YouTube Bülten Init HTTP {init_resp.status_code}: {err_msg}"[:250]
                digest.save(update_fields=["youtube_upload_log"])
                _apply_youtube_error_cooldown(settings_obj, init_resp.status_code, err_msg)
                return {"ok": False, "detail": digest.youtube_upload_log}

            upload_url = init_resp.headers.get("Location")
            if not upload_url:
                digest.youtube_upload_log = "YouTube Resumable Location header alınamadı."
                digest.save(update_fields=["youtube_upload_log"])
                return {"ok": False, "detail": digest.youtube_upload_log}

            put_resp = requests.put(
                upload_url,
                headers={
                    "Authorization": f"Bearer {access_token}",
                    "Content-Type": "video/mp4",
                    "Content-Length": str(file_size),
                },
                data=video_bytes,
                timeout=240,
            )
            if put_resp.status_code not in (200, 201):
                err_msg = put_resp.text[:160]
                digest.youtube_upload_log = f"YouTube Bülten Upload HTTP {put_resp.status_code}: {err_msg}"[:250]
                digest.save(update_fields=["youtube_upload_log"])
                _apply_youtube_error_cooldown(settings_obj, put_resp.status_code, err_msg)
                return {"ok": False, "detail": digest.youtube_upload_log}

            video_id = put_resp.json().get("id", "")
            watch_url = f"https://www.youtube.com/watch?v={video_id}" if video_id else ""

            # Step 3: Automatically set our custom 1280x720 high-CTR YouTube thumbnail!
            thumb_note = ""
            if video_id and digest.thumbnail_url:
                rel_t = digest.thumbnail_url.replace("/media/", "").lstrip("/")
                local_t = Path(settings.MEDIA_ROOT) / rel_t
                if local_t.exists():
                    try:
                        t_resp = requests.post(
                            f"{YOUTUBE_THUMBNAIL_URL}?videoId={video_id}&uploadType=media",
                            headers={
                                "Authorization": f"Bearer {access_token}",
                                "Content-Type": "image/jpeg",
                            },
                            data=local_t.read_bytes(),
                            timeout=30,
                        )
                        if t_resp.status_code in (200, 201):
                            thumb_note = " + Özel 1280x720 Kapak Eklendi!"
                        else:
                            thumb_note = " (Kapak için YouTube tel. doğrulaması gerekir)"
                    except Exception:
                        pass

            now_ts = timezone.now()
            digest.youtube_video_id = video_id
            digest.youtube_watch_url = watch_url
            digest.youtube_uploaded = bool(video_id)
            digest.youtube_uploaded_at = now_ts if video_id else digest.youtube_uploaded_at
            digest.youtube_upload_log = f"YouTube'da yayınlandı! ({watch_url}){thumb_note}"[:250]
            digest.save(
                update_fields=[
                    "youtube_video_id",
                    "youtube_watch_url",
                    "youtube_uploaded",
                    "youtube_uploaded_at",
                    "youtube_upload_log",
                ]
            )
            return {
                "ok": True,
                "video_id": video_id,
                "watch_url": watch_url,
                "detail": digest.youtube_upload_log,
            }
        except Exception as e:
            err = f"YouTube Bülten Yükleme Hatası: {str(e)[:120]}"
            digest.youtube_upload_log = err[:250]
            digest.save(update_fields=["youtube_upload_log"])
            _apply_youtube_error_cooldown(settings_obj, 500, err)
            return {"ok": False, "detail": err}
