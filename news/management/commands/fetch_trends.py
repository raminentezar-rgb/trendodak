from django.core.management.base import BaseCommand
from news.services.article_generator import sync_google_trends_and_generate_news


class Command(BaseCommand):
    help = "Fetches live 'Trending Now' topics from Google Trends Türkiye (geo=TR) and generates SEO news articles."

    def add_arguments(self, parser):
        parser.add_argument(
            "--max-articles",
            type=int,
            default=10,
            help="Maximum number of new articles to generate in this run (default: 10)",
        )
        parser.add_argument(
            "--trends-only",
            action="store_true",
            help="Only fetch and update Google Trends topics without generating articles",
        )

    def handle(self, *args, **options):
        max_art = options["max_articles"]
        gen_art = not options["trends_only"]
        self.stdout.write(self.style.WARNING("Connecting to Google Trends Türkiye (trends.google.com/trending?geo=TR)..."))
        res = sync_google_trends_and_generate_news(
            generate_articles=gen_art,
            max_articles=max_art,
            trigger_type="cli",
        )
        self.stdout.write(
            self.style.SUCCESS(
                f"Done! Trends synced: {res['trends_fetched']} | New SEO articles generated: {res['articles_created']}"
            )
        )
