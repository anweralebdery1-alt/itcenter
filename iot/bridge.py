# -*- coding: utf-8 -*-
"""منطق جسر MQTT (منفصل عن الاتصال ليُختبر بلا وسيط): رسائل الأجهزة ← القاعدة،
وحالة الاتصال، والمهام الدورية (التنبيهات بالانقطاع، الجدولة، مزامنة كلمات السر)."""

import logging
import time
from datetime import timedelta

from django.utils import timezone

from . import alerts, core, mqtt
from .models import Channel, ChannelField, Schedule

logger = logging.getLogger(__name__)
CACHE_SECONDS = 30
_cache = {}          # channel_id → (وقت التحميل، الجهاز، الخطة، الحقول الفعّالة، فعّال؟)


def _channel(channel_id, now_mono=None):
    now_mono = now_mono or time.monotonic()
    hit = _cache.get(channel_id)
    if hit and now_mono - hit[0] < CACHE_SECONDS:
        return hit[1:]
    channel = Channel.objects.select_related('account', 'account__plan').filter(pk=channel_id).first()
    if channel is None:
        _cache.pop(channel_id, None)
        return None, None, None, False
    plan = channel.account.effective_plan()
    active = channel.pk in core.active_channel_ids(channel.account, plan)
    fields = core.active_numbers(channel, plan) if active else {}
    _cache[channel_id] = (now_mono, channel, plan, fields, active)
    return channel, plan, fields, active


def forget(channel_id=None):
    if channel_id is None:
        _cache.clear()
    else:
        _cache.pop(channel_id, None)


def handle(topic, payload, now=None):
    """يعالج رسالة واحدة. يرجع وصفاً قصيراً لنتيجتها (للسجل والاختبارات)."""
    parts = topic.split('/')
    if len(parts) < 3 or parts[0] != 'channels' or not parts[1].isdigit():
        return 'ignored'
    channel_id = int(parts[1])
    kind = parts[2]
    now = now or timezone.now()
    if kind == 'status':
        text = (payload.decode('utf-8', 'replace') if isinstance(payload, (bytes, bytearray)) else str(payload)).strip().lower()
        status = 'online' if text in ('online', '1', 'connected') else 'offline'
        Channel.objects.filter(pk=channel_id).update(mqtt_status=status, mqtt_status_at=now)
        if status == 'online':
            alerts.evaluate(Channel(pk=channel_id), {}, now)       # يعيد تسليح تنبيه الانقطاع
        return status
    if kind != 'publish':
        return 'ignored'
    channel, plan, fields, active = _channel(channel_id)
    if channel is None or not active:
        return 'inactive'
    try:
        core.take_slot(channel.pk, plan.min_interval, now=now)
    except core.RateLimited:
        return 'rate-limited'            # MQTT لا يرد بخطأ: الرسالة الأسرع من الخطة تُهمل
    raw = mqtt.parse_payload('/'.join(parts[3:]), payload)
    values = {}
    for number, value in raw.items():
        if number in fields:
            clean = core.clean_value(value)
            if clean is not None:
                values[number] = clean
    if not values:
        return 'empty'
    core.record(channel, values, now)
    if channel.mqtt_status != 'online':
        Channel.objects.filter(pk=channel.pk).update(mqtt_status='online', mqtt_status_at=now)
        channel.mqtt_status = 'online'
    return 'recorded'


def run_schedules(now=None):
    """جدولات «اضبط حقل التحكم على قيمة في وقت معيّن» — تُنفَّذ مرة في دقيقتها."""
    now = now or timezone.now()
    local = timezone.localtime(now)
    done = 0
    for schedule in (Schedule.objects.filter(enabled=True, at__hour=local.hour, at__minute=local.minute)
                     .select_related('field', 'field__channel', 'account', 'account__plan')):
        if str(local.weekday()) not in schedule.days:
            continue
        if schedule.last_run_at and now - schedule.last_run_at < timedelta(seconds=90):
            continue
        account = schedule.account
        plan = account.effective_plan()
        field = schedule.field
        if plan.max_schedules <= 0 or field.kind != ChannelField.CONTROL or \
                field.pk not in core.active_field_ids(account, plan):
            continue
        value = core.clean_value(schedule.value)
        if value is None:
            continue
        core.record(field.channel, {field.number: value}, now)
        mqtt.push_control(field.channel_id, field.number, value)
        Schedule.objects.filter(pk=schedule.pk).update(last_run_at=now)
        done += 1
    return done


def periodic(now=None):
    """كل ~20 ثانية: تنبيهات الانقطاع، الجدولة، ومزامنة كلمات السر (تغيّر خطة أو جهاز)."""
    fired = alerts.check_offline(now)
    ran = run_schedules(now)
    changed = mqtt.write_auth_files()
    if changed:
        forget()
    return fired, ran, changed
