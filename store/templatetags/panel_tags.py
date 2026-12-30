"""أدوات قوالب لوحة الإدارة الجديدة: أيقونات SVG موحّدة، وقائمة جانبية مرتّبة."""
from django import template
from django.utils.html import format_html
from django.utils.safestring import mark_safe

register = template.Library()

# أيقونات خطّية بسيطة (24×24) — رسمة واحدة لكل قسم بدل خليط الإيموجي
_ICONS = {
    'home': '<path d="M3 10.5 12 3l9 7.5"/><path d="M5 9.5V21h14V9.5"/><path d="M9.5 21v-6h5v6"/>',
    'package': '<path d="M21 8 12 3 3 8v8l9 5 9-5z"/><path d="m3 8 9 5 9-5"/><path d="M12 13v8"/>',
    'tag': '<path d="M20.6 13.4 13.4 20.6a2 2 0 0 1-2.8 0L3 13V3h10l7.6 7.6a2 2 0 0 1 0 2.8z"/><circle cx="7.5" cy="7.5" r="1.5"/>',
    'folder': '<path d="M3 5h6l2 2h10v12H3z"/>',
    'arrows': '<path d="M4 7h14l-4-4"/><path d="M20 17H6l4 4"/>',
    'receipt': '<path d="M5 3h14v18l-3-2-2 2-2-2-2 2-2-2-3 2z"/><path d="M9 8h6M9 12h6M9 16h4"/>',
    'chat': '<path d="M21 12a8 8 0 0 1-11.6 7.1L4 21l1.9-5.4A8 8 0 1 1 21 12z"/>',
    'clock': '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
    'users': '<circle cx="9" cy="8" r="3.5"/><path d="M2.5 20a6.5 6.5 0 0 1 13 0"/><path d="M16 4.5a3.5 3.5 0 0 1 0 7M18 14a6 6 0 0 1 3.5 6"/>',
    'star': '<path d="m12 3 2.8 5.7 6.2.9-4.5 4.4 1 6.2L12 17.3 6.5 20.2l1-6.2L3 9.6l6.2-.9z"/>',
    'bell': '<path d="M6 16v-5a6 6 0 0 1 12 0v5l2 2H4z"/><path d="M10 21h4"/>',
    'key': '<circle cx="8" cy="15" r="4"/><path d="m11 12 9-9M17 6l3 3M15 8l2 2"/>',
    'cap': '<path d="m2 9 10-5 10 5-10 5z"/><path d="M6 11v5c3 2.5 9 2.5 12 0v-5"/><path d="M22 9v6"/>',
    'clipboard': '<rect x="5" y="4" width="14" height="17" rx="2"/><path d="M9 4V2h6v2M9 11h6M9 15h4"/>',
    'video': '<rect x="3" y="6" width="13" height="12" rx="2"/><path d="m16 10 5-3v10l-5-3z"/>',
    'download': '<path d="M12 3v12M7 10l5 5 5-5"/><path d="M4 20h16"/>',
    'briefcase': '<rect x="3" y="7" width="18" height="13" rx="2"/><path d="M8 7V5a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/>',
    'help': '<circle cx="12" cy="12" r="9"/><path d="M9.5 9a2.5 2.5 0 1 1 3.5 2.3c-.6.3-1 .9-1 1.7M12 17h.01"/>',
    'settings': '<circle cx="12" cy="12" r="3"/><path d="M12 2v3M12 19v3M4.9 4.9l2.1 2.1M17 17l2.1 2.1M2 12h3M19 12h3M4.9 19.1 7 17M17 7l2.1-2.1"/>',
    'layout': '<rect x="3" y="3" width="18" height="18" rx="2"/><path d="M3 9h18M9 21V9"/>',
    'user': '<circle cx="12" cy="8" r="4"/><path d="M4 21a8 8 0 0 1 16 0"/>',
    'shield': '<path d="M12 3 4 6v6c0 5 3.5 8 8 9 4.5-1 8-4 8-9V6z"/>',
    'monitor': '<rect x="3" y="4" width="18" height="12" rx="2"/><path d="M8 20h8M12 16v4"/>',
    'sync': '<path d="M20 11a8 8 0 0 0-14.9-3M4 4v4h4"/><path d="M4 13a8 8 0 0 0 14.9 3M20 20v-4h-4"/>',
    'cloud': '<path d="M7 18a5 5 0 1 1 .9-9.9A6 6 0 0 1 19 10a4 4 0 0 1 0 8"/><path d="M12 12v8M9 17l3 3 3-3"/>',
    'phone': '<rect x="7" y="2" width="10" height="20" rx="2"/><path d="M11 18h2"/>',
    'call': '<path d="M5 4h4l2 5-2.5 1.5a11 11 0 0 0 5 5L15 13l5 2v4a2 2 0 0 1-2 2A16 16 0 0 1 3 6a2 2 0 0 1 2-2"/>',
    'external': '<path d="M14 4h6v6M20 4l-9 9"/><path d="M19 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1h5"/>',
    'logout': '<path d="M15 4h3a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2h-3"/><path d="M10 17l-5-5 5-5M5 12h11"/>',
    'menu': '<path d="M4 6h16M4 12h16M4 18h16"/>',
    'search': '<circle cx="11" cy="11" r="7"/><path d="m20 20-4-4"/>',
    'plus': '<path d="M12 5v14M5 12h14"/>',
    'chev': '<path d="m9 6 6 6-6 6"/>',
    'chevl': '<path d="m15 6-6 6 6 6"/>',
    'print': '<path d="M7 9V3h10v6"/><rect x="3" y="9" width="18" height="8" rx="2"/><path d="M7 14h10v7H7z"/>',
    'share': '<circle cx="18" cy="5" r="3"/><circle cx="6" cy="12" r="3"/><circle cx="18" cy="19" r="3"/><path d="m8.6 13.5 6.8 4M15.4 6.5l-6.8 4"/>',
    'check': '<path d="m5 12 5 5 9-10"/>',
    'x': '<path d="M6 6l12 12M18 6 6 18"/>',
    'eye': '<path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/>',
    'eyeoff': '<path d="M3 3l18 18"/><path d="M10.6 5.1A10 10 0 0 1 12 5c6.5 0 10 7 10 7a17 17 0 0 1-3.2 4.1M6.6 6.6C3.8 8.4 2 12 2 12s3.5 7 10 7a9.7 9.7 0 0 0 5.4-1.6"/><path d="M9.9 9.9a3 3 0 0 0 4.2 4.2"/>',
    'lock': '<rect x="4" y="11" width="16" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/>',
    'link': '<path d="M10 14a4 4 0 0 0 5.7 0l3.6-3.6a4 4 0 0 0-5.7-5.7L12 6.3"/><path d="M14 10a4 4 0 0 0-5.7 0l-3.6 3.6a4 4 0 0 0 5.7 5.7l1.6-1.6"/>',
    'save': '<path d="M5 3h11l3 3v15H5z"/><path d="M8 3v5h7V3M8 21v-7h8v7"/>',
    'filter': '<path d="M3 5h18l-7 8v6l-4 2v-8z"/>',
    'image': '<rect x="3" y="4" width="18" height="16" rx="2"/><circle cx="9" cy="10" r="2"/><path d="m21 16-5-5-9 9"/>',
    'alert': '<path d="M12 3 2 20h20z"/><path d="M12 10v4M12 17h.01"/>',
    'trend': '<path d="m3 17 6-6 4 4 8-8"/><path d="M15 7h6v6"/>',
    'box': '<rect x="3" y="3" width="18" height="18" rx="3"/><path d="M3 9h18"/>',
    'edit': '<path d="M4 20h4L19 9l-4-4L4 16z"/><path d="m13.5 6.5 4 4"/>',
    'truck': '<path d="M3 6h11v10H3zM14 10h4l3 3v3h-7"/><circle cx="7" cy="18" r="2"/><circle cx="17" cy="18" r="2"/>',
    'wa': '<path d="M3.5 20.5 5 16a8.5 8.5 0 1 1 3.2 3.1z"/><path d="M9 8.5c0 3.5 3 6.5 6.5 6.5l1-1.5-2-1-1 .8a5 5 0 0 1-2.8-2.8l.8-1-1-2z"/>',
    'sun': '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/>',
    'store': '<path d="M3 9 5 4h14l2 5"/><path d="M3 9a3 3 0 0 0 6 0 3 3 0 0 0 6 0 3 3 0 0 0 6 0"/><path d="M5 12v8h14v-8"/>',
    'cards': '<rect x="8" y="3" width="12" height="16" rx="2"/><path d="M5 6.5V19a2 2 0 0 0 2 2h9"/><path d="m11 11 2 2 4-4"/>',
    'bot': '<rect x="4" y="8" width="16" height="12" rx="3"/><path d="M12 4v4M9 13h.01M15 13h.01M9.5 16.5h5"/><path d="M2 13v3M22 13v3"/>',
    'copy': '<rect x="8" y="8" width="12" height="12" rx="2"/><path d="M16 8V6a2 2 0 0 0-2-2H6a2 2 0 0 0-2 2v8a2 2 0 0 0 2 2h2"/>',
    'send': '<path d="M21 3 10 14"/><path d="m21 3-7 18-4-7-7-4z"/>',
    'grid': '<rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/>',
}

# أيقونة كل قسم (اسم كلاس النموذج)
MODEL_ICONS = {
    'Product': 'package', 'ProductReview': 'tag', 'StockCheckLink': 'cards', 'Category': 'folder', 'StockMove': 'arrows',
    'MobilePos': 'receipt', 'Order': 'receipt', 'ChatThread': 'chat', 'PartsAssistant': 'bot', 'SaleReservation': 'clock', 'Customer': 'users',
    'Review': 'star', 'PushSubscription': 'bell', 'IotPayment': 'receipt', 'IotAccount': 'user', 'IotPlan': 'tag', 'Channel': 'cards', 'IotSettings': 'settings', 'PhoneOTP': 'key',
    'Course': 'cap', 'CourseRegistration': 'clipboard', 'CourseReview': 'star',
    'EducationalVideo': 'video', 'DownloadableFile': 'download',
    'GraduationProject': 'briefcase', 'ProjectHelpRequest': 'help',
    'SiteSettings': 'settings', 'SiteSection': 'layout', 'TeamMember': 'user',
    'PosDevice': 'monitor', 'PosEvent': 'sync', 'AppRelease': 'cloud', 'MobilePosProfile': 'receipt', 'PartnerStore': 'link',
    'User': 'user', 'Group': 'shield',
}


@register.simple_tag
def pn_icon(name, size=18, cls=''):
    paths = _ICONS.get(name) or _ICONS['box']
    return format_html(
        '<svg class="pn-ico {}" width="{}" height="{}" viewBox="0 0 24 24" fill="none" '
        'stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" '
        'aria-hidden="true">{}</svg>', cls, size, size, mark_safe(paths))


@register.simple_tag
def pn_model_icon(object_name, size=18):
    return pn_icon(MODEL_ICONS.get(object_name, 'box'), size)


@register.filter
def pn_strip_emoji(text):
    """يحذف الإيموجي من بداية اسم القسم (الأيقونة صارت رسمة موحّدة)."""
    s = str(text or '')
    i = 0
    while i < len(s) and not s[i].isalnum():
        i += 1
    return s[i:].strip() or s


@register.filter
def pn_iqd(value):
    """مبلغ بالدينار بلا كسور وبفواصل: 125000 → 125,000 (لا يتأثر بلغة الواجهة)."""
    try:
        return f'{int(round(float(value or 0))):,}'
    except (TypeError, ValueError):
        return value


def pos_enabled(user):
    """له حساب بيع مباشر مفعّل ← تظهر له أزرار «أضف للبيع»."""
    if not (user and user.is_authenticated and user.is_active):
        return False
    from store.models import MobilePosProfile
    return MobilePosProfile.objects.filter(user=user, is_active=True).exists()


def assistant_widget_html(request, context_name, csrf_token, base=18):
    """زر مساعد القطع الطافي (لوحة الإدارة وصفحة البيع المباشر) — يحمّل panel/assistant.js بإعداداته."""
    from django.templatetags.static import static
    from django.urls import reverse
    from store.parts_assistant import _allowed
    user = getattr(request, 'user', None)
    if not (user and _allowed(user)):
        return ''
    page = reverse('parts_assistant')
    if context_name == 'admin' and request.path.startswith(page):
        return ''          # الصفحة الكاملة نفسها — لا حاجة للزر
    return format_html(
        '<script src="{}" data-api="{}" data-learn="{}" data-think="{}" data-page="{}" data-ctx="{}" data-pos="{}" '
        'data-csrf="{}" data-base="{}" defer></script>',
        static('panel/assistant.js'), reverse('parts_assistant_api'), reverse('parts_assistant_learn'),
        reverse('parts_assistant_think'), page,
        context_name, '1' if pos_enabled(user) else '', csrf_token or '', base)


@register.simple_tag(takes_context=True)
def pn_assistant_widget(context, context_name='admin', base=18):
    request = context.get('request')
    if request is None:
        return ''
    return assistant_widget_html(request, context_name, context.get('csrf_token'), base)
