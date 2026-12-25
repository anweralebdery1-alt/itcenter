# -*- coding: utf-8 -*-
"""واجهة الأجهزة — بنفس صيغة روابط ThingSpeak تحت /iot/api/ فتعمل أمثلته بتغيير العنوان فقط.

  كتابة:  /iot/api/update?api_key=مفتاح_الكتابة&field1=23.5&field2=60      ← رقم القراءة أو 0
  تحكم:   /iot/api/control?api_key=مفتاح_الكتابة                             ← {"field4": 1, ...}
  آخر قيمة: /iot/api/channels/<id>/fields/<n>/last.txt?api_key=...
  التاريخ: /iot/api/channels/<id>/feeds.json?api_key=...&results=100
  السجل:   /iot/api/channels/<id>/history.json?api_key=...&from=&to=&field=3   ← رسم (متوسط/أدنى/أعلى) + جدول بصفحات

تُقبل GET وPOST (نموذج أو JSON) والمفتاح في الرابط أو الترويسة X-THINGSPEAKAPIKEY.
حدود الخطة: أقل فترة بين إرسالين لكل جهاز (429 + Retry-After)، والحقول خارج الحد تتجاهَل.
"""

import json

from django.http import HttpResponse, JsonResponse
from django.views.decorators.csrf import csrf_exempt

from . import core
from .models import Channel, ChannelField

MAX_RESULTS = 1000


def _params(request):
    data = {}
    data.update(request.GET.items())
    if request.method == 'POST':
        if (request.content_type or '').startswith('application/json'):
            try:
                body = json.loads(request.body.decode('utf-8') or '{}')
                if isinstance(body, dict):
                    data.update({k: v for k, v in body.items() if not isinstance(v, (dict, list))})
            except (ValueError, UnicodeDecodeError):
                pass
        else:
            data.update(request.POST.items())
    return data


def _key(request, data):
    return str(data.get('api_key') or data.get('key') or request.headers.get('X-Thingspeakapikey')
               or request.headers.get('X-Api-Key') or '').strip().upper()


def _text(body, status=200, **headers):
    response = HttpResponse(str(body), status=status, content_type='text/plain; charset=utf-8')
    for name, value in headers.items():
        response[name.replace('_', '-')] = value
    response['Access-Control-Allow-Origin'] = '*'
    return response


def _json(payload, status=200, **headers):
    response = JsonResponse(payload, status=status, json_dumps_params={'ensure_ascii': False})
    for name, value in headers.items():
        response[name.replace('_', '-')] = value
    response['Access-Control-Allow-Origin'] = '*'
    return response


def _channel_for_write(key):
    if not key:
        return None
    return Channel.objects.select_related('account', 'account__plan').filter(write_key=key).first()


def _channel_for_read(pk, key):
    if not key:
        return None
    channel = Channel.objects.select_related('account', 'account__plan').filter(pk=pk).first()
    if channel and key in (channel.read_key, channel.write_key):
        return channel
    return None


def _is_active(channel, plan):
    return channel.pk in core.active_channel_ids(channel.account, plan)


@csrf_exempt
def update(request):
    """إرسال قراءات من الجهاز."""
    data = _params(request)
    channel = _channel_for_write(_key(request, data))
    if channel is None:
        return _text('0', status=401)
    plan = channel.account.effective_plan()
    if not _is_active(channel, plan):
        return _text('0', status=403)
    try:
        core.take_slot(channel.pk, plan.min_interval)
    except core.RateLimited as limited:
        return _text('0', status=429, Retry_After=str(int(limited.wait + 0.99)))
    fields = core.active_numbers(channel, plan)
    values = {}
    for name, raw in data.items():
        if not name.startswith('field'):
            continue
        try:
            number = int(name[5:])
        except ValueError:
            continue
        if number in fields:
            value = core.clean_value(raw)
            if value is not None:
                values[number] = value
    entry = core.record(channel, values)
    if entry is None:
        return _text('0', status=400)
    return _text(entry.entry_id)


@csrf_exempt
def control(request):
    """قيم حقول التحكم (الأزرار والمنزلقات) ليقرأها الجهاز ويتصرف."""
    data = _params(request)
    channel = _channel_for_write(_key(request, data))
    if channel is None:
        return _json({'error': 'Invalid API key'}, status=401)
    plan = channel.account.effective_plan()
    if not _is_active(channel, plan):
        return _json({'error': 'This device is outside your plan limit'}, status=403)
    try:
        core.take_slot(channel.pk, plan.min_interval, field='last_read_at')
    except core.RateLimited as limited:
        return _json({'error': 'Too fast for your plan', 'retry_after': limited.wait}, status=429,
                     Retry_After=str(int(limited.wait + 0.99)))
    fields = core.active_numbers(channel, plan)
    last = channel.last_values or {}
    return _json({f'field{n}': last.get(str(n)) for n, f in fields.items() if f.kind == ChannelField.CONTROL})


def _feed_row(entry_id, created, values, numbers):
    row = {'created_at': created, 'entry_id': entry_id}
    for n in numbers:
        value = values.get(str(n))
        row[f'field{n}'] = None if value is None else str(value)
    return row


def _read_guard(request, pk, min_interval=None):
    data = _params(request)
    channel = _channel_for_read(pk, _key(request, data))
    if channel is None:
        return None, None, None, _json({'error': 'Invalid API key'}, status=401)
    plan = channel.account.effective_plan()
    if not _is_active(channel, plan):
        return None, None, None, _json({'error': 'This device is outside your plan limit'}, status=403)
    try:
        core.take_slot(channel.pk, max(plan.min_interval, min_interval or 0), field='last_read_at')
    except core.RateLimited as limited:
        return None, None, None, _json({'error': 'Too fast for your plan', 'retry_after': limited.wait}, status=429,
                                       Retry_After=str(int(limited.wait + 0.99)))
    return channel, plan, data, None


def _channel_meta(channel, fields):
    meta = {'id': channel.pk, 'name': channel.name, 'description': channel.description,
            'last_entry_id': channel.last_entry_id}
    for n, f in fields.items():
        meta[f'field{n}'] = f.name
    return meta


def _results(data):
    try:
        return max(1, min(MAX_RESULTS, int(data.get('results') or 100)))
    except (TypeError, ValueError):
        return 100


def feeds(request, pk):
    channel, plan, data, error = _read_guard(request, pk)
    if error:
        return error
    fields = core.active_numbers(channel, plan)
    rows = list(channel.entries.order_by('-created_at').values_list('entry_id', 'created_at', 'values')[:_results(data)])
    rows.reverse()
    return _json({'channel': _channel_meta(channel, fields),
                  'feeds': [_feed_row(e, c.isoformat(), v, fields) for e, c, v in rows]})


def feeds_last(request, pk):
    channel, plan, data, error = _read_guard(request, pk)
    if error:
        return error
    fields = core.active_numbers(channel, plan)
    last = channel.last_values or {}
    return _json(_feed_row(channel.last_entry_id, last.get('_at'), last, fields))


def field_feed(request, pk, number):
    channel, plan, data, error = _read_guard(request, pk)
    if error:
        return error
    fields = core.active_numbers(channel, plan)
    if number not in fields:
        return _json({'error': 'Field not found'}, status=404)
    rows = list(channel.entries.order_by('-created_at').values_list('entry_id', 'created_at', 'values')[:_results(data)])
    rows.reverse()
    return _json({'channel': _channel_meta(channel, fields),
                  'feeds': [_feed_row(e, c.isoformat(), v, [number]) for e, c, v in rows if str(number) in v]})


def field_last(request, pk, number, fmt='txt'):
    channel, plan, data, error = _read_guard(request, pk)
    if error:
        return error
    fields = core.active_numbers(channel, plan)
    if number not in fields:
        return _text('', status=404) if fmt == 'txt' else _json({'error': 'Field not found'}, status=404)
    last = channel.last_values or {}
    value = last.get(str(number))
    if fmt == 'txt':
        return _text('' if value is None else value)
    return _json({'created_at': last.get('_at'), 'entry_id': channel.last_entry_id,
                  f'field{number}': None if value is None else str(value)})


HISTORY_MAX_DAYS = 92
HISTORY_INTERVAL = 2      # ثانيتان على الأقل بين طلبين: يقرأ كل قراءات الفترة


def history(request, pk):
    """سجل الجهاز لأي فترة بمفتاح القراءة (للوحات خارجية): نفس بيانات صفحة «السجل» في المنصة.
    part=chart (رسم حقل: متوسط/أدنى/أعلى + إحصاء) أو rows (جدول الأحدث أولاً، before للأقدم) أو all."""
    channel, plan, data, error = _read_guard(request, pk, min_interval=HISTORY_INTERVAL)
    if error:
        return error
    from datetime import datetime, timedelta, timezone as dt_tz
    from .views import _range
    start, end = _range(request)
    start = max(start, end - timedelta(days=HISTORY_MAX_DAYS))
    fields = core.active_numbers(channel, plan)
    keys = {str(n) for n in fields}
    part = data.get('part') or 'all'
    out = {'from': int(start.timestamp() * 1000), 'to': int(end.timestamp() * 1000),
           'fields': {str(n): {'name': f.name, 'unit': f.unit, 'kind': f.kind} for n, f in sorted(fields.items())}}
    if part in ('all', 'chart'):
        try:
            number = int(data.get('field') or 0)
        except (TypeError, ValueError):
            number = 0
        if number not in fields:
            number = next((n for n, f in sorted(fields.items()) if f.kind == ChannelField.SENSOR), None)
        out['field'] = number
        out['chart'] = core.field_history(channel, number, start, end) if number else None
    if part in ('all', 'rows'):
        before = None
        try:
            if data.get('before'):
                before = datetime.fromtimestamp(int(data['before']) / 1000, tz=dt_tz.utc)
        except (TypeError, ValueError, OverflowError, OSError):
            before = None
        rows, more = core.history_rows(channel, start, end, before=before)
        out['rows'] = [{'t': int(ts.timestamp() * 1000), 'id': eid, 'avg': count,
                        'v': {k: v for k, v in (values or {}).items() if k in keys}}
                       for ts, eid, count, values in rows]
        out['more'] = more
        out['next'] = out['rows'][-1]['t'] if more and out['rows'] else None
    return _json(out)
