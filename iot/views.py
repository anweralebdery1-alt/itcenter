# -*- coding: utf-8 -*-
"""صفحات المشترك: الأجهزة وحقولها ومفاتيحها، اللوحات وأدواتها، البيانات الحية، والاشتراك."""

import csv
import json
from datetime import timedelta
from functools import wraps
from urllib.parse import quote

from django.conf import settings
from django.contrib import messages
from django.db.models import Max
from django.http import Http404, HttpResponse, JsonResponse, StreamingHttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from store.models import Customer

from . import core, mqtt
from .models import (AlertLog, AlertRule, Channel, ChannelField, CustomerPush, Dashboard, IotAccount, IotPayment,
                     IotPlan, IotSettings, Schedule, Widget, archive_days, grace_days)

MONTH_CHOICES = (1, 3, 6, 12)
CHART_WINDOWS = ((10, '10 min'), (60, '1 hour'), (360, '6 hours'), (1440, '1 day'), (10080, '1 week'),
                 (43200, '1 month'), (129600, '3 months'))
MAX_FIELD_NUMBER = 50


def _base(request):
    from store.views import _base_context
    return _base_context(request)


def _account(request):
    phone = request.session.get('customer_phone')
    if not phone:
        return None
    customer, _ = Customer.objects.get_or_create(phone=phone)
    account, _ = IotAccount.objects.select_related('plan', 'customer').get_or_create(customer=customer)
    return account


def iot_login_required(view):
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        account = _account(request)
        if account is None:
            if request.method == 'POST' or request.headers.get('Accept', '').startswith('application/json'):
                return JsonResponse({'ok': False, 'error': 'Please sign in first'}, status=401)
            request.session['login_next'] = request.get_full_path()
            return redirect('/account/?next=' + quote(request.get_full_path()))
        now = timezone.now()
        if not account.last_seen_at or now - account.last_seen_at > timedelta(hours=1):
            IotAccount.objects.filter(pk=account.pk).update(last_seen_at=now)    # نشاط يمنع الأرشفة
            account.last_seen_at = now
        request.iot = account
        return view(request, *args, **kwargs)
    return wrapper


def _json_body(request):
    try:
        data = json.loads(request.body.decode('utf-8') or '{}')
    except (ValueError, UnicodeDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _num(value):
    """«12.5» أو «12,5» (فاصلة عشرية عربية) أو «1,250.5» (فاصل آلاف) → رقم."""
    try:
        text = str(value).strip().replace('٫', '.').replace('٬', '')
        if ',' in text and '.' not in text and text.count(',') == 1 and len(text.split(',')[1]) != 3:
            text = text.replace(',', '.')          # 12,5 → 12.5
        text = text.replace(',', '')
        return float(text) if text != '' else None
    except (TypeError, ValueError):
        return None


def _server():
    return 'itcenterstore.com'


def _when(iso):
    """«2026-12-23 14:05:09» بتوقيت بغداد من الطابع المحفوظ."""
    from django.utils.dateparse import parse_datetime
    dt = parse_datetime(iso) if iso else None
    return timezone.localtime(dt).strftime('%Y-%m-%d %H:%M:%S') if dt else ''


# ---------------------------------------------------------------- الصفحة التعريفية
def landing(request):
    context = _base(request)
    context.update({
        'plans': IotPlan.objects.filter(is_active=True),
        'logged_in': bool(request.session.get('customer_phone')),
    })
    return render(request, 'iot/landing.html', context)


def terms(request):
    """شروط الاستخدام — يوافق عليها المشترك قبل إرسال وصل الدفع."""
    context = _base(request)
    context.update({
        'free': IotPlan.free(), 'paid_plans': IotPlan.objects.filter(is_active=True, price_iqd__gt=0),
        'grace_days': grace_days(), 'archive_months': max(1, round(archive_days() / 30)),
        'logged_in': bool(request.session.get('customer_phone')),
    })
    return render(request, 'iot/terms.html', context)


AI_PROMPT = ('I use the ITCenter IoT platform (guide attached). I have an ESP32 with a DHT22 sensor on pin 4. '
             'Send temperature to field1 and humidity to field2, and let a dashboard button on field3 switch a relay on pin 26. '
             'Write the full code with the ITCenterIoT library and explain the wiring.')


def ai_guide(request):
    """دليل Markdown للمساعدات الذكية (ChatGPT / Claude / Gemini) — عام، وبلا مفاتيح أبداً.
    ?channel=<pk> لصاحب الجهاز فقط: يضيف رقم الجهاز وحقوله. يُقدَّم أيضاً على /iot/llms.txt."""
    from django.template.loader import render_to_string
    channel, fields, plan = None, [], IotPlan.free()
    account = _account(request) if request.session.get('customer_phone') else None
    if account:
        plan = account.effective_plan()
        try:
            pk = int(request.GET.get('channel') or 0)
        except ValueError:
            pk = 0
        channel = Channel.objects.filter(pk=pk, account=account).first() if pk else None
        if channel:
            fields = list(channel.fields.all())
    text = render_to_string('iot/ai_guide.md', {
        'base': f'https://{_server()}', 'mqtt_host': getattr(settings, 'IOT_MQTT_PUBLIC_HOST', _server()),
        'plans': IotPlan.objects.filter(is_active=True), 'plan': plan, 'channel': channel, 'fields': fields,
        'channel_id': channel.pk if channel else 'YOUR_DEVICE_ID',
        'interval_ms': int(max(plan.min_interval, 1) * 1000),
    })
    response = HttpResponse(text, content_type='text/markdown; charset=utf-8')
    if request.GET.get('download'):
        name = f'itcenter-iot-device-{channel.pk}.md' if channel else 'itcenter-iot-ai-guide.md'
        response['Content-Disposition'] = f'attachment; filename="{name}"'
    response['X-Robots-Tag'] = 'noindex'
    return response


@iot_login_required
def help_page(request):
    account = request.iot
    context = _base(request)
    context.update({'account': account, 'plan': account.effective_plan(),
                    'channels': list(account.channels.all()), 'ai_prompt': AI_PROMPT})
    return render(request, 'iot/help.html', context)


# ---------------------------------------------------------------- لوحة المشترك
@iot_login_required
def app_home(request):
    account = request.iot
    plan = account.effective_plan()
    if request.method == 'POST':
        action = request.POST.get('action')
        name = (request.POST.get('name') or '').strip()[:80]
        stats = core.usage(account, plan)
        if action == 'new_channel':
            if stats['channels'] >= plan.max_channels:
                messages.error(request, f'Your plan allows {plan.max_channels} device(s) — upgrade to add more.')
            else:
                channel = Channel.objects.create(account=account, name=name or f'Device {stats["channels"] + 1}')
                if stats['fields'] < plan.max_fields:
                    ChannelField.objects.create(channel=channel, number=1, name='Sensor 1')
                return redirect(reverse('iot:channel', args=[channel.pk]) + '#connect')
        elif action == 'unarchive' and account.archived_at:
            account.archived_at = None
            account.save(update_fields=['archived_at'])
            from django.db import transaction
            transaction.on_commit(mqtt.write_auth_files)        # يعود اتصال أجهزته بالوسيط
            messages.success(request, 'Your account is active again — your devices can send data.')
        elif action == 'new_dashboard':
            if stats['dashboards'] >= plan.max_dashboards:
                messages.error(request, f'Your plan allows {plan.max_dashboards} dashboard(s).')
            else:
                dashboard = Dashboard.objects.create(account=account, name=name or 'My dashboard')
                return redirect('iot:dashboard', pk=dashboard.pk)
        return redirect('iot:app')
    active = set(core.active_channel_ids(account, plan))
    channels = list(account.channels.prefetch_related('fields'))
    for channel in channels:
        channel.frozen = channel.pk not in active
        channel.online = channel.is_online(plan.min_interval)
        last = channel.last_values or {}
        channel.last_at = last.get('_at')
        channel.vals = [(f, last.get(f.key)) for f in channel.fields.all()]
    context = _base(request)
    context.update({
        'account': account, 'plan': plan, 'usage': core.usage(account, plan), 'channels': channels,
        'dashboards': account.dashboards.all(),
        'payments': account.payments.select_related('plan')[:5],
        'expiring': account.paid_active() and account.days_left() <= 7,
        'grace': account.grace_until() if account.in_grace() else None,
        'alert_logs': account.alert_logs.all()[:8],
        'push_count': account.push_subs.count(),
        'vapid_public_key': getattr(settings, 'VAPID_PUBLIC_KEY', ''),
    })
    return render(request, 'iot/app.html', context)


def _own_channel(request, pk):
    return get_object_or_404(Channel.objects.select_related('account'), pk=pk, account=request.iot)


@iot_login_required
def channel_detail(request, pk):
    account = request.iot
    channel = _own_channel(request, pk)
    plan = account.effective_plan()
    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'info':
            channel.name = (request.POST.get('name') or channel.name).strip()[:80]
            channel.description = (request.POST.get('description') or '').strip()[:250]
            channel.save(update_fields=['name', 'description'])
            messages.success(request, 'Device saved')
        elif action == 'field':
            _save_field(request, channel, plan)
        elif action == 'delete_field':
            field = channel.fields.filter(pk=request.POST.get('field')).first()
            if field:
                field.delete()
                messages.success(request, 'Field deleted')
        elif action == 'regen':
            from .models import new_key
            which = request.POST.get('which')
            if which == 'write':
                channel.write_key = new_key()
            else:
                channel.read_key = new_key()
            channel.save(update_fields=['write_key', 'read_key'])
            messages.success(request, 'New key created — update it in your device code')
        elif action in ('add_alert', 'delete_alert', 'toggle_alert'):
            _alert_action(request, channel, plan, action)
        elif action in ('add_schedule', 'delete_schedule', 'toggle_schedule'):
            _schedule_action(request, channel, plan, action)
        elif action == 'delete_channel' and request.POST.get('confirm') == channel.name:
            channel.delete()
            messages.success(request, 'Device and all its data deleted')
            return redirect('iot:app')
        tab = {'info': 'settings', 'field': 'fields', 'delete_field': 'fields', 'regen': 'connect',
               'add_alert': 'alerts', 'delete_alert': 'alerts', 'toggle_alert': 'alerts',
               'add_schedule': 'schedules', 'delete_schedule': 'schedules',
               'toggle_schedule': 'schedules'}.get(action, 'overview')
        return redirect(reverse('iot:channel', args=[channel.pk]) + '#' + tab)   # يبقى على نفس التبويب
    allowed = core.active_field_ids(account, plan)
    fields = list(channel.fields.all())
    last = channel.last_values or {}
    for field in fields:
        field.frozen = field.pk not in allowed
        field.last = last.get(field.key)
    used_numbers = {f.number for f in fields}
    context = _base(request)
    context.update({
        'account': account, 'plan': plan, 'channel': channel, 'fields': fields,
        'usage': core.usage(account, plan), 'kinds': ChannelField.KINDS,
        'next_number': next((n for n in range(1, MAX_FIELD_NUMBER + 1) if n not in used_numbers), None),
        'frozen': channel.pk not in core.active_channel_ids(account, plan),
        'server': _server(), 'last_at': _when(last.get('_at')),
        'interval_ms': int(max(plan.min_interval, 1) * 1000),
        'sensor_field': next((f for f in fields if f.kind == ChannelField.SENSOR), None),
        'control_field': next((f for f in fields if f.kind == ChannelField.CONTROL), None),
        'recent': list(channel.entries.order_by('-created_at')[:15]),
        'online': channel.is_online(plan.min_interval),
        'alerts': list(channel.alerts.select_related('field')),
        'alert_kinds': AlertRule.KINDS, 'alert_used': account.alerts.count(),
        'schedules': list(Schedule.objects.filter(field__channel=channel).select_related('field')),
        'schedule_used': account.schedules.count(), 'day_names': list(enumerate(Schedule.DAY_NAMES)),
        'mqtt_host': getattr(settings, 'IOT_MQTT_PUBLIC_HOST', _server()),
        'mqtt_on': mqtt.enabled(),
        'control_fields': [f for f in fields if f.kind == ChannelField.CONTROL and not f.frozen],
    })
    return render(request, 'iot/channel.html', context)


def _alert_action(request, channel, plan, action):
    account = channel.account
    if action == 'add_alert':
        if account.alerts.count() >= plan.max_alerts:
            messages.error(request, f'Your plan allows {plan.max_alerts} alert(s) — upgrade to add more.')
            return
        kind = request.POST.get('kind')
        if kind not in dict(AlertRule.KINDS):
            messages.error(request, 'Choose the alert type')
            return
        threshold = _num(request.POST.get('threshold'))
        field = None
        if kind == AlertRule.OFFLINE:
            threshold = max(1.0, threshold or 5.0)
        else:
            field = channel.fields.filter(pk=request.POST.get('field') or 0).first()
            if field is None or threshold is None:
                messages.error(request, 'Choose a field and enter a value')
                return
        try:
            cooldown = max(1, min(1440, int(request.POST.get('cooldown') or 15)))
        except ValueError:
            cooldown = 15
        AlertRule.objects.create(account=account, channel=channel, field=field, kind=kind,
                                 threshold=threshold, cooldown=cooldown)
        messages.success(request, 'Alert added — make sure phone notifications are enabled in My IoT.')
        return
    rule = channel.alerts.filter(pk=request.POST.get('rule') or 0).first()
    if rule and action == 'delete_alert':
        rule.delete()
    elif rule:
        rule.enabled = not rule.enabled
        rule.active = False
        rule.save(update_fields=['enabled', 'active'])


def _schedule_action(request, channel, plan, action):
    account = channel.account
    if action == 'add_schedule':
        if account.schedules.count() >= plan.max_schedules:
            messages.error(request, 'Schedules are available on the Pro plan.' if plan.max_schedules == 0
                           else f'Your plan allows {plan.max_schedules} schedule(s).')
            return
        field = channel.fields.filter(pk=request.POST.get('field') or 0, kind=ChannelField.CONTROL).first()
        from datetime import datetime
        try:
            at = datetime.strptime((request.POST.get('at') or '').strip(), '%H:%M').time()
        except ValueError:
            at = None
        days = ''.join(sorted(set(d for d in request.POST.getlist('days') if d in '0123456')))
        value = (request.POST.get('value') or '').strip()[:64]
        if not field or not at or not days or value == '':
            messages.error(request, 'Choose the control field, time, days and value')
            return
        Schedule.objects.create(account=account, field=field, at=at, days=days, value=value)
        messages.success(request, 'Schedule added')
        return
    schedule = Schedule.objects.filter(pk=request.POST.get('schedule') or 0, field__channel=channel).first()
    if schedule and action == 'delete_schedule':
        schedule.delete()
    elif schedule:
        schedule.enabled = not schedule.enabled
        schedule.save(update_fields=['enabled'])


def _save_field(request, channel, plan):
    field = channel.fields.filter(pk=request.POST.get('field') or 0).first()
    if field is None:
        if core.usage(channel.account, plan)['fields'] >= plan.max_fields:
            messages.error(request, f'Your plan allows {plan.max_fields} fields (sensor and control together) — upgrade for more.')
            return
        try:
            number = int(request.POST.get('number') or 0)
        except ValueError:
            number = 0
        if not 1 <= number <= MAX_FIELD_NUMBER or channel.fields.filter(number=number).exists():
            messages.error(request, 'Invalid or already used field number')
            return
        field = ChannelField(channel=channel, number=number)
    field.name = (request.POST.get('name') or f'Field {field.number}').strip()[:60]
    field.kind = request.POST.get('kind') if request.POST.get('kind') in dict(ChannelField.KINDS) else field.kind
    field.unit = (request.POST.get('unit') or '').strip()[:15]
    field.min_value = _num(request.POST.get('min_value'))
    field.max_value = _num(request.POST.get('max_value'))
    field.save()
    messages.success(request, f'Field field{field.number} saved')


class _Echo:
    def write(self, value):
        return value


def _parse_when(text):
    """«2026-12-24T14:30» أو «2026-12-24» بتوقيت بغداد ← وقت واعٍ بالمنطقة (أو None)."""
    from django.utils.dateparse import parse_date, parse_datetime
    text = (text or '').strip().replace(' ', 'T')
    if not text:
        return None
    try:
        dt = parse_datetime(text)
        if dt is None:
            day = parse_date(text)
            if day is None:
                return None
            from datetime import datetime
            dt = datetime(day.year, day.month, day.day)
    except ValueError:
        return None
    return timezone.make_aware(dt) if timezone.is_naive(dt) else dt


def _range(request, default_hours=24):
    now = timezone.now()
    end = _parse_when(request.GET.get('to')) or now
    start = _parse_when(request.GET.get('from')) or end - timedelta(hours=default_hours)
    if start > end:
        start, end = end, start
    return start, end


def _row_values(values, fields):
    return ['' if values.get(f.key) is None else values.get(f.key) for f in fields]


@iot_login_required
def export_csv(request, pk):
    """ملف Excel (CSV) لكل القراءات المحفوظة أو لفترة: التفصيلية + متوسطات الدقائق لما أقدم."""
    channel = _own_channel(request, pk)
    plan = request.iot.effective_plan()
    if not plan.export:
        messages.error(request, 'Data export is available on paid plans')
        return redirect('iot:channel', pk=channel.pk)
    fields = list(channel.fields.all())
    start = _parse_when(request.GET.get('from'))
    end = _parse_when(request.GET.get('to'))

    def rows():
        writer = csv.writer(_Echo())
        yield '\ufeff'      # ليفتح Excel العربية صحيحة
        yield writer.writerow(['created_at', 'entry_id', 'type'] + [f'field{f.number} {f.name}' for f in fields])
        for ts, entry_id, count, values in core.iter_history(channel, start, end):
            kind = 'reading' if entry_id is not None else f'minute avg ({count})'
            yield writer.writerow([timezone.localtime(ts).strftime('%Y-%m-%d %H:%M:%S'),
                                   entry_id if entry_id is not None else '', kind]
                                  + _row_values(values or {}, fields))

    name = f'channel-{channel.pk}'
    if start or end:
        name += '_' + '_'.join(timezone.localtime(t).strftime('%Y%m%d-%H%M') for t in (start, end) if t)
    response = StreamingHttpResponse(rows(), content_type='text/csv; charset=utf-8')
    response['Content-Disposition'] = f'attachment; filename="{name}.csv"'
    return response


# ---------------------------------------------------------------- سجل القراءات
@iot_login_required
def channel_history(request, pk):
    account = request.iot
    channel = _own_channel(request, pk)
    plan = account.effective_plan()
    fields = list(channel.fields.all())
    numeric = [f for f in fields if f.kind == ChannelField.SENSOR] + \
              [f for f in fields if f.kind == ChannelField.CONTROL]
    oldest = [t for t in (channel.minutes.order_by('minute').values_list('minute', flat=True).first(),
                          channel.entries.order_by('created_at').values_list('created_at', flat=True).first()) if t]
    context = _base(request)
    context.update({
        'account': account, 'plan': plan, 'channel': channel, 'fields': fields, 'chart_fields': numeric,
        'oldest': min(oldest) if oldest else None,
        'keep_days': account.retention_plan().keep_days, 'raw_days': account.retention_plan().raw_days,
        'fields_json': [{'number': f.number, 'key': f.key, 'name': f.name, 'unit': f.unit} for f in fields],
    })
    return render(request, 'iot/history.html', context)


@iot_login_required
def channel_history_data(request, pk):
    """JSON لصفحة السجل: part=chart (رسم حقل + إحصاء) و/أو part=rows (صفحة جدول، before للأقدم)."""
    channel = _own_channel(request, pk)
    start, end = _range(request)
    part = request.GET.get('part') or 'all'
    out = {'from': int(start.timestamp() * 1000), 'to': int(end.timestamp() * 1000)}
    if part in ('all', 'chart'):
        try:
            number = int(request.GET.get('field') or 0)
        except ValueError:
            number = 0
        field = channel.fields.filter(number=number).first() or channel.fields.first()
        out['field'] = field.number if field else None
        out['chart'] = core.field_history(channel, field.number, start, end) if field else None
    if part in ('all', 'rows'):
        before = None
        try:
            if request.GET.get('before'):
                from datetime import datetime, timezone as dt_tz
                before = datetime.fromtimestamp(int(request.GET['before']) / 1000, tz=dt_tz.utc)
        except (ValueError, OverflowError, OSError):
            before = None
        rows, more = core.history_rows(channel, start, end, before=before)
        out['rows'] = [{'t': int(ts.timestamp() * 1000), 'id': eid, 'avg': count, 'v': values or {}}
                       for ts, eid, count, values in rows]
        out['more'] = more
        out['next'] = out['rows'][-1]['t'] if more and out['rows'] else None
    return JsonResponse(out, json_dumps_params={'ensure_ascii': False})


# ---------------------------------------------------------------- اللوحات
def _own_dashboard(request, pk):
    return get_object_or_404(Dashboard, pk=pk, account=request.iot)


def _widget_json(widget):
    field = widget.field
    return {'id': widget.id, 'kind': widget.kind, 'title': widget.title or field.name, 'wide': widget.wide,
            'field': field.pk, 'number': field.number, 'channel': field.channel_id,
            'channel_name': field.channel.name, 'unit': field.unit,
            'min': field.min_value, 'max': field.max_value, 'options': widget.options or {}}


@iot_login_required
def dashboard_view(request, pk):
    account = request.iot
    dashboard = _own_dashboard(request, pk)
    plan = account.effective_plan()
    if request.method == 'POST':
        return _dashboard_action(request, dashboard, plan)
    widgets = list(dashboard.widgets.select_related('field', 'field__channel'))
    fields = list(ChannelField.objects.filter(channel__account=account).select_related('channel'))
    allowed = core.active_field_ids(account, plan)
    max_minutes = plan.keep_days * 1440
    live = None
    if plan.realtime and mqtt.ws_url():
        # المتصفح يشترك في channels/<id>/live بمستخدم مشاهدة للقراءة فقط (لا مفتاح كتابة في الصفحة)
        active = core.active_channel_ids(account, plan)
        live = {'url': mqtt.ws_url(), 'channels': {
            str(c.pk): {'user': mqtt.viewer_user(c.pk), 'key': c.read_key}
            for c in account.channels.filter(pk__in=active)}}
    context = _base(request)
    context.update({
        'account': account, 'plan': plan, 'dashboard': dashboard,
        'widgets_json': [_widget_json(w) for w in widgets],
        'fields_json': [{'id': f.pk, 'label': f'{f.channel.name} · field{f.number} {f.name}', 'kind': f.kind,
                         'frozen': f.pk not in allowed} for f in fields],
        'kinds': list(Widget.KINDS), 'windows': [(m, label) for m, label in CHART_WINDOWS if m <= max_minutes],
        'interval': max(plan.min_interval, 1),
        'dashboards': account.dashboards.all(),
        'live': live, 'realtime': plan.realtime,
    })
    return render(request, 'iot/dashboard.html', context)


def _dashboard_action(request, dashboard, plan):
    data = _json_body(request)
    action = data.get('action')
    if action == 'add':
        field = ChannelField.objects.filter(pk=data.get('field'), channel__account=request.iot).select_related('channel').first()
        kind = data.get('kind')
        if not field or kind not in dict(Widget.KINDS):
            return JsonResponse({'ok': False, 'error': 'Choose a field and a widget type'}, status=400)
        if kind == 'live' and not plan.realtime:
            return JsonResponse({'ok': False, 'error': 'The live chart is available on the Pro plan'}, status=400)
        if kind in Widget.CONTROL_KINDS and field.kind != ChannelField.CONTROL:
            return JsonResponse({'ok': False, 'error': 'Control widgets need a control field — change the field type on the device page'},
                                status=400)
        if dashboard.widgets.count() >= 40:
            return JsonResponse({'ok': False, 'error': 'This dashboard has the maximum number of widgets'}, status=400)
        options = {}
        for key in ('minutes', 'threshold', 'on', 'off', 'value', 'color', 'step', 'seconds'):
            if data.get(key) not in (None, ''):
                options[key] = data.get(key)
        sort = (dashboard.widgets.aggregate(m=Max('sort'))['m'] or 0) + 1
        widget = Widget.objects.create(dashboard=dashboard, field=field, kind=kind, wide=bool(data.get('wide')),
                                       title=str(data.get('title') or '')[:60], options=options, sort=sort)
        return JsonResponse({'ok': True, 'widget': _widget_json(widget)})
    if action in ('delete', 'move', 'resize'):
        widget = dashboard.widgets.filter(pk=data.get('widget')).first()
        if not widget:
            return JsonResponse({'ok': False, 'error': 'Widget not found'}, status=404)
        if action == 'delete':
            widget.delete()
        elif action == 'resize':
            widget.wide = not widget.wide
            widget.save(update_fields=['wide'])
        else:
            items = list(dashboard.widgets.all())
            index = items.index(widget)
            target = index + (1 if data.get('dir') == 'down' else -1)
            if 0 <= target < len(items):
                items[index], items[target] = items[target], items[index]
                for i, w in enumerate(items):
                    if w.sort != i:
                        Widget.objects.filter(pk=w.pk).update(sort=i)
        return JsonResponse({'ok': True})
    if action == 'rename':
        dashboard.name = str(data.get('name') or dashboard.name).strip()[:80]
        dashboard.save(update_fields=['name'])
        return JsonResponse({'ok': True})
    if action == 'delete_dashboard':
        dashboard.delete()
        return JsonResponse({'ok': True, 'redirect': reverse('iot:app')})
    return JsonResponse({'ok': False, 'error': 'Unknown action'}, status=400)


@iot_login_required
def dashboard_data(request, pk):
    """آخر القيم لكل أداة (خفيف جداً — يُطلب كل دورة)، وسلاسل الرسوم عند الطلب فقط."""
    account = request.iot
    dashboard = _own_dashboard(request, pk)
    plan = account.effective_plan()
    allowed = core.active_field_ids(account, plan)
    widgets = list(dashboard.widgets.select_related('field', 'field__channel'))
    wanted = {int(x) for x in request.GET.get('series', '').split(',') if x.strip().isdigit()}
    max_minutes = plan.keep_days * 1440
    out = []
    for w in widgets:
        last = w.field.channel.last_values or {}
        row = {'id': w.id, 'value': last.get(w.field.key), 'at': last.get('_at'),
               'frozen': w.field_id not in allowed}
        if w.id in wanted and w.kind == 'chart' and not row['frozen']:
            try:
                minutes = int((w.options or {}).get('minutes') or 60)
            except (TypeError, ValueError):
                minutes = 60
            minutes = max(5, min(minutes, max_minutes))
            row['series'] = core.series(w.field.channel, [w.field.number], minutes).get(w.field.key, [])
        out.append(row)
    return JsonResponse({'ok': True, 'interval': max(plan.min_interval, 1), 'widgets': out,
                         'now': timezone.now().isoformat()})


@require_POST
@iot_login_required
def control_set(request, pk):
    """زر/مفتاح/منزلق من اللوحة: يكتب قيمة حقل التحكم فيقرأها الجهاز."""
    account = request.iot
    field = get_object_or_404(ChannelField.objects.select_related('channel'), pk=pk, channel__account=account)
    if field.kind != ChannelField.CONTROL:
        return JsonResponse({'ok': False, 'error': 'This field is read-only'}, status=400)
    if field.pk not in core.active_field_ids(account):
        return JsonResponse({'ok': False, 'error': 'This field is outside your plan limit'}, status=403)
    body = _json_body(request)
    value = core.clean_value(body.get('value'))
    if value is None:
        return JsonResponse({'ok': False, 'error': 'Empty value'}, status=400)
    if isinstance(value, (int, float)):
        if field.min_value is not None and value < field.min_value:
            value = field.min_value
        if field.max_value is not None and value > field.max_value:
            value = field.max_value
        value = core.clean_value(value)       # 1.0 → 1
    entry = core.record(field.channel, {field.number: value})
    # فوري للأجهزة المتصلة بـ MQTT. زر الضغطة حدث لحظي (بلا retain) فلا يتكرر عند إعادة اتصال الجهاز
    mqtt.push_control(field.channel_id, field.number, value, retain=not body.get('momentary'))
    return JsonResponse({'ok': True, 'value': value, 'entry_id': entry.entry_id})


# ---------------------------------------------------------------- الاشتراك والدفع
@iot_login_required
def plans(request):
    account = request.iot
    context = _base(request)
    context.update({'account': account, 'plan': account.effective_plan(),
                    'plans': IotPlan.objects.filter(is_active=True), 'months': MONTH_CHOICES})
    return render(request, 'iot/plans.html', context)


@iot_login_required
def pay(request):
    account = request.iot
    plan = get_object_or_404(IotPlan, code=request.GET.get('plan') or request.POST.get('plan'), is_active=True)
    if plan.price_iqd <= 0:
        raise Http404
    try:
        months = int(request.GET.get('months') or request.POST.get('months') or 1)
    except ValueError:
        months = 1
    months = months if months in MONTH_CHOICES else 1
    amount = plan.price_iqd * months
    pending = account.payments.filter(status=IotPayment.PENDING).first()
    if request.method == 'POST':
        receipt = request.FILES.get('receipt')
        error = ''
        if pending:
            error = 'You already have a request waiting for approval.'
        elif not request.POST.get('agree'):
            error = 'Please read and accept the terms of use first.'
        elif not receipt:
            error = 'Upload a photo of the transfer receipt.'
        elif receipt.size > 8 * 1024 * 1024:
            error = 'The image is too large (max 8 MB).'
        else:
            try:
                from PIL import Image
                Image.open(receipt).verify()
                receipt.seek(0)
            except Exception:
                error = 'The file is not a valid image.'
        if error:
            messages.error(request, error)
            return redirect(f"{reverse('iot:pay')}?plan={plan.code}&months={months}")
        payment = IotPayment.objects.create(account=account, plan=plan, months=months, amount=amount,
                                            receipt=receipt, note=(request.POST.get('note') or '')[:250],
                                            terms_at=timezone.now())
        try:
            from store.views import send_admin_push
            send_admin_push(title='💳 اشتراك إنترنت أشياء بانتظار التأييد',
                            body=f'{plan.name} × {months} شهر — {amount:,} د.ع ({account.customer.phone})',
                            url=reverse('admin:iot_iotpayment_change', args=[payment.pk]),
                            tag=f'iotpay-{payment.pk}')
        except Exception:
            pass
        messages.success(request, 'Receipt received ✓ — your plan starts once we confirm it.')
        return redirect('iot:app')
    context = _base(request)
    context.update({'account': account, 'target': plan, 'months': months, 'amount': amount,
                    'settings_iot': IotSettings.load(), 'pending': pending, 'month_choices': MONTH_CHOICES,
                    'free': IotPlan.free(), 'grace_days': grace_days(),
                    'archive_months': max(1, round(archive_days() / 30))})
    return render(request, 'iot/pay.html', context)


# ---------------------------------------------------------------- إشعارات هاتف المشترك
def push_sw(request):
    """Service Worker للإشعارات فقط (نطاق /iot/) — بلا أي تخزين مؤقت."""
    js = r"""
self.addEventListener('push', function (e) {
  var d = {};
  try { d = e.data ? e.data.json() : {}; } catch (err) { d = { body: e.data ? e.data.text() : '' }; }
  e.waitUntil(self.registration.showNotification(d.title || 'ITCenter IoT', {
    body: d.body || '', icon: '/static/icon.png', badge: '/static/icon.png', dir: 'auto', lang: 'en',
    tag: d.tag || undefined, renotify: !!d.tag, data: { url: d.url || '/iot/app/' }, vibrate: [120, 60, 120]
  }));
});
self.addEventListener('notificationclick', function (e) {
  e.notification.close();
  var url = (e.notification.data && e.notification.data.url) || '/iot/app/';
  e.waitUntil(clients.matchAll({ type: 'window', includeUncontrolled: true }).then(function (list) {
    for (var i = 0; i < list.length; i++) { if ('focus' in list[i]) { list[i].navigate(url); return list[i].focus(); } }
    return clients.openWindow(url);
  }));
});
"""
    response = HttpResponse(js, content_type='application/javascript')
    response['Cache-Control'] = 'no-cache'
    return response


@require_POST
@iot_login_required
def push_subscribe(request):
    data = _json_body(request)
    keys = data.get('keys') or {}
    endpoint, p256dh, auth = data.get('endpoint'), keys.get('p256dh'), keys.get('auth')
    from store.views import _support_push_endpoint
    if not (isinstance(endpoint, str) and _support_push_endpoint(endpoint)
            and all(isinstance(k, str) and 1 <= len(k) <= 255 for k in (p256dh, auth))):
        return JsonResponse({'ok': False, 'error': 'Invalid subscription'}, status=400)
    CustomerPush.objects.update_or_create(endpoint=endpoint, defaults={
        'account': request.iot, 'p256dh': p256dh, 'auth': auth,
        'label': (request.headers.get('User-Agent') or '')[:120]})
    return JsonResponse({'ok': True, 'count': request.iot.push_subs.count()})


@require_POST
@iot_login_required
def push_test(request):
    from . import alerts
    sent = alerts.send_push(request.iot.pk, '🔔 Test notification', 'Notifications work — your device alerts will arrive here.',
                            '/iot/app/', 'iot-test')
    return JsonResponse({'ok': bool(sent), 'sent': sent,
                         'error': '' if sent else 'No phone has notifications enabled yet'})


# ---------------------------------------------------------------- مكتبة أردوينو
def library_zip(request):
    """ITCenterIoT.zip — تُضاف في Arduino IDE من Sketch ← Include Library ← Add .ZIP Library."""
    import io
    import os
    import zipfile
    root = os.path.join(os.path.dirname(__file__), 'arduino', 'ITCenterIoT')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as zf:
        for folder, _, files in os.walk(root):
            for name in files:
                path = os.path.join(folder, name)
                zf.write(path, os.path.join('ITCenterIoT', os.path.relpath(path, root)))
    response = HttpResponse(buf.getvalue(), content_type='application/zip')
    response['Content-Disposition'] = 'attachment; filename="ITCenterIoT.zip"'
    return response
