import html
import json
import math
import re
import urllib.request
from django.utils import timezone
from news.models import NewsArticle, SiteSetting, TrendingTopic, turkish_slugify
from news.services.trends_scraper import (
    FALLBACK_IMAGES_BY_CATEGORY,
    ensure_default_categories,
    fetch_google_news_top_headlines,
    fetch_google_trends_trending_now,
    fetch_news_context_for_keyword,
    fetch_son_dakika_agencies_trends,
    fetch_x_twitter_turkey_trends,
    resolve_category_for_trend,
)
from news.services.turkish_guard import (
    ensure_turkish_text,
    has_non_latin_script,
    is_acceptable_turkish_keyword,
    is_strictly_turkish,
    strip_non_latin_fragments,
)
from news.services.turkish_speech import clean_editorial_turkish_headline


def turkish_lower(text: str) -> str:
    if not text:
        return ""
    return text.replace("İ", "i").replace("I", "ı").lower().replace("i\u0307", "i")


def capitalize_turkish(text: str) -> str:
    if not text:
        return ""
    words = text.split()
    result = []
    for w in words:
        if w.lower() in ["ösym", "kpss", "işkur", "tbmm", "meb", "afad", "gss", "ps5", "gta", "chp", "akp", "mhp", "dem"]:
            result.append(w.upper().replace("IŞKUR", "İŞKUR"))
        else:
            first = w[0]
            if first == "i":
                first_up = "İ"
            elif first == "ı":
                first_up = "I"
            else:
                first_up = first.upper()
            result.append(first_up + w[1:])
    return " ".join(result)


def clean_sentence(text: str) -> str:
    if not text:
        return ""
    text = html.unescape(text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def calculate_seo_score(
    focus_keyword: str,
    title: str,
    seo_title: str,
    seo_description: str,
    summary: str,
    content_html: str,
    faq_items: list,
    featured_image_url: str,
    tags: list,
) -> int:
    score = 45
    kw = turkish_lower(focus_keyword)
    if kw in turkish_lower(title):
        score += 12
    if kw in turkish_lower(seo_title):
        score += 8
    if kw in turkish_lower(seo_description):
        score += 8
    if kw in turkish_lower(summary):
        score += 7
    if "<h2" in content_html.lower():
        score += 6
    if len(content_html) > 1200:
        score += 5
    if faq_items and len(faq_items) >= 2:
        score += 5
    if featured_image_url:
        score += 4
    if tags and len(tags) >= 3:
        score += 3
    return min(score, 99)


def call_gemini_generator(api_key: str, prompt_payload: dict) -> dict | None:
    try:
        key = (api_key or "").strip()
        if not key or len(key) < 20:
            return None

        headers = {"Content-Type": "application/json", "x-goog-api-key": key}
        endpoints = [
            "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite:generateContent",
            "https://generativelanguage.googleapis.com/v1beta/models/gemini-flash-lite-latest:generateContent",
            "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash-lite:generateContent",
        ]
        if key.startswith("AQ."):
            endpoints.append(
                "https://aiplatform.googleapis.com/v1beta1/publishers/google/models/gemini-2.5-flash:generateContent"
            )

        system_prompt = (
            "Sen Türkiye'nin en deneyimli SEO haber editörü ve gazetecisisin. "
            "Verilen Google Trends Türkiye verilerini ve gerçek kaynak haber metinlerini kullanarak "
            "%100 özgün, akıcı, doğru, gazetecilik ilkelerine uygun ve Google Discover / Google Haberler SEO uyumlu "
            "kapsamlı bir Türkçe haber makalesi üret. Yanıtı SADECE geçerli bir JSON objesi olarak döndür. "
            "JSON şeması: {"
            '"title": "Çarpıcı ve SEO uyumlu Türkçe haber başlığı", '
            '"summary": "2-3 cümlelik güçlü haber spotu/özeti", '
            '"content_html": "<h2> alt başlıkları, <p> paragrafları, <ul><li> maddeleri ve <blockquote> içeren zengin HTML gövde", '
            '"key_points": ["Öne çıkan 1. madde", "Öne çıkan 2. madde", "Öne çıkan 3. madde"], '
            '"faq_items": [{"question": "Soru 1?", "answer": "Cevap 1"}, {"question": "Soru 2?", "answer": "Cevap 2"}], '
            '"seo_title": "60-65 karakterlik SEO meta başlığı", '
            '"seo_description": "150-160 karakterlik SEO meta açıklaması"'
            "}"
        )
        body = {
            "contents": [
                {
                    "role": "user",
                    "parts": [
                        {
                            "text": f"{system_prompt}\n\nVERİLER:\n{json.dumps(prompt_payload, ensure_ascii=False)}"
                        }
                    ],
                }
            ],
            "generationConfig": {
                "temperature": 0.4,
                "responseMimeType": "application/json",
            },
        }
        encoded_body = json.dumps(body).encode("utf-8")
        for url in endpoints:
            try:
                req = urllib.request.Request(url, data=encoded_body, headers=headers)
                resp = urllib.request.urlopen(req, timeout=25).read().decode("utf-8")
                data = json.loads(resp)
                parts = data["candidates"][0]["content"]["parts"]
                text_out = next(
                    (p["text"] for p in parts if isinstance(p, dict) and not p.get("thought") and p.get("text")),
                    parts[-1].get("text", ""),
                )
                parsed = json.loads(text_out)
                if isinstance(parsed, dict) and parsed.get("title") and parsed.get("content_html"):
                    return parsed
            except Exception:
                continue
        return None
    except Exception:
        return None


def call_openai_generator(api_key: str, prompt_payload: dict) -> dict | None:
    try:
        url = "https://api.openai.com/v1/chat/completions"
        system_prompt = (
            "Sen Türkiye'nin en deneyimli SEO haber editörü ve gazetecisisin. "
            "Verilen Google Trends Türkiye verilerini ve gerçek kaynak haber metinlerini kullanarak "
            "kapsamlı bir Türkçe haber makalesi üret ve SADECE JSON döndür: "
            '{"title", "summary", "content_html", "key_points", "faq_items", "seo_title", "seo_description"}'
        )
        body = {
            "model": "gpt-4o-mini",
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": json.dumps(prompt_payload, ensure_ascii=False)},
            ],
            "temperature": 0.4,
        }
        req = urllib.request.Request(
            url,
            data=json.dumps(body).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {api_key}",
            },
        )
        resp = urllib.request.urlopen(req, timeout=20).read().decode("utf-8")
        data = json.loads(resp)
        text_out = data["choices"][0]["message"]["content"]
        return json.loads(text_out)
    except Exception:
        return None


def build_smart_hybrid_turkish_article(topic: TrendingTopic, context: dict) -> dict:
    """
    Synthesizes real Turkish news headlines, descriptions, scraped paragraphs, and Google Trends
    search volume & related queries into a comprehensive, journalistic, SEO-optimized Turkish news article.
    Works 100% out-of-the-box without requiring any external paid API keys.
    """
    kw_display = capitalize_turkish(topic.keyword)
    news_items = context.get("news_items") or topic.source_news_items or []
    paragraphs = [clean_sentence(p) for p in context.get("scraped_paragraphs", []) if len(p) > 70]
    related = [q for q in (topic.related_queries or []) if q.lower() != topic.keyword.lower()]
    top_related = related[:8]
    cat_name = topic.category.name if topic.category else "Gündem"

    # 1. Construct a compelling, journalistic Turkish SEO Headline
    primary_news_title = ""
    if news_items:
        raw_t = clean_sentence(news_items[0].get("title", ""))
        # Strip trailing outlet name if present
        if " - " in raw_t:
            raw_t = raw_t.rsplit(" - ", 1)[0].strip()
        if " | " in raw_t:
            raw_t = raw_t.split(" | ")[0].strip()
        primary_news_title = raw_t

    if primary_news_title and len(primary_news_title) >= 22:
        # Use clean native Turkish agency headline directly — NEVER prepend garbled "<kw> Gündemde: "!
        title = clean_editorial_turkish_headline(primary_news_title)
    else:
        if top_related:
            rel_cap = capitalize_turkish(top_related[0])
            title = f"Son Dakika {kw_display}: {rel_cap} Hakkında Öne Çıkan Detaylar"
        else:
            title = f"Son Dakika {kw_display} Gelişmesi: İşte Merak Edilen Tüm Detaylar"

    title = clean_editorial_turkish_headline(title)[:300]

    # 2. Construct Lead / Spot Summary
    snippets = [
        clean_sentence(n.get("snippet", ""))
        for n in news_items
        if n.get("snippet") and len(clean_sentence(n.get("snippet", ""))) > 55
    ]

    if snippets:
        lead_core = snippets[0].rstrip(".")
        if lead_core.endswith("..."):
            lead_core = lead_core[:-3].strip()
        summary = (
            f"{lead_core}. Türkiye gündeminde kısa sürede {topic.search_volume_display} arama hacmine ve "
            f"%{topic.growth_rate} artış oranına ulaşan '{kw_display}' başlığıyla ilgili son dakika gelişmeleri ve "
            f"en çok merak edilen detayları derledik."
        )
    elif paragraphs:
        summary = (
            f"{paragraphs[0]} Google Trends Türkiye verilerine göre {topic.search_volume_display} arama hacmini aşan "
            f"{kw_display} gündemine dair tüm ayrıntılar haberimizde."
        )
    else:
        rel_preview = ", ".join([f"'{capitalize_turkish(r)}'" for r in top_related[:3]])
        rel_clause = f" Özellikle {rel_preview} sorgularıyla" if rel_preview else ""
        summary = (
            f"Türkiye'de günün en çok aranan konuları arasına giren {kw_display},{rel_clause} "
            f"Google Trends'te {topic.search_volume_display} arama barajını aşarak gündemin ilk sıralarına yerleşti. "
            f"İşte {kw_display} hakkında yaşanan son gelişmeler ve resmi detaylar."
        )

    # 3. Extract Key Points (Öne Çıkan Başlıklar)
    key_points = []
    for n in news_items[:4]:
        nt = clean_sentence(n.get("title", ""))
        ns = n.get("source", "Basın")
        if nt and len(nt) > 20:
            key_points.append(f"{nt} ({ns})")
    if not key_points:
        key_points.append(
            f"'{kw_display}' başlığı Google Trends Türkiye'de {topic.search_volume_display} arama hacmi ve +%{topic.growth_rate} ivmeyle zirveye yükseldi."
        )
        if top_related:
            key_points.append(
                f"Kullanıcılar en çok {', '.join(top_related[:4])} konularını araştırıyor."
            )
    if len(key_points) < 3:
        key_points.append(
            f"{cat_name} kategorisinde günün en yüksek etkileşim alan gelişmeleri arasında yer aldı."
        )

    # 4. Build Rich, Multi-Section HTML Body (content_html)
    html_parts = []

    # Introductory paragraph combining real news facts + trend intelligence
    intro_p = (
        f"<p><strong>{kw_display}</strong>, Türkiye'de son saatlerin en çok konuşulan ve araştırılan gündem maddelerinden biri haline geldi. "
        f"Google Trends anlık verilerine göre <strong>{topic.search_volume_display}</strong> üzerinde arama hacmine ulaşan ve "
        f"<strong>+%{topic.growth_rate}</strong> oranında yükseliş kaydeden konu, vatandaşlar ve sosyal medya kullanıcıları tarafından yakından takip ediliyor.</p>"
    )
    html_parts.append(intro_p)

    # Section 1: Real Scraped News Facts & Paragraphs
    h2_1 = f"{kw_display} Neden Gündemde? Son Dakika Gelişmeleri"
    html_parts.append(f"<h2>{h2_1}</h2>")

    if paragraphs:
        for p in paragraphs[:3]:
            html_parts.append(f"<p>{html.escape(p)}</p>")
    elif snippets:
        for s in snippets[:3]:
            clean_s = s.replace("...", ".")
            html_parts.append(f"<p>{html.escape(clean_s)}</p>")
    else:
        html_parts.append(
            f"<p>Kamuoyunda geniş yankı uyandıran <strong>{kw_display}</strong> gelişmesi, ulusal basında ve dijital platformlarda "
            f"en çok okunan haberler arasında yer aldı. Konuyla ilgili yapılan açıklamalar ve yeni detaylar geldikçe gündemdeki hareketlilik devam ediyor.</p>"
        )

    # Editorial Blockquote highlight from primary news source
    if news_items:
        top_n = news_items[0]
        quote_text = clean_sentence(top_n.get("snippet") or top_n.get("title"))
        quote_src = top_n.get("source", "Haber Merkezi")
        if quote_text:
            html_parts.append(
                f'<blockquote>"{html.escape(quote_text)}" <cite>— {html.escape(quote_src)} Gündem Raporu</cite></blockquote>'
            )

    # Section 2: Detailed Coverage & Multi-Source Synthesis
    second_sub = (
        f"{capitalize_turkish(top_related[0])} ve Merak Edilen Ayrıntılar"
        if top_related
        else f"{kw_display} Hakkında Öne Çıkan Detaylar"
    )
    html_parts.append(f"<h2>{html.escape(second_sub)}</h2>")

    if len(paragraphs) > 3:
        for p in paragraphs[3:6]:
            html_parts.append(f"<p>{html.escape(p)}</p>")
    elif len(news_items) > 1:
        synth_lines = []
        for ni in news_items[1:5]:
            t_txt = clean_sentence(ni.get("title", ""))
            s_txt = clean_sentence(ni.get("snippet", ""))
            src_txt = ni.get("source", "Basın")
            if s_txt and len(s_txt) > 40:
                synth_lines.append(f"<strong>{html.escape(src_txt)}</strong> tarafından aktarılan bilgilere göre; {html.escape(s_txt)}")
            elif t_txt:
                synth_lines.append(f"<strong>{html.escape(src_txt)}</strong> kaynaklarında <em>\"{html.escape(t_txt)}\"</em> başlığıyla gelişmenin ayrıntılarına dikkat çekildi.")
        for sl in synth_lines:
            html_parts.append(f"<p>{sl}</p>")

    # Section 3: Google Trends Search Breakdown & Related Queries for High SEO Value
    if top_related:
        html_parts.append(f"<h2>Google Trends Verileri: {kw_display} İle İlgili En Çok Ne종 Aranıyor?</h2>".replace("Ne종", "Ne"))
        html_parts.append(
            f"<p>Arama motoru trend analizlerine göre Türkiye genelinde <strong>{kw_display}</strong> anahtar kelimesiyle bağlantılı olarak "
            f"kullanıcıların en yoğun ilgi gösterdiği alt başlıklar ve sorgular şunlar oldu:</p>"
        )
        list_items = "".join(
            [
                f"<li><strong>{html.escape(capitalize_turkish(rq))}</strong> — Gündemdeki son gelişmeler ve güncel sorgulamalar.</li>"
                for rq in top_related[:6]
            ]
        )
        html_parts.append(f"<ul>{list_items}</ul>")

    if len(paragraphs) > 6:
        for p in paragraphs[6:8]:
            html_parts.append(f"<p>{html.escape(p)}</p>")

    content_html = "\n".join(html_parts)

    # 5. Build Structured FAQ Items (Sıkça Sorulan Sorular) for Google FAQPage Schema
    faq_items = [
        {
            "question": f"{kw_display} neden gündemde ve son gelişmeler neler?",
            "answer": (
                snippets[0]
                if snippets
                else (
                    paragraphs[0]
                    if paragraphs
                    else f"{kw_display}, son dakika gelişmeleri ve kamuoyuna yansıyan açıklamaların ardından Türkiye'de {topic.search_volume_display} arama hacmiyle gündemin üst sıralarına yerleşti."
                )
            ),
        }
    ]

    if top_related:
        q2_topic = capitalize_turkish(top_related[0])
        faq_items.append(
            {
                "question": f"{q2_topic} konusunda yeni bir açıklama var mı?",
                "answer": (
                    paragraphs[1]
                    if len(paragraphs) > 1
                    else (
                        snippets[1]
                        if len(snippets) > 1
                        else f"{q2_topic} başlığı, {kw_display} gündemi kapsamında vatandaşların en çok araştırdığı konular arasında yer alıyor. Resmi duyurular ve güncel bilgiler haberimizde anlık olarak güncellenmektedir."
                    )
                ),
            }
        )

    faq_items.append(
        {
            "question": f"{kw_display} Google Trends'te ne kadar arandı?",
            "answer": (
                f"Google Trends Türkiye 'Şu Anda Trend Olanlar' verilerine göre {kw_display} başlığı "
                f"{topic.search_volume_display} arama hacmine ulaşmış ve %{topic.growth_rate} oranında artış göstermiştir."
            ),
        }
    )

    # 6. SEO Meta Title & Meta Description
    seo_title = f"{title[:180]} | Son Dakika {kw_display} Haberleri"[:240]
    seo_description = summary[:320]

    return {
        "title": title,
        "summary": summary,
        "content_html": content_html,
        "key_points": key_points[:5],
        "faq_items": faq_items[:4],
        "seo_title": seo_title,
        "seo_description": seo_description,
        "engine_used": "Smart Hybrid SEO Engine",
    }


def generate_or_update_article_for_topic(topic: TrendingTopic, force_regenerate: bool = False) -> NewsArticle:
    """
    Takes a TrendingTopic, fetches live Turkish news articles & images for it,
    and generates or updates its SEO-optimized NewsArticle.
    """
    existing = getattr(topic, "article", None)
    if existing and not force_regenerate:
        return existing

    # Strict 100% Turkish Gate: never generate articles for non-Latin foreign keywords (Russian/Arabic/Hebrew/etc.)
    if not is_acceptable_turkish_keyword(topic.keyword):
        raise ValueError(f"Türkçe olmayan anahtar kelime atlandı: {topic.keyword}")

    settings_obj = SiteSetting.get_solo()
    context = fetch_news_context_for_keyword(
        topic.keyword,
        topic.related_queries,
        geo_code=topic.geo_code or "TR",
    )

    # Prepend any official agency / Google News items already attached to the topic — ALWAYS enforce pure Turkish!
    if topic.source_news_items:
        existing_urls = {n.get("url") for n in context["news_items"]}
        pre_items = []
        for n in topic.source_news_items:
            if n.get("url") in existing_urls:
                continue
            tr_title = ensure_turkish_text(n.get("title", ""))
            tr_snippet = ensure_turkish_text(n.get("snippet", "")) if n.get("snippet") else ""
            if tr_title and is_strictly_turkish(tr_title):
                cleaned_item = dict(n)
                cleaned_item["title"] = tr_title
                cleaned_item["snippet"] = tr_snippet if is_strictly_turkish(tr_snippet) else ""
                cleaned_item["source"] = strip_non_latin_fragments(n.get("source", "")) or "Haber Merkezi"
                pre_items.append(cleaned_item)
        context["news_items"] = pre_items + context["news_items"]
        if not context["best_image"]:
            for n in topic.source_news_items:
                if n.get("image"):
                    context["best_image"] = n["image"]
                    context["best_image_source"] = strip_non_latin_fragments(n.get("source", "")) or "Haber Ajansı"
                    break

    # Final safety pass on context items & paragraphs to guarantee zero Russian/Hebrew/German/English leaks
    safe_news = []
    for n in context.get("news_items", []):
        nt = ensure_turkish_text(n.get("title", ""))
        ns = ensure_turkish_text(n.get("snippet", "")) if n.get("snippet") else ""
        if nt and is_strictly_turkish(nt):
            item_copy = dict(n)
            item_copy["title"] = nt
            item_copy["snippet"] = ns if is_strictly_turkish(ns) else ""
            item_copy["source"] = strip_non_latin_fragments(n.get("source", "")) or "Haber Merkezi"
            safe_news.append(item_copy)
    context["news_items"] = safe_news
    context["scraped_paragraphs"] = [
        p_tr for p in context.get("scraped_paragraphs", [])
        for p_tr in [ensure_turkish_text(p)]
        if len(p_tr) >= 65 and is_strictly_turkish(p_tr)
    ]

    # Save enriched source news items & thumbnail on the TrendingTopic
    if context["news_items"]:
        topic.source_news_items = context["news_items"]
    if context["best_image"] and not topic.thumbnail_url:
        topic.thumbnail_url = context["best_image"]

    prompt_payload = {
        "trend_keyword": topic.keyword,
        "search_volume": topic.search_volume_display,
        "growth_rate_percent": topic.growth_rate,
        "related_queries": (topic.related_queries or [])[:15],
        "source_news_headlines_and_snippets": context["news_items"][:6],
        "source_article_paragraphs": context["scraped_paragraphs"][:6],
    }

    generated = None
    engine_label = "Smart Hybrid SEO Engine"

    if settings_obj.ai_provider == "gemini" and settings_obj.gemini_api_key.strip():
        generated = call_gemini_generator(settings_obj.gemini_api_key.strip(), prompt_payload)
        if generated:
            engine_label = "Google Gemini 2.0 Flash AI"

    elif settings_obj.ai_provider == "openai" and settings_obj.openai_api_key.strip():
        generated = call_openai_generator(settings_obj.openai_api_key.strip(), prompt_payload)
        if generated:
            engine_label = "OpenAI GPT-4o AI"

    if not generated or not generated.get("title") or not generated.get("content_html"):
        generated = build_smart_hybrid_turkish_article(topic, context)
        engine_label = generated.get("engine_used", "Smart Hybrid SEO Engine")

    # Final 100% Pure Turkish Guard on generated title, summary, key points, FAQ, and HTML body
    generated["title"] = ensure_turkish_text(generated.get("title", "")) or f"{capitalize_turkish(topic.keyword)} Son Dakika Gelişmeleri"
    generated["summary"] = ensure_turkish_text(generated.get("summary", "")) or generated["title"]
    generated["seo_title"] = ensure_turkish_text(generated.get("seo_title") or generated["title"])
    generated["seo_description"] = ensure_turkish_text(generated.get("seo_description") or generated["summary"])
    generated["key_points"] = [
        kp_tr for kp in (generated.get("key_points") or [])
        for kp_tr in [ensure_turkish_text(str(kp))]
        if kp_tr and is_strictly_turkish(kp_tr)
    ]
    cleaned_faqs = []
    for fq in (generated.get("faq_items") or []):
        q_tr = ensure_turkish_text(str(fq.get("question", "")))
        a_tr = ensure_turkish_text(str(fq.get("answer", "")))
        if q_tr and a_tr:
            cleaned_faqs.append({"question": q_tr, "answer": a_tr})
    generated["faq_items"] = cleaned_faqs
    generated["content_html"] = strip_non_latin_fragments(generated.get("content_html", ""))

    # Apply Automated SEO Internal Linking across the article body
    if settings_obj.auto_internal_linking:
        try:
            from news.services.internal_linker import apply_seo_internal_links
            generated["content_html"] = apply_seo_internal_links(
                generated["content_html"],
                topic.keyword,
                topic.category,
            )
        except Exception:
            pass

    # Select best high-resolution image with guaranteed category fallback
    cat_slug = topic.category.slug if topic.category else "gundem"
    featured_image = (
        context.get("best_image")
        or topic.thumbnail_url
        or FALLBACK_IMAGES_BY_CATEGORY.get(cat_slug, FALLBACK_IMAGES_BY_CATEGORY["gundem"])
    )
    image_source = context.get("best_image_source") or "Gündem Haber Ajansı"

    # Prepare tags from keyword + top related queries
    raw_tags = [topic.keyword] + [q for q in (topic.related_queries or [])[:10] if q.lower() != topic.keyword.lower()]
    tags = list(dict.fromkeys(raw_tags))[:10]

    # Prepare source references
    source_refs = [
        {
            "name": n.get("source", "Haber Kaynağı"),
            "title": n.get("title", ""),
            "url": n.get("url", ""),
        }
        for n in (context["news_items"] or topic.source_news_items or [])[:5]
        if n.get("title")
    ]

    word_count = len(re.sub(r"<[^>]+>", " ", generated["content_html"]).split())
    reading_time = max(2, math.ceil(word_count / 160))

    seo_score = calculate_seo_score(
        focus_keyword=topic.keyword,
        title=generated["title"],
        seo_title=generated.get("seo_title", generated["title"]),
        seo_description=generated.get("seo_description", generated["summary"]),
        summary=generated["summary"],
        content_html=generated["content_html"],
        faq_items=generated.get("faq_items", []),
        featured_image_url=featured_image,
        tags=tags,
    )

    is_breaking = topic.rank <= 5 or topic.growth_rate >= 700 or topic.search_volume >= 100_000
    is_featured = topic.rank <= 8 or topic.search_volume >= 50_000

    article_defaults = {
        "category": topic.category,
        "title": generated["title"][:315],
        "summary": generated["summary"],
        "content_html": generated["content_html"],
        "key_points": generated.get("key_points", []),
        "faq_items": generated.get("faq_items", []),
        "source_references": source_refs,
        "featured_image_url": featured_image,
        "image_alt": f"{capitalize_turkish(topic.keyword)} - {generated['title'][:120]}",
        "image_source": image_source,
        "focus_keyword": topic.keyword,
        "seo_title": (generated.get("seo_title") or generated["title"])[:245],
        "seo_description": (generated.get("seo_description") or generated["summary"])[:345],
        "tags": tags,
        "seo_score": seo_score,
        "generation_engine": engine_label,
        "reading_time": reading_time,
        "is_breaking": is_breaking,
        "is_featured": is_featured,
        "is_published": True,
    }

    if existing:
        for k, v in article_defaults.items():
            setattr(existing, k, v)
        existing.save()
        article = existing
    else:
        article = NewsArticle.objects.create(
            trending_topic=topic,
            **article_defaults,
        )

    topic.status = "generated"
    topic.save()

    # 0) Calculate & store YouTube Shorts Viral Potential Score (0-100)
    try:
        from news.services.viral_selector import update_article_viral_score
        update_article_viral_score(article)
    except Exception:
        pass

    # Post-Generation Pipeline:
    # 1) Branded News Card / Watermark Image Generator
    if settings_obj.auto_generate_watermark:
        try:
            from news.services.image_watermark import generate_branded_news_card
            generate_branded_news_card(article, brand_text=settings_obj.watermark_brand_text or settings_obj.site_name)
        except Exception:
            pass

    # 2) Instant Search Engine Indexing (Google Indexing API + IndexNow)
    if settings_obj.auto_index_on_publish:
        try:
            from news.services.google_indexer import notify_search_engines_for_article
            notify_search_engines_for_article(article)
        except Exception:
            pass

    # 3) Social Media Auto-Publisher (Telegram, Instagram & Twitter/X)
    if settings_obj.auto_publish_social:
        try:
            from news.services.social_publisher import auto_publish_article_to_social
            auto_publish_article_to_social(article)
        except Exception:
            pass

    # 4) Automated YouTube Shorts (9:16 1080x1920 MP4 Video) Generator & YouTube Channel Auto-Uploader
    # When Smart Viral Selector is ON (default), we do NOT blindly upload every article!
    # Instead, pick_and_upload_best_viral_short() selects ONLY the #1 highest-scoring viral story at paced intervals.
    if settings_obj.auto_generate_youtube_short and is_strictly_turkish(article.title):
        if not settings_obj.youtube_smart_viral_selector:
            try:
                from news.services.youtube_shorts import generate_youtube_short_video
                generate_youtube_short_video(article, force=True)
                if settings_obj.auto_upload_youtube_short and settings_obj.youtube_refresh_token.strip():
                    from news.services.youtube_uploader import upload_short_to_youtube
                    upload_short_to_youtube(article)
            except Exception:
                pass

    return article


def sync_google_trends_and_generate_news(
    generate_articles: bool = True,
    max_articles: int | None = None,
    trigger_type: str = "manual",
    geo_filter: str | None = None,
    source_filter: str | None = None,
) -> dict:
    """
    Full Multi-Source & Multi-Country Viral News Pipeline:
    1) Google Trends (TR, US, DE, GB, AZ)
    2) Son Dakika Official Turkish Agencies RSS (TRT Haber, NTV, CNN Türk, AA, Habertürk)
    3) Google News Türkiye Top Stories ('Manşetler')
    4) X (Twitter) Türkiye Live Trending Topics
    """
    from news.models import SyncLog
    from news.services.process_lock import cross_process_lock

    with cross_process_lock("autopilot_sync") as sync_acquired:
        if not sync_acquired:
            return {
                "trends_fetched": 0,
                "articles_created": 0,
                "skipped": True,
                "detail": "Senkronizasyon başka bir işlemde devam ediyor.",
            }
        return _sync_google_trends_and_generate_news_locked(
            generate_articles=generate_articles,
            max_articles=max_articles,
            trigger_type=trigger_type,
            geo_filter=geo_filter,
            source_filter=source_filter,
        )


def _sync_google_trends_and_generate_news_locked(
    generate_articles: bool = True,
    max_articles: int | None = None,
    trigger_type: str = "manual",
    geo_filter: str | None = None,
    source_filter: str | None = None,
) -> dict:
    from news.models import SyncLog

    log = SyncLog.objects.create(trigger_type=trigger_type, status="running")
    settings_obj = SiteSetting.get_solo()
    categories_by_slug = ensure_default_categories()

    if max_articles is None:
        max_articles = settings_obj.max_articles_per_sync

    trends_saved = []

    # SOURCE 1: Google Trends (Multi-Country)
    if not source_filter or source_filter in ("all", "google_trends"):
        if geo_filter and geo_filter in ("TR", "US", "DE", "GB", "AZ"):
            geos = [geo_filter]
        else:
            raw_geos = [g.strip().upper() for g in (settings_obj.enabled_geos or "TR").split(",") if g.strip()]
            geos = [g for g in raw_geos if g in ("TR", "US", "DE", "GB", "AZ")] or ["TR"]

        for geo in geos:
            per_geo_limit = 22 if geo == "TR" else 6
            raw_trends = fetch_google_trends_trending_now(geo=geo, limit=per_geo_limit)
            if not raw_trends:
                continue

            TrendingTopic.objects.filter(geo_code=geo, source_platform="google_trends").update(is_active=False, rank=999)

            for item in raw_trends:
                kw = item["keyword"]
                if not is_acceptable_turkish_keyword(kw):
                    continue
                cat = resolve_category_for_trend(
                    kw,
                    item.get("related_queries", []),
                    item.get("trends_category_ids", []),
                    categories_by_slug,
                    geo_code=geo,
                )
                topic, _ = TrendingTopic.objects.update_or_create(
                    keyword=kw,
                    defaults={
                        "slug": turkish_slugify(kw),
                        "source_platform": "google_trends",
                        "geo_code": geo,
                        "rank": item["rank"],
                        "search_volume": item["search_volume"],
                        "search_volume_display": item["search_volume_display"],
                        "growth_rate": item["growth_rate"],
                        "is_active": True,
                        "trend_started_at": item["trend_started_at"],
                        "related_queries": item["related_queries"],
                        "trends_category_ids": item["trends_category_ids"],
                        "category": cat,
                    },
                )
                if item.get("thumbnail_url") and not topic.thumbnail_url:
                    topic.thumbnail_url = item["thumbnail_url"]
                if item.get("source_news_items") and not topic.source_news_items:
                    topic.source_news_items = item["source_news_items"]
                topic.save()
                trends_saved.append(topic)

    # SOURCE 2: Son Dakika Official Turkish News Agencies (TRT Haber, NTV, CNN Türk, AA, Habertürk)
    if (not source_filter or source_filter in ("all", "son_dakika")) and not geo_filter:
        if settings_obj.enable_son_dakika_rss or source_filter == "son_dakika":
            agency_items = fetch_son_dakika_agencies_trends(limit_per_agency=2)
            if agency_items:
                TrendingTopic.objects.filter(source_platform="son_dakika").update(is_active=False, rank=999)
                for item in agency_items:
                    kw = item["keyword"]
                    cat = resolve_category_for_trend(kw, item.get("related_queries", []), [], categories_by_slug, geo_code="TR")
                    topic, _ = TrendingTopic.objects.update_or_create(
                        keyword=kw,
                        defaults={
                            "slug": turkish_slugify(kw),
                            "source_platform": "son_dakika",
                            "geo_code": "TR",
                            "rank": item["rank"],
                            "search_volume": item["search_volume"],
                            "search_volume_display": item["search_volume_display"],
                            "growth_rate": item["growth_rate"],
                            "is_active": True,
                            "trend_started_at": item["trend_started_at"],
                            "related_queries": item["related_queries"],
                            "category": cat,
                            "thumbnail_url": item.get("thumbnail_url", ""),
                            "source_news_items": item.get("source_news_items", []),
                        },
                    )
                    trends_saved.append(topic)

    # SOURCE 3: Google News Türkiye Top Stories ('Manşetler')
    if (not source_filter or source_filter in ("all", "google_news")) and not geo_filter:
        if settings_obj.enable_google_news_top or source_filter == "google_news":
            gn_items = fetch_google_news_top_headlines(limit=6)
            if gn_items:
                TrendingTopic.objects.filter(source_platform="google_news").update(is_active=False, rank=999)
                for item in gn_items:
                    kw = item["keyword"]
                    cat = resolve_category_for_trend(kw, item.get("related_queries", []), [], categories_by_slug, geo_code="TR")
                    topic, _ = TrendingTopic.objects.update_or_create(
                        keyword=kw,
                        defaults={
                            "slug": turkish_slugify(kw),
                            "source_platform": "google_news",
                            "geo_code": "TR",
                            "rank": item["rank"],
                            "search_volume": item["search_volume"],
                            "search_volume_display": item["search_volume_display"],
                            "growth_rate": item["growth_rate"],
                            "is_active": True,
                            "trend_started_at": item["trend_started_at"],
                            "related_queries": item["related_queries"],
                            "category": cat,
                            "source_news_items": item.get("source_news_items", []),
                        },
                    )
                    trends_saved.append(topic)

    # SOURCE 4: X (Twitter) Türkiye Live Trending Topics
    if (not source_filter or source_filter in ("all", "x_twitter")) and not geo_filter:
        if settings_obj.enable_x_twitter_trends or source_filter == "x_twitter":
            x_items = fetch_x_twitter_turkey_trends(limit=8)
            if x_items:
                TrendingTopic.objects.filter(source_platform="x_twitter").update(is_active=False, rank=999)
                for item in x_items:
                    kw = item["keyword"]
                    cat = resolve_category_for_trend(kw, item.get("related_queries", []), [], categories_by_slug, geo_code="TR")
                    topic, _ = TrendingTopic.objects.update_or_create(
                        keyword=kw,
                        defaults={
                            "slug": turkish_slugify(kw),
                            "source_platform": "x_twitter",
                            "geo_code": "TR",
                            "rank": item["rank"],
                            "search_volume": item["search_volume"],
                            "search_volume_display": item["search_volume_display"],
                            "growth_rate": item["growth_rate"],
                            "is_active": True,
                            "trend_started_at": item["trend_started_at"],
                            "related_queries": item["related_queries"],
                            "category": cat,
                        },
                    )
                    trends_saved.append(topic)

    articles_created = 0
    if generate_articles:
        # Prioritize Turkey (TR) trends first by rank (1..N), then international trends
        tr_pending = [
            t for t in trends_saved
            if t.geo_code == "TR" and (not hasattr(t, "article") or t.article is None)
        ]
        other_pending = [
            t for t in trends_saved
            if t.geo_code != "TR" and (not hasattr(t, "article") or t.article is None)
        ]
        pending_topics = (tr_pending + other_pending)[:max_articles]

        # Generate in reverse order so Rank #1 gets the newest published_at timestamp!
        for topic in reversed(pending_topics):
            try:
                generate_or_update_article_for_topic(topic, force_regenerate=False)
                articles_created += 1
            except Exception:
                continue

    now = timezone.now()
    settings_obj.last_sync_at = now
    settings_obj.save(update_fields=["last_sync_at"])

    # Smart Viral YouTube Shorts Selector: if daily quota & pacing slot allow, upload ONLY the #1 most viral story!
    viral_upload_note = ""
    if (
        generate_articles
        and settings_obj.youtube_smart_viral_selector
        and settings_obj.auto_upload_youtube_short
        and settings_obj.youtube_refresh_token.strip()
    ):
        try:
            from news.services.viral_selector import pick_and_upload_best_viral_short
            v_res = pick_and_upload_best_viral_short(force_now=False)
            if v_res.get("ok"):
                viral_upload_note = f" | YouTube Viral Short: {v_res.get('article_title', '')[:45]} ({v_res.get('viral_score')}/100)"
        except Exception:
            pass

    log.completed_at = now
    log.trends_fetched = len(trends_saved)
    log.articles_created = articles_created
    log.status = "success"
    log.details = (
        f"Google Trends Türkiye'den {len(trends_saved)} anlık trend çekildi ve "
        f"{articles_created} yeni SEO uyumlu haber makalesi üretildi.{viral_upload_note}"
    )
    log.save()

    return {
        "trends_fetched": len(trends_saved),
        "articles_created": articles_created,
        "log_id": log.id,
    }
