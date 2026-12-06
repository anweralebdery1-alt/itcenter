"""مزامنة المتاجر الشريكة: تحديث إصدارات الكتالوج ثم إشعار كل شريك بما تغيّر.

يُشغَّل كل دقيقة من cron على الخادم:
    python manage.py partner_sync
    python manage.py partner_sync --full     # إعادة إرسال كل الكتالوج لكل الشركاء
"""
from django.core.management.base import BaseCommand

from store import partner_feed
from store.models import PartnerStore


class Command(BaseCommand):
    help = 'تحديث كتالوج الشركاء وإرسال التغييرات لهم (webhook)'

    def add_arguments(self, parser):
        parser.add_argument('--full', action='store_true', help='إعادة إرسال الكتالوج كاملاً')

    def handle(self, *args, **opts):
        if opts['full']:
            PartnerStore.objects.update(last_delivered_version=0, fail_count=0)
        changed, report = partner_feed.sync_all(force=opts['full'])
        lines = [f'تغيّر {changed}'] + [f'{name}: أُرسل {n}' + (f' — {err}' if err else '') for name, n, err in report]
        waiting = 'انتظار قبل إعادة المحاولة'
        if changed or any(n or (err and err != waiting) for _, n, err in report):
            self.stdout.write(' | '.join(lines))
