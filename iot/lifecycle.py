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


def free_summary():
    free = IotPlan.free()
    devices = 'أول جهاز' if free.max_channels == 1 else f'أول {free.max_channels} أجهزة'
    return f'{devices} و{free.max_fields} حقول'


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
        return ('⏳ اشتراكك ينتهي قريباً',
                f'خطة «{plan}» تنتهي {expires:%Y-%m-%d} (خلال {days_ar(days)}). جدّد حتى لا يرجع حسابك للخطة المجانية.')
    if stage == 1:
        return ('⏳ اشتراكك ينتهي خلال 24 ساعة',
                f'خطة «{plan}» تنتهي {expires:%Y-%m-%d %H:%M}. جدّد الآن حتى لا يرجع حسابك للخطة المجانية.')
    grace = timezone.localtime(account.grace_until())
    return ('⌛ انتهى اشتراكك',
            f'رجع حسابك للخطة المجانية: {free_summary()} تعمل والباقي متوقف دون حذف. '
            f'قراءاتك القديمة محفوظة حتى {grace:%Y-%m-%d} — جدّد لاستعادة كل شيء.')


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
        body = (f'لم يصل شيء من أجهزتك ولم تدخل المنصة منذ {months} أشهر، فأوقفنا اتصال أجهزتك. '
                'إعداداتك محفوظة — ادخل «منصتي» واضغط «إعادة تفعيل».')
        AlertLog.objects.create(account=account, message=('🗄️ أُرشف حسابك — ' + body)[:250])
        alerts.send_push(account.pk, '🗄️ أُرشف حسابك في منصة إنترنت الأشياء', body, '/iot/app/', f'iot-archive-{account.pk}')
        archived.append(account.pk)
    if archived:
        mqtt.write_auth_files()
    return archived
