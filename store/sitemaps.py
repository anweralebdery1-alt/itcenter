from django.contrib.sitemaps import Sitemap
from django.urls import reverse

from .models import Course, EducationalVideo, Product


class ProductSitemap(Sitemap):
    changefreq = 'daily'
    priority = 0.8
    protocol = 'https'

    def items(self):
        return Product.objects.storefront().filter(quantity__gt=0).order_by('-updated_at')

    def lastmod(self, obj):
        return obj.updated_at

    def location(self, obj):
        return obj.get_absolute_url()


class StaticViewSitemap(Sitemap):
    changefreq = 'weekly'
    priority = 0.6
    protocol = 'https'

    def items(self):
        return ['home', 'courses', 'videos', 'graduation_projects', 'about', 'iot:landing', 'iot:terms']

    def location(self, item):
        return reverse(item)


class CourseSitemap(Sitemap):
    changefreq = 'weekly'
    priority = 0.6
    protocol = 'https'

    def items(self):
        return Course.objects.filter(is_active=True).order_by('-created_at')


class VideoSitemap(Sitemap):
    changefreq = 'monthly'
    priority = 0.5
    protocol = 'https'

    def items(self):
        return EducationalVideo.objects.filter(is_active=True).order_by('project_number', 'id')


SITEMAPS = {
    'products': ProductSitemap,
    'pages': StaticViewSitemap,
    'courses': CourseSitemap,
    'videos': VideoSitemap,
}
