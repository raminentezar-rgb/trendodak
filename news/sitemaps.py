from django.contrib.sitemaps import Sitemap
from news.models import Category, NewsArticle


class ArticleSitemap(Sitemap):
    changefreq = "hourly"
    priority = 0.9

    def items(self):
        return NewsArticle.objects.filter(is_published=True).order_by("-published_at")[:500]

    def lastmod(self, obj):
        return obj.updated_at


class CategorySitemap(Sitemap):
    changefreq = "hourly"
    priority = 0.8

    def items(self):
        return Category.objects.all()
