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
