from news.models import Category, NewsArticle, SiteSetting, TrendingTopic
from news.services.market_data import get_live_turkish_market_rates


def global_news_context(request):
    try:
        categories = Category.objects.all()
        live_trends = (
            TrendingTopic.objects.filter(is_active=True, geo_code="TR")
            .select_related("article", "category")
            .order_by("rank")[:18]
        )
        breaking_articles = NewsArticle.objects.filter(is_published=True, is_breaking=True).select_related("category")[:8]
        site_settings = SiteSetting.get_solo()
        market_rates = get_live_turkish_market_rates()
    except Exception:
        categories = []
        live_trends = []
        breaking_articles = []
        site_settings = None
        market_rates = []

    return {
        "nav_categories": categories,
        "live_trends_ticker": live_trends,
        "breaking_articles_ticker": breaking_articles,
        "site_settings": site_settings,
        "live_market_rates": market_rates,
    }
