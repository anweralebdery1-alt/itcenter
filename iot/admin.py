# -*- coding: utf-8 -*-
from django.contrib import admin, messages
from django.shortcuts import redirect
from django.urls import path, reverse
from django.utils import timezone
from django.utils.html import format_html

from . import core
from .models import Channel, ChannelField, IotAccount, IotPayment, IotPlan, IotSettings


def _actor(request):
    try:
        from store.admin import _actor_name
        return _actor_name(request.user)
    except Exception:
        return request.user.get_username()


@admin.register(IotPlan)
class IotPlanAdmin(admin.ModelAdmin):
    list_display = ('name', 'code', 'price_iqd', 'max_fields', 'max_channels', 'min_interval',
                    'max_dashboards', 'max_alerts', 'max_schedules', 'raw_days', 'keep_days', 'export',
                    'is_active', 'sort')
    list_editable = ('price_iqd', 'max_fields', 'max_channels', 'min_interval', 'max_dashboards',
                     'max_alerts', 'max_schedules', 'raw_days', 'keep_days', 'export', 'is_active', 'sort')


@admin.register(IotPayment)
class IotPaymentAdmin(admin.ModelAdmin):
    list_display = ('created_at', 'customer', 'plan', 'months', 'amount', 'status_badge', 'receipt_thumb')
    list_filter = ('status', 'plan')
    search_fields = ('account__customer__phone', 'account__customer__full_name', 'note')
    readonly_fields = ('account', 'plan', 'months', 'amount', 'note', 'receipt_big', 'status',
                       'created_at', 'reviewed_at', 'reviewed_by', 'account_state', 'terms_at')
    fields = ('receipt_big', 'account', 'account_state', 'plan', 'months', 'amount', 'note', 'status',
              'admin_note', 'terms_at', 'created_at', 'reviewed_at', 'reviewed_by')
    actions = ('approve_selected', 'reject_selected')
    change_form_template = 'admin/iot/iotpayment/change_form.html'

    def has_add_permission(self, request):
        return False

    @admin.display(description='الزبون')
    def customer(self, obj):
        c = obj.account.customer
        return f'{c.full_name or "—"} · {c.phone}'

    @admin.display(description='الحالة')
    def status_badge(self, obj):
        colors = {'pending': '#ef6c00', 'approved': '#2e7d32', 'rejected': '#c62828'}
        return format_html('<b style="color:{}">{}</b>', colors.get(obj.status, '#555'), obj.get_status_display())

    @admin.display(description='الوصل')
    def receipt_thumb(self, obj):
        if not obj.receipt:
            return '—'
        return format_html('<a href="{0}" target="_blank"><img src="{0}" style="height:46px;border-radius:6px"></a>',
                           obj.receipt.url)

    @admin.display(description='صورة وصل التحويل')
    def receipt_big(self, obj):
        if not obj.receipt:
            return '—'
        return format_html('<a href="{0}" target="_blank"><img src="{0}" style="max-width:420px;max-height:520px;'
                           'border-radius:10px;border:1px solid #ddd"></a>', obj.receipt.url)

    @admin.display(description='خطته الحالية')
    def account_state(self, obj):
        account = obj.account
        if account.paid_active():
            return f'{account.plan} حتى {timezone.localtime(account.plan_expires_at):%Y-%m-%d}'
        return 'مجانية'

    def get_urls(self):
        return [
            path('<int:pk>/decide/<str:decision>/', self.admin_site.admin_view(self.decide),
                 name='iot_iotpayment_decide'),
        ] + super().get_urls()

    def decide(self, request, pk, decision):
        payment = IotPayment.objects.select_related('account', 'plan').get(pk=pk)
        if request.method == 'POST' and self.has_change_permission(request, payment):
            if decision == 'approve' and payment.status != IotPayment.APPROVED:
                payment.approve(by=_actor(request))
                messages.success(request, f'تم تأييد الدفع وتفعيل «{payment.plan}» حتى '
                                          f'{timezone.localtime(payment.account.plan_expires_at):%Y-%m-%d}')
            elif decision == 'reject' and payment.status == IotPayment.PENDING:
                payment.reject(by=_actor(request), note=request.POST.get('admin_note', ''))
                messages.warning(request, 'رُفض الطلب')
        return redirect(reverse('admin:iot_iotpayment_change', args=[pk]))

    @admin.action(description='تأييد الدفع وتفعيل الخطة')
    def approve_selected(self, request, queryset):
        done = 0
        for payment in queryset.select_related('account', 'plan'):
            if payment.status != IotPayment.APPROVED:
                payment.approve(by=_actor(request))
                done += 1
        messages.success(request, f'أُيِّد {done} طلب')

    @admin.action(description='رفض')
    def reject_selected(self, request, queryset):
        n = 0
        for payment in queryset.filter(status=IotPayment.PENDING):
            payment.reject(by=_actor(request))
            n += 1
        messages.warning(request, f'رُفض {n} طلب')


class ChannelInline(admin.TabularInline):
    model = Channel
    extra = 0
    fields = ('name', 'last_entry_id', 'last_write_at', 'created_at')
    readonly_fields = fields
    can_delete = False
    show_change_link = True


@admin.register(IotAccount)
class IotAccountAdmin(admin.ModelAdmin):
    list_display = ('__str__', 'plan', 'plan_expires_at', 'state', 'usage_text', 'last_seen_at', 'created_at')
    list_filter = ('plan', ('archived_at', admin.EmptyFieldListFilter))
    readonly_fields = ('last_seen_at', 'archived_at')
    actions = ('unarchive_selected',)
    search_fields = ('customer__phone', 'customer__full_name')
    autocomplete_fields = ()
    raw_id_fields = ('customer',)
    inlines = (ChannelInline,)

    @admin.display(description='الحالة')
    def state(self, obj):
        if obj.archived_at:
            return format_html('<b style="color:#8d6e63">مؤرشف منذ {}</b>', timezone.localtime(obj.archived_at).strftime('%Y-%m-%d'))
        if obj.paid_active():
            return format_html('<b style="color:#2e7d32">{}</b>', 'مدفوع')
        if obj.in_grace():
            return format_html('<b style="color:#ef6c00">فترة سماح حتى {}</b>',
                               timezone.localtime(obj.grace_until()).strftime('%Y-%m-%d'))
        return 'مجاني'

    @admin.action(description='إعادة تفعيل الحسابات المؤرشفة')
    def unarchive_selected(self, request, queryset):
        n = queryset.filter(archived_at__isnull=False).update(archived_at=None, last_seen_at=timezone.now())
        from . import mqtt
        mqtt.write_auth_files()
        messages.success(request, f'أُعيد تفعيل {n} حساب')

    @admin.display(description='الاستهلاك')
    def usage_text(self, obj):
        u = core.usage(obj)
        p = u['plan']
        return f'حقول {u["fields"]}/{p.max_fields} · أجهزة {u["channels"]}/{p.max_channels}'


class FieldInline(admin.TabularInline):
    model = ChannelField
    extra = 0


@admin.register(Channel)
class ChannelAdmin(admin.ModelAdmin):
    list_display = ('name', 'account', 'last_entry_id', 'last_write_at', 'created_at')
    search_fields = ('name', 'account__customer__phone')
    readonly_fields = ('write_key', 'read_key', 'last_values', 'last_entry_id', 'last_write_at', 'last_read_at')
    inlines = (FieldInline,)


@admin.register(IotSettings)
class IotSettingsAdmin(admin.ModelAdmin):
    def has_add_permission(self, request):
        return not IotSettings.objects.exists()

    def changelist_view(self, request, extra_context=None):
        obj = IotSettings.load()
        return redirect(reverse('admin:iot_iotsettings_change', args=[obj.pk]))
