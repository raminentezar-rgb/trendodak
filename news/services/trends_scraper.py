import json
import re
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone as dt_timezone
from bs4 import BeautifulSoup
from django.utils import timezone
from news.models import Category, TrendingTopic, turkish_slugify
from news.services.turkish_guard import (
    ensure_turkish_text,
    has_non_latin_script,
    is_acceptable_turkish_keyword,
    is_strictly_turkish,
    strip_non_latin_fragments,
    translate_text_to_turkish,
)

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

DEFAULT_CATEGORIES = [
    {
        "name": "Gündem",
        "name_fa": "اخبار داغ و جامعه",
        "slug": "gundem",
        "description": "Türkiye'de anlık en çok konuşulan gündem maddeleri ve son dakika gelişmeleri.",
        "icon": "fa-fire-flame-curved",
        "color": "red",
        "trends_category_ids": [14, 19],
        "order": 1,
    },
    {
        "name": "Dünya & Avrupa",
        "name_fa": "جهان، آمریکا و اروپا",
        "slug": "dunya-avrupa",
        "description": "ABD, Almanya, Avrupa ve dünyada şu anda trend olan küresel gelişmeler ve gurbetçi gündemi.",
        "icon": "fa-earth-americas",
        "color": "indigo",
        "trends_category_ids": [11, 12],
        "order": 2,
    },
    {
        "name": "Siyaset & Hukuk",
        "name_fa": "سیاست و قانون",
        "slug": "siyaset-hukuk",
        "description": "TBMM, bakanlıklar, yargı paketleri, siyaset dünyası ve resmi açıklamalar.",
        "icon": "fa-landmark",
        "color": "blue",
        "trends_category_ids": [10],
        "order": 3,
    },
    {
        "name": "Eğitim & Kariyer",
        "name_fa": "آموزش، آزمون و استخدام",
        "slug": "egitim-kariyer",
        "description": "ÖSYM, KPSS, MEB, İŞKUR ilanları, memur ve personel alımı son dakika duyuruları.",
        "icon": "fa-graduation-cap",
        "color": "emerald",
        "trends_category_ids": [9],
        "order": 4,
    },
    {
        "name": "Ekonomi & Finans",
        "name_fa": "اقتصاد و بازار",
        "slug": "ekonomi-finans",
        "description": "Piyasalar, altın, döviz, taşınmaz, emekli maaşları, prim borçları ve aktüel fırsatlar.",
        "icon": "fa-chart-line",
        "color": "amber",
        "trends_category_ids": [3, 18],
        "order": 5,
    },
    {
        "name": "Magazin & Dizi",
        "name_fa": "فرهنگ، هنر و سریال",
        "slug": "magazin-dizi",
        "description": "Televizyon dizileri, yeni bölümler, ünlü isimler, sinema ve kültür sanat haberleri.",
        "icon": "fa-clapperboard",
        "color": "purple",
        "trends_category_ids": [4, 1],
        "order": 6,
    },
    {
        "name": "Teknoloji & Oyun",
        "name_fa": "فناوری و بازی",
        "slug": "teknoloji-oyun",
        "description": "PlayStation, oyun dünyası, yapay zeka, akıllı cihazlar ve dijital trendler.",
        "icon": "fa-microchip",
        "color": "cyan",
        "trends_category_ids": [6, 15],
        "order": 7,
    },
    {
        "name": "Spor",
        "name_fa": "ورزشی",
        "slug": "spor",
        "description": "Süper Lig, Avrupa kupaları, NBA, milli takım, transferler ve canlı maç gündemi.",
        "icon": "fa-futbol",
        "color": "green",
        "trends_category_ids": [17],
        "order": 8,
    },
    {
        "name": "Sağlık & Yaşam",
        "name_fa": "سلامت و سبک زندگی",
        "slug": "saglik-yasam",
        "description": "Sağlık Bakanlığı duyuruları, yaşam, astroloji, hava durumu ve doğa.",
        "icon": "fa-heart-pulse",
        "color": "rose",
        "trends_category_ids": [7, 5, 8],
        "order": 9,
    },
]

FALLBACK_IMAGES_BY_CATEGORY = {
    "gundem": "https://images.unsplash.com/photo-1524231757912-21f4fe3a7200?auto=format&fit=crop&w=1200&q=80",
    "dunya-avrupa": "https://images.unsplash.com/photo-1451187580459-43490279c0fa?auto=format&fit=crop&w=1200&q=80",
    "siyaset-hukuk": "https://images.unsplash.com/photo-1527838832700-5059252407fa?auto=format&fit=crop&w=1200&q=80",
    "egitim-kariyer": "https://images.unsplash.com/photo-1434030216411-0b793f4b4173?auto=format&fit=crop&w=1200&q=80",
    "ekonomi-finans": "https://images.unsplash.com/photo-1611974789855-9c2a0a7236a3?auto=format&fit=crop&w=1200&q=80",
    "magazin-dizi": "https://images.unsplash.com/photo-1522869635100-9f4c5e86aa37?auto=format&fit=crop&w=1200&q=80",
    "teknoloji-oyun": "https://images.unsplash.com/photo-1606144042614-b2417e99c4e3?auto=format&fit=crop&w=1200&q=80",
    "spor": "https://images.unsplash.com/photo-1508098682722-e99c43a406b2?auto=format&fit=crop&w=1200&q=80",
    "saglik-yasam": "https://images.unsplash.com/photo-1505751172876-fa1923c5c528?auto=format&fit=crop&w=1200&q=80",
}


def is_likely_turkish(text: str) -> bool:
    return is_strictly_turkish(text)


def translate_to_turkish(text: str) -> str:
    """
    Translates international (US/DE/GB/AZ) headlines or snippets into fluent Turkish
    using Google's fast GTX endpoint and strips any residual non-Latin scripts.
    """
    return translate_text_to_turkish(text)


def ensure_default_categories():
    categories = {}
    for item in DEFAULT_CATEGORIES:
        cat, _ = Category.objects.update_or_create(
            slug=item["slug"],
            defaults={
                "name": item["name"],
                "name_fa": item["name_fa"],
                "description": item["description"],
                "icon": item["icon"],
                "color": item["color"],
                "trends_category_ids": item["trends_category_ids"],
                "order": item["order"],
            },
        )
        categories[cat.slug] = cat
    return categories


def format_search_volume_tr(vol: int) -> str:
    if vol >= 1_000_000:
        val = vol // 1_000_000
        return f"{val}M+"
    if vol >= 1_000:
        val = vol // 1_000
        return f"{val}B+"
    return f"{vol}+"


def resolve_category_for_trend(
    keyword: str,
    related_queries: list,
    cat_ids: list,
    categories_by_slug: dict,
    geo_code: str = "TR",
) -> Category:
    kw_lower = (keyword + " " + " ".join(related_queries[:8])).replace("İ", "i").replace("I", "ı").lower()

    if any(w in kw_lower for w in ["ösym", "kpss", "işkur", "meb", "sınav", "atama", "personel alımı", "üniversite", "burs", "okul"]):
        return categories_by_slug.get("egitim-kariyer")
    if any(w in kw_lower for w in ["israil", "netanyahu", "gazze", "hamas", "trump", "putin", "rusya", "ukrayna", "nato", "f-35", "s-400", "iran", "yunanistan", "azerbaycan", "zengezur", "ab parlamentosu"]):
        return categories_by_slug.get("dunya-avrupa") or categories_by_slug.get("gundem")
    if re.search(r"\b(maç|maçı|spor|galatasaray|fenerbahçe|beşiktaş|trabzonspor|süper lig|lig|gol|transfer|nba|ufc|champions league|bundesliga|premier league|laliga|arda güler|osimhen)\b", kw_lower):
        return categories_by_slug.get("spor")
    if any(w in kw_lower for w in ["bölüm izle", "fragman", "dizi", "film", "oyuncu", "şarkıcı", "konser", "netflix", "trailer", "episode"]):
        return categories_by_slug.get("magazin-dizi")
    if any(w in kw_lower for w in ["playstation", "ps5", "ps 5", "xbox", "gta", "oyun", "iphone", "samsung", "yapay zeka", "chatgpt", "apple", "openai", "nvidia", "tesla", "google"]):
        return categories_by_slug.get("teknoloji-oyun")
    if any(w in kw_lower for w in ["altın", "dolar", "borsa", "prim borcu", "gss", "emekli", "maaş", "asgari ücret", "a101", "bim", "aktüel", "taşınmaz", "vergi", "kredi", "bitcoin", "crypto", "stock"]):
        return categories_by_slug.get("ekonomi-finans")
    if any(w in kw_lower for w in ["bakan", "tbmm", "meclis", "cumhurbaşkanı", "erdoğan", "genel af", "yargı paketi", "parti", "belediye", "vali"]):
        return categories_by_slug.get("siyaset-hukuk")

    for cid in cat_ids:
        for slug, cat in categories_by_slug.items():
            if cid in (cat.trends_category_ids or []):
                return cat

    if geo_code != "TR":
        return categories_by_slug.get("dunya-avrupa") or categories_by_slug.get("gundem")

    return categories_by_slug.get("gundem")


def fetch_google_trends_trending_now(geo: str = "TR", limit: int = 25) -> list[dict]:
    """
    Scrapes live 'Trending Now' data from Google Trends for any target country:
    geo in ('TR', 'US', 'DE', 'GB', 'AZ')
    """
    results_by_key = {}
    rss_lookup = {}

    # Step 1: Fetch Google Trends RSS for extra metadata/thumbnails
    try:
        rss_url = f"https://trends.google.com/trending/rss?geo={geo}"
        req_rss = urllib.request.Request(rss_url, headers={"User-Agent": USER_AGENT})
        xml_bytes = urllib.request.urlopen(req_rss, timeout=10).read()
        root = ET.fromstring(xml_bytes.decode("utf-8", errors="ignore"))
        ns = {"ht": "https://trends.google.com/trending/rss"}

        for item in root.findall(".//item"):
            title = (item.findtext("title") or "").strip()
            if not title or not is_acceptable_turkish_keyword(title):
                continue
            key = title.lower()
            traffic_str = (
                (item.findtext("ht:approx_traffic", namespaces=ns) or "1000+")
                .replace(",", "")
                .replace(".", "")
                .replace("+", "")
            )
            try:
                vol = int(traffic_str)
            except ValueError:
                vol = 2000
            pic = (item.findtext("ht:picture", namespaces=ns) or "").strip()
            news_list = []
            for ni in item.findall("ht:news_item", namespaces=ns):
                n_title = (ni.findtext("ht:news_item_title", namespaces=ns) or "").strip()
                n_url = (ni.findtext("ht:news_item_url", namespaces=ns) or "").strip()
                n_source = (ni.findtext("ht:news_item_source", namespaces=ns) or "").strip()
                n_pic = (ni.findtext("ht:news_item_picture", namespaces=ns) or "").strip()
                n_snippet = (ni.findtext("ht:news_item_snippet", namespaces=ns) or "").strip()
                if n_title and n_url:
                    n_title_tr = ensure_turkish_text(n_title)
                    n_snippet_tr = ensure_turkish_text(n_snippet) if n_snippet else ""
                    if n_title_tr and is_strictly_turkish(n_title_tr):
                        news_list.append(
                            {
                                "title": n_title_tr,
                                "url": n_url,
                                "source": strip_non_latin_fragments(n_source) or "Haber Merkezi",
                                "image": n_pic,
                                "snippet": n_snippet_tr if is_strictly_turkish(n_snippet_tr) else "",
                            }
                        )
            rss_lookup[key] = {
                "keyword": title,
                "search_volume": vol,
                "thumbnail_url": pic,
                "source_news_items": news_list,
            }
    except Exception:
        pass

    # Step 2: Fetch primary 'Trending Now' ds:0 JSON payload
    try:
        page_url = f"https://trends.google.com/trending?geo={geo}&hl=tr"
        req_page = urllib.request.Request(
            page_url,
            headers={
                "User-Agent": USER_AGENT,
                "Accept-Language": "tr-TR,tr;q=0.9,en-US;q=0.8,en;q=0.7",
            },
        )
        html = urllib.request.urlopen(req_page, timeout=12).read().decode("utf-8", errors="ignore")
        match = re.search(
            r"AF_initDataCallback\(\{key:\s*'ds:0'.*?data:(\[.*?\]),\s*sideChannel:",
            html,
            re.DOTALL,
        )
        if match:
            data = json.loads(match.group(1))
            raw_items = data[1] if len(data) > 1 and isinstance(data[1], list) else []
            for idx, raw in enumerate(raw_items[:limit], start=1):
                keyword = (raw[0] or "").strip()
                if not keyword or not is_acceptable_turkish_keyword(keyword):
                    continue
                key = keyword.lower()
                start_ts = raw[3][0] if (len(raw) > 3 and raw[3]) else None
                end_ts = raw[4][0] if (len(raw) > 4 and raw[4]) else None
                vol = int(raw[6]) if (len(raw) > 6 and raw[6]) else 1000
                growth = int(raw[8]) if (len(raw) > 8 and raw[8]) else 100
                raw_rel = raw[9] if (len(raw) > 9 and isinstance(raw[9], list)) else [keyword]
                related_queries = [
                    rq.strip() for rq in raw_rel
                    if isinstance(rq, str) and rq.strip() and not has_non_latin_script(rq)
                ] or [keyword]
                cat_ids = raw[10] if (len(raw) > 10 and isinstance(raw[10], list)) else []

                started_dt = (
                    datetime.fromtimestamp(start_ts, tz=dt_timezone.utc)
                    if start_ts
                    else timezone.now()
                )
                rss_extra = rss_lookup.get(key, {})

                results_by_key[key] = {
                    "keyword": keyword,
                    "geo_code": geo,
                    "rank": idx,
                    "search_volume": vol,
                    "search_volume_display": format_search_volume_tr(vol),
                    "growth_rate": growth,
                    "is_active": end_ts is None,
                    "trend_started_at": started_dt,
                    "related_queries": related_queries[:35],
                    "trends_category_ids": cat_ids,
                    "thumbnail_url": rss_extra.get("thumbnail_url", ""),
                    "source_news_items": rss_extra.get("source_news_items", []),
                }
    except Exception:
        pass

    next_rank = len(results_by_key) + 1
    for key, rss_item in rss_lookup.items():
        if key not in results_by_key and len(results_by_key) < limit:
            vol = rss_item["search_volume"]
            results_by_key[key] = {
                "keyword": rss_item["keyword"],
                "geo_code": geo,
                "rank": next_rank,
                "search_volume": vol,
                "search_volume_display": format_search_volume_tr(vol),
                "growth_rate": 500,
                "is_active": True,
                "trend_started_at": timezone.now(),
                "related_queries": [rss_item["keyword"]],
                "trends_category_ids": [],
                "thumbnail_url": rss_item.get("thumbnail_url", ""),
                "source_news_items": rss_item.get("source_news_items", []),
            }
            next_rank += 1

    return list(results_by_key.values())


def fetch_news_context_for_keyword(keyword: str, related_queries: list = None, geo_code: str = "TR") -> dict:
    """
    Fetches real-time Turkish news articles for a given trend keyword.
    If the trend originates from US/DE/GB/AZ and hasn't been covered in Turkish media yet
    (First-Mover Advantage!), it fetches international news and translates it into fluent Turkish!
    """
    news_items = []
    best_image = ""
    best_image_source = ""
    scraped_paragraphs = []

    # 1. Always check Turkish News first (mkt=tr-TR)
    markets_to_check = ["tr-TR"]
    if geo_code == "US":
        markets_to_check.append("en-US")
    elif geo_code == "DE":
        markets_to_check.append("de-DE")
    elif geo_code == "GB":
        markets_to_check.append("en-GB")

    for mkt in markets_to_check:
        if len(news_items) >= 4:
            break
        try:
            q = urllib.parse.quote(keyword)
            bing_url = f"https://www.bing.com/news/search?q={q}&format=rss&mkt={mkt}"
            req = urllib.request.Request(bing_url, headers={"User-Agent": USER_AGENT})
            xml_data = urllib.request.urlopen(req, timeout=6).read().decode("utf-8", errors="ignore")
            root = ET.fromstring(xml_data)

            for item in root.findall(".//item")[:5]:
                title = (item.findtext("title") or "").strip()
                raw_link = (item.findtext("link") or "").strip()
                desc = (item.findtext("description") or "").strip()
                pub_date = (item.findtext("pubDate") or "").strip()

                direct_url = raw_link
                parsed_qs = urllib.parse.parse_qs(urllib.parse.urlparse(raw_link).query)
                if "url" in parsed_qs and parsed_qs["url"]:
                    direct_url = parsed_qs["url"][0]

                source_name = "Dünya Basını" if mkt != "tr-TR" else "Türkiye Haber Merkezi"
                thumb_url = ""
                for child in item:
                    tag_name = child.tag.split("}")[-1] if "}" in child.tag else child.tag
                    if tag_name == "Source" and child.text:
                        source_name = child.text.strip()
                    elif tag_name == "Image" and child.text:
                        thumb_url = child.text.strip()
                        if "pid=News" in thumb_url and "&w=" not in thumb_url:
                            thumb_url = thumb_url.replace("http://", "https://") + "&w=800&h=480&c=7"

                if title:
                    # Strictly ensure 100% pure Turkish title & description (no Russian/Hebrew/German/English/Arabic)
                    title = ensure_turkish_text(title)
                    desc = ensure_turkish_text(desc) if desc else ""
                    if not title or not is_strictly_turkish(title):
                        continue
                    if desc and not is_strictly_turkish(desc):
                        desc = ""

                    # Relevance guard: require at least 1 meaningful keyword token match so unrelated news
                    # (e.g. a football match inside a UN aid article) never mixes in!
                    kw_tokens = {
                        w for w in re.findall(r"[a-zğüşöçı0-9]{3,}", keyword.replace("İ", "i").replace("I", "ı").lower())
                        if w not in {"son", "dakika", "gündem", "haber", "yeni", "için", "ile", "olan", "büyük"}
                    }
                    blob_low = f"{title} {desc}".replace("İ", "i").replace("I", "ı").lower()
                    if kw_tokens and not any(tok in blob_low for tok in kw_tokens):
                        continue

                    news_items.append(
                        {
                            "title": title,
                            "url": direct_url,
                            "source": strip_non_latin_fragments(source_name) or "Haber Merkezi",
                            "snippet": desc,
                            "image": thumb_url,
                            "pub_date": pub_date,
                        }
                    )
                    if thumb_url and not best_image:
                        best_image = thumb_url
                        best_image_source = source_name
        except Exception:
            continue

    # 2. Query Google News RSS (TR:tr)
    try:
        q = urllib.parse.quote(keyword)
        gn_url = f"https://news.google.com/rss/search?q={q}+when:2d&hl=tr&gl=TR&ceid=TR:tr"
        req_gn = urllib.request.Request(gn_url, headers={"User-Agent": USER_AGENT})
        gn_xml = urllib.request.urlopen(req_gn, timeout=6).read().decode("utf-8", errors="ignore")
        gn_root = ET.fromstring(gn_xml)
        existing_titles = {n["title"].lower()[:40] for n in news_items}

        for item in gn_root.findall(".//item")[:4]:
            raw_title = (item.findtext("title") or "").strip()
            link = (item.findtext("link") or "").strip()
            source_el = item.find("source")
            source_name = source_el.text.strip() if (source_el is not None and source_el.text) else "Gündem Basın"
            clean_title = raw_title.rsplit(" - ", 1)[0].strip() if " - " in raw_title else raw_title

            if clean_title and clean_title.lower()[:40] not in existing_titles:
                existing_titles.add(clean_title.lower()[:40])
                clean_title = ensure_turkish_text(clean_title)
                if not clean_title or not is_strictly_turkish(clean_title):
                    continue
                news_items.append(
                    {
                        "title": clean_title,
                        "url": link,
                        "source": strip_non_latin_fragments(source_name) or "Gündem Basın",
                        "snippet": "",
                        "image": "",
                        "pub_date": (item.findtext("pubDate") or ""),
                    }
                )
    except Exception:
        pass

    # 3. Scrape top 2 direct news URLs for high-res og:image and detailed factual paragraphs
    direct_candidates = [
        n for n in news_items
        if n.get("url") and "news.google.com" not in n["url"] and "bing.com" not in n["url"]
    ][:2]

    for candidate in direct_candidates:
        try:
            req_art = urllib.request.Request(candidate["url"], headers={"User-Agent": USER_AGENT})
            art_html = urllib.request.urlopen(req_art, timeout=5).read().decode("utf-8", errors="ignore")
            soup = BeautifulSoup(art_html, "html.parser")

            og_img = soup.find("meta", property="og:image") or soup.find("meta", attrs={"name": "twitter:image"})
            if og_img and og_img.get("content"):
                img_val = og_img["content"].strip()
                if img_val.startswith("http"):
                    best_image = img_val
                    best_image_source = candidate.get("source", "Basın Ajansı")

            for p in soup.find_all("p"):
                txt = p.get_text(" ", strip=True)
                if 75 <= len(txt) <= 650 and not any(
                    bad in txt.lower()
                    for bad in ["çerez", "cookie", "abone ol", "telif hakkı", "tüm hakları saklıdır", "whatsapp"]
                ):
                    txt = ensure_turkish_text(txt)
                    if len(txt) >= 65 and is_strictly_turkish(txt) and txt not in scraped_paragraphs:
                        scraped_paragraphs.append(txt)
                if len(scraped_paragraphs) >= 8:
                    break
        except Exception:
            continue

    return {
        "news_items": news_items[:8],
        "best_image": best_image,
        "best_image_source": best_image_source,
        "scraped_paragraphs": scraped_paragraphs[:8],
    }


def _extract_focus_keyword_from_headline(headline: str) -> str:
    """
    Extracts a concise 2-4 word SEO focus keyword from a Turkish breaking news headline
    WITHOUT splitting Turkish apostrophes (e.g. "Erdoğan'dan" -> "Erdoğan", "Kocaeli'nde" -> "Kocaeli").
    """
    clean = re.sub(r"^(SON DAKİKA|Son Dakika|SON DURUM|FLAŞ)\s*[:|!.-]*\s*", "", headline).strip()
    if ":" in clean:
        prefix = clean.split(":", 1)[0].strip()
        if 4 <= len(prefix) <= 45 and len(prefix.split()) <= 5:
            return prefix
    if "!" in clean:
        prefix = clean.split("!", 1)[0].strip()
        if 4 <= len(prefix) <= 42 and len(prefix.split()) <= 5:
            return prefix
    # Strip Turkish apostrophe case suffixes cleanly BEFORE tokenizing so we never emit "Erdoğan dan" or "Kocaeli nde"!
    no_suffix = re.sub(r"['’][a-zA-ZğĞüÜşŞıİöÖçÇ]{1,6}\b", "", clean)
    words = re.sub(r"[^\w\sğĞüÜşŞıİöÖçÇ-]", " ", no_suffix).split()
    stop = {
        "bir", "ve", "ile", "için", "bu", "da", "de", "mi", "mı", "mu", "mü",
        "çok", "daha", "son", "yeni", "dan", "den", "tan", "ten", "nda", "nde",
        "nin", "nın", "nun", "nün", "sabah", "bugün", "yarın", "işte",
    }
    significant = [w for w in words if w.lower() not in stop and len(w) > 2]
    chosen = significant[:3] if len(significant) >= 3 else words[:3]
    return " ".join(chosen)[:55].strip() or clean[:40]


def fetch_son_dakika_agencies_trends(limit_per_agency: int = 3) -> list[dict]:
    """
    Scrapes real-time 'Son Dakika' (Breaking News) & 'Manşet' feeds directly from
    Turkey's top national news agencies: TRT Haber, NTV, CNN Türk, Anadolu Ajansı, Habertürk.
    """
    agencies = [
        ("TRT Haber", "https://www.trthaber.com/sondakika.rss", 250_000),
        ("NTV Haber", "https://www.ntv.com.tr/gundem.rss", 200_000),
        ("CNN Türk", "https://www.cnnturk.com/feed/rss/all/news", 200_000),
        ("Anadolu Ajansı", "https://www.aa.com.tr/tr/rss/default?cat=guncel", 150_000),
        ("Habertürk", "https://www.haberturk.com/rss/manset.xml", 150_000),
    ]
    results = []
    seen_keys = set()
    rank_counter = 1

    for agency_name, feed_url, est_vol in agencies:
        try:
            req = urllib.request.Request(feed_url, headers={"User-Agent": USER_AGENT})
            xml_str = urllib.request.urlopen(req, timeout=6).read().decode("utf-8", errors="ignore")
            root = ET.fromstring(xml_str)
            items = root.findall(".//item") or root.findall(".//{http://www.w3.org/2005/Atom}entry")

            added_for_agency = 0
            for item in items:
                if added_for_agency >= limit_per_agency:
                    break
                title = (
                    item.findtext("title")
                    or item.findtext("{http://www.w3.org/2005/Atom}title")
                    or ""
                ).strip()
                link = (
                    item.findtext("link")
                    or item.findtext("{http://www.w3.org/2005/Atom}id")
                    or ""
                ).strip()
                if not link:
                    link_el = item.find("{http://www.w3.org/2005/Atom}link")
                    if link_el is not None:
                        link = link_el.attrib.get("href", "")

                raw_desc = (
                    item.findtext("description")
                    or item.findtext("{http://www.w3.org/2005/Atom}summary")
                    or ""
                )
                desc_clean = BeautifulSoup(raw_desc, "html.parser").get_text(" ", strip=True)

                # Extract thumbnail from enclosure / media:content / img tag
                thumb = ""
                enc = item.find("enclosure")
                if enc is not None and enc.attrib.get("url"):
                    thumb = enc.attrib["url"]
                if not thumb:
                    for child in item:
                        if "content" in child.tag or "thumbnail" in child.tag or "image" in child.tag:
                            thumb = child.attrib.get("url") or (child.text or "").strip()
                            if thumb.startswith("http"):
                                break

                if not title or len(title) < 15:
                    continue

                focus_kw = _extract_focus_keyword_from_headline(title)
                key = focus_kw.lower()
                if key in seen_keys or len(key) < 4:
                    continue
                seen_keys.add(key)

                results.append(
                    {
                        "keyword": focus_kw,
                        "source_platform": "son_dakika",
                        "geo_code": "TR",
                        "rank": rank_counter,
                        "search_volume": est_vol,
                        "search_volume_display": format_search_volume_tr(est_vol),
                        "growth_rate": 900,
                        "is_active": True,
                        "trend_started_at": timezone.now(),
                        "related_queries": [focus_kw, f"{focus_kw} son dakika", f"{focus_kw} {agency_name}"],
                        "trends_category_ids": [],
                        "thumbnail_url": thumb if thumb.startswith("http") else "",
                        "source_news_items": [
                            {
                                "title": title,
                                "url": link,
                                "source": agency_name,
                                "image": thumb if thumb.startswith("http") else "",
                                "snippet": desc_clean[:350],
                            }
                        ],
                    }
                )
                rank_counter += 1
                added_for_agency += 1
        except Exception:
            continue

    return results


def fetch_google_news_top_headlines(limit: int = 8) -> list[dict]:
    """
    Scrapes Google News Türkiye Top Stories ('Manşetler' - https://news.google.com/rss?hl=tr&gl=TR&ceid=TR:tr),
    capturing the stories Google's algorithm is actively pushing to Google Discover in Turkey.
    """
    results = []
    seen_keys = set()
    try:
        url = "https://news.google.com/rss?hl=tr&gl=TR&ceid=TR:tr"
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        xml_str = urllib.request.urlopen(req, timeout=6).read().decode("utf-8", errors="ignore")
        root = ET.fromstring(xml_str)

        for idx, item in enumerate(root.findall(".//item")[:limit], start=1):
            raw_title = (item.findtext("title") or "").strip()
            link = (item.findtext("link") or "").strip()
            source_el = item.find("source")
            source_name = source_el.text.strip() if (source_el is not None and source_el.text) else "Google Haberler"
            clean_title = raw_title.rsplit(" - ", 1)[0].strip() if " - " in raw_title else raw_title
            if not clean_title:
                continue

            focus_kw = _extract_focus_keyword_from_headline(clean_title)
            key = focus_kw.lower()
            if key in seen_keys or len(key) < 4:
                continue
            seen_keys.add(key)

            # Parse cluster headlines from Google News HTML description
            raw_desc = item.findtext("description") or ""
            soup = BeautifulSoup(raw_desc, "html.parser")
            cluster_titles = [a.get_text(" ", strip=True) for a in soup.find_all("a") if len(a.get_text(strip=True)) > 20]
            related_qs = [focus_kw] + [_extract_focus_keyword_from_headline(ct) for ct in cluster_titles[:4]]

            news_items = [
                {
                    "title": ct,
                    "url": link,
                    "source": source_name,
                    "image": "",
                    "snippet": " • ".join(cluster_titles[:3]),
                }
                for ct in (cluster_titles[:3] or [clean_title])
            ]

            results.append(
                {
                    "keyword": focus_kw,
                    "source_platform": "google_news",
                    "geo_code": "TR",
                    "rank": idx,
                    "search_volume": 300_000,
                    "search_volume_display": "300B+",
                    "growth_rate": 1000,
                    "is_active": True,
                    "trend_started_at": timezone.now(),
                    "related_queries": list(dict.fromkeys(related_qs))[:10],
                    "trends_category_ids": [],
                    "thumbnail_url": "",
                    "source_news_items": news_items,
                }
            )
    except Exception:
        pass
    return results


def fetch_x_twitter_turkey_trends(limit: int = 8) -> list[dict]:
    """
    Scrapes live X (Twitter) Turkey trending topics & hashtags from trends24.in/turkey/.
    """
    results = []
    seen_keys = set()
    try:
        url = "https://trends24.in/turkey/"
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        html_str = urllib.request.urlopen(req, timeout=6).read().decode("utf-8", errors="ignore")
        soup = BeautifulSoup(html_str, "html.parser")
        raw_tags = [a.get_text(strip=True) for a in soup.select(".trend-card__list a")]

        rank = 1
        for raw_tag in raw_tags:
            if len(results) >= limit:
                break
            clean_kw = raw_tag.lstrip("#").strip()
            # Split CamelCase hashtags into natural Turkish words if longer than 16 chars without spaces
            if " " not in clean_kw and len(clean_kw) > 14:
                clean_kw = re.sub(r"([a-zğüşöçı])([A-ZĞÜŞİÖÇ])", r"\1 \2", clean_kw)

            key = clean_kw.lower()
            if key in seen_keys or len(clean_kw) < 3 or not is_acceptable_turkish_keyword(clean_kw):
                continue
            seen_keys.add(key)

            results.append(
                {
                    "keyword": clean_kw,
                    "source_platform": "x_twitter",
                    "geo_code": "TR",
                    "rank": rank,
                    "search_volume": 100_000,
                    "search_volume_display": "100B+",
                    "growth_rate": 850,
                    "is_active": True,
                    "trend_started_at": timezone.now(),
                    "related_queries": [clean_kw, raw_tag, f"{clean_kw} neden gündemde", f"{clean_kw} twitter"],
                    "trends_category_ids": [],
                    "thumbnail_url": "",
                    "source_news_items": [],
                }
            )
            rank += 1
    except Exception:
        pass
    return results
