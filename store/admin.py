import json
import logging
import secrets

from django import forms
from django.contrib import admin
from django.core.exceptions import ValidationError
from django.db.models import Count, F, FloatField, Q, Sum, Value
from django.db.models.functions import LPad
from django.http import JsonResponse
from django.template.loader import render_to_string
from django.template.response import TemplateResponse
from django.urls import path, reverse
from django.utils.html import format_html
from django.utils.safestring import mark_safe
from .pos_sync import push_products_to_offline
from .models import (
    MAX_PRODUCT_IMAGES,
    AppRelease,
    BotLesson,
    BotThought,
    BotWord,
    Category,
    ChatMessage,
    ChatThread,
    Course,
    CourseLecture,
    CourseMedia,
    CourseRegistration,
    CourseReview,
    Customer,
    DownloadableFile,
    EducationalVideo,
    GraduationProject,
    Order,
    OrderItem,
    MobilePosProfile,
    PhoneOTP,
    PosDevice,
    PosEvent,
    Product,
    ProjectHelpRequest,
    ProductImage,
    ProductReview,
    PushSubscription,
    StockMove,
    Review,
    SaleReservation,
    SiteSection,
    PartnerFeedItem,
    PartnerStore,
    SiteSettings,
    StockCheck,
    StockCheckClaim,
    StockCheckLink,
    TeamMember,
)

logger = logging.getLogger(__name__)

admin.site.site_header = 'إدارة المتجر'
admin.site.site_title = 'إدارة المتجر'
admin.site.index_title = 'لوحة التحكم'


def _badge_count_for_model(object_name):
    if object_name == 'Order':
        return Order.objects.filter(status='pending').count()
    if object_name == 'ChatThread':
        return ChatThread.objects.filter(admin_unread__gt=0).count()
    if object_name == 'SaleReservation':
        return SaleReservation.objects.filter(status='reserved').count()
    if object_name == 'PhoneOTP':
        return PhoneOTP.objects.filter(is_used=False).count()
    if object_name == 'ProjectHelpRequest':
        return ProjectHelpRequest.objects.filter(status='new').count()
    if object_name == 'CourseRegistration':
        return CourseRegistration.objects.filter(status='pending').count()
    if object_name == 'IotPayment':
        return _iot_pending()
    return 0


_default_get_app_list = admin.site.get_app_list

# تصنيف قوائم لوحة التحكم في مجموعات عربية مرتّبة (أسماء كلاسات النماذج)
_ADMIN_GROUPS = [
    ('المبيعات والزبائن', ['MobilePos', 'Order', 'ChatThread', 'PartsAssistant', 'BotWord', 'BotLesson', 'BotThought',
                           'SaleReservation', 'Customer']),
    ('المنتجات والمخزون', ['ProductReview', 'StockCheckLink', 'Product', 'Category', 'StockMove']),
    ('تفاعل الزبائن', ['Review', 'PushSubscription', 'PhoneOTP']),
    ('المحتوى التعليمي', ['Course', 'CourseRegistration', 'CourseReview', 'EducationalVideo', 'DownloadableFile']),
    ('مشاريع التخرّج', ['GraduationProject', 'ProjectHelpRequest']),
    ('واجهة الموقع', ['SiteSettings', 'SiteSection', 'TeamMember']),
    ('الإعدادات', ['SupportPushSettings']),
    ('البرنامج والمزامنة', ['MobilePosProfile', 'PosDevice', 'PosEvent', 'AppRelease', 'PartnerStore']),
    ('إنترنت الأشياء', ['IotPayment', 'IotAccount', 'IotPlan', 'Channel', 'IotSettings']),
    ('المستخدمون والصلاحيات', ['User', 'Group']),
]

# أسماء أوضح في القائمة الجانبية (بدون تغيير أسماء النماذج نفسها)
_ADMIN_NAV_NAMES = {
    'ProductReview': 'المنتجات والأسعار',
    'Product': 'جدول المنتجات المتقدّم',
}


def _get_app_list_grouped(request, app_label=None):
    """يعيد تنظيم قوائم الأدمن في مجموعات عربية مصنّفة بدل تجميعها تحت «Store»."""
    app_list = _default_get_app_list(request, app_label)
    if app_label is not None:          # صفحة تطبيق واحد: اترك الافتراضي
        return app_list
    models_by_name = {}
    for app in app_list:
        for model in app.get('models', []):
            name = model.get('object_name')
            model['pn_badge'] = _badge_count_for_model(name)
            if name in _ADMIN_NAV_NAMES:
                model['name'] = _ADMIN_NAV_NAMES[name]
            models_by_name[name] = model
    user = request.user
    if (user.is_active and user.is_staff and
            (user.has_perm('store.view_chatthread') or user.has_perm('store.change_chatthread'))):
        models_by_name['SupportPushSettings'] = {
            'name': 'إشعارات الدعم', 'object_name': 'SupportPushSettings',
            'admin_url': reverse('support_push_page'), 'add_url': None,
            'perms': {'view': True}, 'view_only': True, 'pn_badge': 0,
        }
    if user.is_active and user.is_staff and (user.has_perm('store.view_product') or
                                             user.has_perm('store.view_productreview')):
        models_by_name['PartsAssistant'] = {
            'name': 'مساعد القطع', 'object_name': 'PartsAssistant',
            'admin_url': reverse('parts_assistant'), 'add_url': None,
            'perms': {'view': True}, 'view_only': True, 'pn_badge': 0,
        }
    if user.is_active and MobilePosProfile.objects.filter(user=user, is_active=True).exists():
        # البيع المباشر (/pos/) — لمن له حساب بيع مباشر فقط، وإلا لا تفتح له الصفحة
        models_by_name['MobilePos'] = {
            'name': 'البيع المباشر', 'object_name': 'MobilePos',
            'admin_url': '/pos/', 'add_url': None,
            'perms': {'view': True}, 'view_only': True, 'pn_badge': 0,
        }
    grouped, used = [], set()
    for idx, (title, names) in enumerate(_ADMIN_GROUPS):
        models = [models_by_name[n] for n in names if n in models_by_name]
        if not models:
            continue
        used.update(n for n in names if n in models_by_name)
        grouped.append({'name': title, 'app_label': f'group_{idx}',
                        'app_url': '', 'has_module_perms': True, 'models': models})
    others = [m for n, m in models_by_name.items() if n not in used]
    if others:
        grouped.append({'name': '🗂️ أخرى', 'app_label': 'group_other',
                        'app_url': '', 'has_module_perms': True, 'models': others})
    return grouped


admin.site.get_app_list = _get_app_list_grouped


def _fmt_iqd(n):
    try:
        return f"{int(round(n or 0)):,}"
    except Exception:
        return "0"


PRICED_Q = Q(price_usd__gt=0) | Q(price_locked=True)
NO_IMAGE_Q = Q(image='') | Q(image__isnull=True)


def _today_shop_sales():
    """مبيعات اليوم من الحاسبتين والهاتف (وصولات البرنامج) — عددها وصافيها."""
    from datetime import timedelta

    from django.utils import timezone
    today = timezone.localtime().strftime('%Y-%m-%d')
    since = (timezone.now() - timedelta(days=2)).strftime('%Y-%m-%dT%H:%M')
    sales, deleted = {}, set()
    for entity_uuid, op, payload in (PosEvent.objects.filter(entity='sale', created_at__gte=since)
                                     .order_by('seq').values_list('entity_uuid', 'op', 'payload')):
        payload = payload or {}
        key = payload.get('uuid') or entity_uuid
        if op == 'delete':
            deleted.add(key)
            continue
        sales.setdefault(key, {}).update({k: v for k, v in payload.items() if k != 'items' or v})
    count, net = 0, 0.0
    for key, sale in sales.items():
        if key in deleted or sale.get('is_quote') or not str(sale.get('date') or '').startswith(today):
            continue
        try:
            net += float(sale.get('total') or 0) - float(sale.get('discount') or 0)
        except (TypeError, ValueError):
            continue
        count += 1
    return count, net


def _dashboard_context(request):
    """كل ما تعرضه الصفحة الرئيسية للوحة: أرقام اليوم، وما يحتاج انتباهك، وآخر الطلبات."""
    from django.utils import timezone

    P = Product.objects.filter(deleted_at__isnull=True)
    total = P.count()
    visible = P.filter(reviewed=True).count()
    verified = P.filter(PRICED_Q).count()
    vis_unverified = P.filter(reviewed=True).exclude(PRICED_Q).count()
    zero_visible = P.filter(reviewed=True, sell_price__lte=0).count()
    ready_hidden = (P.filter(reviewed=False, quantity__gt=0, sell_price__gt=0).filter(PRICED_Q)
                    .exclude(NO_IMAGE_Q).count())
    out_visible = P.filter(reviewed=True, quantity__lte=0).count()
    in_stock = P.filter(quantity__gt=0)
    inv_buy = in_stock.aggregate(v=Sum(F('buy_price') * F('quantity'), output_field=FloatField()))['v'] or 0
    inv_sell = in_stock.aggregate(v=Sum(F('sell_price') * F('quantity'), output_field=FloatField()))['v'] or 0
    low_stock = list(P.filter(reviewed=True, quantity__gt=0, quantity__lte=2).order_by('quantity', 'name')[:8])

    start = timezone.localtime().replace(hour=0, minute=0, second=0, microsecond=0)
    orders_today = Order.objects.filter(created_at__gte=start).exclude(status='cancelled')
    today_orders_n = orders_today.count()
    today_orders_v = orders_today.aggregate(v=Sum('total'))['v'] or 0
    pending = Order.objects.filter(status='pending').count()
    confirmed_open = Order.objects.filter(status='confirmed', prepared_at__isnull=True).count()
    unread_chats = ChatThread.objects.filter(admin_unread__gt=0).count()
    reserved = SaleReservation.objects.filter(status='reserved').count()
    reviews_pending = Review.objects.filter(is_approved=False).count()
    regs_pending = CourseRegistration.objects.filter(status='pending').count()
    help_new = ProjectHelpRequest.objects.filter(status='new').count()
    try:
        shop_n, shop_v = _today_shop_sales()
    except Exception:
        logger.exception('today shop sales failed')
        shop_n, shop_v = 0, 0

    ws = reverse('admin:store_productreview_changelist')
    attention = [
        {'icon': 'receipt', 'tone': 'bad', 'count': pending, 'title': 'طلبات جديدة تنتظر التأكيد',
         'url': reverse('admin:store_order_changelist') + '?status=pending'},
        {'icon': 'chat', 'tone': 'bad', 'count': unread_chats, 'title': 'محادثات غير مقروءة',
         'url': reverse('admin:store_chatthread_changelist')},
        {'icon': 'truck', 'tone': 'warn', 'count': confirmed_open, 'title': 'طلبات مؤكّدة لم تُجهَّز بعد',
         'url': reverse('admin:store_order_changelist') + '?status=confirmed'},
        {'icon': 'clock', 'tone': 'warn', 'count': reserved, 'title': 'حجوزات بيع قائمة',
         'url': reverse('admin:store_salereservation_changelist') + '?status__exact=reserved'},
        {'icon': 'tag', 'tone': 'warn', 'count': vis_unverified, 'title': 'منتجات ظاهرة سعرها غير مؤكَّد',
         'url': ws + '?f=unverified_visible'},
        {'icon': 'alert', 'tone': 'bad', 'count': zero_visible, 'title': 'منتجات ظاهرة بلا سعر بيع',
         'url': ws + '?f=zero_visible'},
        {'icon': 'eye', 'tone': 'info', 'count': ready_hidden, 'title': 'منتجات مخفية جاهزة للإظهار',
         'url': ws + '?f=ready', 'hint': 'متوفرة ولها صورة وسعر مؤكَّد'},
        {'icon': 'package', 'tone': 'mute', 'count': out_visible, 'title': 'منتجات ظاهرة نافدة',
         'url': ws + '?f=out_visible'},
        {'icon': 'cards', 'tone': 'warn', 'count': len(_grey_ids()), 'title': 'منتجات بانتظار التأكيد بالمحل',
         'url': ws + '?f=grey', 'hint': 'القائمة الرمادية من تدقيق البطاقات'},
        {'icon': 'receipt', 'tone': 'bad', 'count': _iot_pending(), 'title': 'اشتراكات إنترنت الأشياء بانتظار التأييد',
         'url': '/admin/iot/iotpayment/?status__exact=pending', 'hint': 'تحقق من صورة وصل التحويل ثم أيِّد'},
        {'icon': 'star', 'tone': 'info', 'count': reviews_pending, 'title': 'تقييمات تنتظر الاعتماد',
         'url': reverse('admin:store_review_changelist') + '?is_approved__exact=0'},
        {'icon': 'clipboard', 'tone': 'info', 'count': regs_pending, 'title': 'تسجيلات دورات معلّقة',
         'url': reverse('admin:store_courseregistration_changelist') + '?status__exact=pending'},
        {'icon': 'help', 'tone': 'info', 'count': help_new, 'title': 'طلبات مساعدة مشاريع جديدة',
         'url': reverse('admin:store_projecthelprequest_changelist') + '?status__exact=new'},
    ]
    attention = [a for a in attention if a['count']]

    recent = list(Order.objects.annotate(n_items=Count('items')).order_by('-created_at')[:6])
    for o in recent:
        o.badge = _ORDER_BADGE.get(o.status, 'mute')

    try:
        from . import stock_check
        check = stock_check.progress()
        check['url'] = reverse('admin:store_stockchecklink_changelist')
    except Exception:
        logger.exception('stock check progress failed')
        check = None

    def pct(a, b):
        return round(100.0 * a / b, 1) if b else 0

    return {
        'kpis': [
            {'icon': 'store', 'k': 'var(--pn-success)', 'ks': 'var(--pn-success-soft)', 'label': 'مبيعات المحل اليوم',
             'value': _fmt_iqd(shop_v), 'unit': 'د.ع', 'hint': f'{shop_n} وصل من الحاسبتين والهاتف'},
            {'icon': 'receipt', 'k': 'var(--pn-accent)', 'ks': 'var(--pn-accent-soft)', 'label': 'طلبات الموقع اليوم',
             'value': _fmt_iqd(today_orders_n), 'unit': '', 'hint': f'بقيمة {_fmt_iqd(today_orders_v)} د.ع · تنتظر التأكيد: {pending}',
             'url': reverse('admin:store_order_changelist')},
            {'icon': 'package', 'k': 'var(--pn-primary)', 'ks': 'var(--pn-primary-soft)', 'label': 'المنتجات',
             'value': _fmt_iqd(total), 'unit': '', 'hint': f'ظاهرة {visible} · مخفية {total - visible}', 'url': ws},
            {'icon': 'trend', 'k': 'var(--pn-violet)', 'ks': 'var(--pn-violet-soft)', 'label': 'قيمة المخزون (بيع)',
             'value': _fmt_iqd(inv_sell), 'unit': 'د.ع', 'hint': f'شراء {_fmt_iqd(inv_buy)} · ربح متوقّع {_fmt_iqd(inv_sell - inv_buy)}'},
        ],
        'attention': attention,
        'check': check,
        'recent_orders': recent,
        'low_stock': low_stock,
        'pricing': {
            'total': total, 'verified': verified, 'unverified': total - verified,
            'visible': visible, 'hidden': total - visible,
            'verified_pct': pct(verified, total), 'visible_pct': pct(visible, total),
            'vis_unverified': vis_unverified, 'ws': ws,
        },
    }


_ORDER_BADGE = {'pending': 'warn', 'confirmed': 'pri', 'prepared': 'ok', 'shipped': 'vio',
                'delivered': 'ok', 'paid': 'info', 'cancelled': 'bad'}


_orig_index = admin.site.index


def _index_with_stats(request, extra_context=None):
    extra_context = extra_context or {}
    try:
        extra_context['dash'] = _dashboard_context(request)
    except Exception:
        logger.exception('dashboard stats computation failed')
    # لتفعيل الإشعارات بضغطة واحدة من شريط الأدمن (المفتاح العام ليس سرّاً)
    from django.conf import settings as _settings
    extra_context['vapid_public_key'] = getattr(_settings, 'VAPID_PUBLIC_KEY', '')
    return _orig_index(request, extra_context)


admin.site.index = _index_with_stats


@admin.register(SiteSettings)
class SiteSettingsAdmin(admin.ModelAdmin):
    fieldsets = (
        ('هوية الموقع', {'fields': ('site_name', 'tagline', 'logo')}),
        ('واجهة الصفحة الرئيسية', {'fields': ('hero_title', 'hero_subtitle', 'hero_image')}),
        ('ألوان المتجر', {'fields': ('primary_color', 'accent_color')}),
        ('معلومات التواصل', {
            'fields': (('phone', 'phone_label'), ('phone2', 'phone2_label'), 'whatsapp', 'address'),
            'description': 'يظهر العنوان ورقما الهاتفين في أعلى الموقع على الجوال.'}),
        ('التسعير التلقائي — سعر الصرف وشرائح النقل والربح', {
            'fields': ('usd_rate',
                       ('tier1_max_usd', 'tier1_ship_pct', 'tier1_profit_pct'),
                       ('tier2_max_usd', 'tier2_ship_pct', 'tier2_profit_pct'),
                       ('tier3_max_usd', 'tier3_ship_pct', 'tier3_profit_pct'),
                       ('tier4_max_usd', 'tier4_ship_pct', 'tier4_profit_pct'),
                       ('tier5_max_usd', 'tier5_ship_pct', 'tier5_profit_pct'),
                       ('tier6_max_usd', 'tier6_ship_pct', 'tier6_profit_pct'),
                       ('tier7_ship_pct', 'tier7_profit_pct'),
                       ('round_threshold', 'round_step_low', 'round_step_high'),
                       'tiers_preview'),
            'description': 'السعر الدولاري يحدّد شريحة المنتج. سعر الشراء = الدولاري × (1 + نقل الشريحة٪) × سعر الصرف. '
                           'سعر البيع = الشراء × (1 + ربح الشريحة٪)، ولا ينزل عن «أدنى سعر بيع» (سعر أردونك) إن وُجد. '
                           'سعر البيع يُقرَّب للأعلى: حتى «حدّ التقريب» بالخطوة الصغيرة، وما فوقه بالكبيرة (سعر الشراء لأقرب 50). المنتج الذي كُتب فيه «هامش نقل خاص» يأخذ نسبته هو بدل الشريحة. '
                           '⚠️ الحفظ يُعيد تسعير كل منتج له سعر دولاري فوراً.',
        }),
        ('التوصيل', {
            'fields': ('delivery_fee', 'delivery_fees_by_province'),
            'description': 'الأجور العامة لكل المحافظات، ومحافظات بأجور خاصة (مثل النجف = 4000). '
                           'تظهر للزبون في السلة وتتغيّر فور اختياره محافظته.',
        }),
        ('بوت الدردشة', {
            'fields': ('bot_wait_minutes', 'bot_staff_idle_minutes', 'work_hours', 'delivery_time', 'bot_llm'),
            'description': 'البوت يجيب الزبائن تلقائياً. حين يطلب الزبون موظفاً يسكت البوت، ثم يعود يساعده '
                           'إن لم يرد أحد خلال المدة الأولى. وبعد رد الموظف يعود البوت إن سأل الزبون بعد المدة الثانية.',
        }),
        ('تحسين محركات البحث (SEO)', {
            'fields': ('meta_description', 'meta_keywords', 'google_site_verification'),
            'description': 'إعدادات تساعد على ظهور المتجر في نتائج بحث جوجل بسرعة.',
        }),
    )

    readonly_fields = ('tiers_preview',)

    @admin.display(description='الشرائح الحالية (بعد الحفظ)')
    def tiers_preview(self, obj):
        if not obj or not obj.pk:
            return '—'
        rate = obj.usd_rate or 0
        rows = []
        tiers = obj.price_tiers()
        counts = [0] * len(tiers)
        priced = Product.objects.filter(deleted_at__isnull=True, price_usd__gt=0)
        fixed = priced.exclude(shipping_pct=None).count()
        for usd in priced.filter(shipping_pct=None).values_list('price_usd', flat=True):
            for i, (lo, hi, _, _) in enumerate(tiers):
                if hi is None or usd < hi:
                    counts[i] += 1
                    break
        for i, (lo, hi, ship, profit) in enumerate(tiers):
            rng = f'أقل من {hi:g}$' if lo == 0 else (f'من {lo:g}$ إلى أقل من {hi:g}$' if hi else f'{lo:g}$ فأكثر')
            ex = (lo + hi) / 2 if hi else lo * 1.5
            buy = Product._round50(ex * rate * (1 + ship / 100.0))
            sell = obj.round_sell(ex * rate * (1 + ship / 100.0) * (1 + profit / 100.0))
            rows.append(format_html(
                '<tr><td>{}</td><td>{}</td><td>{}%</td><td>{}%</td><td>{}$ ← شراء {} / بيع {}</td><td>{}</td></tr>',
                i + 1, rng, f'{ship:g}', f'{profit:g}', f'{ex:g}', f'{buy:,}', f'{sell:,}', counts[i]))
        head = ('<table style="border-collapse:collapse;font-size:13px" cellpadding="6" border="1">'
                '<tr style="background:#f3f6fa"><th>#</th><th>السعر الدولاري</th><th>النقل</th>'
                '<th>الربح</th><th>مثال</th><th>منتجات تتبعها</th></tr>')
        note = format_html('<div style="margin-top:6px;color:#b45309">{} منتجاً لها «هامش نقل خاص» ثابت ولا تتبع شرائح النقل (لكنها تتبع ربح الشريحة).</div>', fixed) if fixed else ''
        return format_html('{}{}</table>{}', mark_safe(head), mark_safe(''.join(rows)), note)

    def has_add_permission(self, request):
        return not SiteSettings.objects.exists()


def _reconcile_price_fields(obj, form):
    """يوفّق بين «السعر الدولاري» و«الشراء/البيع» حسب الحقل الذي عدّله المستخدم فعلاً:
    - عدّل السعر الدولاري فقط → اشتق الشراء/البيع منه آلياً.
    - عدّل الشراء/البيع يدوياً → احترم القيمة المكتوبة (لا تُكتب فوقها)، ووفّق
      السعر الدولاري مع سعر الشراء الجديد لتبقى متّسقة عند تغيير الإعدادات لاحقاً.
    يُصلح خطأ كان يعيد كتابة التعديل اليدوي من المعادلة فيضيع السعر الجديد."""
    changed = set(getattr(form, 'changed_data', None) or [])
    manual_price = bool(changed & {'buy_price', 'sell_price'})
    if obj.price_usd and (changed & {'price_usd', 'shipping_pct', 'sell_floor', 'price_locked'}) and not manual_price:
        res = obj.compute_prices()
        if res:
            obj.buy_price, obj.sell_price = res
    elif 'buy_price' in changed and obj.buy_price:
        usd = SiteSettings.load().usd_from_buy(obj.buy_price, obj.shipping_pct)
        if usd:
            obj.price_usd = usd


class CategoryAdminForm(forms.ModelForm):
    """استمارة التصنيف: الأب يُختار بنفس القوائم المتتابعة المستعملة في المنتج."""

    class Meta:
        model = Category
        fields = ('name', 'parent', 'order', 'is_active')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['parent'] = CategoryCascadeField(
            label='التصنيف الأب',
            help_text='اتركه فارغاً ليكون تصنيفاً رئيسياً.',
            exclude_branch=self.instance if self.instance.pk else None,
        )
        self.fields['parent'].initial = self.instance.parent_id


@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin):
    """صفحة التصنيفات: شجرة واحدة للكل، وإضافة الفروع من مكانها.

    كانت قائمة مسطّحة من ٦٥ سطراً لا يُعرف منها من ابن من. صارت شجرة
    الرئيسية أولاً وتحت كل واحد فروعه، ومع كل عقدة زر «＋ فرع» يضيف تحتها
    مباشرة — نفس نقطة الإضافة التي تستعملها استمارة المنتج.
    """

    form = CategoryAdminForm
    list_display = ('name', 'parent', 'order', 'is_active')
    list_editable = ('order', 'is_active')
    search_fields = ('name',)
    list_filter = ('is_active',)
    ordering = ('order', 'name')

    def get_urls(self):
        return [
            path('quick-add/', self.admin_site.admin_view(self.category_quick_add),
                 name='store_category_quick_add'),
        ] + super().get_urls()

    def changelist_view(self, request, extra_context=None):
        # ?flat=1 يُرجع جدول جانغو المعتاد (للتعديل الجماعي والحذف)
        if request.GET.get('flat'):
            return super().changelist_view(request, extra_context)

        counts = dict(
            Product.objects.visible()
            .exclude(category__isnull=True)
            .values_list('category')
            .annotate(total=Count('id'))
        )
        nodes = list(Category.objects.order_by('order', 'name'))
        by_parent = {}
        for node in nodes:
            by_parent.setdefault(node.parent_id, []).append(node)

        def build(parent_id, depth):
            branch = []
            for node in by_parent.get(parent_id, []):
                subs = build(node.pk, depth + 1)
                branch.append({
                    'id': node.pk,
                    'name': node.name,
                    'is_active': node.is_active,
                    'own_count': counts.get(node.pk, 0),
                    'total_count': counts.get(node.pk, 0) + sum(s['total_count'] for s in subs),
                    'change_url': reverse('admin:store_category_change', args=[node.pk]),
                    'shop_url': f'/?view=electronics&category={node.pk}',
                    'subs': subs,
                })
            return branch

        context = {
            **self.admin_site.each_context(request),
            'title': 'التصنيفات',
            'opts': self.model._meta,
            'roots': build(None, 0),
            'total': len(nodes),
            'add_url': reverse('admin:store_category_quick_add'),
            'flat_url': f'{request.path}?flat=1',
            'can_add': request.user.has_perm('store.add_category'),
        }
        return TemplateResponse(request, 'admin/store/category_tree.html', context)

    def category_quick_add(self, request):
        """يضيف تصنيفاً من شجرة التصنيفات أو من استمارة المنتج بلا مغادرة الصفحة."""
        if request.method != 'POST':
            return JsonResponse({'ok': False, 'error': 'POST only'}, status=405)
        if not request.user.has_perm('store.add_category'):
            return JsonResponse({'ok': False, 'error': 'لا صلاحية لإضافة تصنيف.'},
                                status=403)

        name = (request.POST.get('name') or '').strip()
        if not name:
            return JsonResponse({'ok': False, 'error': 'اكتب اسم التصنيف.'})

        parent = None
        parent_id = (request.POST.get('parent') or '').strip()
        if parent_id:
            parent = Category.objects.filter(pk=parent_id).first()
            if parent is None:
                return JsonResponse({'ok': False, 'error': 'التصنيف الأب غير موجود.'})

        if Category.objects.filter(name=name, parent=parent).exists():
            return JsonResponse({'ok': False, 'error': f'«{name}» موجود هنا مسبقاً.'})

        category = Category.objects.create(name=name, parent=parent)
        return JsonResponse({
            'ok': True,
            'id': category.pk,
            'name': category.name,
            'parent': str(parent.pk) if parent else None,
        })


@admin.register(SiteSection)
class SiteSectionAdmin(admin.ModelAdmin):
    list_display = ('title', 'section_type', 'url', 'order', 'is_active')
    list_editable = ('order', 'is_active')
    list_filter = ('section_type', 'is_active')
    search_fields = ('title', 'description')


class ProductImagesWidget(forms.ClearableFileInput):
    """منطقة واحدة لكل صور المنتج: لصق (Ctrl+V) أو سحب أو اختيار من الحاسبة.

    استبدلت حقل «الصورة الرئيسية» أعلى الاستمارة وجدول «الصور الإضافية»
    أسفلها — كانا مكانين منفصلين لشيء واحد.
    """
    allow_multiple_selected = True

    def __init__(self, attrs=None):
        super().__init__(attrs)
        self.product = None

    def value_from_datadict(self, data, files, name):
        if hasattr(files, 'getlist'):
            return files.getlist(name)
        value = files.get(name)
        return [value] if value else []

    def render(self, name, value, attrs=None, renderer=None):
        existing = []
        product = self.product
        if product is not None and product.pk:
            if product.image:
                existing.append({'token': 'main', 'url': product.image.url,
                                 'is_main': True})
            for extra in product.gallery_images.all():
                existing.append({'token': f'g{extra.pk}', 'url': extra.image.url,
                                 'is_main': False})
        return render_to_string('admin/store/product_images_widget.html', {
            'field_name': name,
            'existing': existing,
            'max_images': MAX_PRODUCT_IMAGES,
        })


class CategoryCascadeWidget(forms.Widget):
    """قوائم متتابعة للتصنيفات: الرئيسية أولاً، ثم أبناء ما اخترته، وهكذا.

    القائمة الطويلة الواحدة التي تسرد ٦٥ تصنيفاً بصيغة «الأب › الابن» صعبة
    التصفّح. هنا لا يرى المستخدم إلا ما يخصّ مستواه، ويستطيع إضافة تصنيف
    جديد في أي مستوى بلا مغادرة الصفحة.
    """

    def __init__(self, attrs=None, exclude_branch=None):
        super().__init__(attrs)
        # عند تعديل تصنيف لا يجوز أن يُعرض هو ولا فروعه كأب له
        self.excluded = set(exclude_branch.descendant_ids()) if exclude_branch else set()

    def get_context(self, name, value, attrs):
        return {}

    def value_from_datadict(self, data, files, name):
        return data.get(name) or None

    def render(self, name, value, attrs=None, renderer=None):
        tree = {'__roots__': []}
        queryset = Category.objects.filter(is_active=True).order_by('order', 'name')
        if self.excluded:
            queryset = queryset.exclude(pk__in=self.excluded)
        for category in queryset:
            tree[str(category.pk)] = {
                'name': category.name,
                'parent': str(category.parent_id) if category.parent_id else None,
                'children': [],
            }
        for key, item in tree.items():
            if key == '__roots__':
                continue
            if item['parent'] and item['parent'] in tree:
                tree[item['parent']]['children'].append(key)
            elif not item['parent']:
                tree['__roots__'].append(key)

        return render_to_string('admin/store/category_cascade_widget.html', {
            'field_name': name,
            'value': value or '',
            'tree_json': json.dumps(tree, ensure_ascii=False),
            'add_url': reverse('admin:store_category_quick_add'),
            'selected_path': value or '',
        })


class CategoryCascadeField(forms.ModelChoiceField):

    def __init__(self, *args, exclude_branch=None, **kwargs):
        kwargs.setdefault('queryset', Category.objects.all())
        kwargs.setdefault('required', False)
        kwargs.setdefault('label', 'التصنيف')
        kwargs.setdefault('widget', CategoryCascadeWidget(exclude_branch=exclude_branch))
        super().__init__(*args, **kwargs)


class MultiImageField(forms.FileField):
    """حقل يقبل عدة ملفات دفعة واحدة.

    forms.FileField القياسي يتحقق من ملف واحد ويرفض القائمة، فنُمرّر كل ملف
    على التحقق وحده ونُرجع قائمة نظيفة.
    """

    widget = ProductImagesWidget

    def clean(self, data, initial=None):
        if not data:
            return []
        if not isinstance(data, (list, tuple)):
            data = [data]
        return [super(MultiImageField, self).clean(item, initial)
                for item in data if item]


class ProductAdminForm(forms.ModelForm):
    specifications_text = forms.CharField(
        required=False,
        label='المواصفات',
        help_text='اكتب كل مواصفة في سطر مستقل بالشكل: الخاصية: القيمة',
        widget=forms.Textarea(
            attrs={
                'rows': 8,
                'placeholder': (
                    'نوع المتحكم: Arduino Uno\n'
                    'جهد التشغيل: 5V\n'
                    'اللون: أزرق'
                ),
            }
        ),
    )

    product_images = MultiImageField(
        required=False,
        label='صور المنتج',
        help_text=f'حتى {MAX_PRODUCT_IMAGES} صور. الأولى هي الرئيسية.',
    )

    category = CategoryCascadeField(
        help_text='اختر المستوى الرئيسي، فتظهر قائمة أبنائه، وهكذا حتى آخر مستوى.',
    )

    class Meta:
        model = Product
        exclude = ('specifications', 'views_count', 'image')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['product_images'].widget.product = self.instance
        if self.instance and self.instance.pk:
            specifications = self.instance.specifications or {}
            if isinstance(specifications, dict):
                self.fields['specifications_text'].initial = '\n'.join(
                    f'{key}: {value}'
                    for key, value in specifications.items()
                )

    def clean_specifications_text(self):
        raw_text = self.cleaned_data.get('specifications_text', '')
        specifications = {}
        for line_number, raw_line in enumerate(raw_text.splitlines(), start=1):
            line = raw_line.strip()
            if not line:
                continue

            separators = [
                position
                for position in (line.find(':'), line.find('='), line.find('：'))
                if position > 0
            ]
            if not separators:
                raise ValidationError(
                    f'السطر {line_number} غير صحيح. '
                    'اكتب المواصفة بالشكل: الخاصية: القيمة'
                )

            separator_position = min(separators)
            key = line[:separator_position].strip()
            value = line[separator_position + 1:].strip()
            if not key or not value:
                raise ValidationError(
                    f'السطر {line_number} يجب أن يحتوي خاصية وقيمة.'
                )
            specifications[key] = value
        return specifications

    def clean_product_images(self):
        uploads = [f for f in (self.cleaned_data.get('product_images') or []) if f]
        for upload in uploads:
            content_type = getattr(upload, 'content_type', '') or ''
            if not content_type.startswith('image/'):
                raise ValidationError(f'«{upload.name}» ليس صورة.')
        return uploads

    def clean(self):
        cleaned = super().clean()
        uploads = cleaned.get('product_images') or []
        removed = self._removed_tokens()

        kept = 0
        if self.instance and self.instance.pk:
            if self.instance.image and 'main' not in removed:
                kept += 1
            kept += sum(1 for extra in self.instance.gallery_images.all()
                        if f'g{extra.pk}' not in removed)

        if kept + len(uploads) > MAX_PRODUCT_IMAGES:
            raise ValidationError(
                f'الحد الأقصى {MAX_PRODUCT_IMAGES} صور للمنتج — '
                f'عندك {kept} وتحاول إضافة {len(uploads)}.')
        return cleaned

    def _removed_tokens(self):
        if hasattr(self.data, 'getlist'):
            return set(self.data.getlist('pi_remove'))
        return set()

    def save(self, commit=True):
        instance = super().save(commit=False)
        instance.specifications = self.cleaned_data['specifications_text']
        if commit:
            instance.save()
            self.save_m2m()
            self.apply_images(instance)
        return instance

    def apply_images(self, product):
        """يُستدعى بعد حفظ المنتج.

        لوحة إدارة Django تستدعي save(commit=False) ثم تحفظ الكائن بنفسها،
        فلا يمكن وضع معالجة الصور داخل فرع commit=True — لن يُنفَّذ أبداً.
        """
        removed = self._removed_tokens()

        if 'main' in removed and product.image:
            product.image = None
            product.thumbnail = None
            product.save(update_fields=['image', 'thumbnail'])

        for extra in list(product.gallery_images.all()):
            if f'g{extra.pk}' in removed:
                extra.delete()

        self._store_uploads(product, self.cleaned_data.get('product_images') or [])

    def _store_uploads(self, product, uploads):
        """أول صورة تملأ الرئيسية إن كانت فارغة، والباقي في المعرض."""
        if not uploads:
            return
        pending = list(uploads)

        if not product.image:
            product.image = pending.pop(0)
            product.thumbnail = None
            product.save()

        used = set(product.gallery_images.values_list('position', flat=True))
        for upload in pending:
            position = next((slot for slot in range(1, MAX_PRODUCT_IMAGES)
                             if slot not in used), None)
            if position is None:
                break
            used.add(position)
            ProductImage.objects.create(product=product, image=upload, position=position)


class HasImageFilter(admin.SimpleListFilter):
    title = 'الصورة'
    parameter_name = 'has_image'

    def lookups(self, request, model_admin):
        return (('no', 'بلا صورة'), ('yes', 'لها صورة'))

    def queryset(self, request, queryset):
        if self.value() == 'no':
            return queryset.filter(Q(image='') | Q(image__isnull=True))
        if self.value() == 'yes':
            return queryset.exclude(Q(image='') | Q(image__isnull=True))
        return queryset


@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):
    form = ProductAdminForm
    # قالب مخصّص: يُخفي الفلتر الجانبي ويضيف شريط دليل الألوان في الأعلى
    change_list_template = 'admin/store/product/change_list.html'

    def get_queryset(self, request):
        # نضيف تعليق sku_pad أولاً ثم نرتّب — وإلا رتّب الأساس قبل وجود التعليق.
        qs = self.model._default_manager.get_queryset().annotate(
            sku_pad=LPad('sku', 12, Value('0')))
        ordering = self.get_ordering(request)
        if ordering:
            qs = qs.order_by(*ordering)
        return qs

    @admin.display(description='SKU', ordering='sku_pad')
    def sku_col(self, obj):
        return obj.sku

    @admin.display(description='صورة')
    def image_preview(self, obj):
        if obj.image:
            return format_html(
                '<img src="{}" style="height:46px;width:46px;object-fit:cover;'
                'border-radius:4px;border:1px solid #ddd" />', obj.image.url)
        return format_html('<span style="color:#c62828;font-size:11px">بلا صورة</span>')

    def save_model(self, request, obj, form, change):
        _reconcile_price_fields(obj, form)
        super().save_model(request, obj, form, change)
        form.apply_images(obj)
        if change:
            push_products_to_offline([obj], user_name=_push_actor(request))

    list_display = ('image_preview', 'name', 'sku_col', 'buy_price', 'sell_price', 'competitor_price',
                    'price_flag', 'review_flag', 'quantity', 'category',
                    'is_featured', 'is_offer', 'updated_at')
    list_editable = ('sell_price', 'competitor_price', 'quantity', 'is_featured', 'is_offer')
    search_fields = ('name', 'sku', 'description')
    # الفلاتر تبقى مسجّلة (لتعمل روابط القوائم السريعة في الشريط العلوي)،
    # لكن القالب المخصّص يُخفي شريطها الجانبي لتوسيع مساحة الجدول.
    list_filter = ('auto_filled', 'needs_review', HasImageFilter, 'is_featured', 'category', 'is_offer')

    def get_ordering(self, request):
        # الترتيب الافتراضي حسب SKU رقمياً (يعتمد تعليق sku_pad في get_queryset)
        return ['sku_pad']
    readonly_fields = ('legacy_name', 'uuid', 'views_count', 'created_at', 'updated_at')
    actions = ('mark_featured', 'unmark_featured', 'clear_review_flags')
    fieldsets = (
        ('صور المنتج', {
            'fields': ('product_images',),
            'description': 'الصق صورة منسوخة، أو اسحبها، أو اخترها من الحاسبة. '
                           'تُضاف مباشرة ويبقى المكان جاهزاً للصورة التالية.',
        }),
        ('بيانات المنتج', {
            'fields': ('name', 'sku', 'description', 'specifications_text'),
        }),
        ('الأسعار والمخزون', {
            'fields': ('price_usd', 'shipping_pct', 'price_locked', 'buy_price', 'aliexpress_url', 'sell_price',
                       'sell_floor', 'competitor_price',
                       'competitor_url', 'quantity', 'is_offer'),
            'description': 'اكتب السعر الدولاري فقط ويُحسب الشراء والبيع تلقائياً من سعر الصرف '
                           'والهوامش في إعدادات الموقع. سعر المنافس = أردنك أو متجر عراقي؛ لوحة '
                           'القائمة تلوّن الفرق بينه وبين سعر بيعك.',
        }),
        ('المراجعة والملء التلقائي', {
            'fields': ('legacy_name', 'auto_filled', 'needs_review', 'review_note', ('verified_by', 'verified_at')),
            'description': 'المنتجات المملوءة تلقائياً مُعلَّمة هنا. من قائمة المنتجات صفِّ بـ«مملوء تلقائياً» '
                           'أو «يحتاج انتباهاً» لمراجعة الدفعة، وبعد التأكد أزِل العلامتين.',
        }),
        ('الإبراز وأولوية الظهور', {
            'fields': ('is_featured', 'featured_priority'),
            'description': 'فعّل «منتج مميّز» ليظهر أولاً في الصفحة الرئيسية. الأولوية الأعلى تظهر قبل غيرها.',
        }),
        ('التنظيم', {'fields': ('category',)}),
        ('معلومات النظام', {'fields': ('uuid', 'views_count', 'created_at', 'updated_at')}),
    )

    @staticmethod
    def _badge(bg, text, fg='#fff'):
        return format_html(
            '<span style="background:{};color:{};padding:2px 6px;border-radius:4px;'
            'white-space:nowrap;font-size:11px">{}</span>', bg, fg, text)

    @admin.display(description='مقارنة السعر')
    def price_flag(self, obj):
        cp = obj.competitor_price or 0
        sp = obj.sell_price or 0
        if cp <= 0:
            return format_html('<span style="color:#999">—</span>')
        if sp <= 0:
            return format_html('<span style="color:#999">بلا سعر بيع</span>')
        diff = (sp - cp) / cp
        pct = round(diff * 100)
        if diff >= 0.30:
            return self._badge('#b71c1c', f'أعلى بكثير +{pct}%')
        if diff <= -0.30:
            return self._badge('#0d47a1', f'أقل بكثير {pct}%')
        if diff >= 0.10:
            return self._badge('#ef6c00', f'أعلى +{pct}%')
        if diff <= -0.10:
            return self._badge('#00838f', f'أقل {pct}%')
        return self._badge('#2e7d32', f'ضمن النطاق {pct:+d}%')

    @admin.display(description='مراجعة')
    def review_flag(self, obj):
        if obj.needs_review:
            return self._badge('#ff5252', 'راجعني')
        if obj.auto_filled:
            return self._badge('#ffca28', 'تلقائي', fg='#000')
        return ''

    @admin.action(description='إزالة علامة المراجعة/الملء التلقائي عن المحدد')
    def clear_review_flags(self, request, queryset):
        updated = queryset.update(auto_filled=False, needs_review=False)
        self.message_user(request, f'تم اعتماد {updated} منتجاً وإزالة علاماتها.')

    @admin.action(description='تمييز المنتجات المحددة (إبراز)')
    def mark_featured(self, request, queryset):
        updated = queryset.update(is_featured=True)
        self.message_user(request, f'تم تمييز {updated} منتجاً.')

    @admin.action(description='إلغاء تمييز المنتجات المحددة')
    def unmark_featured(self, request, queryset):
        updated = queryset.update(is_featured=False)
        self.message_user(request, f'تم إلغاء تمييز {updated} منتجاً.')


# ======================= مساحة «المنتجات والأسعار» =======================
# صفحة عمل واحدة بدل جدول Django المزدحم: فلاتر بأعداد، بحث، وتعديل الاسم
# والأسعار في مكانها مع حفظ فوري لكل منتج — بنفس منطق الحفظ القديم تماماً.

def _iot_pending():
    try:
        from iot.models import IotPayment
        return IotPayment.objects.filter(status=IotPayment.PENDING).count()
    except Exception:
        return 0


def _grey_ids():
    try:
        from . import stock_check
        return list(stock_check.grey_checks())
    except Exception:
        return []


def _ws_filters():
    """(المفتاح، العنوان، الشرط، يظهر كتبويب؟)"""
    has_img = ~NO_IMAGE_Q
    return [
        ('all', 'الكل', Q(), True),
        ('visible', 'ظاهرة', Q(reviewed=True), True),
        ('hidden', 'مخفية', Q(reviewed=False), True),
        ('unverified', 'سعر غير مؤكَّد', ~PRICED_Q, True),
        ('ready', 'جاهزة للإظهار',
         Q(reviewed=False, quantity__gt=0, sell_price__gt=0) & PRICED_Q & has_img, True),
        ('noimage', 'بلا صورة', NO_IMAGE_Q, True),
        ('zero', 'بلا سعر بيع', Q(sell_price__lte=0), True),
        ('out', 'نافدة', Q(quantity__lte=0), True),
        ('low', 'قليلة (١–٢)', Q(quantity__gt=0, quantity__lte=2), True),
        ('locked', 'سعر يدوي مقفل', Q(price_locked=True), True),
        ('attention', 'يحتاج انتباهاً', Q(needs_review=True), True),
        ('grey', 'للتأكيد بالمحل', Q(pk__in=_grey_ids()), True),
        ('unverified_visible', 'ظاهرة بسعر غير مؤكَّد', Q(reviewed=True) & ~PRICED_Q, False),
        ('zero_visible', 'ظاهرة بلا سعر بيع', Q(reviewed=True, sell_price__lte=0), False),
        ('out_visible', 'ظاهرة ونافدة', Q(reviewed=True, quantity__lte=0), False),
    ]


_WS_SORTS = [
    ('sku', 'رقم الحافظة', ('sku_pad', 'id')),
    ('name', 'الاسم', ('name',)),
    ('sell_desc', 'الأغلى أولاً', ('-sell_price',)),
    ('sell_asc', 'الأرخص أولاً', ('sell_price',)),
    ('qty', 'الأقل كمية', ('quantity', 'sku_pad')),
    ('updated', 'آخر تعديل', ('-updated_at',)),
]


def _ws_category_choices():
    """كل التصنيفات بمساراتها الكاملة من استعلام واحد."""
    rows = {c['id']: c for c in Category.objects.values('id', 'name', 'parent_id')}

    def path(cid, depth=0):
        c = rows.get(cid)
        if not c or depth > 8:
            return ''
        parent = path(c['parent_id'], depth + 1) if c['parent_id'] else ''
        return f'{parent} › {c["name"]}' if parent else c['name']
    return sorted(((cid, path(cid)) for cid in rows), key=lambda x: x[1])


def _ws_num(v):
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def _ws_row(p, s, cat_paths=None):
    """بيانات منتج واحد كما تعرضها مساحة العمل (وتُعاد بعد كل حفظ)."""
    usd = _ws_num(p.price_usd)
    buy, sell = _ws_num(p.buy_price) or 0, _ws_num(p.sell_price) or 0
    comp = _ws_num(p.competitor_price)
    tier = None
    if usd:
        tier = {'ship': p.effective_shipping_pct(s), 'profit': p.effective_profit_pct(s),
                'own_ship': p.shipping_pct is not None}
    cmp_pct = cmp_tone = None
    if comp and comp > 0 and sell > 0:
        d = (sell - comp) / comp
        cmp_pct = round(d * 100)
        cmp_tone = ('bad' if d >= 0.30 else 'warn' if d >= 0.10 else
                    'pri' if d <= -0.30 else 'info' if d <= -0.10 else 'ok')
    margin = round((sell - buy) / buy * 100) if buy > 0 and sell > 0 else None
    eng = (p.name or '').split('|')[0].strip()
    img = ''
    try:
        img = p.list_image_url or ''
    except Exception:
        img = ''
    return {
        'id': p.pk, 'name': p.name or '', 'legacy': p.legacy_name or '', 'sku': p.sku or '',
        'qty': p.quantity, 'usd': usd, 'buy': buy, 'sell': sell, 'comp': comp,
        'floor': _ws_num(p.sell_floor), 'ship_override': _ws_num(p.shipping_pct),
        'locked': bool(p.price_locked), 'reviewed': bool(p.reviewed), 'needs_review': bool(p.needs_review),
        'featured': bool(p.is_featured), 'verified': bool((usd or 0) > 0 or p.price_locked),
        'by': p.verified_by or '',
        'img': img, 'cat': (cat_paths or {}).get(p.category_id, ''), 'eng': eng,
        'alibaba': p.alibaba_url or '', 'aliexpress': p.aliexpress_url or '', 'competitor_url': p.competitor_url or '',
        'tier': tier, 'cmp_pct': cmp_pct, 'cmp_tone': cmp_tone, 'margin': margin,
        'change_url': reverse('admin:store_product_change', args=[p.pk]),
    }


def _actor_name(user):
    """اسم المستخدم كما يُعرف في المحل (اسم البيع المباشر: انور/مهند) وإلا اسمه أو حسابه."""
    try:
        prof = user.mobile_pos
        if prof and prof.pos_username:
            return prof.pos_username[:60]
    except Exception:
        pass
    return (user.first_name or user.get_username() or '')[:60]


def _push_actor(request):
    user = getattr(request, 'user', None)
    return _actor_name(user) if user is not None and user.is_authenticated else 'الموقع'


def _mark_verified(obj, user):
    from django.utils import timezone as _tz
    obj.verified_by = _actor_name(user)
    obj.verified_at = _tz.now()


_WS_EDITABLE = ('name', 'price_usd', 'buy_price', 'sell_price', 'competitor_price', 'reviewed', 'price_locked')


@admin.register(ProductReview)
class ProductReviewAdmin(admin.ModelAdmin):
    """صفحة مراجعة وتسعير: مقارنة الاسم القديم/الجديد + الصورة + أسعار الشراء/البيع
    + روابط علي إكسبريس والمنافس، مع تعديل مباشر للاسم والأسعار وزر «تم الفحص»."""
    change_list_template = 'admin/store/productreview/change_list.html'
    list_per_page = 100
    search_fields = ('name', 'sku', 'legacy_name')
    list_filter = ('reviewed', 'needs_review', 'auto_filled', 'price_locked', HasImageFilter, 'category')
    list_display = ('image_preview', 'legacy_name', 'name', 'price_usd', 'buy_price', 'bab_link',
                    'ali_link', 'sell_price', 'competitor_price', 'comp_link', 'price_flag', 'reviewed_flag')
    list_display_links = ('legacy_name',)
    list_editable = ('name', 'price_usd', 'buy_price', 'sell_price', 'competitor_price')
    actions = ('save_confirm_show', 'hide_from_site')

    # ---------------- مساحة العمل ----------------
    WS_PAGE_SIZE = 40

    def get_urls(self):
        wrap = self.admin_site.admin_view
        return [
            path('api/<int:pk>/save/', wrap(self.ws_save), name='store_productreview_ws_save'),
            path('api/bulk/', wrap(self.ws_bulk), name='store_productreview_ws_bulk'),
            # الجدول القديم بإجراءاته الجماعية — احتياطاً لمن يريده
            path('classic/', wrap(self.classic_changelist), name='store_productreview_classic'),
        ] + super().get_urls()

    def classic_changelist(self, request):
        return super().changelist_view(request)

    def changelist_view(self, request, extra_context=None):
        if request.method == 'POST':
            return super().changelist_view(request, extra_context)
        if not self.has_view_or_change_permission(request):
            from django.core.exceptions import PermissionDenied
            raise PermissionDenied
        from django.core.paginator import Paginator

        filters = _ws_filters()
        fmap = {k: (label, q) for k, label, q, _ in filters}
        f = request.GET.get('f') or 'all'
        if f not in fmap:
            f = 'all'
        q = (request.GET.get('q') or '').strip()
        cat = request.GET.get('cat') or ''
        by = request.GET.get('by') or ''
        sort = request.GET.get('sort') or 'sku'
        sorts = {k: order for k, _, order in _WS_SORTS}
        if sort not in sorts:
            sort = 'sku'

        scope = Product.objects.filter(deleted_at__isnull=True)
        for token in q.split()[:6]:
            scope = scope.filter(Q(name__icontains=token) | Q(legacy_name__icontains=token) | Q(sku__iexact=token))
        if cat.isdigit():
            c = Category.objects.filter(pk=int(cat)).first()
            if c:
                scope = scope.filter(category_id__in=c.descendant_ids())
        verifiers = sorted(v for v in Product.objects.filter(deleted_at__isnull=True)
                           .exclude(verified_by='').values_list('verified_by', flat=True).distinct())
        if by == 'none':
            scope = scope.filter(verified_by='')
        elif by in verifiers:
            scope = scope.filter(verified_by=by)
        else:
            by = ''
        counts = scope.aggregate(**{k: Count('id', filter=fq) for k, _, fq, _ in filters})

        qs = (scope.filter(fmap[f][1]).annotate(sku_pad=LPad('sku', 12, Value('0')))
              .order_by(*sorts[sort]))
        page = Paginator(qs, self.WS_PAGE_SIZE).get_page(request.GET.get('page'))

        s = SiteSettings.load()
        cats = _ws_category_choices()
        cat_paths = dict(cats)
        rows = [_ws_row(p, s, cat_paths) for p in page.object_list]

        def url_with(**kw):
            params = {'f': f, 'q': q, 'cat': cat, 'by': by, 'sort': sort}
            params.update(kw)
            from urllib.parse import urlencode
            return '?' + urlencode({k: v for k, v in params.items() if v and not (k == 'f' and v == 'all')
                                    and not (k == 'sort' and v == 'sku')})

        tabs = [{'key': k, 'label': label, 'n': counts.get(k, 0), 'on': k == f, 'url': url_with(f=k, page='')}
                for k, label, _, show in filters if show or k == f]
        pages = []
        if page.paginator.num_pages > 1:
            for n in page.paginator.get_elided_page_range(page.number, on_each_side=2, on_ends=1):
                pages.append({'n': n, 'url': url_with(page=n) if isinstance(n, int) else '', 'on': n == page.number})

        context = dict(self.admin_site.each_context(request))
        context.update({
            'title': 'المنتجات والأسعار',
            'opts': self.model._meta,
            'rows': rows, 'tabs': tabs, 'page': page, 'pages': pages,
            'f': f, 'f_label': fmap[f][0], 'q': q, 'cat': cat, 'sort': sort, 'by': by, 'verifiers': verifiers,
            'sorts': [(k, label) for k, label, _ in _WS_SORTS], 'cats': cats,
            'total_scope': counts.get('all', 0),
            'prev_url': url_with(page=page.previous_page_number()) if page.has_previous() else '',
            'next_url': url_with(page=page.next_page_number()) if page.has_next() else '',
            'pricing_cfg': {
                'rate': s.usd_rate or 0,
                'tiers': [[lo or 0, hi, ship, profit] for lo, hi, ship, profit in s.price_tiers()],
                'round_threshold': s.round_threshold or 0,
                'step_low': s.round_step_low or 50, 'step_high': s.round_step_high or 250,
            },
            'save_url': reverse('admin:store_productreview_ws_save', args=[0]).replace('/0/', '/{id}/'),
            'bulk_url': reverse('admin:store_productreview_ws_bulk'),
            'classic_url': reverse('admin:store_productreview_classic'),
            'add_url': reverse('admin:store_product_add'),
            'settings_url': reverse('admin:store_sitesettings_changelist'),
            'can_change': self.has_change_permission(request),
        })
        return TemplateResponse(request, 'admin/store/productreview/workspace.html', context)

    def ws_save(self, request, pk):
        """حفظ منتج واحد من مساحة العمل — نفس منطق الحفظ في الأدمن (save_model)."""
        if request.method != 'POST':
            return JsonResponse({'ok': False, 'error': 'POST فقط'}, status=405)
        if not self.has_change_permission(request):
            return JsonResponse({'ok': False, 'error': 'لا تملك صلاحية التعديل'}, status=403)
        obj = Product.objects.filter(pk=pk, deleted_at__isnull=True).first()
        if not obj:
            return JsonResponse({'ok': False, 'error': 'المنتج غير موجود'}, status=404)
        try:
            data = json.loads(request.body.decode('utf-8') or '{}')
        except (ValueError, UnicodeDecodeError):
            return JsonResponse({'ok': False, 'error': 'بيانات غير صالحة'}, status=400)
        fields = [k for k in _WS_EDITABLE if k in data]
        if not fields:
            return JsonResponse({'ok': False, 'error': 'لا شيء للحفظ'}, status=400)
        post = {}
        for k in fields:
            v = data[k]
            if isinstance(v, bool):
                if v:
                    post[k] = 'on'
            elif v is None:
                post[k] = ''
            else:
                post[k] = str(v).replace(',', '').strip() if k != 'name' else str(v).strip()
        Form = forms.modelform_factory(Product, fields=fields)
        form = Form(post, instance=obj)
        if not form.is_valid():
            errs = '؛ '.join(f'{form.fields[k].label}: {" ".join(v)}' if k in form.fields else ' '.join(v)
                            for k, v in form.errors.items())
            return JsonResponse({'ok': False, 'error': errs or 'قيمة غير صحيحة'}, status=400)
        obj = form.save(commit=False)
        if obj.reviewed:
            obj.needs_review = False
        if (('reviewed' in form.changed_data and obj.reviewed)
                or ('price_locked' in form.changed_data and obj.price_locked)):
            _mark_verified(obj, request.user)
        _reconcile_price_fields(obj, form)
        obj.save()
        if form.changed_data:
            self.log_change(request, obj, self.construct_change_message(request, form, None))
            push_products_to_offline([obj], user_name=_push_actor(request))
        cat_paths = dict(_ws_category_choices()) if obj.category_id else {}
        return JsonResponse({'ok': True, 'changed': form.changed_data,
                             'row': _ws_row(obj, SiteSettings.load(), cat_paths)})

    def ws_bulk(self, request):
        """إظهار/إخفاء عدّة منتجات دفعة واحدة."""
        if request.method != 'POST':
            return JsonResponse({'ok': False, 'error': 'POST فقط'}, status=405)
        if not self.has_change_permission(request):
            return JsonResponse({'ok': False, 'error': 'لا تملك صلاحية التعديل'}, status=403)
        try:
            data = json.loads(request.body.decode('utf-8') or '{}')
        except (ValueError, UnicodeDecodeError):
            return JsonResponse({'ok': False, 'error': 'بيانات غير صالحة'}, status=400)
        ids = [int(i) for i in (data.get('ids') or []) if str(i).isdigit()][:500]
        action = data.get('action')
        qs = Product.objects.filter(pk__in=ids, deleted_at__isnull=True)
        if action == 'show':
            from django.utils import timezone as _tz
            n = qs.update(reviewed=True, needs_review=False, verified_by=_actor_name(request.user),
                          verified_at=_tz.now())
            msg = 'إظهار في الموقع'
        elif action == 'hide':
            n = qs.update(reviewed=False)
            msg = 'إخفاء من الموقع'
        else:
            return JsonResponse({'ok': False, 'error': 'إجراء غير معروف'}, status=400)
        for obj in qs:
            self.log_change(request, obj, msg)
        return JsonResponse({'ok': True, 'updated': n})

    @admin.display(description='ظاهر للزبائن؟')
    def reviewed_flag(self, obj):
        if obj.reviewed:
            return format_html('<span style="background:#2e7d32;color:#fff;padding:2px 6px;'
                               'border-radius:4px;font-size:11px;white-space:nowrap">✓ ظاهر</span>')
        return format_html('<span style="background:#9e9e9e;color:#fff;padding:2px 6px;'
                           'border-radius:4px;font-size:11px;white-space:nowrap">مخفي — قيد المراجعة</span>')

    def get_changelist_form(self, request, **kwargs):
        # الاسم كصندوق نص متعدّد الأسطر يلتف بدل مربّع سطر واحد يُخفي النص،
        # مع dir=rtl لضبط تحديد النص العربي عند التعديل
        widgets = kwargs.setdefault('widgets', {})
        widgets['name'] = forms.Textarea(attrs={
            'rows': 2, 'class': 'review-name-edit', 'dir': 'rtl',
            'style': 'unicode-bidi:plaintext'})
        return super().get_changelist_form(request, **kwargs)

    def save_model(self, request, obj, form, change):
        # تأشير «تم الفحص» يزيل علامة «يحتاج انتباهاً» تلقائياً
        if obj.reviewed:
            obj.needs_review = False
        _reconcile_price_fields(obj, form)
        super().save_model(request, obj, form, change)
        push_products_to_offline([obj], user_name=_push_actor(request))

    def get_queryset(self, request):
        qs = Product._default_manager.get_queryset().filter(deleted_at__isnull=True).annotate(
            sku_pad=LPad('sku', 12, Value('0')))
        return qs.order_by('sku_pad')

    @admin.display(description='صورة')
    def image_preview(self, obj):
        if obj.image:
            return format_html('<img src="{}" style="height:46px;width:46px;object-fit:cover;'
                               'border-radius:4px;border:1px solid #ddd" />', obj.image.url)
        return format_html('<span style="color:#c62828;font-size:11px">بلا صورة</span>')

    @admin.display(description='علي بابا')
    def bab_link(self, obj):
        if obj.alibaba_url:
            return format_html('<a href="{}" target="_blank" rel="noopener">🔗 فتح</a>', obj.alibaba_url)
        return format_html('<span style="color:#bbb">—</span>')

    @admin.display(description='علي إكسبريس')
    def ali_link(self, obj):
        if obj.aliexpress_url:
            return format_html('<a href="{}" target="_blank" rel="noopener">🔗 فتح</a>', obj.aliexpress_url)
        return format_html('<span style="color:#bbb">—</span>')

    @admin.display(description='المنافس')
    def comp_link(self, obj):
        if obj.competitor_url:
            return format_html('<a href="{}" target="_blank" rel="noopener">🔗 فتح</a>', obj.competitor_url)
        return format_html('<span style="color:#bbb">—</span>')

    @admin.display(description='مقارنة')
    def price_flag(self, obj):
        cp = obj.competitor_price or 0
        sp = obj.sell_price or 0
        if cp <= 0 or sp <= 0:
            return format_html('<span style="color:#999">—</span>')
        diff = (sp - cp) / cp
        pct = round(diff * 100)
        def b(bg, t, fg='#fff'):
            return format_html('<span style="background:{};color:{};padding:2px 6px;'
                               'border-radius:4px;font-size:11px;white-space:nowrap">{}</span>', bg, fg, t)
        if diff >= 0.30: return b('#b71c1c', f'أعلى +{pct}%')
        if diff <= -0.30: return b('#0d47a1', f'أقل {pct}%')
        if diff >= 0.10: return b('#ef6c00', f'أعلى +{pct}%')
        if diff <= -0.10: return b('#00838f', f'أقل {pct}%')
        return b('#2e7d32', f'{pct:+d}%')

    @admin.action(description='✅ حفظ التعديلات + تأييد الفحص + إظهار في الموقع')
    def save_confirm_show(self, request, queryset):
        """إجراء واحد: يحفظ تعديلات الاسم/الأسعار المكتوبة في الصفحة، ثم يؤشّر
        المحدَّد «تم الفحص» فيصبح ظاهراً للزبائن في الموقع."""
        saved = 0
        try:
            FormSet = self.get_changelist_formset(request)
            prefix = FormSet.get_default_prefix()
            modified = self._get_list_editable_queryset(request, prefix)
            formset = FormSet(request.POST, request.FILES, queryset=modified)
            if formset.is_valid():
                for form in formset.forms:
                    if form.has_changed():
                        obj = self.save_form(request, form, change=True)
                        self.save_model(request, obj, form, change=True)
                        saved += 1
            else:
                self.message_user(
                    request,
                    'تعذّر حفظ بعض التعديلات (قيمة غير صحيحة)؛ تم تأييد الفحص دون حفظ تلك الصفوف.',
                    level='warning')
        except Exception:
            logger.exception('save_confirm_show: formset save failed')
        from django.utils import timezone as _tz
        updated = queryset.update(reviewed=True, needs_review=False, verified_by=_actor_name(request.user),
                                  verified_at=_tz.now())
        self.message_user(
            request,
            f'حُفظت تعديلات {saved} صفّاً، واعتُمد {updated} منتجاً وأصبح ظاهراً للزبائن في الموقع.')

    @admin.action(description='🚫 إخفاء المحدَّد من الموقع (إلغاء الاعتماد)')
    def hide_from_site(self, request, queryset):
        updated = queryset.update(reviewed=False)
        self.message_user(request, f'أُخفي {updated} منتجاً عن الزبائن (عاد قيد المراجعة).')


@admin.register(PushSubscription)
class PushSubscriptionAdmin(admin.ModelAdmin):
    list_display = ('label', 'created_at')
    readonly_fields = ('endpoint', 'p256dh', 'auth', 'created_at')


@admin.register(Review)
class ReviewAdmin(admin.ModelAdmin):
    list_display = ('product', 'name', 'rating', 'is_approved', 'created_at')
    list_editable = ('is_approved',)
    list_filter = ('is_approved', 'rating', 'created_at')
    search_fields = ('product__name', 'name', 'comment')
    readonly_fields = ('created_at',)


@admin.register(Customer)
class CustomerAdmin(admin.ModelAdmin):
    list_display = ('full_name', 'phone', 'province', 'created_at')
    search_fields = ('full_name', 'phone', 'province')


_ORDER_STATUS_COLORS = {
    'pending': ('#fff4e5', '#b45309'),
    'confirmed': ('#e8f1ff', '#0B4EA2'),
    'prepared': ('#e7f6ec', '#1b7a3d'),
    'shipped': ('#f3e8ff', '#6b21a8'),
    'delivered': ('#dcfce7', '#166534'),
    'paid': ('#e3f7f5', '#0f766e'),
    'cancelled': ('#fdecea', '#b71c1c'),
}


def _wa_number(phone):
    """رقم واتساب دولي من رقم الطلب: 07XXXXXXXXX أو 9647XXXXXXXXX → 9647XXXXXXXXX."""
    import re
    digits = re.sub(r'\D', '', phone or '')
    return ('964' + digits[-10:]) if len(digits) >= 10 else ''


def _order_full_address(order):
    """المحافظة — المنطقة — العنوان (لنسخه لشركة التوصيل)."""
    return ' — '.join(p.strip() for p in (order.province, order.district, order.address) if p and p.strip())


def _order_delivery_text(order):
    """معلومات التوصيل جاهزة للنسخ: الاسم والهاتف والعنوان وأقرب نقطة دالة والمبلغ."""
    wa = _wa_number(order.phone)
    lines = [f'طلب #{order.pk}', f'الاسم: {order.full_name}',
             f"الهاتف: {('0' + wa[3:]) if wa else (order.phone or '')}",
             f'العنوان: {_order_full_address(order)}']
    if (order.landmark or '').strip():
        lines.append(f'أقرب نقطة دالة: {order.landmark.strip()}')
    lines.append(f'المبلغ: {_fmt_iqd(order.total)} د.ع')
    return '\n'.join(lines)


def _order_share_text(order, items, site, link):
    """نص الوصل الذي يُرسل للزبون على واتساب (بلا أرقام الحافظات)."""
    lines = [f'مرحباً {order.full_name} 👋', f'وصل طلبك رقم #{order.pk} من {site.site_name}:', '']
    for it in items:
        lines.append(f'• {it.product_name} × {it.quantity} = {_fmt_iqd(it.line_total)} د.ع')
    lines += ['', f'مجموع المواد: {_fmt_iqd(order.items_subtotal)} د.ع']
    lines.append(f'التوصيل: {_fmt_iqd(order.delivery_fee)} د.ع' if order.delivery_fee else 'التوصيل: مجاناً')
    lines += [f'الإجمالي: {_fmt_iqd(order.total)} د.ع', f'الحالة: {order.get_status_display()}', '',
              f'الوصل كاملاً: {link}', 'شكراً لتسوقك معنا 🌟']
    return '\n'.join(lines)


# الخطوة التالية المنطقية لكل حالة (أزرار سريعة). «التجهيز» يأتي من برنامج الأوفلاين
# لأنه يصدر الوصل ويضبط المخزون — لذا لا زر له هنا.
_ORDER_NEXT = {
    'pending': [('confirmed', 'تأكيد الطلب', 'primary'), ('cancelled', 'إلغاء الطلب', 'danger')],
    'confirmed': [('cancelled', 'إلغاء الطلب', 'danger')],
    'prepared': [('shipped', 'خرج للتوصيل', 'primary')],
    'shipped': [('delivered', 'تم التسليم', 'success')],
}
_ORDER_HINT = {
    'confirmed': 'الخطوة التالية: «تجهيز» الطلب من برنامج الأوفلاين (تبويب طلبات الموقع) ليصدر وصله.',
    'pending': 'اتصل بالزبون أو راسله ثم أكّد الطلب.',
}


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):
    """الطلب يُعرض كفاتورة مرتّبة: مادة · عدد · سعر · مجموع، ثم التوصيل والإجمالي."""
    change_form_template = 'admin/store/order/change_form.html'
    list_display = ('order_no', 'full_name', 'phone', 'province', 'items_count', 'total_display',
                    'status_badge', 'created_at', 'invoice_link')
    list_display_links = ('order_no', 'full_name')
    list_filter = ('status', 'payment_method', 'province', 'created_at')
    search_fields = ('full_name', 'phone', 'uuid', 'id')
    list_per_page = 50
    readonly_fields = ('uuid', 'created_at', 'subtotal', 'total',
                       'prepared_at', 'pos_receipt_no', 'payment_method',
                       'cancelled_at', 'cancelled_by', 'cancel_reason')
    fieldsets = (
        ('حالة الطلب', {'fields': ('status', 'delivery_fee'),
                        'description': 'تعديل أجور التوصيل يُعيد حساب الإجمالي عند الحفظ.'}),
        ('بيانات الزبون والتوصيل', {
            'fields': (('full_name', 'phone'), ('province', 'district'), 'address', 'landmark'),
            'classes': ('collapse',)}),
        ('تفاصيل', {
            'fields': (('subtotal', 'total'), 'payment_method',
                       ('prepared_at', 'pos_receipt_no'), ('uuid', 'created_at'),
                       ('cancelled_by', 'cancelled_at'), 'cancel_reason'),
            'classes': ('collapse',)}),
    )

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(_items=Count('items'))

    @admin.display(description='رقم', ordering='id')
    def order_no(self, obj):
        return f'#{obj.id}'

    @admin.display(description='المواد', ordering='_items')
    def items_count(self, obj):
        return getattr(obj, '_items', None) or obj.items.count()

    @admin.display(description='الإجمالي', ordering='total')
    def total_display(self, obj):
        return format_html('<b>{}</b> د.ع', _fmt_iqd(obj.total))

    @admin.display(description='الحالة', ordering='status')
    def status_badge(self, obj):
        bg, fg = _ORDER_STATUS_COLORS.get(obj.status, ('#eee', '#333'))
        return format_html('<span style="background:{};color:{};padding:3px 10px;border-radius:999px;'
                           'font-weight:700;font-size:12px;white-space:nowrap">{}</span>',
                           bg, fg, obj.get_status_display())

    @admin.display(description='الفاتورة')
    def invoice_link(self, obj):
        return format_html('<a class="button" style="padding:4px 10px;border-radius:8px;white-space:nowrap" '
                           'href="{}">🧾 عرض</a>', reverse('admin:store_order_change', args=[obj.pk]))

    def get_urls(self):
        urls = super().get_urls()
        wrap = self.admin_site.admin_view
        custom = [
            path('<int:pk>/invoice/', wrap(self.invoice_view), name='store_order_invoice'),
            path('<int:pk>/set-status/', wrap(self.set_status_view), name='store_order_set_status'),
            path('classic/', wrap(self.classic_changelist), name='store_order_classic'),
        ]
        return custom + urls

    # ---------------- قائمة الطلبات الجديدة ----------------
    ORDERS_PAGE_SIZE = 30

    def classic_changelist(self, request):
        return super().changelist_view(request)

    def changelist_view(self, request, extra_context=None):
        if request.method == 'POST':
            return super().changelist_view(request, extra_context)
        if not self.has_view_or_change_permission(request):
            from django.core.exceptions import PermissionDenied
            raise PermissionDenied
        from urllib.parse import urlencode

        from django.core.paginator import Paginator
        status = request.GET.get('status') or request.GET.get('status__exact') or ''
        q = (request.GET.get('q') or '').strip()
        scope = Order.objects.all()
        if q:
            cond = Q(full_name__icontains=q) | Q(phone__icontains=q.lstrip('0')) | Q(province__icontains=q)
            if q.lstrip('#').isdigit():
                cond |= Q(pk=int(q.lstrip('#')))
            scope = scope.filter(cond)
        tabs_def = [('', 'الكل')] + [(k, v) for k, v in Order.STATUS_CHOICES]
        counts = scope.aggregate(n_all=Count('id'), **{k: Count('id', filter=Q(status=k)) for k, _ in Order.STATUS_CHOICES})
        if status not in dict(Order.STATUS_CHOICES):
            status = ''
        qs = (scope.filter(status=status) if status else scope).order_by('-created_at').prefetch_related('items')
        page = Paginator(qs, self.ORDERS_PAGE_SIZE).get_page(request.GET.get('page'))

        def url_with(**kw):
            params = {'status': status, 'q': q}
            params.update(kw)
            return '?' + urlencode({k: v for k, v in params.items() if v})

        tabs = []
        for k, label in tabs_def:
            n = counts['n_all'] if not k else counts.get(k, 0)
            if k and not n and k not in ('pending', 'confirmed', 'prepared', 'shipped', 'delivered'):
                continue
            tabs.append({'key': k, 'label': label, 'n': n, 'on': k == status, 'url': url_with(status=k, page='')})
        orders = []
        for o in page.object_list:
            items = list(o.items.all())
            o.items_list = items[:3]
            o.items_more = max(0, len(items) - 3)
            o.items_n = len(items)
            o.badge = _ORDER_BADGE.get(o.status, 'mute')
            o.wa = _wa_number(o.phone)
            o.delivery_text = _order_delivery_text(o)
            orders.append(o)
        pages = []
        if page.paginator.num_pages > 1:
            for n in page.paginator.get_elided_page_range(page.number, on_each_side=2, on_ends=1):
                pages.append({'n': n, 'url': url_with(page=n) if isinstance(n, int) else '', 'on': n == page.number})
        context = dict(self.admin_site.each_context(request))
        context.update({
            'title': 'الطلبات', 'opts': self.model._meta, 'orders': orders, 'tabs': tabs, 'page': page,
            'pages': pages, 'status': status, 'q': q,
            'prev_url': url_with(page=page.previous_page_number()) if page.has_previous() else '',
            'next_url': url_with(page=page.next_page_number()) if page.has_next() else '',
            'classic_url': reverse('admin:store_order_classic'),
        })
        return TemplateResponse(request, 'admin/store/order/orders.html', context)

    def set_status_view(self, request, pk):
        """أزرار الحالة السريعة في صفحة الطلب — تمرّ بنفس save_model (الإلغاء يعيد المخزون)."""
        from django.contrib import messages
        from django.http import HttpResponseRedirect
        order = Order.objects.filter(pk=pk).first()
        back = reverse('admin:store_order_change', args=[pk])
        if not order:
            return HttpResponseRedirect(reverse('admin:store_order_changelist'))
        if request.method != 'POST' or not self.has_change_permission(request, order):
            return HttpResponseRedirect(back)
        new = request.POST.get('quick_status', '')
        allowed = [k for k, _, _ in _ORDER_NEXT.get(order.status, [])]
        if new not in allowed:
            messages.warning(request, 'لا يمكن نقل الطلب لهذه الحالة من هنا — استعمل حقل الحالة أسفل الصفحة.')
            return HttpResponseRedirect(back)
        old_label = order.get_status_display()
        order.status = new
        self.save_model(request, order, None, True)
        self.log_change(request, order, f'الحالة: {old_label} ← {order.get_status_display()}')
        messages.success(request, f'صار الطلب #{order.pk}: {order.get_status_display()}')
        return HttpResponseRedirect(back)

    def _invoice_context(self, order, request=None):
        settings_obj = SiteSettings.load()
        items = list(order.items.select_related('product'))
        bg, fg = _ORDER_STATUS_COLORS.get(order.status, ('#eee', '#333'))
        public_url = reverse('order_invoice_public', args=[order.uuid])
        if request is not None:
            public_url = request.build_absolute_uri(public_url)
        wa = _wa_number(order.phone)
        text = _order_share_text(order, items, settings_obj, public_url)
        from urllib.parse import quote
        return {
            'order': order, 'items': items, 'site': settings_obj,
            'subtotal': order.items_subtotal,
            'qty_total': sum(int(i.quantity or 0) for i in items),
            'status_bg': bg, 'status_fg': fg,
            'public_url': public_url, 'share_text': text,
            'wa_url': f'https://wa.me/{wa}?text={quote(text)}' if wa else '',
            'wa_chat_url': f'https://wa.me/{wa}' if wa else '',
            'phone_local': ('0' + wa[3:]) if wa else order.phone,
            'full_address': _order_full_address(order),
            'delivery_text': _order_delivery_text(order),
            'next_actions': [{'status': k, 'label': lbl, 'tone': tone} for k, lbl, tone in _ORDER_NEXT.get(order.status, [])],
            'next_hint': _ORDER_HINT.get(order.status, ''),
            'status_badge': _ORDER_BADGE.get(order.status, 'mute'),
        }

    def invoice_view(self, request, pk):
        order = Order.objects.filter(pk=pk).first()
        if not order:
            from django.http import Http404
            raise Http404
        context = self._invoice_context(order)
        context['autoprint'] = request.GET.get('print') == '1'
        return TemplateResponse(request, 'admin/store/order/invoice_print.html', context)

    def change_view(self, request, object_id, form_url='', extra_context=None):
        extra_context = extra_context or {}
        order = Order.objects.filter(pk=object_id).first()
        if order:
            extra_context.update(self._invoice_context(order, request))
        return super().change_view(request, object_id, form_url, extra_context)

    def save_model(self, request, obj, form, change):
        previous = (Order.objects.filter(pk=obj.pk).values_list('status', flat=True).first()
                    if change else None)
        if change:
            # الإجمالي = المواد + التوصيل دائماً (الطلبات القديمة بلا subtotal تُحسب من موادها)
            obj.subtotal = obj.items_subtotal
            obj.delivery_fee = max(0.0, float(obj.delivery_fee or 0))
            obj.total = obj.subtotal + obj.delivery_fee
        if change and obj.status == 'cancelled' and previous != 'cancelled':
            from django.utils import timezone as _tz
            obj.cancelled_at = _tz.now()
            obj.cancelled_by = 'admin'
        super().save_model(request, obj, form, change)
        if change and obj.status == 'cancelled' and previous != 'cancelled':
            from django.contrib import messages
            if previous == 'prepared':
                messages.warning(request, 'هذا الطلب جُهّز في البرنامج ووصله صادر — ألغِ الوصل من '
                                          'البرنامج لتعود المواد للمخزون.')
            else:
                from .pos_sync import release_online_order_moves
                moves = release_online_order_moves(obj, note_suffix=' (من لوحة الإدارة)')
                if moves:
                    messages.success(request, f'أُعيدت مواد الطلب للمخزون ({len(moves)} مادة) '
                                              'وستصل للحاسبتين عند المزامنة.')


@admin.register(BotWord)
class BotWordAdmin(admin.ModelAdmin):
    """كلمات يعلّمها الموظف لعقل البوت ومساعد القطع (store/brain.py) — يفهمها الاثنان خلال دقيقة."""
    list_display = ('word', 'meaning', 'created_by', 'updated_at')
    search_fields = ('word', 'meaning')
    fields = ('word', 'meaning')

    def save_model(self, request, obj, form, change):
        if not obj.created_by_id:
            obj.created_by = request.user
        super().save_model(request, obj, form, change)
        from .brain import forget_cache
        forget_cache()

    def delete_model(self, request, obj):
        super().delete_model(request, obj)
        from .brain import forget_cache
        forget_cache()


@admin.register(BotLesson)
class BotLessonAdmin(admin.ModelAdmin):
    """ما تعلّمه العقل من اختياراتكم: السؤال ← القطعة. احذف الدرس الخطأ فيرجع البوت لترتيبه العادي."""
    list_display = ('text', 'product', 'source', 'hits', 'user', 'updated_at')
    list_filter = ('source',)
    search_fields = ('text', 'product__name')
    readonly_fields = ('text', 'key', 'product', 'source', 'hits', 'user', 'updated_at')
    fields = readonly_fields

    def has_add_permission(self, request):
        return False

    def delete_model(self, request, obj):
        super().delete_model(request, obj)
        from .brain import forget_cache
        forget_cache()

    def delete_queryset(self, request, queryset):
        super().delete_queryset(request, queryset)
        from .brain import forget_cache
        forget_cache()


@admin.register(BotThought)
class BotThoughtAdmin(admin.ModelAdmin):
    """ما فهمه النموذج اللغوي المحلي من كلام لم يفهمه العقل. الخطأ احذفه (يُعاد فهمه)،
    والمتكرر الصحيح علّمه للمساعد كلمةً من «🎓 علّم المساعد» حتى يُفهم فوراً بلا نموذج."""
    list_display = ('text', 'understood', 'hits', 'ms', 'created_at')
    search_fields = ('text', 'parts')
    readonly_fields = ('text', 'parts', 'hits', 'ms', 'created_at')
    fields = readonly_fields

    @admin.display(description='فهمه النموذج')
    def understood(self, obj):
        return ' | '.join(obj.phrases()) or '— ليس طلب قطعة'

    def has_add_permission(self, request):
        return False


@admin.register(ChatThread)
class ChatThreadAdmin(admin.ModelAdmin):
    """صندوق المحادثات: قائمة المحادثات بجانب المحادثة المفتوحة، يتحدّث تلقائياً."""
    change_list_template = 'admin/store/chatthread/inbox.html'
    list_display = ('__str__', 'phone', 'admin_unread', 'last_message_at')

    def has_add_permission(self, request):
        return False

    def get_urls(self):
        from . import chat
        wrap = self.admin_site.admin_view
        custom = [
            path('api/threads/', wrap(chat.admin_threads), name='store_chat_threads'),
            path('api/<int:pk>/messages/', wrap(chat.admin_messages), name='store_chat_messages'),
            path('api/<int:pk>/reply/', wrap(chat.admin_reply), name='store_chat_reply'),
        ]
        return custom + super().get_urls()

    def changelist_view(self, request, extra_context=None):
        settings_obj = SiteSettings.load()
        context = dict(self.admin_site.each_context(request))
        context.update({
            'title': 'المحادثات',
            'opts': self.model._meta,
            'wa_intl': settings_obj.whatsapp_intl,
            'open_thread': request.GET.get('t', ''),
            'quick_replies': [
                'أهلاً بك، نعم المنتج متوفر ✅',
                'المنتج غير متوفر حالياً، نقدر نوفّره لك خلال أيام إن رغبت.',
                f'أجور التوصيل {settings_obj.delivery_fee_text()}، والدفع عند الاستلام.',
                'تم تجهيز طلبك وسيصلك خلال 1–3 أيام 🚚',
                'تفضّل، كيف نقدر نساعدك؟',
            ],
        })
        return TemplateResponse(request, self.change_list_template, context)


@admin.register(PhoneOTP)
class PhoneOTPAdmin(admin.ModelAdmin):
    list_display = ('phone', 'code', 'is_used', 'created_at')
    list_filter = ('is_used', 'created_at')
    search_fields = ('phone',)


class DownloadableFileInline(admin.TabularInline):
    model = DownloadableFile
    extra = 0


class CourseLectureInline(admin.TabularInline):
    model = CourseLecture
    extra = 1
    fields = ('order', 'title', 'duration', 'description')


class CourseMediaInline(admin.TabularInline):
    model = CourseMedia
    extra = 1
    fields = ('order', 'media_type', 'image', 'video_url', 'caption')


@admin.register(Course)
class CourseAdmin(admin.ModelAdmin):
    list_display = ('title', 'trainer', 'price', 'duration', 'lectures_count', 'is_active', 'created_at')
    list_editable = ('is_active',)
    search_fields = ('title', 'description', 'trainer')
    inlines = (CourseLectureInline, CourseMediaInline, DownloadableFileInline)

    @admin.display(description='المحاضرات')
    def lectures_count(self, obj):
        return obj.lectures.count()


@admin.register(CourseRegistration)
class CourseRegistrationAdmin(admin.ModelAdmin):
    list_display = ('full_name', 'phone', 'course', 'status', 'created_at')
    list_editable = ('status',)
    list_filter = ('status', 'course')
    search_fields = ('full_name', 'phone', 'course__title')
    readonly_fields = ('full_name', 'phone', 'course', 'created_at')
    fields = ('full_name', 'phone', 'course', 'status', 'created_at')

    def has_add_permission(self, request):
        return False


@admin.register(CourseReview)
class CourseReviewAdmin(admin.ModelAdmin):
    list_display = ('name', 'course', 'rating', 'is_approved', 'created_at')
    list_editable = ('is_approved',)
    list_filter = ('is_approved', 'rating', 'course')
    search_fields = ('name', 'phone', 'comment', 'course__title')


@admin.register(EducationalVideo)
class EducationalVideoAdmin(admin.ModelAdmin):
    list_display = ('project_number', 'title', 'video_url', 'is_active', 'created_at')
    list_display_links = ('title',)
    list_editable = ('is_active',)
    ordering = ('project_number', 'id')
    search_fields = ('title', 'description', 'components')
    inlines = (DownloadableFileInline,)
    fields = ('title', 'video_url', 'thumbnail', 'description', 'components', 'wiring', 'code', 'source', 'is_active')
    actions = ('renumber_projects',)

    @admin.action(description='إعادة ترقيم المشاريع بالتسلسل (بلا فراغات)')
    def renumber_projects(self, request, queryset):
        import re
        n = 0
        for n, video in enumerate(EducationalVideo.objects.order_by('project_number', 'id'), start=1):
            title = re.sub(r'^مشروع\s*\d+\s*[:：]\s*', '', video.title).strip()
            video.project_number = n
            video.title = f'مشروع {n}: {title}'
            video.save(update_fields=['project_number', 'title'])
        self.message_user(request, f'تمت إعادة ترقيم {n} مشروعاً بالتسلسل.')


@admin.register(DownloadableFile)
class DownloadableFileAdmin(admin.ModelAdmin):
    list_display = ('title', 'is_free', 'created_at')
    search_fields = ('title', 'description')


@admin.register(TeamMember)
class TeamMemberAdmin(admin.ModelAdmin):
    list_display = ('name', 'role', 'phone', 'order', 'is_active')
    list_editable = ('order', 'is_active')
    search_fields = ('name', 'role', 'bio', 'phone')


@admin.register(GraduationProject)
class GraduationProjectAdmin(admin.ModelAdmin):
    list_display = ('title', 'category', 'study_type', 'year', 'order', 'is_active', 'created_at')
    list_display_links = ('title',)
    list_editable = ('category', 'order', 'is_active')
    list_filter = ('category', 'is_active')
    search_fields = ('title', 'description', 'study_type')
    fields = ('title', 'category', 'image', 'description', 'study_type', 'year', 'order', 'is_active')


@admin.register(ProjectHelpRequest)
class ProjectHelpRequestAdmin(admin.ModelAdmin):
    list_display = ('full_name', 'phone', 'specialization', 'study_type', 'status', 'created_at')
    list_editable = ('status',)
    list_filter = ('status', 'study_type')
    search_fields = ('full_name', 'phone', 'specialization', 'details')
    readonly_fields = ('full_name', 'phone', 'specialization', 'study_type', 'details', 'created_at')
    fields = ('full_name', 'phone', 'specialization', 'study_type', 'details', 'status', 'created_at')

    def has_add_permission(self, request):
        return False


@admin.register(AppRelease)
class AppReleaseAdmin(admin.ModelAdmin):
    list_display = ('version', 'is_active', 'is_mandatory', 'size_mb', 'created_at')
    list_editable = ('is_active', 'is_mandatory')
    readonly_fields = ('sha256', 'size_bytes', 'created_at')
    fields = ('version', 'installer', 'notes', 'is_active', 'is_mandatory',
              'sha256', 'size_bytes', 'created_at')

    @admin.display(description='الحجم')
    def size_mb(self, obj):
        return f'{(obj.size_bytes or 0) / 1048576:.1f} MB'


class PosDeviceAdminForm(forms.ModelForm):
    """معرّف الجهاز اختياري في اللوحة — يُولَّد تلقائياً إن تُرك فارغاً."""
    class Meta:
        model = PosDevice
        fields = ('name', 'device_id', 'is_active')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['device_id'].required = False
        self.fields['device_id'].help_text = (
            'اتركه فارغاً ليُولَّد تلقائياً. يميّز هذه الحاسبة عن غيرها في المزامنة.')


@admin.register(PosDevice)
class PosDeviceAdmin(admin.ModelAdmin):
    form = PosDeviceAdminForm
    list_display = ('name', 'device_id', 'is_active', 'last_seen', 'created_at')
    list_editable = ('is_active',)
    readonly_fields = ('token', 'last_seen', 'created_at')
    search_fields = ('name', 'device_id')

    def save_model(self, request, obj, form, change):
        """يولّد رمز اتصال ومعرّف جهاز فريدين عند الإنشاء، ثم يعرض الرمز لينسخه المالك.
        الرمز حقل للقراءة فقط في اللوحة، فلا يُدخَل يدوياً ولا يُنشأ جهاز بلا رمز."""
        creating = not change
        if creating:
            if not obj.device_id:
                obj.device_id = secrets.token_hex(16)
            if not obj.token:
                obj.token = secrets.token_hex(32)
        super().save_model(request, obj, form, change)
        if creating:
            self.message_user(request, format_html(
                'تم إنشاء الجهاز «{}». انسخ <b>رمز الاتصال</b> التالي وضعه في حقل '
                '«رمز الاتصال (٦٤ حرفاً)» بشاشة إعدادات هذه الحاسبة، ثم اضغط «مزامنة الآن»:'
                '<br><code style="user-select:all;font-size:14px;background:#f5f5f5;'
                'padding:4px 8px;display:inline-block;margin-top:6px;direction:ltr">{}</code>',
                obj.name or obj.device_id, obj.token))


@admin.register(StockMove)
class StockMoveAdmin(admin.ModelAdmin):
    list_display = ('created_at', 'product_uuid', 'delta', 'reason', 'device_id', 'note')
    list_filter = ('reason', 'device_id')
    search_fields = ('product_uuid', 'ref_uuid', 'note')
    readonly_fields = tuple(field.name for field in StockMove._meta.fields)

    def has_add_permission(self, request):
        return False


@admin.register(MobilePosProfile)
class MobilePosProfileAdmin(admin.ModelAdmin):
    """من يبيع بالبيع المباشر (صفحة /pos/ — هاتف أو حاسبة). الدخول بنفس حساب لوحة الإدارة."""
    list_display = ('pos_username', 'user', 'receipt_prefix', 'last_receipt_no', 'is_active', 'open_link')
    readonly_fields = ('device_id',)

    @admin.display(description='صفحة البيع')
    def open_link(self, obj):
        return format_html('<a href="/pos/" target="_blank">فتح /pos/</a>')


@admin.register(PosEvent)
class PosEventAdmin(admin.ModelAdmin):
    list_display = ('seq', 'entity', 'op', 'user_name', 'entity_uuid', 'device_id',
                    'created_at', 'received_at')
    list_filter = ('entity', 'op', 'device_id', 'user_name')
    search_fields = ('uuid', 'entity_uuid')
    readonly_fields = tuple(field.name for field in PosEvent._meta.fields)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(SaleReservation)
class SaleReservationAdmin(admin.ModelAdmin):
    list_display = ('full_name', 'phone', 'total', 'status', 'created_at')
    list_filter = ('status', 'created_at')
    search_fields = ('full_name', 'phone', 'uuid')
    readonly_fields = ('uuid', 'created_at')


# ======================= تدقيق المنتجات بالتقليب =======================

@admin.register(StockCheckLink)
class StockCheckLinkAdmin(admin.ModelAdmin):
    """لوحة التدقيق: رابط لكل شخص، تقدّم الجولة، والأسعار التي تغيّرت لنقلها للبرنامج."""

    def get_urls(self):
        wrap = self.admin_site.admin_view
        return [
            path('add-person/', wrap(self.add_person), name='store_stockchecklink_add_person'),
            path('new-round/', wrap(self.new_round), name='store_stockchecklink_new_round'),
            path('<int:pk>/regen/', wrap(self.regen), name='store_stockchecklink_regen'),
            path('<int:pk>/toggle/', wrap(self.toggle), name='store_stockchecklink_toggle'),
        ] + super().get_urls()

    def changelist_view(self, request, extra_context=None):
        if not self.has_view_or_change_permission(request):
            from django.core.exceptions import PermissionDenied
            raise PermissionDenied
        from urllib.parse import quote

        from . import stock_check
        pr = stock_check.progress()
        since = pr['since']
        checks = stock_check.round_checks(since)
        links = []
        for link in StockCheckLink.objects.all():
            url = request.build_absolute_uri(reverse('stock_check', args=[link.token]))
            mine = checks.filter(link=link)
            text = (f'رابط تدقيق منتجات المحل ({link.name}):\n{url}\n\n'
                    'افتحه من الهاتف: اسحب البطاقة يميناً إذا المنتج موجود وسعره صحيح (يظهر في الموقع)، '
                    'ويساراً لإخفائه. تقدر تعدّل السعر والاسم وتلتقط صورة قبل السحب.')
            links.append({'obj': link, 'url': url, 'grey_url': url + '?mode=grey',
                          'done': mine.count(), 'ok': mine.filter(action='ok').count(),
                          'hide': mine.filter(action='hide').count(), 'wa': 'https://wa.me/?text=' + quote(text)})
        price_rows = [c for c in checks.filter(action='ok').select_related('product', 'link').order_by('-created_at')
                      if c.price_changed][:200]
        greys = stock_check.grey_checks(since)
        grey_rows = sorted((c for c in greys.values()),
                           key=lambda c: ((c.product.sku or '').rjust(12, '0'), c.product_id))
        for c in grey_rows:
            c.proposed = c.new_sell if (c.new_sell is not None and c.old_sell is not None
                                        and abs(c.new_sell - c.old_sell) > 0.5) else None
        recent = list(StockCheck.objects.select_related('product', 'link').order_by('-created_at')[:40])
        context = dict(self.admin_site.each_context(request))
        context.update({'title': 'تدقيق المنتجات بالتقليب', 'opts': self.model._meta, 'pr': pr, 'links': links,
                        'price_rows': price_rows, 'recent': recent, 'grey_rows': grey_rows})
        return TemplateResponse(request, 'admin/store/stockchecklink/board.html', context)

    def _back(self):
        from django.http import HttpResponseRedirect
        return HttpResponseRedirect(reverse('admin:store_stockchecklink_changelist'))

    def add_person(self, request):
        from django.contrib import messages
        name = (request.POST.get('name') or '').strip()[:60]
        if request.method == 'POST' and name and self.has_add_permission(request):
            from . import stock_check
            stock_check.round_start()
            link = StockCheckLink.objects.create(name=name)
            self.log_addition(request, link, 'رابط تدقيق جديد')
            messages.success(request, f'أُنشئ رابط «{name}» — انسخه أو أرسله بواتساب.')
        return self._back()

    def new_round(self, request):
        from django.contrib import messages
        from django.utils import timezone as _tz
        if request.method == 'POST' and self.has_change_permission(request):
            SiteSettings.objects.filter(pk=SiteSettings.load().pk).update(check_round_at=_tz.now())
            StockCheckClaim.objects.all().delete()
            messages.success(request, 'بدأت جولة تدقيق جديدة — عادت كل المنتجات للبطاقات.')
        return self._back()

    def regen(self, request, pk):
        from django.contrib import messages
        link = StockCheckLink.objects.filter(pk=pk).first()
        if request.method == 'POST' and link and self.has_change_permission(request, link):
            link.token = StockCheckLink.new_token()
            link.save(update_fields=['token'])
            self.log_change(request, link, 'رابط جديد (القديم أُبطل)')
            messages.success(request, f'رابط جديد لـ«{link.name}» — الرابط القديم لم يعد يعمل.')
        return self._back()

    def toggle(self, request, pk):
        link = StockCheckLink.objects.filter(pk=pk).first()
        if request.method == 'POST' and link and self.has_change_permission(request, link):
            link.is_active = not link.is_active
            link.save(update_fields=['is_active'])
            self.log_change(request, link, 'تفعيل' if link.is_active else 'إيقاف')
        return self._back()


# ======================= الربط مع المتاجر الشريكة =======================

@admin.register(PartnerStore)
class PartnerStoreAdmin(admin.ModelAdmin):
    """لوحة الربط: لكل متجر شريك مفتاح سحب وسر توقيع ورابط إشعارات، وحالة التسليم."""
    fields = ('name', 'webhook_url', 'discount_pct', 'is_active')

    def get_urls(self):
        wrap = self.admin_site.admin_view
        return [
            path('sync-now/', wrap(self.sync_now), name='store_partnerstore_sync_now'),
            path('<int:pk>/action/', wrap(self.partner_action), name='store_partnerstore_action'),
        ] + super().get_urls()

    def changelist_view(self, request, extra_context=None):
        if not self.has_view_or_change_permission(request):
            from django.core.exceptions import PermissionDenied
            raise PermissionDenied
        from . import partner_feed
        latest = partner_feed.latest_version()
        rows = []
        for p in PartnerStore.objects.all():
            pending = PartnerFeedItem.objects.filter(version__gt=p.last_delivered_version).count() if p.webhook_url else 0
            rows.append({'obj': p, 'pending': pending, 'in_sync': bool(p.webhook_url) and pending == 0 and not p.fail_count})
        context = dict(self.admin_site.each_context(request))
        context.update({
            'title': 'الربط مع المتاجر الشريكة', 'opts': self.model._meta, 'rows': rows, 'latest': latest,
            'published': PartnerFeedItem.objects.filter(active=True).count(),
            'last_change': PartnerFeedItem.objects.order_by('-version').values_list('changed_at', flat=True).first(),
            'docs_url': request.build_absolute_uri(reverse('partner_api_docs')),
            'api_base': request.build_absolute_uri('/api/partner/v1/'),
        })
        return TemplateResponse(request, 'admin/store/partnerstore/board.html', context)

    def _back(self):
        from django.http import HttpResponseRedirect
        return HttpResponseRedirect(reverse('admin:store_partnerstore_changelist'))

    def sync_now(self, request):
        from django.contrib import messages

        from . import partner_feed
        if request.method == 'POST' and self.has_change_permission(request):
            changed, report = partner_feed.sync_all(force=True)
            parts = [f'تغيّر {changed} منتجاً']
            parts += [f'{name}: أُرسل {n}' + (f' (خطأ: {err})' if err else '') for name, n, err in report]
            messages.info(request, ' — '.join(parts))
        return self._back()

    def partner_action(self, request, pk):
        from django.contrib import messages

        from . import partner_feed
        p = PartnerStore.objects.filter(pk=pk).first()
        if request.method != 'POST' or not p or not self.has_change_permission(request, p):
            return self._back()
        act = request.POST.get('act')
        if act == 'ping':
            if not p.webhook_url:
                messages.warning(request, 'اكتب رابط استلام الإشعارات أولاً.')
            else:
                try:
                    partner_feed.send_ping(p)
                    messages.success(request, f'وصل الإشعار التجريبي إلى «{p.name}» ✓')
                except Exception as exc:
                    messages.error(request, f'لم يصل الإشعار التجريبي: {exc}')
        elif act == 'resend':
            PartnerStore.objects.filter(pk=p.pk).update(last_delivered_version=0, fail_count=0)
            p.refresh_from_db()
            n, err = partner_feed.deliver(p, force=True)
            (messages.error if err else messages.success)(
                request, f'أُعيد إرسال الكتالوج: {n} منتج' + (f' — توقف بخطأ: {err}' if err else ''))
        elif act == 'regen_key':
            p.api_key = ''
            p.save()
            self.log_change(request, p, 'مفتاح ربط جديد')
            messages.success(request, 'مفتاح ربط جديد — المفتاح القديم لم يعد يعمل، حدّثه في موقع الشريك.')
        elif act == 'regen_secret':
            p.webhook_secret = ''
            p.save()
            self.log_change(request, p, 'سر توقيع جديد')
            messages.success(request, 'سر توقيع جديد — حدّثه في موقع الشريك.')
        return self._back()
