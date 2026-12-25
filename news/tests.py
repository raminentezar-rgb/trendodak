from django.test import Client, TestCase
from django.urls import reverse
from news.models import Category, NewsArticle, SiteSetting, TrendingTopic, turkish_slugify
from news.services.image_watermark import generate_branded_news_card
from news.services.trends_scraper import ensure_default_categories


class TrendHaberTests(TestCase):
    def setUp(self):
        from django.utils import timezone
        self.client = Client()
        self.settings_obj = SiteSetting.get_solo()
        self.settings_obj.last_sync_at = timezone.now()
        self.settings_obj.auto_generate_youtube_short = False
        self.settings_obj.save()
        self.categories = ensure_default_categories()
        self.topic = TrendingTopic.objects.create(
            keyword="ösym",
            slug=turkish_slugify("ösym"),
            rank=1,
            search_volume=1000000,
            search_volume_display="1M+",
            growth_rate=1000,
            is_active=True,
            related_queries=["ösym", "kpss sonuçları", "ösym giriş"],
            category=self.categories["egitim-kariyer"],
            status="generated",
        )
        self.article = NewsArticle.objects.create(
            trending_topic=self.topic,
            category=self.categories["egitim-kariyer"],
            title="ÖSYM KPSS Sonuçları Açıklandı: AİS ve e-Devlet Sorgulama Ekranı",
            summary="ÖSYM tarafından gerçekleştirilen KPSS sonuçları erişime açıldı.",
            content_html="<h2>ÖSYM Sonuç Ekranı</h2><p>Adaylar sonuçlarını AİS üzerinden öğrenebilir.</p>",
            key_points=["Sonuçlar açıklandı", "AİS ekranı aktif"],
            faq_items=[{"question": "KPSS sonuçları nereden öğrenilir?", "answer": "ÖSYM AİS üzerinden."}],
            focus_keyword="ösym",
            seo_title="ÖSYM KPSS Sonuçları Açıklandı | Son Dakika",
            seo_description="ÖSYM KPSS sonuçları sorgulama ekranı ve detaylar.",
            tags=["ösym", "kpss sonuçları"],
            seo_score=96,
            is_breaking=True,
            is_featured=True,
            is_published=True,
        )

    def test_turkish_slugify(self):
        self.assertEqual(turkish_slugify("Kübra Güran Yiğitbaşı"), "kubra-guran-yigitbasi")
        self.assertEqual(turkish_slugify("ÖSYM & İŞKUR Sonuçları"), "osym-iskur-sonuclari")

    def test_branded_news_card_generation(self):
        card_url = generate_branded_news_card(self.article, brand_text="TRENDHABER TÜRKİYE")
        self.assertTrue(card_url.startswith("/media/news_cards/"))
        self.assertTrue(card_url.endswith(".jpg"))
        self.assertEqual(self.article.display_image, card_url)

    def test_indexnow_verification_endpoint(self):
        key = self.settings_obj.indexnow_api_key
        resp = self.client.get(f"/{key}.txt")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.content.decode("utf-8"), key)

    def test_pwa_manifest_and_multi_geo_filter(self):
        resp_pwa = self.client.get(reverse("news:pwa_manifest"))
        self.assertEqual(resp_pwa.status_code, 200)
        resp_geo = self.client.get(reverse("news:trends_live") + "?ulke=US")
        self.assertEqual(resp_geo.status_code, 200)
        resp_shorts = self.client.get(reverse("news:shorts_gallery"))
        self.assertEqual(resp_shorts.status_code, 200)

    def test_youtube_short_metadata_and_script(self):
        from news.services.youtube_shorts import build_youtube_short_script, format_youtube_short_metadata
        script = build_youtube_short_script(self.article)
        self.assertGreaterEqual(len(script), 3)
        meta = format_youtube_short_metadata(self.article, "https://trendodak.com/haber/test/")
        self.assertIn("#Shorts", meta["title"])
        self.assertLessEqual(len(meta["title"]), 100)
        self.assertEqual(meta["category_id"], "25")

    def test_public_pages_status_codes(self):
        for url in [
            reverse("news:home"),
            self.article.get_absolute_url(),
            self.categories["egitim-kariyer"].get_absolute_url(),
            reverse("news:trends_live"),
            reverse("news:search") + "?q=ösym",
            reverse("news:google_news_sitemap"),
            reverse("news:rss_feed"),
            reverse("news:robots_txt"),
            "/sitemap.xml",
        ]:
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 200, f"Failed on URL: {url}")

        # Verify /panel/ is protected for anonymous visitors and returns 200 for staff users
        panel_resp = self.client.get(reverse("news:panel_dashboard"))
        self.assertEqual(panel_resp.status_code, 302)

        from django.contrib.auth import get_user_model
        User = get_user_model()
        staff_user = User.objects.create_user(username="staff_tester", password="pw", is_staff=True)
        self.client.force_login(staff_user)
        staff_panel_resp = self.client.get(reverse("news:panel_dashboard"))
        self.assertEqual(staff_panel_resp.status_code, 200)
        self.client.logout()

    def test_strict_turkish_guard_and_youtube_gate(self):
        from news.services.turkish_guard import (
            is_acceptable_turkish_keyword,
            is_strictly_turkish,
            strip_non_latin_fragments,
        )
        from news.services.youtube_uploader import upload_short_to_youtube

        # Must REJECT Russian, Hebrew, Arabic, German, English, Spanish
        self.assertFalse(is_strictly_turkish("Пособие Gündemde: Стали известны даты выплаты пенсий"))
        self.assertFalse(is_strictly_turkish("Hayatta kalanların ödeneği (קצבת שאירים) ödenir."))
        self.assertFalse(is_strictly_turkish("ريال سوسيداد ضد الريال Gündemde"))
        self.assertFalse(is_strictly_turkish("Cyberangriff auf großen internationalen Dienstleister"))
        self.assertFalse(is_strictly_turkish("GTA 6 Map Compared With Past Games: What We Know"))
        self.assertFalse(is_acceptable_turkish_keyword("Пособие"))
        self.assertFalse(is_acceptable_turkish_keyword("الطقس غدًا"))

        # Must ACCEPT pure Turkish including ALL CAPS & tricky words
        self.assertTrue(is_strictly_turkish("ÇILGIN SAYISAL LOTO SONUÇLARI 2 ARALIK 2026"))
        self.assertTrue(is_strictly_turkish("Vali Gül: Mürettebat bugün tahliye edilecek"))
        self.assertTrue(is_strictly_turkish("TÜİK Aralık kira artış oranı açıklandı"))
        self.assertTrue(is_strictly_turkish("Filistin'den dünya kiliselerine İsrail çağrısı"))

        # Clean parenthetical Hebrew/Russian stripping
        cleaned = strip_non_latin_fragments("Hayatta kalanların ödeneği (קצבת שאירים) Ulusal Sigorta tarafından ödenir.")
        self.assertEqual(cleaned, "Hayatta kalanların ödeneği Ulusal Sigorta tarafından ödenir.")

        # Pre-upload gate must block non-Turkish articles from ever reaching YouTube
        foreign_art = NewsArticle.objects.create(
            category=self.categories["gundem"],
            title="Пособие Gündemde: Стали известны даты выплаты пенсий",
            summary="Почти 30 тысяч пенсий назначили.",
            content_html="<p>Test</p>",
            focus_keyword="пособие",
            is_published=True,
        )
        res = upload_short_to_youtube(foreign_art)
        self.assertFalse(res["ok"])
        self.assertIn("Türkçe", res["detail"])

    def test_viral_shorts_selector_and_pacing(self):
        from datetime import timedelta
        from django.utils import timezone
        from news.services.viral_selector import (
            calculate_viral_shorts_score,
            get_youtube_shorts_queue_status,
            update_article_viral_score,
        )

        # High-volume breaking economy story vs. low-volume old story
        hot_topic = TrendingTopic.objects.create(
            keyword="altın fiyatları rekor",
            slug=turkish_slugify("altın fiyatları rekor"),
            rank=1,
            search_volume=500000,
            search_volume_display="500B+",
            growth_rate=1000,
            is_active=True,
            category=self.categories["ekonomi-finans"],
            status="generated",
        )
        hot_art = NewsArticle.objects.create(
            trending_topic=hot_topic,
            category=self.categories["ekonomi-finans"],
            title="Son Dakika: Gram Altın ve Dolar Rekor Kırdı! Emekli Maaşı Zammı Açıklandı",
            summary="Altın fiyatları ve dolar kuru rekor seviyelere ulaştı.",
            content_html="<p>Ekonomi gündeminde son dakika gelişmesi.</p>",
            featured_image_url="https://cdn.trthaber.com/images/altin.jpg",
            image_source="TRT Haber",
            source_references=[{"name": "TRT Haber"}, {"name": "NTV"}, {"name": "Anadolu Ajansı"}],
            focus_keyword="altın fiyatları rekor",
            seo_title="Gram Altın Rekor Kırdı",
            seo_description="Altın fiyatları son dakika",
            is_breaking=True,
            is_published=True,
        )

        cold_topic = TrendingTopic.objects.create(
            keyword="hava durumu küçük ilçe",
            slug=turkish_slugify("hava durumu küçük ilçe"),
            rank=40,
            search_volume=500,
            search_volume_display="500+",
            growth_rate=50,
            is_active=False,
            category=self.categories["saglik-yasam"],
            status="generated",
        )
        cold_art = NewsArticle.objects.create(
            trending_topic=cold_topic,
            category=self.categories["saglik-yasam"],
            title="Hava sıcaklığı yarın biraz değişecek",
            summary="Bölgede hava sıcaklığı değişiyor.",
            content_html="<p>Hava durumu detayları.</p>",
            focus_keyword="hava durumu küçük ilçe",
            seo_title="Hava sıcaklığı",
            seo_description="Hava durumu",
            is_breaking=False,
            is_published=True,
            published_at=timezone.now() - timedelta(hours=20),
        )

        hot_score = update_article_viral_score(hot_art)
        cold_score = update_article_viral_score(cold_art)
        self.assertGreaterEqual(hot_score, 85)
        self.assertGreater(hot_score, cold_score + 30)

        # Category diversity penalty when last uploaded was same category
        div_score, div_bd = calculate_viral_shorts_score(
            hot_art, last_uploaded_category_id=self.categories["ekonomi-finans"].id
        )
        self.assertEqual(div_bd["diversity_adj"], -8)
        self.assertLess(div_score, hot_score)

        # Duplicate topic penalty when similar tokens already uploaded today
        dup_score, dup_bd = calculate_viral_shorts_score(
            hot_art, recent_uploaded_token_sets=[{"altın", "rekor", "dolar", "kırdı"}]
        )
        self.assertLessEqual(dup_bd["diversity_adj"], -28)
        self.assertLess(dup_score, hot_score - 20)

        # Queue status ranks hot_art #1 ahead of cold_art
        q_status = get_youtube_shorts_queue_status(limit_candidates=5)
        self.assertTrue(len(q_status["top_candidates"]) >= 2)
        self.assertEqual(q_status["top_candidates"][0]["article"].id, hot_art.id)

    def test_cross_process_lock_and_short_validation(self):
        import tempfile
        from pathlib import Path
        from news.services.process_lock import cross_process_lock
        from news.services.youtube_shorts import _split_sentences_chunk, validate_short_mp4_integrity

        # Lock acquires cleanly and rejects nested/competing acquisition
        with cross_process_lock("unit_test_lock_check") as acq1:
            self.assertTrue(acq1)
            with cross_process_lock("unit_test_lock_check") as acq2:
                self.assertFalse(acq2)

        # Tiny stub sentence ('İşte son tahminler...') merges cleanly instead of becoming a 1-second scene
        chunks = _split_sentences_chunk(
            "İstanbul'da hafta sonu yoğun kar yağışı bekleniyor. İşte son tahminler...",
            max_chars=140,
        )
        self.assertEqual(len(chunks), 1)
        self.assertIn("İşte son tahminler", chunks[0])

        # Corrupt / tiny MP4 must be rejected by validate_short_mp4_integrity
        with tempfile.NamedTemporaryFile(suffix=".mp4", delete=False) as tf:
            tf.write(b"not a real mp4 file" * 100)
            bad_path = Path(tf.name)
        try:
            ok, reason = validate_short_mp4_integrity(bad_path)
            self.assertFalse(ok)
            self.assertTrue(len(reason) > 0)
        finally:
            if bad_path.exists():
                bad_path.unlink()

    def test_daily_digest_story_selection_and_metadata(self):
        from datetime import date
        from news.models import DailyDigestVideo
        from news.services.daily_digest import (
            format_daily_digest_youtube_metadata,
            format_turkish_date,
            select_top_stories_for_daily_digest,
        )

        self.assertEqual(format_turkish_date(date(2026, 12, 5)), "5 Aralık 2026")

        # Create 3 distinct Turkish stories + 1 non-Turkish story (must be excluded)
        for idx, (cat_slug, kw, title) in enumerate(
            [
                ("ekonomi-finans", "gram altın rekor", "Gram altın ve dolar kuru bugün rekor kırdı"),
                ("spor", "fenerbahçe transfer", "Fenerbahçe'de yıldız golcü transferinde son dakika gelişmesi"),
                ("gundem", "istanbul kar tatili", "İstanbul'da beklenen kar yağışı için resmi tarih açıklandı"),
                ("gundem", "пособие", "Пособие Gündemde: Стали известны даты выплаты"),
            ],
            start=1,
        ):
            NewsArticle.objects.create(
                category=self.categories[cat_slug],
                title=title,
                summary=f"{title} hakkında tüm resmi detaylar ve son açıklamalar.",
                content_html=f"<p>{title} konusunda yetkililerden peş peşe kritik açıklamalar geldi ve gündem hareketlendi.</p>",
                focus_keyword=kw,
                seo_title=title,
                seo_description=title,
                is_published=True,
                is_breaking=(idx == 1),
            )

        selected = select_top_stories_for_daily_digest(count=3)
        self.assertEqual(len(selected), 3)
        for art in selected:
            self.assertNotIn("Пособие", art.title)

        digest = DailyDigestVideo.objects.create(
            digest_date=date(2026, 12, 5),
            title="🚨 Gram altın rekor kırdı | Son Dakika Analiz",
            chapters_json=[
                {"time": "00:00", "title": "1. Son Dakika Gelişmesi"},
                {"time": "00:35", "title": "2. Olayın Perde Arkası"},
                {"time": "01:12", "title": "3. Kritik Detaylar"},
            ],
            duration_seconds=195,
        )
        digest.articles.set(selected)
        meta = format_daily_digest_youtube_metadata(digest, "https://trendodak.com")
        self.assertNotIn("#Shorts", meta["title"])
        self.assertIn("00:00 1. Son Dakika Gelişmesi", meta["description"])
        self.assertIn("00:35 2. Olayın Perde Arkası", meta["description"])
        self.assertEqual(meta["category_id"], "25")
        # Regression check: YouTube title MUST match digest.title (thumbnail hero) even if M2M order differs!
        self.assertTrue(meta["title"].startswith("🚨"))
        self.assertIn("Gram altın rekor kırdı", meta["title"])
        self.assertIn("Son Dakika Analiz", meta["title"])

        # Verify focused 5-chapter single-topic deep dive builder
        from news.services.daily_digest import build_focused_deep_dive_chapters
        dd = build_focused_deep_dive_chapters(selected[0], api_key="")
        self.assertEqual(len(dd["chapters"]), 5)
        self.assertTrue(len(dd["thumb_hook"]) >= 5)
        self.assertTrue(len(dd["yt_title_core"]) >= 10)

    def test_turkish_editorial_headlines_and_speech_normalizer(self):
        from news.services.trends_scraper import _extract_focus_keyword_from_headline
        from news.services.turkish_speech import clean_editorial_turkish_headline, normalize_turkish_for_speech
        from news.services.youtube_shorts import build_youtube_short_script

        # Apostrophe suffixes must NEVER split into "Erdoğan dan" or "Kocaeli nde"
        kw1 = _extract_focus_keyword_from_headline("Başkan Erdoğan'dan muhalefete sert sözler")
        self.assertNotIn(" dan", kw1.lower())
        kw2 = _extract_focus_keyword_from_headline("Kocaeli'nde eğitime kar molası verildi")
        self.assertNotIn(" nde", kw2.lower())

        # Garbled "<kw> Gündemde:" prefix must be stripped cleanly
        self.assertEqual(
            clean_editorial_turkish_headline("Erdoğan Dan Kabine Gündemde: Başkan Erdoğan'dan muhalefete sert sözler"),
            "Başkan Erdoğan'dan muhalefete sert sözler",
        )
        self.assertEqual(
            clean_editorial_turkish_headline("Kocaeli Nde Eğitime Gündemde: Kocaeli'nde eğitime kar molası"),
            "Kocaeli'nde eğitime kar molası",
        )

        # Broadcast Turkish speech pronunciation dictionary
        spoken = normalize_turkish_for_speech("GS-RİZE MAÇI! AKP'ye ve İBB'ye TÜİK'ten %25 zam ve 100 TL açıklaması")
        self.assertIn("Galatasaray", spoken)
        self.assertIn("AK Parti'ye", spoken)
        self.assertIn("İstanbul Büyükşehir Belediyesi", spoken)
        self.assertIn("Tüik", spoken)
        self.assertIn("yüzde 25", spoken)
        self.assertIn("Türk lirası", spoken)

        # Shorts script must NEVER contain repetitive 'Google News Manşet verilerinde ... arama hacmi' filler
        # AND must stay tightly paced inside the proven 27-32s golden sweet spot (~<=540 chars)!
        script = build_youtube_short_script(self.article, use_ai=False)
        for sc in script:
            self.assertNotEqual(sc["tag"], "TREND ANALİZİ")
            self.assertNotIn("arama hacmi", sc["display_text"].lower())
            self.assertNotIn("arama hacmi", sc["narration"].lower())
        self.assertLessEqual(sum(len(sc["narration"]) for sc in script), 540)

        # Regression test for KAAN P1 (boilerplate timestamp + 3x duplicate headline + 'uz.' stub)
        from news.services.youtube_shorts import _is_near_duplicate_sentence, _is_robot_or_truncated_sentence
        self.assertTrue(_is_robot_or_truncated_sentence("Türkiye gündeminde kısa sürede 300B+ arama hacmine ulaşan haber"))
        self.assertTrue(_is_robot_or_truncated_sentence("Kiev ve müttefikleri ateşkesin bayram dönemi boyunca uz."))
        self.assertTrue(
            _is_near_duplicate_sentence(
                "Gök Vatan'da milli gurur: KAAN P1 ilk uçuşunu başarıyla gerçekleştirdi",
                ["Gök Vatan’da milli gurur: KAAN P1 ilk uçuşunu başarıyla gerçekleştirdi"],
            )
        )
        kaan_art = NewsArticle.objects.create(
            category=self.categories["gundem"],
            title="Son dakika... Gök Vatan’da milli gurur: KAAN P1 ilk uçuşunu başarıyla gerçekleştirdi",
            summary="24.12.2026 - 17:23 | Son Güncellenme: 24.12.2026 - 17:23 . Türkiye gündeminde kısa sürede 300B+ arama hacmine ve %1000 artış oranına ulaşan KAAN P1.",
            content_html="<p>Milli muharip uçak KAAN P1 prototipi ilk test uçuşunu başarıyla tamamladı.</p>",
            key_points=["Gök Vatan'da milli gurur: KAAN P1 ilk uçuşunu başarıyla gerçekleştirdi"],
            focus_keyword="kaan p1",
            is_breaking=True,
            is_published=True,
        )
        kaan_script = build_youtube_short_script(kaan_art, use_ai=False)
        for sc in kaan_script:
            self.assertNotIn("arama hacmi", sc["narration"].lower())
            self.assertNotIn("güncellenme", sc["narration"].lower())

        # Data-driven viral selector must rank proven winners (F-35/S-400, Emekli Maaşı) far above low-CTR routine tech
        from news.services.viral_selector import calculate_viral_shorts_score
        defense_art = NewsArticle.objects.create(
            category=self.categories["dunya-avrupa"],
            title="Son dakika: Trump'tan Türkiye ve F-35 açıklaması! S-400 krizi çözüldü mü?",
            summary="F-35 ve S-400 gündeminde son dakika gelişmesi.",
            content_html="<p>Detaylar burada.</p>",
            featured_image_url="https://cdn.trthaber.com/images/f35.jpg",
            focus_keyword="f-35 s-400",
            is_breaking=True,
            is_published=True,
        )
        routine_tech_art = NewsArticle.objects.create(
            category=self.categories["teknoloji-oyun"],
            title="Yeni yapay zeka uygulaması için fuar açılışını yaptı",
            summary="Fuar açılışı gerçekleşti.",
            content_html="<p>Detaylar burada.</p>",
            featured_image_url="https://cdn.trthaber.com/images/tech.jpg",
            focus_keyword="yapay zeka fuar",
            is_breaking=False,
            is_published=True,
        )
        sc_def, _ = calculate_viral_shorts_score(defense_art)
        sc_tech, _ = calculate_viral_shorts_score(routine_tech_art)
        self.assertGreater(sc_def, sc_tech + 20)

        # Fake livestream/beIN Sports clickbait MUST be blocked completely (score=0) for Shorts & 16:9 Deep Dive
        from news.services.viral_selector import is_livestream_clickbait
        spam_match_art = NewsArticle.objects.create(
            category=self.categories["spor"],
            title="Beşiktaş Rizespor Maçı Canlı Yayın beIN SPORTS 1 Full HD Şifresiz İzle",
            summary="Maç canlı yayın izleme ekranı.",
            content_html="<p>Canlı izle.</p>",
            featured_image_url="https://cdn.trthaber.com/images/bjk.jpg",
            focus_keyword="beşiktaş canlı izle",
            is_breaking=True,
            is_published=True,
        )
        self.assertTrue(is_livestream_clickbait(spam_match_art.title))
        self.assertFalse(is_livestream_clickbait("Galatasaray'da yıldız golcü transferinde son dakika"))
        sc_spam, _ = calculate_viral_shorts_score(spam_match_art)
        self.assertEqual(sc_spam, 0)

        # Israel/Netanyahu domestic politics without Turkey/F-35 strategic angle must be heavily deprioritized
        netanyahu_art = NewsArticle.objects.create(
            category=self.categories["dunya-avrupa"],
            title="Blair ve Netanyahu'nun, İsrail yanlısı Ellison ailesini CBS ve CNN'i satın almaya teşvik ettiği iddia edildi",
            summary="İsrail ve ABD medya gelişmesi.",
            content_html="<p>Detaylar burada.</p>",
            featured_image_url="https://cdn.trthaber.com/images/news.jpg",
            focus_keyword="netanyahu israil",
            is_breaking=False,
            is_published=True,
        )
        sc_net, _ = calculate_viral_shorts_score(netanyahu_art)
        self.assertGreater(sc_def, sc_net + 25)

        # Hollow Turkish SEO question-spam wrappers & Turkish-inflected same-day duplicate topics must be caught!
        from news.services.viral_selector import _extract_topic_tokens, is_seo_question_spam
        self.assertTrue(is_seo_question_spam("DEPREM SON DAKİKA 23 ARALIK! Bugün deprem mi oldu, nerede, kaç şiddetinde?"))
        self.assertTrue(is_seo_question_spam("Asgari ücrete yüzde kaç zam geldi? Asgariye yüzde kaç zam geldi?"))
        self.assertFalse(is_seo_question_spam("6 Şubat depremlerinden kaçtılar, çöken binanın enkazında kaldılar"))

        asgari_art_2 = NewsArticle.objects.create(
            category=self.categories["ekonomi-finans"],
            title="Asgari ücrete yapılacak yeni zam oranları açıklandı",
            summary="2027 asgari ücret açıklaması.",
            content_html="<p>Detaylar.</p>",
            featured_image_url="https://cdn.trthaber.com/images/asgari.jpg",
            focus_keyword="asgari ücret",
            is_breaking=True,
            is_published=True,
        )
        prev_asgari_tokens = _extract_topic_tokens("TÜRK-İŞ ve HAK-İŞ'ten asgari ücret açıklaması")
        sc_fresh, _ = calculate_viral_shorts_score(asgari_art_2)
        sc_dup_day, bd_dup_day = calculate_viral_shorts_score(asgari_art_2, recent_uploaded_token_sets=[prev_asgari_tokens])
        self.assertLessEqual(bd_dup_day["diversity_adj"], -32)
        self.assertLess(sc_dup_day, sc_fresh - 25)

        # Verify word-by-word Turkish Karaoke ASS subtitle generator
        import tempfile
        from pathlib import Path
        from news.services.turkish_speech import generate_karaoke_ass_subtitles
        with tempfile.TemporaryDirectory() as td:
            ass_file = Path(td) / "test_karaoke.ass"
            generate_karaoke_ass_subtitles(
                scenes=[{"narration": "Son dakika! Emekli maaşı zammında kritik gelişme açıklandı."}],
                scene_windows=[(0.18, 5.20)],
                out_ass_path=str(ass_file),
            )
            ass_txt = ass_file.read_text(encoding="utf-8-sig")
            self.assertIn("Style: Karaoke,Arial,66", ass_txt)
            self.assertIn("Emekli", ass_txt)
            self.assertIn("açıklandı.", ass_txt)
            self.assertIn(r"\c&H0024BFFB&", ass_txt)
            self.assertGreaterEqual(ass_txt.count("Dialogue: 0,"), 6)

        # Trailing outlet parentheses & Obama/newspaper stock URLs must be caught cleanly
        from news.services.trends_scraper import FALLBACK_IMAGES_BY_CATEGORY
        from news.services.youtube_shorts import _is_generic_stock_url, _split_sentences_chunk
        self.assertNotIn("photo-1541872703-74c5e44368f9", str(FALLBACK_IMAGES_BY_CATEGORY.values()))
        self.assertNotIn("photo-1504711434969-e33886168f5c", str(FALLBACK_IMAGES_BY_CATEGORY.values()))
        self.assertTrue(_is_generic_stock_url("https://images.unsplash.com/photo-1541872703-74c5e44368f9"))
        self.assertFalse(_is_generic_stock_url("https://cdn.trthaber.com/images/real-news.jpg"))
        clean_chunks = _split_sentences_chunk("Mardin 1969, Sarıyer maçı hazırlıklarını tamamladı (TRT Haber)", max_chars=55)
        self.assertFalse(clean_chunks[0].endswith("("))
        self.assertNotIn("(TRT Haber)", clean_chunks[0])
