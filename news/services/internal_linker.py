import re
from news.models import NewsArticle
from news.services.turkish_guard import is_acceptable_turkish_keyword, is_strictly_turkish


def apply_seo_internal_links(article_html: str, current_focus_keyword: str, current_category=None) -> str:
    """
    Automatically injects internal SEO links (<a href="/haber/...">) for other published
    trending keywords found inside the article paragraphs, plus a contextual 'İlgili Haber'
    recommendation box to boost crawl depth and pages-per-session.
    """
    if not article_html:
        return article_html

    raw_candidates = list(
        NewsArticle.objects.filter(is_published=True)
        .exclude(focus_keyword__iexact=current_focus_keyword)
        .values("title", "slug", "focus_keyword", "category_id")[:80]
    )
    candidates = [
        c for c in raw_candidates
        if is_strictly_turkish(c["title"] or "") and is_acceptable_turkish_keyword(c["focus_keyword"] or "")
    ]
    if not candidates:
        return article_html

    # Sort candidates by keyword length descending so longer specific phrases match first
    candidates.sort(key=lambda x: len(x["focus_keyword"] or ""), reverse=True)

    linked_count = 0
    max_links = 4
    linked_slugs = set()

    # Split HTML into paragraphs and other tags so we only replace inside <p>...</p>
    parts = re.split(r"(<p>.*?</p>)", article_html, flags=re.DOTALL)

    for idx, part in enumerate(parts):
        if linked_count >= max_links:
            break
        if not (part.startswith("<p>") and part.endswith("</p>")):
            continue
        # Skip if paragraph already contains an anchor tag
        if "<a " in part:
            continue

        for cand in candidates:
            if linked_count >= max_links:
                break
            kw = (cand["focus_keyword"] or "").strip()
            if len(kw) < 4 or cand["slug"] in linked_slugs:
                continue

            pattern = re.compile(rf"\b({re.escape(kw)})\b", flags=re.IGNORECASE)
            if pattern.search(part):
                url = f"/haber/{cand['slug']}/"
                safe_title = cand["title"].replace('"', "&quot;")
                replacement = (
                    f'<a href="{url}" title="{safe_title}" '
                    f'class="text-rose-600 font-bold underline decoration-rose-300 hover:text-rose-700">'
                    r"\1</a>"
                )
                parts[idx], n_subs = pattern.subn(replacement, part, count=1)
                if n_subs > 0:
                    linked_count += 1
                    linked_slugs.add(cand["slug"])
                    part = parts[idx]

    updated_html = "".join(parts)

    # Also append an inline "Okuma Önerisi" box after the 2nd paragraph if not already present
    if "internal-read-more-box" not in updated_html and candidates:
        # Pick a related article in the same category if possible
        rec = None
        if current_category:
            for c in candidates:
                if c["category_id"] == current_category.id:
                    rec = c
                    break
        if not rec:
            rec = candidates[0]

        rec_url = f"/haber/{rec['slug']}/"
        rec_box = (
            f'<div class="internal-read-more-box my-6 p-4 rounded-xl bg-rose-50/80 border-l-4 border-rose-600 flex items-center justify-between gap-3">'
            f'<div>'
            f'<span class="text-[11px] font-extrabold uppercase text-rose-600 block">🔥 GÜNDEMDEKİ DİĞER ÖNEMLİ HABER</span>'
            f'<a href="{rec_url}" class="text-sm font-extrabold text-slate-900 hover:text-rose-600 transition">{rec["title"]}</a>'
            f'</div>'
            f'<a href="{rec_url}" class="shrink-0 bg-rose-600 text-white text-xs font-bold px-3 py-1.5 rounded-lg hover:bg-rose-500 transition">Haberi Oku →</a>'
            f'</div>'
        )
        # Insert before the second <h2> if present
        h2_positions = [m.start() for m in re.finditer(r"<h2>", updated_html)]
        if len(h2_positions) >= 2:
            pos = h2_positions[1]
            updated_html = updated_html[:pos] + rec_box + "\n" + updated_html[pos:]
        else:
            updated_html = updated_html + "\n" + rec_box

    return updated_html
