from django.contrib.syndication.views import Feed
from news.models import NewsArticle


class LatestNewsFeed(Feed):
    title = "TRENDODAK - Son Dakika Google Trends Türkiye & Dünya Haberleri"
    link = "/"
    description = "Google Trends Türkiye ve Dünya verilerine göre anlık üretilen son dakika haberleri ve gündem başlıkları."

    def items(self):
        return NewsArticle.objects.filter(is_published=True).order_by("-published_at")[:30]

    def item_title(self, item):
        return item.title

    def item_description(self, item):
        return item.summary

    def item_pubdate(self, item):
        return item.published_at
