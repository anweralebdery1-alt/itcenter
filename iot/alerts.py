# -*- coding: utf-8 -*-
"""تنبيهات المشترك: «إذا تجاوزت قيمة حدّاً» أو «إذا انقطع الجهاز» ← إشعار على هاتفه.

ننبّه عند التحوّل فقط (الشرط لم يكن متحققاً ثم تحقق)، وبين تنبيهين لنفس القاعدة فترة دنيا،
فلا يُغرق المشترك بإشعار كل ثانية ما دامت الحرارة مرتفعة.
"""

import json
import logging
import threading
from datetime import timedelta

from django.conf import settings
from django.db.models import Q
from django.utils import timezone

from .models import AlertLog, AlertRule, Channel, CustomerPush

logger = logging.getLogger(__name__)
KEEP_LOGS = 60


# ---------------------------------------------------------------- الإرسال
def send_push(account_id, title, body, url='/iot/app/', tag=''):
    """إشعار لكل أجهزة المشترك المفعّلة. آمن: لا يرفع استثناءً."""
    private_pem = getattr(settings, 'VAPID_PRIVATE_PEM', '')
    subs = list(CustomerPush.objects.filter(account_id=account_id))
    if not private_pem or not subs:
        return 0
    try:
        from py_vapid import Vapid
        from pywebpush import webpush
        vapid = Vapid.from_pem(private_pem.encode())
    except Exception:
        logger.exception('iot push: could not load VAPID key')
        return 0
    claims = {'sub': getattr(settings, 'VAPID_SUBJECT', 'mailto:admin@example.com')}
    payload = json.dumps({'title': title, 'body': body, 'url': url, 'tag': tag})
    sent = 0
    for sub in subs:
        try:
            webpush(subscription_info={'endpoint': sub.endpoint, 'keys': {'p256dh': sub.p256dh, 'auth': sub.auth}},
                    data=payload, vapid_private_key=vapid, vapid_claims=dict(claims), timeout=5)
            sent += 1
        except Exception as error:
            status = getattr(getattr(error, 'response', None), 'status_code', None)
            if status in (404, 410):
                sub.delete()
            else:
                logger.warning('iot push error %s: %s', sub.pk, error)
    return sent


def _send_async(*args, **kwargs):
    threading.Thread(target=send_push, args=args, kwargs=kwargs, daemon=True).start()


def fire(rule, message, now=None, sync=False):
    now = now or timezone.now()
    AlertRule.objects.filter(pk=rule.pk).update(active=True, last_fired_at=now)
    rule.active, rule.last_fired_at = True, now
    AlertLog.objects.create(account_id=rule.account_id, rule=rule, message=message[:250])
    old = AlertLog.objects.filter(account_id=rule.account_id).order_by('-created_at').values_list('pk', flat=True)[KEEP_LOGS:]
    AlertLog.objects.filter(pk__in=list(old)).delete()
    args = (rule.account_id, '🔔 ' + rule.channel.name, message, f'/iot/app/channel/{rule.channel_id}/', f'iot-alert-{rule.pk}')
    if sync:
        send_push(*args)
    else:
        _send_async(*args)


def _cooled(rule, now):
    return not rule.last_fired_at or now - rule.last_fired_at >= timedelta(minutes=rule.cooldown or 0)


# ---------------------------------------------------------------- التقييم
def evaluate(channel, values, now=None):
    """تُستدعى بعد كل قراءة. values: {"1": 23.5, ...}."""
    now = now or timezone.now()
    rules = list(AlertRule.objects.filter(channel=channel, enabled=True)
                 .filter(Q(kind=AlertRule.OFFLINE) | Q(field__number__in=[int(k) for k in values if k.isdigit()]))
                 .select_related('field', 'channel'))
    for rule in rules:
        if rule.kind == AlertRule.OFFLINE:
            if rule.active:                       # عاد الجهاز ← نعيد تسليح القاعدة
                AlertRule.objects.filter(pk=rule.pk).update(active=False)
            continue
        raw = values.get(str(rule.field.number))
        if not isinstance(raw, (int, float)) or isinstance(raw, bool):
            continue
        hit = (raw > rule.threshold if rule.kind == AlertRule.ABOVE
               else raw < rule.threshold if rule.kind == AlertRule.BELOW
               else abs(raw - rule.threshold) < 1e-9)
        if hit and not rule.active and _cooled(rule, now):
            unit = f' {rule.field.unit}' if rule.field.unit else ''
            fire(rule, f'{rule.field.name} = {raw:g}{unit} — {rule.describe()}', now)
        elif not hit and rule.active:
            AlertRule.objects.filter(pk=rule.pk).update(active=False)


def check_offline(now=None):
    """تُستدعى دورياً (جسر MQTT): أجهزة لها قاعدة «منقطع أكثر من N دقيقة»."""
    now = now or timezone.now()
    fired = 0
    for rule in (AlertRule.objects.filter(enabled=True, kind=AlertRule.OFFLINE, active=False,
                                          account__archived_at__isnull=True).select_related('channel')):
        channel = rule.channel
        last = channel.last_activity()
        offline_mqtt = channel.mqtt_status == 'offline'
        gone = (offline_mqtt and channel.mqtt_status_at and now - channel.mqtt_status_at >= timedelta(minutes=rule.threshold)) \
            or (channel.mqtt_status != 'online' and last and now - last >= timedelta(minutes=rule.threshold))
        if gone and _cooled(rule, now):
            fire(rule, f'Device "{channel.name}" has been offline for more than {rule.threshold:g} min', now, sync=True)
            fired += 1
    return fired
