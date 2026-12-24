# -*- coding: utf-8 -*-
"""إشعار IndexNow بالصفحات المعدّلة (كل ساعة من cron)، أو بكل صفحات الموقع مرة واحدة (--all)."""

from datetime import timedelta

from django.core.management.base import BaseCommand
from django.urls import reverse
from django.utils import timezone

from store import indexnow
from store.models import Course, EducationalVideo, Product


class Command(BaseCommand):
    help = 'IndexNow: إعلام محركات البحث بالصفحات الجديدة/المعدّلة'

    def add_arguments(self, parser):
        parser.add_argument('--all', action='store_true', help='كل صفحات خريطة الموقع')
        parser.add_argument('--minutes', type=int, default=70, help='المعدّل خلال هذه الدقائق (افتراضي 70)')

    def handle(self, *args, **opts):
        if not indexnow.enabled():
            self.stdout.write('INDEXNOW_KEY غير مضبوط — لا شيء')
            return
        products = Product.objects.storefront().filter(quantity__gt=0)
        if opts['all']:
            paths = [p.get_absolute_url() for p in products]
            paths += [c.get_absolute_url() for c in Course.objects.filter(is_active=True)]
            paths += [v.get_absolute_url() for v in EducationalVideo.objects.filter(is_active=True)]
            paths += [reverse(n) for n in ('home', 'courses', 'videos', 'graduation_projects', 'about',
                                           'iot:landing', 'iot:terms')]
            paths += ['/llms.txt']
        else:
            since = timezone.now() - timedelta(minutes=opts['minutes'])
            paths = [p.get_absolute_url() for p in Product.objects.storefront().filter(updated_at__gte=since)]
        sent = indexnow.submit(paths) if paths else 0
        self.stdout.write(f'IndexNow: {sent} من {len(paths)} رابط')
