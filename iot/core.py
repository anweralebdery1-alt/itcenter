# -*- coding: utf-8 -*-
"""منطق مشترك بين واجهة الأجهزة ولوحة المشترك: حدود الخطة، تسجيل القيم، وسلاسل الرسوم."""

from datetime import timedelta

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from .models import Channel, ChannelField, Entry, MinuteEntry

MAX_VALUE_LEN = 64


# ---------------------------------------------------------------- الحدود
def usage(account, plan=None):
    plan = plan or account.effective_plan()
    return {
        'plan': plan,
        'fields': ChannelField.objects.filter(channel__account=account).count(),
        'channels': account.channels.count(),
        'dashboards': account.dashboards.count(),
    }


def active_channel_ids(account, plan=None):
    """الأجهزة ضمن حد الخطة (الأقدم أولاً). الزائد بعد انتهاء اشتراك يتجمد ولا يُحذف."""
    plan = plan or account.effective_plan()
    return list(account.channels.order_by('created_at', 'pk').values_list('pk', flat=True)[:plan.max_channels])


def active_field_ids(account, plan=None):
    plan = plan or account.effective_plan()
    channels = active_channel_ids(account, plan)
    return set(ChannelField.objects.filter(channel_id__in=channels)
               .order_by('channel__created_at', 'channel_id', 'number')
               .values_list('pk', flat=True)[:plan.max_fields])


def active_numbers(channel, plan=None):
    """أرقام الحقول الفعالة في هذا الجهاز {رقم: الحقل}."""
    account = channel.account
    plan = plan or account.effective_plan()
    allowed = active_field_ids(account, plan)
    return {f.number: f for f in channel.fields.all() if f.pk in allowed}


def clean_value(raw):
    """رقم إن أمكن (يُخزَّن رقماً لتعمل المتوسطات والرسوم)، وإلا نص قصير."""
    text = str(raw).strip()[:MAX_VALUE_LEN]
    if text == '':
        return None
    try:
        number = float(text)
        if number != number or number in (float('inf'), float('-inf')):
            return text
        return int(number) if number.is_integer() and abs(number) < 1e15 else round(number, 6)
    except ValueError:
        return text


# ---------------------------------------------------------------- الكتابة
class RateLimited(Exception):
    def __init__(self, wait):
        super().__init__(wait)
        self.wait = wait


def take_slot(channel_id, interval, field='last_write_at', now=None):
    """يحجز «فتحة» إرسال إن مرّت الفترة الدنيا منذ آخر مرة — تحديث مشروط واحد بلا سباق."""
    now = now or timezone.now()
    threshold = now - timedelta(seconds=max(0.0, interval - 0.05))   # سماح بسيط لتذبذب توقيت الأجهزة
    free = Q(**{f'{field}__isnull': True}) | Q(**{f'{field}__lte': threshold})
    updated = Channel.objects.filter(Q(pk=channel_id) & free).update(**{field: now})
    if updated:
        return 0.0
    last = Channel.objects.filter(pk=channel_id).values_list(field, flat=True).first()
    wait = interval - (now - last).total_seconds() if last else interval
    raise RateLimited(max(0.1, round(wait, 1)))


def record(channel, values, now=None):
    """يسجل قراءة: صف تاريخ + آخر القيم في الجهاز. values: {رقم الحقل: قيمة نظيفة}."""
    now = now or timezone.now()
    clean = {str(k): v for k, v in values.items() if v is not None}
    if not clean:
        return None
    with transaction.atomic():
        locked = Channel.objects.select_for_update().only('last_entry_id', 'last_values').get(pk=channel.pk)
        entry_id = locked.last_entry_id + 1
        last = dict(locked.last_values or {})
        last.update(clean)
        last['_at'] = now.isoformat()
        Channel.objects.filter(pk=channel.pk).update(last_entry_id=entry_id, last_values=last)
        entry = Entry.objects.create(channel_id=channel.pk, entry_id=entry_id, created_at=now, values=clean)
    channel.last_values = last
    channel.last_entry_id = entry_id
    try:
        from . import alerts
        alerts.evaluate(channel, clean, now)
    except Exception:
        import logging
        logging.getLogger(__name__).exception('iot alerts failed')
    return entry


# ---------------------------------------------------------------- القراءة للرسوم
def series(channel, numbers, minutes, max_points=300, now=None):
    """قيم الحقول خلال آخر «minutes» دقيقة: من القراءات التفصيلية، ومن متوسطات الدقائق لما أقدم.
    يُختصر إلى max_points نقطة (متوسط كل شريحة زمنية) حتى تبقى الرسوم خفيفة."""
    now = now or timezone.now()
    since = now - timedelta(minutes=minutes)
    keys = [str(n) for n in numbers]
    points = []      # (timestamp, values)
    for minute, values in (MinuteEntry.objects.filter(channel=channel, minute__gte=since)
                           .order_by('minute').values_list('minute', 'values')):
        points.append((minute, values))
    raw_from = points[-1][0] + timedelta(minutes=1) if points else since
    for created, values in (Entry.objects.filter(channel=channel, created_at__gte=raw_from)
                            .order_by('created_at').values_list('created_at', 'values')):
        points.append((created, values))
    out = {k: [] for k in keys}
    if not points:
        return out
    span = (now - since).total_seconds()
    bucket = max(1.0, span / max_points)
    buckets = {}
    for ts, values in points:
        slot = int((ts - since).total_seconds() // bucket)
        acc = buckets.setdefault(slot, {})
        for k in keys:
            v = values.get(k)
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                s, c, t = acc.get(k, (0.0, 0, ts))
                acc[k] = (s + v, c + 1, ts)
    for slot in sorted(buckets):
        for k, (s, c, ts) in buckets[slot].items():
            out[k].append([int(ts.timestamp() * 1000), round(s / c, 4)])
    return out
