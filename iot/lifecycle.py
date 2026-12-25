# -*- coding: utf-8 -*-
"""دورة حياة الاشتراك (يُشغَّل كل ساعة من cron عبر iot_lifecycle):

1) تذكير على الهاتف قبل انتهاء الاشتراك بـ7 أيام، وقبله بيوم، وعند انتهائه (مرة واحدة لكل مرحلة).
2) أرشفة الحساب الخامل: لا قراءة ولا اتصال ولا دخول منذ IOT_ARCHIVE_DAYS ← تتوقف أجهزته عن
   الوسيط والواجهة، وتبقى إعداداته (الأجهزة والحقول واللوحات والمفاتيح) حتى يعيد تفعيله بزر.
   القراءات نفسها تكون قد حُذفت أصلاً بانتهاء مدة حفظها، فالحساب المؤرشف لا يشغل مساحة تُذكر.
"""

import math
from datetime import timedelta

from django.db.models import Q
from django.utils import timezone

from .models import AlertLog, IotAccount, IotPlan, archive_days

REMIND_DAYS = 7


def days_ar(n):
    if n == 1:
        return 'يوم واحد'
    if n == 2:
        return 'يومين'
    return f'{n} أيام' if 3 <= n <= 10 else f'{n} يوماً'


def days_en(n):
    return '1 day' if n == 1 else f'{n} days'


def free_summary():
    free = IotPlan.free()
    devices = 'your first device' if free.max_channels == 1 else f'your first {free.max_channels} devices'
    return f'{devices} and {free.max_fields} fields'


def _stage(account, now):
    """7 = خلال أسبوع، 1 = خلال يوم، 0 = انتهى (خلال يومين من انتهائه)، None = لا تذكير."""
    left = account.plan_expires_at - now
    if left > timedelta(days=REMIND_DAYS):
        return None
    if left > timedelta(days=1):
        return 7
    if left > timedelta(0):
        return 1
    if -left <= timedelta(days=2):
        return 0
    return None


def _notice(account, stage, now):
    plan = account.plan.name
    expires = timezone.localtime(account.plan_expires_at)
    if stage == 7:
        days = math.ceil((account.plan_expires_at - now).total_seconds() / 86400)
        return ('⏳ Your plan ends soon',
                f'Your {plan} plan ends on {expires:%Y-%m-%d} (in {days_en(days)}). Renew to keep it from dropping to the Free plan.')
    if stage == 1:
        return ('⏳ Your plan ends within 24 hours',
                f'Your {plan} plan ends on {expires:%Y-%m-%d %H:%M}. Renew now to keep it from dropping to the Free plan.')
    grace = timezone.localtime(account.grace_until())
    return ('⌛ Your plan has ended',
            f'Your account is back on the Free plan: {free_summary()} keep working, the rest is paused (nothing is deleted). '
            f'Your older readings are kept until {grace:%Y-%m-%d} — renew to get everything back.')


def remind_expiring(now=None):
    from . import alerts
    now = now or timezone.now()
    sent = 0
    accounts = IotAccount.objects.filter(plan__isnull=False, plan_expires_at__gt=now - timedelta(days=2),
                                         plan_expires_at__lte=now + timedelta(days=REMIND_DAYS)).select_related('plan')
    for account in accounts:
        stage = _stage(account, now)
        current = account.notice_stage if account.notice_for == account.plan_expires_at else None
        if stage is None or (current is not None and stage >= current):
            continue
        title, body = _notice(account, stage, now)
        AlertLog.objects.create(account=account, message=f'{title} — {body}'[:250])
        alerts.send_push(account.pk, title, body, '/iot/app/plans/', f'iot-plan-{account.pk}')
        IotAccount.objects.filter(pk=account.pk).update(notice_for=account.plan_expires_at, notice_stage=stage)
        sent += 1
    return sent


def archive_idle(now=None):
    from . import alerts, mqtt
    now = now or timezone.now()
    cutoff = now - timedelta(days=archive_days())
    archived = []
    candidates = (IotAccount.objects.filter(archived_at__isnull=True, created_at__lt=cutoff)
                  .filter(Q(last_seen_at__isnull=True) | Q(last_seen_at__lt=cutoff))
                  .select_related('plan').prefetch_related('channels'))
    for account in candidates:
        if account.paid_active(now) or account.in_grace(now) or not account.channels.all():
            continue                 # المشترك الساري لا يُؤرشف، والحساب بلا أجهزة لا شيء فيه يُؤرشف
        last = account.last_activity()
        if last and last >= cutoff:
            continue
        if not IotAccount.objects.filter(pk=account.pk, archived_at__isnull=True).update(archived_at=now):
            continue
        months = max(1, round(archive_days() / 30))
        body = (f'No data from your devices and no sign-in for {months} months, so your devices were disconnected. '
                'Your settings are kept — open My IoT and press "Reactivate".')
        AlertLog.objects.create(account=account, message=('🗄️ Account archived — ' + body)[:250])
        alerts.send_push(account.pk, '🗄️ Your IoT account was archived', body, '/iot/app/', f'iot-archive-{account.pk}')
        archived.append(account.pk)
    if archived:
        mqtt.write_auth_files()
    return archived
