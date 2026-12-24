# -*- coding: utf-8 -*-
"""تذكيرات انتهاء الاشتراك وأرشفة الحسابات الخاملة (كل ساعة من cron)."""

from django.core.management.base import BaseCommand

from iot import lifecycle


class Command(BaseCommand):
    help = 'تذكير المشتركين قبل انتهاء الاشتراك وأرشفة الحسابات الخاملة'

    def handle(self, *args, **opts):
        sent = lifecycle.remind_expiring()
        archived = lifecycle.archive_idle()
        self.stdout.write(f'تذكيرات: {sent} · أُرشف: {len(archived)}')
