import json
import re
import urllib.parse
import urllib.request

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

# Any non-Latin script ranges: Cyrillic, Hebrew, Arabic/Persian, Greek, Armenian, Georgian, CJK, Kana, Hangul, Indic, Thai
NON_LATIN_SCRIPT_RE = re.compile(
    r"[\u0370-\u03FF\u0400-\u052F\u0530-\u058F\u0590-\u05FF\u0600-\u06FF"
    r"\u0750-\u077F\u08A0-\u08FF\u0900-\u0E7F\u10A0-\u10FF"
    r"\u3000-\u30FF\u3400-\u9FFF\uAC00-\uD7AF\uFB50-\uFDFF\uFE70-\uFEFF]"
)

# Parenthetical blocks containing any non-Latin script (e.g., "(קצבת שאירים)" or "(Пособие)")
PAREN_NON_LATIN_RE = re.compile(
    r"\s*[\(\[\{][^\)\]\}]*"
    r"[\u0370-\u03FF\u0400-\u052F\u0530-\u058F\u0590-\u05FF\u0600-\u06FF"
    r"\u0750-\u077F\u08A0-\u08FF\u0900-\u0E7F\u10A0-\u10FF"
    r"\u3000-\u30FF\u3400-\u9FFF\uAC00-\uD7AF][^\)\]\}]*[\)\]\}]"
)

TURKISH_UNIQUE_CHARS = set("ğĞşŞıİ")
TURKISH_SPECIAL_CHARS = set("ğĞşŞıİçÇöÖüÜ")


def _tr_lower(text: str) -> str:
    return text.replace("İ", "i").replace("I", "ı").lower().replace("i\u0307", "i")


TURKISH_STOPWORDS = {
    "ve", "ile", "için", "bir", "bu", "ne", "mi", "mı", "mu", "mü",
    "son", "dakika", "olan", "göre", "kadar", "nasıl", "kimdir", "nedir",
    "hakkında", "açıklama", "açıklandı", "açıklaması", "gelişme", "gelişmeler", "gündem",
    "gündemde", "türkiye", "yeni", "oldu", "olacak", "yapıldı", "edildi", "edilecek",
    "tarihi", "saat", "kaçta", "nerede", "hangi", "olarak", "daha", "çok",
    "tüm", "önce", "sonra", "karşı", "arasında", "üzere", "gibi", "ancak",
    "fakat", "ama", "veya", "haber", "haberi", "haberleri", "detaylar",
    "detayları", "merak", "edilen", "işte", "sonrası", "öncesi", "büyük",
    "ilk", "ikinci", "üçüncü", "devam", "ediyor", "verildi", "verdi", "alındı",
    "başladı", "bitti", "kazandı", "kaybetti", "çıkacak", "gelecek", "bildirdi",
    "duyurdu", "duyuruldu", "fiyatı", "fiyatları", "oranı", "oranları", "puan",
    "durumu", "maçı", "maç", "lig", "hafta", "gün", "ay", "yıl", "bugün", "yarın", "dün",
    "aralık", "kasım", "ocak", "şubat", "mart", "nisan", "mayıs", "haziran",
    "temmuz", "ağustos", "eylül", "ekim", "istanbul", "ankara", "izmir",
    "bakanı", "bakanlığı", "başkanı", "kararı", "karar", "soruşturma", "gözaltı",
    "operasyon", "deprem", "hava", "tatil", "okullar", "emekli", "maaş", "zam",
    "kira", "enflasyon", "dolar", "altın", "borsa", "kişi", "kişilik", "yaralı",
    "hayatını", "dikkat", "çekti", "tepki", "konuştu", "sonuçları", "sonuç",
    "loto", "sayısal", "çekiliş", "vali", "belediye", "polis", "jandarma",
    "mahkeme", "savcılık", "ceza", "trafik", "kaza", "yangın", "fırtına",
    "tahliye", "kurtarma", "mesaj", "başvuru", "sınav", "ekonomi", "piyasa",
    "faiz", "bankası", "tüik", "tbmm", "meclis", "cumhurbaşkanı", "erdoğan",
    "galatasaray", "fenerbahçe", "beşiktaş", "trabzonspor", "süper", "transfer",
    "derbi", "dizi", "bölüm", "fragman", "izle", "eleme", "adayı", "dünya",
    "avrupa", "filistin", "israil", "ukrayna", "rusya", "abd", "çin",
}

FOREIGN_LATIN_STOPWORDS = {
    # English
    "the", "and", "with", "from", "that", "this", "have", "has", "had",
    "were", "was", "are", "will", "would", "could", "should", "about",
    "after", "before", "into", "over", "under", "between", "through",
    "against", "during", "what", "when", "where", "which", "whose",
    "their", "they", "them", "your", "our", "his", "her", "its", "not",
    "but", "for", "you", "all", "can", "out", "who", "how", "why",
    "new", "news", "breaking", "update", "updates", "report", "reports",
    "says", "said", "according", "officials", "police", "people", "years",
    "today", "yesterday", "tomorrow", "week", "month", "year", "game",
    "match", "watch", "live", "score", "scores", "highlights", "compared",
    "past", "games", "know", "here", "there", "more", "most", "some",
    "predictions", "affluent", "shoppers", "embracing", "goodbye", "hello",
    # German (excluding 'den' which collides with Turkish '-den' suffix!)
    "der", "die", "das", "und", "mit", "für", "auf", "ein", "eine",
    "einen", "einem", "einer", "nicht", "von", "vom", "zum", "zur",
    "ist", "sind", "war", "waren", "wird", "werden", "hat", "haben",
    "bei", "nach", "über", "unter", "aus", "dem", "sich",
    "auch", "noch", "nur", "wie", "aber", "oder", "wenn", "weil",
    "durch", "gegen", "ohne", "wieder", "heute", "morgen", "gestern",
    "großen", "informiert", "kundinnen", "kunden", "trauer", "dienstleister",
    "cyberangriff", "fußballspieler", "freizeitlöwe", "tickets", "termine",
    "nachrichten", "aktuell", "deutschland", "münchen", "berlin", "hamburg",
    # French / Spanish / Italian
    "les", "pour", "dans", "avec", "sur", "est", "sont", "une",
    "los", "las", "para", "por", "con", "del", "una", "pero", "ante",
    "confirmada", "alineación", "gli", "della", "delle", "degli", "nella",
    "sono", "alla", "anche",
}

# German/Dutch/Nordic uniquely non-Turkish letters
FOREIGN_LATIN_CHARS = set("ßäÄëËïÏæÆøØåÅñÑáÁéÉíÍóÓúÚàÀèÈìÌòÒùÙêÊîÎôÔûÛ")


def has_non_latin_script(text: str) -> bool:
    if not text:
        return False
    return bool(NON_LATIN_SCRIPT_RE.search(text))


def strip_non_latin_fragments(text: str) -> str:
    """
    Cleanly removes any parenthetical foreign-script insertions (e.g. Hebrew/Russian/Arabic)
    and any stray non-Latin characters without breaking Turkish punctuation.
    """
    if not text:
        return ""
    cleaned = PAREN_NON_LATIN_RE.sub("", text)
    cleaned = NON_LATIN_SCRIPT_RE.sub("", cleaned)
    cleaned = re.sub(r"\(\s*[,;:\-/]*\s*\)", "", cleaned)
    cleaned = re.sub(r"\[\s*[,;:\-/]*\s*\]", "", cleaned)
    cleaned = re.sub(r"\s+([,.;:!?])", r"\1", cleaned)
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
    return cleaned


def is_strictly_turkish(text: str, allow_short_proper_noun: bool = True) -> bool:
    """
    Strictly verifies that `text` is pure Turkish (no Cyrillic/Hebrew/Arabic/Greek/CJK,
    no untranslated German/English/French/Spanish sentences).
    """
    if not text or not text.strip():
        return True
    s = text.strip()

    # 1. Zero tolerance for any non-Latin script (Russian, Hebrew, Arabic, Greek, CJK, etc.)
    if has_non_latin_script(s):
        return False

    # 2. Check for uniquely non-Turkish Latin diacritics like German 'ß', 'ä', Spanish 'ñ', etc.
    foreign_char_hits = sum(1 for ch in s if ch in FOREIGN_LATIN_CHARS)
    if foreign_char_hits >= 1 and not any(ch in TURKISH_UNIQUE_CHARS for ch in s):
        return False

    s_tr_low = _tr_lower(s)
    words = re.findall(r"[a-zA-ZğĞüÜşŞıİöÖçÇßäÄñÑéÉáÁóÓúÚ]+", s_tr_low)
    if not words:
        return True

    tr_word_hits = sum(1 for w in words if w in TURKISH_STOPWORDS)
    foreign_word_hits = sum(1 for w in words if w in FOREIGN_LATIN_STOPWORDS)
    has_unique_tr_char = any(ch in TURKISH_UNIQUE_CHARS for ch in s) or ("ı" in s_tr_low and s.isupper())
    has_tr_cedilla = ("ç" in s_tr_low) and foreign_word_hits == 0

    # Strong foreign sentence detection (German / English / French / Spanish)
    if foreign_word_hits >= 2 and foreign_word_hits >= tr_word_hits:
        return False
    if foreign_word_hits >= 1 and len(words) >= 4 and not has_unique_tr_char and tr_word_hits == 0:
        return False

    # Short phrases / proper nouns (e.g., "TÜİK", "Galatasaray", "Apple iPhone 17")
    if len(words) <= 3:
        if allow_short_proper_noun:
            return foreign_word_hits == 0 or has_unique_tr_char or tr_word_hits > 0
        return has_unique_tr_char or has_tr_cedilla or tr_word_hits > 0

    # Longer titles / sentences (>= 4 words): must have positive Turkish signal!
    if has_unique_tr_char or has_tr_cedilla or tr_word_hits >= 1:
        # Still reject mixed/untranslated headlines dominated by English/German words
        if foreign_word_hits >= 2 and foreign_word_hits > tr_word_hits:
            return False
        return True

    # Check common Turkish suffixes when ASCII-only Turkish text occurs
    tr_suffix_re = re.compile(
        r"(lar|ler|ları|leri|daki|deki|taki|teki|dan|den|tan|ten|nin|nın|nun|nün|"
        r"yor|ecek|acak|tir|tır|tur|tür|dir|dır|dur|dür|miş|mış|muş|müş|"
        r"inde|ında|unda|ünde|ine|ına|una|üne|si|sı|su|sü)$"
    )
    suffix_hits = sum(1 for w in words if len(w) >= 5 and tr_suffix_re.search(w))
    if suffix_hits >= 1 and foreign_word_hits == 0:
        return True

    return False


def is_acceptable_turkish_keyword(keyword: str) -> bool:
    """
    Validates whether a scraped trend keyword is safe to ingest for a 100% Turkish news site.
    Immediately rejects Cyrillic, Arabic, Hebrew, Greek, CJK keywords (e.g. 'Пособие', 'الطقس غدًا').
    """
    if not keyword or len(keyword.strip()) < 2:
        return False
    s = keyword.strip()
    if has_non_latin_script(s):
        return False
    # Reject purely foreign phrases with German/English stopwords and no Turkish cue
    words = re.findall(r"[a-zA-ZğĞüÜşŞıİöÖçÇßäÄ]+", s.lower())
    if len(words) >= 3:
        foreign_hits = sum(1 for w in words if w in FOREIGN_LATIN_STOPWORDS)
        tr_hits = sum(1 for w in words if w in TURKISH_STOPWORDS)
        has_tr_char = any(ch in TURKISH_UNIQUE_CHARS for ch in s)
        if foreign_hits >= 2 and tr_hits == 0 and not has_tr_char:
            return False
    return True


def translate_text_to_turkish(text: str) -> str:
    """
    Translates any non-Turkish headline, snippet, or paragraph into fluent Turkish via Google GTX,
    then strips any leftover non-Latin parenthetical fragments (Hebrew/Russian/Arabic).
    """
    if not text or len(text.strip()) < 2:
        return ""
    src = text.strip()[:1200]
    try:
        q = urllib.parse.quote(src)
        url = f"https://translate.googleapis.com/translate_a/single?client=gtx&sl=auto&tl=tr&dt=t&q={q}"
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        raw = urllib.request.urlopen(req, timeout=5).read().decode("utf-8", errors="ignore")
        data = json.loads(raw)
        translated = "".join([seg[0] for seg in data[0] if seg and seg[0]]).strip()
        if translated:
            return strip_non_latin_fragments(translated)
    except Exception:
        pass
    return strip_non_latin_fragments(src)


def ensure_turkish_text(text: str, allow_translate: bool = True, allow_short_proper_noun: bool = True) -> str:
    """
    Master Turkish-only guarantee function:
    1) If already strictly Turkish -> returns cleaned text.
    2) Otherwise translates to Turkish (if allow_translate=True) and strips any residual non-Latin script.
    """
    if not text or not text.strip():
        return ""
    cleaned = text.strip()
    if is_strictly_turkish(cleaned, allow_short_proper_noun=allow_short_proper_noun):
        return cleaned

    if allow_translate:
        translated = translate_text_to_turkish(cleaned)
        if translated and is_strictly_turkish(translated, allow_short_proper_noun=allow_short_proper_noun):
            return translated
        # Even if short/ambiguous, never allow non-Latin script through
        return strip_non_latin_fragments(translated)

    return strip_non_latin_fragments(cleaned)
