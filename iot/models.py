# -*- coding: utf-8 -*-
"""منصة إنترنت الأشياء: أجهزة (قنوات) بحقول قراءة وتحكم، لوحات بأدوات، وخطط اشتراك.

الصيغة على طريقة ThingSpeak: لكل جهاز مفتاح كتابة ومفتاح قراءة، والجهاز يرسل
field1..fieldN. آخر قيمة لكل حقل محفوظة في Channel.last_values (تحديث واحد لكل
إرسال بدل تحديث كل حقل)، والتاريخ في Entry، ويُختصر بعد أيام إلى متوسط كل دقيقة.
"""

import secrets
import uuid as uuid_module
from datetime import timedelta

from django.conf import settings
from django.db import models
from django.utils import timezone


def grace_days():
    """أيام تبقى فيها قراءات الخطة المدفوعة بعد انتهائها، فلا يخسر من يجدّد متأخراً تاريخه."""
    return getattr(settings, 'IOT_GRACE_DAYS', 30)


def archive_days():
    """حساب بلا قراءات وبلا دخول هذه المدة يُؤرشف (تتوقف أجهزته وتبقى إعداداته)."""
    return getattr(settings, 'IOT_ARCHIVE_DAYS', 180)


def new_key():
    """مفتاح بطول 16 حرفاً كمفاتيح ThingSpeak."""
    return secrets.token_hex(8).upper()


class IotPlan(models.Model):
    code = models.SlugField(max_length=20, unique=True, verbose_name='الرمز')
    name = models.CharField(max_length=60, verbose_name='الاسم')
    price_iqd = models.PositiveIntegerField(default=0, verbose_name='السعر الشهري (د.ع)')
    max_fields = models.PositiveSmallIntegerField(verbose_name='عدد الحقول (قراءة + تحكم)')
    max_channels = models.PositiveSmallIntegerField(verbose_name='عدد الأجهزة')
    min_interval = models.FloatField(verbose_name='أقل فترة بين إرسالين (ثانية)')
    max_dashboards = models.PositiveSmallIntegerField(verbose_name='عدد اللوحات')
    raw_days = models.PositiveSmallIntegerField(default=7, verbose_name='حفظ القراءات التفصيلية (يوم)')
    keep_days = models.PositiveSmallIntegerField(default=30, verbose_name='مدة الحفظ الكلية (يوم)',
                                                 help_text='بعد القراءات التفصيلية تبقى بمتوسط كل دقيقة حتى هذه المدة')
    export = models.BooleanField(default=False, verbose_name='تصدير البيانات')
    max_alerts = models.PositiveSmallIntegerField(default=1, verbose_name='عدد التنبيهات')
    max_schedules = models.PositiveSmallIntegerField(default=0, verbose_name='عدد الجدولات')
    realtime = models.BooleanField(default=False, verbose_name='بث لحظي',
                                   help_text='رسم سريع حي عبر MQTT (حتى 50 قراءة/ث) — لا يُخزَّن فلا يثقل القرص')
    is_active = models.BooleanField(default=True, verbose_name='معروضة')
    sort = models.PositiveSmallIntegerField(default=0, verbose_name='الترتيب')

    class Meta:
        ordering = ('sort', 'price_iqd')
        verbose_name = 'خطة'
        verbose_name_plural = 'الخطط'

    def __str__(self):
        return self.name

    @classmethod
    def free(cls):
        plan = cls.objects.filter(code='free').first()
        if plan is None:      # احتياط: لا يتعطل شيء لو حُذفت الخطة المجانية بالخطأ
            plan = cls(code='free', name='Free', max_fields=3, max_channels=1, min_interval=10,
                       max_dashboards=1, raw_days=7, keep_days=30)
        return plan


class IotAccount(models.Model):
    customer = models.OneToOneField('store.Customer', on_delete=models.CASCADE, related_name='iot',
                                    verbose_name='الزبون')
    plan = models.ForeignKey(IotPlan, null=True, blank=True, on_delete=models.PROTECT,
                             verbose_name='الخطة المدفوعة')
    plan_expires_at = models.DateTimeField(null=True, blank=True, verbose_name='تنتهي في')
    created_at = models.DateTimeField(auto_now_add=True)
    last_seen_at = models.DateTimeField(null=True, blank=True, verbose_name='آخر دخول للمنصة')
    archived_at = models.DateTimeField(null=True, blank=True, verbose_name='مؤرشف منذ',
                                       help_text='حساب خامل: أجهزته متوقفة وإعداداته محفوظة حتى يعيد تفعيله')
    # تذكير انتهاء الاشتراك: لأي تاريخ انتهاء أُرسل، وآخر مرحلة (7 أيام ← يوم ← انتهى=0)
    notice_for = models.DateTimeField(null=True, blank=True, editable=False)
    notice_stage = models.PositiveSmallIntegerField(null=True, blank=True, editable=False)

    class Meta:
        verbose_name = 'حساب'
        verbose_name_plural = 'الحسابات'

    def __str__(self):
        return f'{self.customer.full_name or ""} {self.customer.phone}'.strip()

    def paid_active(self, now=None):
        now = now or timezone.now()
        return bool(self.plan_id and self.plan_expires_at and self.plan_expires_at > now)

    def effective_plan(self):
        """الخطة الفعلية الآن: المدفوعة إن لم تنتهِ، وإلا المجانية (البيانات لا تُحذف)."""
        return self.plan if self.paid_active() else IotPlan.free()

    def days_left(self):
        if not self.paid_active():
            return 0
        return max(0, (self.plan_expires_at - timezone.now()).days)

    def grace_until(self):
        """نهاية فترة السماح بعد انتهاء الاشتراك (None إن لم يشترك قط)."""
        if not (self.plan_id and self.plan_expires_at):
            return None
        return self.plan_expires_at + timedelta(days=grace_days())

    def in_grace(self, now=None):
        now = now or timezone.now()
        until = self.grace_until()
        return bool(until and not self.paid_active(now) and now < until)

    def retention_plan(self, now=None):
        """الخطة التي تُحسب بها مدة حفظ القراءات: المدفوعة ما دامت سارية أو في فترة السماح."""
        now = now or timezone.now()
        if self.paid_active(now) or self.in_grace(now):
            free = IotPlan.free()
            if self.plan.keep_days >= free.keep_days:
                return self.plan
            return free
        return self.effective_plan()

    def last_activity(self):
        """آخر نشاط: دخول المنصة أو قراءة/كتابة/اتصال أي جهاز (وتاريخ الإنشاء كحد أدنى)."""
        times = [self.created_at, self.last_seen_at]
        for channel in self.channels.all():
            times.append(channel.last_activity())
        return max([t for t in times if t], default=None)


class Channel(models.Model):
    account = models.ForeignKey(IotAccount, on_delete=models.CASCADE, related_name='channels')
    name = models.CharField(max_length=80, verbose_name='اسم الجهاز')
    description = models.CharField(max_length=250, blank=True, verbose_name='وصف')
    write_key = models.CharField(max_length=16, unique=True, default=new_key, verbose_name='مفتاح الكتابة')
    read_key = models.CharField(max_length=16, unique=True, default=new_key, verbose_name='مفتاح القراءة')
    last_values = models.JSONField(default=dict, blank=True)    # {"1": "23.5", ...}
    last_entry_id = models.PositiveIntegerField(default=0)
    last_write_at = models.DateTimeField(null=True, blank=True)
    last_read_at = models.DateTimeField(null=True, blank=True)
    # MQTT: الجهاز يعلن «online» عند الاتصال، والوسيط ينشر وصيته «offline» عند انقطاعه
    mqtt_status = models.CharField(max_length=10, blank=True)
    mqtt_status_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ('created_at', 'pk')
        verbose_name = 'جهاز'
        verbose_name_plural = 'الأجهزة'

    def __str__(self):
        return self.name

    def last_activity(self):
        return max([t for t in (self.last_write_at, self.last_read_at, self.mqtt_status_at) if t], default=None)

    def is_online(self, interval=10, now=None):
        """متصل: أعلن عبر MQTT أنه متصل، أو أرسل/قرأ خلال 3 دورات (دقيقة على الأقل)."""
        now = now or timezone.now()
        if self.mqtt_status == 'online':
            return True
        if self.mqtt_status == 'offline' and self.mqtt_status_at and \
                (not self.last_write_at or self.mqtt_status_at >= self.last_write_at):
            return False
        last = self.last_activity()
        return bool(last and (now - last).total_seconds() <= max(60, interval * 3))


class ChannelField(models.Model):
    SENSOR, CONTROL = 'sensor', 'control'
    KINDS = [(SENSOR, 'Sensor (reading)'), (CONTROL, 'Control (button/slider)')]
    channel = models.ForeignKey(Channel, on_delete=models.CASCADE, related_name='fields')
    number = models.PositiveSmallIntegerField(verbose_name='رقم الحقل')
    name = models.CharField(max_length=60, verbose_name='الاسم')
    kind = models.CharField(max_length=10, choices=KINDS, default=SENSOR, verbose_name='النوع')
    unit = models.CharField(max_length=15, blank=True, verbose_name='الوحدة')
    min_value = models.FloatField(null=True, blank=True, verbose_name='أقل قيمة')
    max_value = models.FloatField(null=True, blank=True, verbose_name='أعلى قيمة')

    class Meta:
        ordering = ('channel_id', 'number')
        unique_together = ('channel', 'number')
        verbose_name = 'حقل'
        verbose_name_plural = 'الحقول'

    def __str__(self):
        return f'field{self.number} · {self.name}'

    @property
    def key(self):
        return str(self.number)


class Entry(models.Model):
    id = models.BigAutoField(primary_key=True)
    channel = models.ForeignKey(Channel, on_delete=models.CASCADE, related_name='entries')
    entry_id = models.PositiveIntegerField()
    created_at = models.DateTimeField()
    values = models.JSONField(default=dict)       # {"1": 23.5, "2": "on"}

    class Meta:
        indexes = [models.Index(fields=['channel', 'created_at'])]


class MinuteEntry(models.Model):
    """متوسط كل دقيقة بعد انتهاء مدة القراءات التفصيلية — حجم صغير لرسوم طويلة."""
    id = models.BigAutoField(primary_key=True)
    channel = models.ForeignKey(Channel, on_delete=models.CASCADE, related_name='minutes')
    minute = models.DateTimeField()
    values = models.JSONField(default=dict)
    count = models.PositiveIntegerField(default=0)

    class Meta:
        unique_together = ('channel', 'minute')
        indexes = [models.Index(fields=['channel', 'minute'])]


class Dashboard(models.Model):
    account = models.ForeignKey(IotAccount, on_delete=models.CASCADE, related_name='dashboards')
    name = models.CharField(max_length=80, verbose_name='الاسم')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ('created_at', 'pk')
        verbose_name = 'لوحة'
        verbose_name_plural = 'اللوحات'

    def __str__(self):
        return self.name


class Widget(models.Model):
    KINDS = [
        ('chart', 'Chart'), ('gauge', 'Gauge'), ('number', 'Number'),
        ('lamp', 'Status lamp'), ('switch', 'On/off switch'), ('button', 'Push button'),
        ('slider', 'Slider'), ('live', 'Live chart'),
    ]
    CONTROL_KINDS = ('switch', 'button', 'slider')
    dashboard = models.ForeignKey(Dashboard, on_delete=models.CASCADE, related_name='widgets')
    field = models.ForeignKey(ChannelField, on_delete=models.CASCADE, related_name='widgets')
    kind = models.CharField(max_length=10, choices=KINDS)
    title = models.CharField(max_length=60, blank=True)
    wide = models.BooleanField(default=False)
    sort = models.PositiveSmallIntegerField(default=0)
    options = models.JSONField(default=dict, blank=True)   # minutes, on/off, threshold, color

    class Meta:
        ordering = ('sort', 'pk')


def receipt_path(instance, filename):
    ext = (filename.rsplit('.', 1)[-1] if '.' in filename else 'jpg').lower()[:5]
    return f'iot_receipts/{uuid_module.uuid4().hex}.{ext}'


class IotPayment(models.Model):
    PENDING, APPROVED, REJECTED = 'pending', 'approved', 'rejected'
    STATUS = [(PENDING, 'بانتظار التأييد'), (APPROVED, 'مؤيَّد'), (REJECTED, 'مرفوض')]
    account = models.ForeignKey(IotAccount, on_delete=models.CASCADE, related_name='payments',
                                verbose_name='الحساب')
    plan = models.ForeignKey(IotPlan, on_delete=models.PROTECT, verbose_name='الخطة')
    months = models.PositiveSmallIntegerField(default=1, verbose_name='الأشهر')
    amount = models.PositiveIntegerField(verbose_name='المبلغ (د.ع)')
    receipt = models.ImageField(upload_to=receipt_path, blank=True, verbose_name='صورة وصل التحويل',
                                help_text='فارغ للدفع النقدي في المحل')
    note = models.CharField(max_length=250, blank=True, verbose_name='ملاحظة الزبون')
    status = models.CharField(max_length=10, choices=STATUS, default=PENDING, verbose_name='الحالة')
    admin_note = models.CharField(max_length=250, blank=True, verbose_name='ملاحظة الإدارة')
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='التاريخ')
    reviewed_at = models.DateTimeField(null=True, blank=True)
    reviewed_by = models.CharField(max_length=60, blank=True)
    terms_at = models.DateTimeField(null=True, blank=True, verbose_name='وافق على شروط الاستخدام في')

    class Meta:
        ordering = ('-created_at',)
        verbose_name = 'طلب اشتراك'
        verbose_name_plural = 'طلبات الاشتراك'

    def __str__(self):
        return f'{self.plan} × {self.months} — {self.account}'

    def approve(self, by=''):
        """يفعّل الخطة: تمديد من تاريخ الانتهاء إن كانت نفس الخطة سارية، وإلا من الآن."""
        if self.status == self.APPROVED:
            return
        account = self.account
        now = timezone.now()
        start = (account.plan_expires_at if account.paid_active(now) and account.plan_id == self.plan_id
                 else now)
        account.plan = self.plan
        account.plan_expires_at = start + timedelta(days=30 * self.months)
        account.archived_at = None          # الدفع يعيد تفعيل الحساب المؤرشف
        account.save(update_fields=['plan', 'plan_expires_at', 'archived_at'])
        self.status = self.APPROVED
        self.reviewed_at = now
        self.reviewed_by = (by or '')[:60]
        self.save(update_fields=['status', 'reviewed_at', 'reviewed_by'])

    def reject(self, by='', note=''):
        self.status = self.REJECTED
        self.reviewed_at = timezone.now()
        self.reviewed_by = (by or '')[:60]
        if note:
            self.admin_note = note[:250]
        self.save(update_fields=['status', 'reviewed_at', 'reviewed_by', 'admin_note'])


class IotSettings(models.Model):
    """إعدادات الدفع اليدوي (رقم الماستر وتعليمات التحويل) — صف واحد."""
    card_number = models.CharField(max_length=40, blank=True, verbose_name='رقم الماستر كارد للتحويل')
    card_holder = models.CharField(max_length=80, blank=True, verbose_name='اسم صاحب البطاقة')
    instructions = models.TextField(blank=True, verbose_name='تعليمات الدفع',
                                    default='Transfer the amount to the card number above, then upload a photo of the receipt. '
                                            'Your plan starts once we confirm it (usually within a few hours).')

    class Meta:
        verbose_name = 'إعدادات المنصة'
        verbose_name_plural = 'إعدادات المنصة'

    def __str__(self):
        return 'إعدادات منصة إنترنت الأشياء'

    @classmethod
    def load(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj


class AlertRule(models.Model):
    ABOVE, BELOW, EQUAL, OFFLINE = 'above', 'below', 'equal', 'offline'
    KINDS = [(ABOVE, 'Above'), (BELOW, 'Below'), (EQUAL, 'Equals'), (OFFLINE, 'Device offline for more than (min)')]
    account = models.ForeignKey(IotAccount, on_delete=models.CASCADE, related_name='alerts')
    channel = models.ForeignKey(Channel, on_delete=models.CASCADE, related_name='alerts')
    field = models.ForeignKey(ChannelField, null=True, blank=True, on_delete=models.CASCADE, related_name='alerts')
    kind = models.CharField(max_length=10, choices=KINDS)
    threshold = models.FloatField(default=0)
    cooldown = models.PositiveSmallIntegerField(default=15, verbose_name='أقل فترة بين تنبيهين (دقيقة)')
    enabled = models.BooleanField(default=True)
    active = models.BooleanField(default=False)          # الشرط متحقق الآن (ننبّه عند التحوّل فقط)
    last_fired_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ('created_at', 'pk')
        verbose_name = 'تنبيه'
        verbose_name_plural = 'التنبيهات'

    def describe(self):
        if self.kind == self.OFFLINE:
            return f'"{self.channel.name}" offline for more than {self.threshold:g} min'
        sign = {'above': '>', 'below': '<', 'equal': '='}[self.kind]
        unit = f' {self.field.unit}' if self.field and self.field.unit else ''
        return f'{self.field.name if self.field else "?"} {sign} {self.threshold:g}{unit} ({self.channel.name})'


class AlertLog(models.Model):
    account = models.ForeignKey(IotAccount, on_delete=models.CASCADE, related_name='alert_logs')
    rule = models.ForeignKey(AlertRule, null=True, on_delete=models.SET_NULL, related_name='logs')
    message = models.CharField(max_length=250)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ('-created_at',)


class Schedule(models.Model):
    """جدولة حقل تحكم: «اضبط field3 = 1 الساعة 18:00 أيام كذا» — ينفّذها جسر MQTT كل دقيقة."""
    account = models.ForeignKey(IotAccount, on_delete=models.CASCADE, related_name='schedules')
    field = models.ForeignKey(ChannelField, on_delete=models.CASCADE, related_name='schedules')
    at = models.TimeField(verbose_name='الوقت')
    days = models.CharField(max_length=7, default='0123456', verbose_name='الأيام')   # 0=الاثنين … 6=الأحد
    value = models.CharField(max_length=64, default='1', verbose_name='القيمة')
    enabled = models.BooleanField(default=True)
    last_run_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ('at', 'pk')

    DAY_NAMES = ('Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun')

    def days_label(self):
        if self.days == '0123456':
            return 'Every day'
        return ', '.join(self.DAY_NAMES[int(d)] for d in self.days if d.isdigit() and int(d) < 7)


class CustomerPush(models.Model):
    """اشتراك إشعارات هاتف المشترك (من صفحة المنصة) — لتنبيهاته."""
    account = models.ForeignKey(IotAccount, on_delete=models.CASCADE, related_name='push_subs')
    endpoint = models.TextField(unique=True)
    p256dh = models.CharField(max_length=255)
    auth = models.CharField(max_length=255)
    label = models.CharField(max_length=120, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
