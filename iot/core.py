# -*- coding: utf-8 -*-
"""منطق مشترك بين واجهة الأجهزة ولوحة المشترك: حدود الخطة، تسجيل القيم، وسلاسل الرسوم."""

from datetime import timedelta

from django.db import transaction
from django.db.models import F, Func, Q, TextField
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
    """الأجهزة ضمن حد الخطة (الأقدم أولاً). الزائد بعد انتهاء اشتراك يتجمد ولا يُحذف،
    والحساب المؤرشف كل أجهزته متوقفة (لا كتابة ولا اتصال MQTT) حتى يعيد تفعيله."""
    if getattr(account, 'archived_at', None):
        return []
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


# ---------------------------------------------------------------- سجل القراءات (أي فترة)
class FieldText(Func):
    """قيمة حقل واحد من JSON القراءة نصاً — أخف كثيراً من جلب القاموس كله لكل صف.
    لا نستعمل values__5: مفاتيحنا أرقام فيفسّرها PostgreSQL فهرس مصفوفة ويعيد NULL."""
    output_field = TextField()

    def __init__(self, key, source='values'):
        self.key = str(key)
        super().__init__(F(source))

    def as_sql(self, compiler, connection, **extra):          # SQLite وغيره
        lhs, params = compiler.compile(self.source_expressions[0])
        return f'JSON_EXTRACT({lhs}, %s)', [*params, f'$."{self.key}"']

    def as_postgresql(self, compiler, connection, **extra):
        lhs, params = compiler.compile(self.source_expressions[0])
        return f'({lhs} ->> %s)', [*params, self.key]


def as_number(value):
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
    else:
        try:
            number = float(str(value).strip())
        except ValueError:
            return None
    if number != number or number in (float('inf'), float('-inf')):
        return None
    return number


def field_history(channel, number, start, end, max_points=500):
    """رسم حقل واحد بين وقتين: لكل شريحة زمنية المتوسط والأدنى والأعلى، مع إحصاء الفترة كلها.
    يجمع القراءات التفصيلية ومتوسطات الدقائق (لما أقدم من مدة التفصيل)، ويقطع الخط عند انقطاع الجهاز."""
    key = str(number)
    span = max(1.0, (end - start).total_seconds())
    bucket = max(1.0, span / max_points)
    buckets = {}
    stats = {'count': 0, 'min': None, 'max': None, 'sum': 0.0, 'first': None, 'last': None}

    def add(ts, raw, weight):
        value = as_number(raw)
        if value is None:
            return
        slot = int((ts - start).total_seconds() // bucket)
        acc = buckets.get(slot)
        if acc is None:
            buckets[slot] = [value * weight, weight, value, value]
        else:
            acc[0] += value * weight
            acc[1] += weight
            acc[2] = min(acc[2], value)
            acc[3] = max(acc[3], value)
        stats['count'] += weight
        stats['sum'] += value * weight
        stats['min'] = value if stats['min'] is None else min(stats['min'], value)
        stats['max'] = value if stats['max'] is None else max(stats['max'], value)
        stats['first'] = ts if stats['first'] is None or ts < stats['first'] else stats['first']
        stats['last'] = ts if stats['last'] is None or ts > stats['last'] else stats['last']

    minutes = (MinuteEntry.objects.filter(channel=channel, minute__gte=start, minute__lt=end)
               .annotate(v=FieldText(key)).values_list('minute', 'v', 'count'))
    for minute, raw, count in minutes.iterator(chunk_size=5000):
        add(minute, raw, max(1, count or 1))
    raws = (Entry.objects.filter(channel=channel, created_at__gte=start, created_at__lt=end)
            .annotate(v=FieldText(key)).values_list('created_at', 'v'))
    for created, raw in raws.iterator(chunk_size=5000):
        add(created, raw, 1)

    slots = sorted(buckets)
    gaps = sorted(b - a for a, b in zip(slots, slots[1:]))
    typical = gaps[len(gaps) // 2] if gaps else 1
    limit = max(5, typical * 4)            # فجوة أطول بكثير من المعتاد = الجهاز كان منقطعاً
    start_ms = start.timestamp() * 1000
    points, previous = [], None
    for slot in slots:
        if previous is not None and slot - previous > limit:
            points.append(None)
        s, w, lo, hi = buckets[slot]
        x = int(start_ms + (slot + 0.5) * bucket * 1000)
        points.append([x, round(s / w, 4), round(lo, 4), round(hi, 4)])
        previous = slot
    count = stats['count']
    summary = {
        'count': count,
        'min': round(stats['min'], 4) if count else None,
        'max': round(stats['max'], 4) if count else None,
        'avg': round(stats['sum'] / count, 4) if count else None,
        'first': int(stats['first'].timestamp() * 1000) if stats['first'] else None,
        'last': int(stats['last'].timestamp() * 1000) if stats['last'] else None,
    }
    return {'points': points, 'stats': summary, 'bucket': bucket}


def history_rows(channel, start, end, before=None, limit=100):
    """صفحة من جدول القراءات (الأحدث أولاً): تفصيلية، ومتوسطات دقائق لما أقدم.
    كل صف: (الوقت، رقم القراءة أو None، عدد قراءات الدقيقة أو None، القيم)."""
    upper = min(end, before) if before else end
    raws = list(Entry.objects.filter(channel=channel, created_at__gte=start, created_at__lt=upper)
                .order_by('-created_at').values_list('created_at', 'entry_id', 'values')[:limit + 1])
    mins = list(MinuteEntry.objects.filter(channel=channel, minute__gte=start, minute__lt=upper)
                .order_by('-minute').values_list('minute', 'count', 'values')[:limit + 1])
    rows = [(ts, eid, None, v) for ts, eid, v in raws] + [(ts, None, c, v) for ts, c, v in mins]
    rows.sort(key=lambda r: r[0], reverse=True)
    return rows[:limit], len(rows) > limit


def iter_history(channel, start=None, end=None):
    """كل القراءات المحفوظة تصاعدياً (للتصدير): متوسطات الدقائق والتفصيلية مدموجة حسب الوقت."""
    import heapq
    raws = Entry.objects.filter(channel=channel)
    mins = MinuteEntry.objects.filter(channel=channel)
    if start:
        raws, mins = raws.filter(created_at__gte=start), mins.filter(minute__gte=start)
    if end:
        raws, mins = raws.filter(created_at__lt=end), mins.filter(minute__lt=end)
    a = ((ts, None, c, v) for ts, c, v in
         mins.order_by('minute').values_list('minute', 'count', 'values').iterator(chunk_size=2000))
    b = ((ts, eid, None, v) for ts, eid, v in
         raws.order_by('created_at').values_list('created_at', 'entry_id', 'values').iterator(chunk_size=2000))
    return heapq.merge(a, b, key=lambda r: r[0])
