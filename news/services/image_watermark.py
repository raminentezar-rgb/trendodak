from io import BytesIO
import os
from pathlib import Path
import textwrap
import urllib.request
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont
from django.conf import settings
from django.utils import timezone

USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"


def _load_turkish_font(size: int, bold: bool = True) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """
    Loads a system TrueType font that supports full Turkish characters (ğ, ü, ş, ı, İ, ö, ç).
    Works across Windows (Segoe UI, Arial) and Linux (DejaVuSans, LiberationSans).
    """
    candidates = (
        [
            "C:/Windows/Fonts/segoeuib.ttf",
            "C:/Windows/Fonts/arialbd.ttf",
            "C:/Windows/Fonts/tahomabd.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        ]
        if bold
        else [
            "C:/Windows/Fonts/segoeui.ttf",
            "C:/Windows/Fonts/arial.ttf",
            "C:/Windows/Fonts/tahoma.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        ]
    )
    for path in candidates:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size=size)
            except Exception:
                continue
    return ImageFont.load_default()


def _create_fallback_editorial_canvas(width: int = 1200, height: int = 675) -> Image.Image:
    base = Image.new("RGB", (width, height), (15, 23, 42))
    draw = ImageDraw.Draw(base)
    for y in range(height):
        r = int(15 + (y / height) * 35)
        g = int(23 + (y / height) * 12)
        b = int(42 + (y / height) * 30)
        draw.line([(0, y), (width, y)], fill=(r, g, b))
    return base


def _center_crop_resize(img: Image.Image, target_w: int = 1200, target_h: int = 675) -> Image.Image:
    img = img.convert("RGB")
    src_w, src_h = img.size
    target_ratio = target_w / target_h
    src_ratio = src_w / src_h

    if src_ratio > target_ratio:
        new_w = int(src_h * target_ratio)
        left = (src_w - new_w) // 2
        img = img.crop((left, 0, left + new_w, src_h))
    else:
        new_h = int(src_w / target_ratio)
        top = (src_h - new_h) // 2
        img = img.crop((0, top, src_w, top + new_h))

    return img.resize((target_w, target_h), Image.Resampling.LANCZOS)


def generate_branded_news_card(article, brand_text: str = "TRENDODAK.COM") -> str:
    """
    Generates a 1200x675 (Google Discover 16:9 standard) branded news card with:
    - Source background image (cropped, sharpened, contrast-enhanced)
    - Cinematic gradient overlay
    - Google Trends Türkiye rank & search volume badge
    - Category pill & SON DAKİKA badge
    - Crisp Turkish headline overlay & brand watermark bar
    Returns the relative media URL: '/media/news_cards/<slug>.jpg'
    """
    width, height = 1200, 675
    bg_img = None

    if article.featured_image_url:
        try:
            req = urllib.request.Request(article.featured_image_url, headers={"User-Agent": USER_AGENT})
            raw_bytes = urllib.request.urlopen(req, timeout=7).read()
            bg_img = Image.open(BytesIO(raw_bytes))
            bg_img = _center_crop_resize(bg_img, width, height)
            bg_img = ImageEnhance.Contrast(bg_img).enhance(1.08)
        except Exception:
            bg_img = None

    if bg_img is None:
        bg_img = _create_fallback_editorial_canvas(width, height)

    canvas = bg_img.convert("RGBA")

    # Build dark cinematic gradient overlay (top bar + bottom 65% headline zone)
    overlay = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    ov_draw = ImageDraw.Draw(overlay)

    # Top subtle dark gradient (0..130px)
    for y in range(130):
        alpha = int(165 * (1 - y / 130))
        ov_draw.line([(0, y), (width, y)], fill=(10, 15, 30, alpha))

    # Bottom rich gradient (220..675px)
    for y in range(220, height):
        progress = (y - 220) / (height - 220)
        alpha = int(245 * (progress ** 1.15))
        ov_draw.line([(0, y), (width, y)], fill=(9, 13, 26, min(248, alpha)))

    canvas = Image.alpha_composite(canvas, overlay)
    draw = ImageDraw.Draw(canvas)

    # Load Turkish fonts
    font_badge = _load_turkish_font(20, bold=True)
    font_title = _load_turkish_font(44, bold=True)
    font_brand = _load_turkish_font(22, bold=True)
    font_meta = _load_turkish_font(19, bold=False)

    # 1. Top-Left Badges: SON DAKİKA + Category
    x_cursor = 48
    y_top = 38

    # Red "SON DAKİKA" badge
    breaking_txt = "SON DAKİKA" if article.is_breaking else "GÜNDEM ÖZEL"
    draw.rounded_rectangle([x_cursor, y_top, x_cursor + 175, y_top + 44], radius=10, fill=(225, 29, 72, 245))
    draw.text((x_cursor + 22, y_top + 9), breaking_txt, font=font_badge, fill=(255, 255, 255, 255))
    x_cursor += 190

    # Category Pill
    cat_name = (article.category.name if article.category else "TÜRKİYE").upper()
    cat_w = max(140, len(cat_name) * 14 + 40)
    draw.rounded_rectangle([x_cursor, y_top, x_cursor + cat_w, y_top + 44], radius=10, fill=(15, 23, 42, 220), outline=(255, 255, 255, 70), width=1)
    draw.text((x_cursor + 20, y_top + 9), cat_name, font=font_badge, fill=(248, 250, 252, 255))

    # 2. Top-Right Badge: Google Trends Country, Volume & Rank
    if article.trending_topic:
        t = article.trending_topic
        geo_names = {"TR": "TR", "US": "ABD/DÜNYA", "DE": "ALMANYA", "GB": "İNGİLTERE", "AZ": "AZERBAYCAN"}
        g_lbl = geo_names.get(t.geo_code, t.geo_code)
        trend_txt = f"GOOGLE TRENDS {g_lbl} #{t.rank} • {t.search_volume_display} ARAMA (+%{t.growth_rate})"
    else:
        trend_txt = f"GOOGLE TRENDS TR • #{article.focus_keyword.upper()}"

    tr_w = min(540, len(trend_txt) * 12 + 44)
    draw.rounded_rectangle([width - 48 - tr_w, y_top, width - 48, y_top + 44], radius=10, fill=(16, 185, 129, 235))
    draw.text((width - 48 - tr_w + 20, y_top + 9), trend_txt, font=font_badge, fill=(6, 24, 18, 255))

    # 3. Focus Keyword Eyebrow Tag above headline
    kw_tag = f"ODAK TREND: #{article.focus_keyword.upper()}"
    draw.text((52, 370), kw_tag, font=font_badge, fill=(251, 113, 133, 255))

    # 4. Left Vertical Red Accent Bar + Wrapped Turkish Headline
    draw.rounded_rectangle([48, 405, 58, 575], radius=4, fill=(225, 29, 72, 255))

    wrapped_lines = textwrap.wrap(article.title, width=42)[:3]
    y_text = 402
    for line in wrapped_lines:
        draw.text((76, y_text), line, font=font_title, fill=(255, 255, 255, 255))
        y_text += 58

    # 5. Bottom Watermark Footer Strip (605..675px)
    draw.rectangle([0, 608, width, height], fill=(15, 23, 42, 245))
    draw.line([(0, 608), (width, 608)], fill=(225, 29, 72, 220), width=3)

    # Brand Logo Emblem (Concentric Odak Radar Rings) in Footer
    draw.ellipse([48, 622, 84, 658], fill=(225, 29, 72, 255))
    draw.ellipse([55, 629, 77, 651], outline=(255, 255, 255, 235), width=2)
    draw.ellipse([63, 637, 69, 643], fill=(255, 255, 255, 255))
    draw.text((96, 626), brand_text.upper(), font=font_brand, fill=(255, 255, 255, 255))

    # Right side footer metadata
    now_str = timezone.localtime(article.published_at).strftime("%d.%m.%Y • %H:%M")
    footer_right = f"Google Trends Türkiye Haber Merkezi  |  {now_str}"
    draw.text((width - 520, 628), footer_right, font=font_meta, fill=(148, 163, 184, 255))

    # Save JPEG to MEDIA_ROOT/news_cards/<slug>.jpg
    cards_dir = Path(settings.MEDIA_ROOT) / "news_cards"
    cards_dir.mkdir(parents=True, exist_ok=True)
    file_name = f"{article.slug[:120]}.jpg"
    out_path = cards_dir / file_name

    final_rgb = canvas.convert("RGB")
    final_rgb.save(out_path, format="JPEG", quality=92, optimize=True)

    rel_url = f"{settings.MEDIA_URL.rstrip('/')}/news_cards/{file_name}"
    article.watermarked_image_url = rel_url
    article.save(update_fields=["watermarked_image_url"])

    # Also automatically generate the dedicated 1080x1080 Instagram Post Card!
    try:
        generate_instagram_post_card(article, brand_text=brand_text)
    except Exception:
        pass

    return rel_url


def generate_instagram_post_card(article, brand_text: str = "TRENDODAK.COM") -> str:
    """
    Generates a dedicated 1080x1080 Square HD Instagram News Post Card
    (inspired by top Turkish Instagram news accounts like BPT Haber / Pusholder / TRT Haber).
    Saves to MEDIA_ROOT/instagram_posts/<slug>-ig.jpg and updates article.instagram_image_url.
    """
    width, height = 1080, 1080
    bg_img = None

    if article.featured_image_url:
        try:
            req = urllib.request.Request(article.featured_image_url, headers={"User-Agent": USER_AGENT})
            raw_bytes = urllib.request.urlopen(req, timeout=7).read()
            bg_img = Image.open(BytesIO(raw_bytes))
            bg_img = _center_crop_resize(bg_img, width, height)
            bg_img = ImageEnhance.Contrast(bg_img).enhance(1.1)
        except Exception:
            bg_img = None

    if bg_img is None:
        bg_img = _create_fallback_editorial_canvas(width, height)

    canvas = bg_img.convert("RGBA")
    overlay = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    ov_draw = ImageDraw.Draw(overlay)

    # Top dark gradient (0..160px)
    for y in range(160):
        alpha = int(185 * (1 - y / 160))
        ov_draw.line([(0, y), (width, y)], fill=(9, 13, 22, alpha))

    # Bottom deep editorial gradient (340..1080px)
    for y in range(340, height):
        progress = (y - 340) / (height - 340)
        alpha = int(252 * (progress ** 0.95))
        ov_draw.line([(0, y), (width, y)], fill=(9, 13, 22, min(250, alpha)))

    canvas = Image.alpha_composite(canvas, overlay)
    draw = ImageDraw.Draw(canvas)

    font_badge = _load_turkish_font(22, bold=True)
    font_eyebrow = _load_turkish_font(23, bold=True)
    font_title = _load_turkish_font(48, bold=True)
    font_summary = _load_turkish_font(25, bold=False)
    font_footer_b = _load_turkish_font(23, bold=True)
    font_footer_m = _load_turkish_font(20, bold=False)

    # 1. Top-Left: SON DAKİKA + Category Badge
    x_cur = 54
    y_top = 46
    breaking_txt = "🚨 SON DAKİKA" if article.is_breaking else "🔥 GÜNDEM ÖZEL"
    draw.rounded_rectangle([x_cur, y_top, x_cur + 205, y_top + 48], radius=12, fill=(225, 29, 72, 245))
    draw.text((x_cur + 22, y_top + 10), breaking_txt.replace("🚨 ", "").replace("🔥 ", ""), font=font_badge, fill=(255, 255, 255, 255))
    x_cur += 220

    cat_name = (article.category.name if article.category else "TÜRKİYE").upper()
    cat_w = max(150, len(cat_name) * 15 + 44)
    draw.rounded_rectangle([x_cur, y_top, x_cur + cat_w, y_top + 48], radius=12, fill=(15, 23, 42, 225), outline=(255, 255, 255, 80), width=1)
    draw.text((x_cur + 22, y_top + 10), cat_name, font=font_badge, fill=(248, 250, 252, 255))

    # 2. Top-Right: TrendOdak Brand Pill (T + Globe O)
    brand_pill_w = 245
    bx1 = width - 54 - brand_pill_w
    draw.rounded_rectangle([bx1, y_top, width - 54, y_top + 48], radius=12, fill=(9, 13, 22, 235), outline=(225, 29, 72, 180), width=2)
    draw.ellipse([bx1 + 16, y_top + 11, bx1 + 42, y_top + 37], outline=(244, 63, 94, 255), width=2)
    draw.line([(bx1 + 16, y_top + 24), (bx1 + 42, y_top + 24)], fill=(244, 63, 94, 255), width=2)
    draw.text((bx1 + 54, y_top + 10), "TRENDODAK", font=font_badge, fill=(255, 255, 255, 255))

    # 3. Eyebrow Trend Tag (y=520)
    if article.trending_topic:
        t = article.trending_topic
        src_lbl = t.source_info["label"].upper()
        eyebrow = f"{src_lbl} • #{article.focus_keyword.upper()} ({t.search_volume_display} ARAMA)"
    else:
        eyebrow = f"GÜNDEM ODAĞI • #{article.focus_keyword.upper()}"
    draw.text((56, 520), eyebrow[:62], font=font_eyebrow, fill=(251, 113, 133, 255))

    # 4. Vertical Red Bar + Multi-Line Bold Turkish Headline (y=562..800)
    draw.rounded_rectangle([54, 565, 66, 825], radius=5, fill=(225, 29, 72, 255))
    title_lines = textwrap.wrap(article.title, width=33)[:4]
    y_t = 560
    for line in title_lines:
        draw.text((86, y_t), line, font=font_title, fill=(255, 255, 255, 255))
        y_t += 64

    # 5. Concise 2-Line Spot Summary below Headline (y=845..930)
    summary_lines = textwrap.wrap(article.summary, width=62)[:2]
    y_s = max(y_t + 16, 840)
    for s_line in summary_lines:
        if y_s > 935:
            break
        draw.text((56, y_s), s_line, font=font_summary, fill=(203, 213, 225, 245))
        y_s += 36

    # 6. Bottom Instagram Call-to-Action Footer Bar (985..1080px)
    draw.rectangle([0, 985, width, height], fill=(15, 23, 42, 250))
    draw.line([(0, 985), (width, 985)], fill=(225, 29, 72, 240), width=4)

    # Left: T-Globe Icon + @trendodak
    draw.rounded_rectangle([54, 1008, 102, 1056], radius=10, fill=(225, 29, 72, 255))
    draw.ellipse([66, 1020, 90, 1044], outline=(255, 255, 255, 255), width=2)
    draw.text((116, 1018), "@trendodak  •  TRENDODAK.COM", font=font_footer_b, fill=(255, 255, 255, 255))

    # Right: Bio Link CTA
    cta_txt = "Haberin Detayları Bio'daki Linkte  →"
    draw.text((width - 420, 1020), cta_txt, font=font_footer_m, fill=(251, 191, 36, 255))

    ig_dir = Path(settings.MEDIA_ROOT) / "instagram_posts"
    ig_dir.mkdir(parents=True, exist_ok=True)
    file_name = f"{article.slug[:110]}-ig.jpg"
    out_path = ig_dir / file_name

    canvas.convert("RGB").save(out_path, format="JPEG", quality=93, optimize=True)
    rel_url = f"{settings.MEDIA_URL.rstrip('/')}/instagram_posts/{file_name}"
    article.instagram_image_url = rel_url
    article.save(update_fields=["instagram_image_url"])
    return rel_url
