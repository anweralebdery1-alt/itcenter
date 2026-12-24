# -*- coding: utf-8 -*-
"""ضغط بيانات منصة إنترنت الأشياء (يُشغَّل كل ساعة من cron):

1) القراءات التفصيلية الأقدم من raw_days (أسبوع) → متوسط كل دقيقة لكل حقل رقمي، ثم تُحذف.
2) متوسطات الدقائق الأقدم من keep_days (شهر، أو 3 أشهر للاحترافية) تُحذف.
   بعد انتهاء الاشتراك تبقى مدة الخطة المدفوعة طوال فترة السماح (IOT_GRACE_DAYS) ثم تُطبَّق المجانية.

يعمل يوماً بيوم لكل جهاز حتى لا يحمّل الذاكرة مهما كبرت البيانات.
"""

from datetime import timedelta

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from iot.models import Channel, Entry, MinuteEntry


def _minute(ts):
    return ts.replace(second=0, microsecond=0)


def compact_channel(channel, now=None):
    now = now or timezone.now()
    plan = channel.account.retention_plan(now)     # المدفوعة حتى نهاية فترة السماح
    raw_cutoff = now - timedelta(days=plan.raw_days)
    keep_cutoff = now - timedelta(days=plan.keep_days)
    folded = deleted_raw = 0
    oldest = Entry.objects.filter(channel=channel, created_at__lt=raw_cutoff).order_by('created_at') \
        .values_list('created_at', flat=True).first()
    while oldest is not None and oldest < raw_cutoff:
        day_end = min(raw_cutoff, _minute(oldest) + timedelta(days=1))
        buckets = {}
        rows = Entry.objects.filter(channel=channel, created_at__gte=oldest, created_at__lt=day_end) \
            .values_list('created_at', 'values').iterator(chunk_size=5000)
        for created, values in rows:
            acc = buckets.setdefault(_minute(created), {'n': 0, 'sum': {}, 'cnt': {}, 'last': {}})
            acc['n'] += 1
            for key, value in (values or {}).items():
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    acc['sum'][key] = acc['sum'].get(key, 0.0) + value
                    acc['cnt'][key] = acc['cnt'].get(key, 0) + 1
                else:
                    acc['last'][key] = value       # النصوص: آخر قيمة في الدقيقة
        with transaction.atomic():
            existing = {m.minute: m for m in MinuteEntry.objects.filter(channel=channel, minute__in=list(buckets))}
            new_rows = []
            for minute, acc in buckets.items():
                values = {k: round(acc['sum'][k] / acc['cnt'][k], 6) for k in acc['sum']}
                values.update({k: v for k, v in acc['last'].items() if k not in values})
                row = existing.get(minute)
                if row:
                    # دقيقة سبق ضغط جزء منها: متوسط موزون
                    merged = dict(row.values)
                    for k, v in values.items():
                        old = merged.get(k)
                        if isinstance(old, (int, float)) and isinstance(v, (int, float)):
                            merged[k] = round((old * row.count + v * acc['n']) / (row.count + acc['n']), 6)
                        else:
                            merged[k] = v
                    row.values, row.count = merged, row.count + acc['n']
                    row.save(update_fields=['values', 'count'])
                else:
                    new_rows.append(MinuteEntry(channel=channel, minute=minute, values=values, count=acc['n']))
            MinuteEntry.objects.bulk_create(new_rows, batch_size=1000)
            deleted_raw += Entry.objects.filter(channel=channel, created_at__gte=oldest,
                                                created_at__lt=day_end).delete()[0]
        folded += len(buckets)
        oldest = Entry.objects.filter(channel=channel, created_at__lt=raw_cutoff).order_by('created_at') \
            .values_list('created_at', flat=True).first()
    expired = MinuteEntry.objects.filter(channel=channel, minute__lt=keep_cutoff).delete()[0]
    expired += Entry.objects.filter(channel=channel, created_at__lt=keep_cutoff).delete()[0]
    return folded, deleted_raw, expired


class Command(BaseCommand):
    help = 'ضغط قراءات إنترنت الأشياء القديمة إلى متوسط كل دقيقة وحذف ما تجاوز مدة الحفظ'

    def handle(self, *args, **opts):
        totals = [0, 0, 0]
        for channel in Channel.objects.select_related('account', 'account__plan').iterator():
            for i, n in enumerate(compact_channel(channel)):
                totals[i] += n
        self.stdout.write(f'دقائق: {totals[0]} · قراءات ضُغطت: {totals[1]} · حُذف لانتهاء المدة: {totals[2]}')
