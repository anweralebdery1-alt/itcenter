from django import template

register = template.Library()


@register.filter
def iqd(value):
    """15000 → 15,000 (بلا كسور ولا تعريب للفواصل)."""
    try:
        return f'{int(round(float(value))):,}'
    except (TypeError, ValueError):
        return value


@register.filter
def secs(value):
    """10.0 → 10 · 0.5 → 0.5"""
    try:
        return f'{float(value):g}'
    except (TypeError, ValueError):
        return value


@register.filter
def times(value, arg):
    try:
        return float(value) * float(arg)
    except (TypeError, ValueError):
        return ''


# أيقونات خطية بنفس أسلوب أيقونات لوحة الإدارة (pn_icon) + ما تحتاجه المنصة
_EXTRA = {
    'cpu': '<rect x="7" y="7" width="10" height="10" rx="1.5"/><path d="M10 2v3M14 2v3M10 19v3M14 19v3M2 10h3M2 14h3M19 10h3M19 14h3"/>',
    'wifi': '<path d="M5 12.5a10 10 0 0 1 14 0M8.5 16a5 5 0 0 1 7 0"/><circle cx="12" cy="19.5" r="1"/>',
    'trash': '<path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13"/>',
    'gauge': '<path d="M4 17a8 8 0 1 1 16 0"/><path d="m12 17 4-5"/>',
    'toggle': '<rect x="2" y="7" width="20" height="10" rx="5"/><circle cx="16" cy="12" r="3"/>',
    'code': '<path d="m8 8-4 4 4 4M16 8l4 4-4 4"/>',
    'dot': '<circle cx="12" cy="12" r="4" fill="currentColor"/>',
    'chevd': '<path d="m6 9 6 6 6-6"/>',
    'book': '<path d="M4 5.5A2.5 2.5 0 0 1 6.5 3H20v14H6.5A2.5 2.5 0 0 0 4 19.5z"/><path d="M4 19.5A2.5 2.5 0 0 0 6.5 22H20v-5"/>',
    'spark': '<path d="M12 3l1.9 5.1L19 10l-5.1 1.9L12 17l-1.9-5.1L5 10l5.1-1.9z"/><path d="M19 16l.7 1.8 1.8.7-1.8.7L19 21l-.7-1.8-1.8-.7 1.8-.7z"/>',
}


@register.simple_tag
def iot_icon(name, size=18):
    from django.utils.html import format_html
    from django.utils.safestring import mark_safe
    from store.templatetags.panel_tags import _ICONS
    paths = _EXTRA.get(name) or _ICONS.get(name) or _ICONS['box']
    return format_html('<svg class="iot-ico" width="{}" height="{}" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
                       'stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">{}</svg>',
                       size, size, mark_safe(paths))


@register.filter
def iot_val(value):
    """القيمة كما أرسلها الجهاز: 27.22 لا «27,22» (Django يعرّب الفاصلة العشرية)."""
    if value is None or value == '':
        return '—'
    if isinstance(value, float):
        return f'{value:g}' if abs(value) < 1e15 else str(value)
    return str(value)


@register.filter
def ago(dt):
    """منذ لحظات / منذ 5 دقائق / منذ ساعتين / منذ 3 أيام."""
    if not dt:
        return ''
    from django.utils import timezone
    s = max(0, (timezone.now() - dt).total_seconds())
    if s < 60:
        return 'منذ لحظات'
    if s < 3600:
        n = int(s // 60)
        return 'منذ دقيقة' if n == 1 else f'منذ {n} دقائق' if n <= 10 else f'منذ {n} دقيقة'
    if s < 86400:
        n = int(s // 3600)
        return 'منذ ساعة' if n == 1 else 'منذ ساعتين' if n == 2 else f'منذ {n} ساعات' if n <= 10 else f'منذ {n} ساعة'
    n = int(s // 86400)
    return 'منذ يوم' if n == 1 else 'منذ يومين' if n == 2 else f'منذ {n} أيام' if n <= 10 else f'منذ {n} يوماً'


@register.filter
def num_input(value):
    """قيمة رقمية داخل حقل إدخال: 50 لا «50,0» (التعريب كان يحوّلها 500 عند الحفظ)."""
    if value is None or value == '':
        return ''
    try:
        return f'{float(value):g}'
    except (TypeError, ValueError):
        return str(value)


@register.filter
def ar_days(n):
    """«يوم واحد» / «يومين» / «4 أيام» / «15 يوماً»."""
    from iot.lifecycle import days_ar
    try:
        return days_ar(int(n))
    except (TypeError, ValueError):
        return n
