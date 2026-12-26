"""تدقيق المنتجات بتقليب البطاقات — /check/<رمز>/

لكل شخص رابط سرّي يفتح بطاقات المنتجات على الهاتف بملء الشاشة:
  يمين ← المنتج موجود وسعره صحيح: يُعتمد ويظهر في المتجر.
  يسار ← غير موجود/لا يُعرض: يُخفى من المتجر (لا يُحذف).
السعر والاسم يُعدَّلان في البطاقة قبل السحب، والصورة تُلتقط من كاميرا الهاتف.
البطاقات تُحجز مؤقتاً لصاحب الرابط حتى لا يدقّق شخصان المنتج نفسه معاً.
"""
import json
from datetime import timedelta

from django.db import transaction
from django.db.models import Q, Value
from django.db.models.functions import LPad
from django.http import Http404, JsonResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_GET, require_POST

from .models import Category, Product, SiteSettings, StockCheck, StockCheckClaim, StockCheckLink

BATCH = 20
CLAIM_MINUTES = 20
MODES = {
    'all': 'كل المنتجات',
    'hidden': 'المخفية فقط',
    'unverified': 'سعرها غير مؤكَّد',
    'noimage': 'بلا صورة',
    'grey': 'القائمة الرمادية (للتأكيد بالمحل)',
}
GREY_REASONS = ('تأكيد وجودها بالحافظة', 'تأكيد السعر', 'تأكيد الاسم أو الموديل', 'تحتاج صورة من المحل', 'تأكيد الكمية')
_PRICED = Q(price_usd__gt=0) | Q(price_locked=True)


def _link_or_404(token):
    link = StockCheckLink.objects.filter(token=token, is_active=True).first()
    if not link:
        raise Http404
    return link


def round_start():
    """بداية الجولة الحالية (تُنشأ أول مرة عند الحاجة)."""
    s = SiteSettings.load()
    if not s.check_round_at:
        SiteSettings.objects.filter(pk=s.pk).update(check_round_at=timezone.now())
        s.refresh_from_db()
    return s.check_round_at


def round_checks(since=None):
    since = since or round_start()
    return StockCheck.objects.filter(undone=False, created_at__gte=since)


def grey_checks(since=None):
    """آخر تقليبة لكل منتج في الجولة إن كانت «للتأكيد بالمحل» ← {رقم المنتج: التقليبة}."""
    since = since or round_start()
    latest = {}
    for chk in (round_checks(since).filter(product__deleted_at__isnull=True)
                .select_related('link').order_by('created_at', 'pk')):
        latest[chk.product_id] = chk
    return {pid: chk for pid, chk in latest.items() if chk.action == 'grey'}


def card_verified_ids():
    """المنتجات المؤكَّدة يدوياً بالبطاقات: آخر تقليبة غير ملغاة لها (من أي جولة) «تأكيد».
    الإخفاء أو «للتأكيد بالمحل» بعد التأكيد يُلغيان العلامة."""
    latest = {}
    for pid, action in (StockCheck.objects.filter(undone=False)
                        .order_by('created_at', 'pk').values_list('product_id', 'action').iterator()):
        latest[pid] = action
    return {pid for pid, action in latest.items() if action == 'ok'}


def progress(since=None):
    since = since or round_start()
    total = Product.objects.filter(deleted_at__isnull=True).count()
    checks = round_checks(since).filter(product__deleted_at__isnull=True)
    done = checks.values('product_id').distinct().count()
    ok = checks.filter(action='ok').count()
    hidden = checks.filter(action='hide').count()
    prices = sum(1 for c in checks.filter(action='ok').only('old_sell', 'new_sell') if c.price_changed)
    grey = len(grey_checks(since))
    return {'total': total, 'done': done, 'left': max(0, total - done), 'ok': ok, 'hidden': hidden,
            'prices': prices, 'grey': grey, 'pct': round(100.0 * done / total, 1) if total else 0, 'since': since}


def _num(v):
    if v is None:
        return None
    s = str(v).strip()
    for i, d in enumerate('٠١٢٣٤٥٦٧٨٩'):
        s = s.replace(d, str(i))
    for i, d in enumerate('۰۱۲۳۴۵۶۷۸۹'):
        s = s.replace(d, str(i))
    s = s.replace(',', '').replace('٬', '').replace(' ', '').replace('٫', '.')
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return float('nan')


def _cat_paths():
    rows = {c['id']: c for c in Category.objects.values('id', 'name', 'parent_id')}

    def path(cid, depth=0):
        c = rows.get(cid)
        if not c or depth > 8:
            return ''
        parent = path(c['parent_id'], depth + 1) if c['parent_id'] else ''
        return f'{parent} › {c["name"]}' if parent else c['name']
    return {cid: path(cid) for cid in rows}


def _breakdown(p, s):
    """تفصيل سعر الشراء والبيع: الدولار × الصرف + الشحن = الشراء، + الربح = سعر الخطة."""
    usd = p.price_usd or 0
    if usd <= 0:
        return None
    rate = s.usd_rate or 0
    ship = p.effective_shipping_pct(s)
    profit = p.effective_profit_pct(s)
    base = usd * rate
    ship_amt = base * ship / 100.0
    buy = base + ship_amt
    plan_sell = s.round_sell(max(buy * (1 + profit / 100.0), p.sell_floor or 0))
    return {
        'usd': round(usd, 4), 'rate': rate, 'base': round(base), 'ship_pct': ship,
        'own_ship': p.shipping_pct is not None, 'ship_amt': round(ship_amt),
        'buy': Product._round50(buy), 'profit_pct': profit,
        'profit_amt': round(buy * profit / 100.0), 'plan_sell': plan_sell,
        'floor': p.sell_floor or 0,
    }


def _grey_info(chk):
    if not chk:
        return None
    proposed = chk.new_sell if chk.new_sell is not None and chk.old_sell is not None and abs(chk.new_sell - chk.old_sell) > 0.5 else None
    return {'note': chk.note or '', 'by': chk.link.name if chk.link_id else '',
            'when': timezone.localtime(chk.created_at).strftime('%m-%d %H:%M'), 'proposed': proposed}


def _card(p, cats=None, s=None, grey=None):
    from urllib.parse import quote
    s = s or SiteSettings.load()
    img = ''
    try:
        if p.image:
            img = p.image.url
    except Exception:
        img = ''
    usd = p.price_usd or 0
    eng = (p.name or '').split('|')[0].strip() or p.name or ''
    when = ''
    if p.verified_at:
        when = timezone.localtime(p.verified_at).strftime('%Y-%m-%d')
    return {
        'id': p.pk, 'name': p.name or '', 'legacy': p.legacy_name or '', 'sku': p.sku or '',
        'qty': p.quantity, 'sell': p.sell_price or 0, 'buy': p.buy_price or 0, 'usd': usd,
        'comp': p.competitor_price or 0, 'locked': bool(p.price_locked),
        'verified': bool(usd > 0 or p.price_locked), 'reviewed': bool(p.reviewed),
        'img': img, 'cat': (cats or {}).get(p.category_id, ''),
        'by': p.verified_by or '', 'by_when': when,
        'calc': _breakdown(p, s),
        'google': 'https://www.google.com/search?tbm=isch&q=' + quote(eng),
        'alibaba': p.alibaba_url or ('https://www.alibaba.com/trade/search?SearchText=' + quote(eng)),
        'alibaba_saved': bool(p.alibaba_url),
        'grey': _grey_info(grey),
    }


def _pending(link, mode='all', start='', exclude=()):
    since = round_start()
    now = timezone.now()
    others = StockCheckClaim.objects.filter(until__gt=now).exclude(link=link).values('product_id')
    if mode == 'grey':
        # القائمة الرمادية: ما أُجّل للتأكيد بالمحل (رغم أنه «قُلِّب») حتى يُحسم بيمين أو يسار
        qs = Product.objects.filter(deleted_at__isnull=True, pk__in=list(grey_checks(since))).exclude(pk__in=others)
    else:
        done = StockCheck.objects.filter(undone=False, created_at__gte=since).values('product_id')
        qs = (Product.objects.filter(deleted_at__isnull=True)
              .exclude(pk__in=done).exclude(pk__in=others))
    if exclude:
        qs = qs.exclude(pk__in=list(exclude))
    if mode == 'hidden':
        qs = qs.filter(reviewed=False)
    elif mode == 'unverified':
        qs = qs.exclude(_PRICED)
    elif mode == 'noimage':
        qs = qs.filter(Q(image='') | Q(image__isnull=True))
    qs = qs.annotate(sku_pad=LPad('sku', 12, Value('0')))
    start = (start or '').strip()
    if start:
        qs = qs.filter(sku_pad__gte=start.rjust(12, '0')[-12:])
    return qs.order_by('sku_pad', 'id')


def _claim(link, products):
    until = timezone.now() + timedelta(minutes=CLAIM_MINUTES)
    for p in products:
        StockCheckClaim.objects.update_or_create(product=p, defaults={'link': link, 'until': until})


def _batch(link, mode, start, exclude):
    qs = _pending(link, mode, start, exclude)
    items = list(qs[:BATCH])
    left = qs.count()
    _claim(link, items)
    cats = _cat_paths()
    s = SiteSettings.load()
    greys = grey_checks() if mode == 'grey' else {}
    return [_card(p, cats, s, greys.get(p.pk)) for p in items], left


def _params(request):
    mode = request.GET.get('mode') or 'all'
    if mode not in MODES:
        mode = 'all'
    start = (request.GET.get('from') or '').strip()[:12]
    exclude = []
    for part in (request.GET.get('exclude') or '').split(','):
        if part.strip().isdigit():
            exclude.append(int(part))
    return mode, start, exclude[:400]


@ensure_csrf_cookie
@require_GET
def check_page(request, token):
    link = _link_or_404(token)
    mode, start, exclude = _params(request)
    cards, left = _batch(link, mode, start, exclude)
    StockCheckLink.objects.filter(pk=link.pk).update(last_used_at=timezone.now())
    response = render(request, 'store/stock_check.html', {
        'link': link, 'cards': cards, 'left': left, 'mode': mode, 'start': start,
        'mode_label': MODES[mode],
        'modes': MODES, 'progress': progress(), 'grey_reasons': GREY_REASONS,
    })
    response['X-Robots-Tag'] = 'noindex, nofollow'
    response['Referrer-Policy'] = 'no-referrer'
    return response


@require_GET
def check_more(request, token):
    link = _link_or_404(token)
    mode, start, exclude = _params(request)
    cards, left = _batch(link, mode, start, exclude)
    return JsonResponse({'ok': True, 'cards': cards, 'left': left})


def _json(request):
    try:
        return json.loads(request.body.decode('utf-8') or '{}')
    except (ValueError, UnicodeDecodeError):
        return None


@require_POST
def check_act(request, token):
    link = _link_or_404(token)
    data = _json(request)
    if data is None:
        return JsonResponse({'ok': False, 'error': 'بيانات غير صالحة'}, status=400)
    action = data.get('action')
    try:
        pid = int(data.get('id'))
    except (TypeError, ValueError):
        return JsonResponse({'ok': False, 'error': 'منتج غير معروف'}, status=400)

    if action == 'skip':
        StockCheckClaim.objects.filter(product_id=pid, link=link).delete()
        return JsonResponse({'ok': True})
    if action not in ('ok', 'hide', 'grey'):
        return JsonResponse({'ok': False, 'error': 'إجراء غير معروف'}, status=400)
    round_start()        # الجولة تبدأ قبل أول تسجيل، وإلا سقطت التقليبة خارجها

    with transaction.atomic():
        p = Product.objects.select_for_update().filter(pk=pid, deleted_at__isnull=True).first()
        if not p:
            return JsonResponse({'ok': False, 'error': 'المنتج غير موجود'}, status=404)
        chk = StockCheck(link=link, product=p, action=action, old_reviewed=p.reviewed,
                         old_needs_review=p.needs_review, old_locked=p.price_locked,
                         old_sell=p.sell_price, new_sell=p.sell_price,
                         old_verified_by=p.verified_by or '', old_verified_at=p.verified_at)
        if action == 'grey':
            # للتأكيد بالمحل: لا يتغيّر المنتج — نحفظ السبب والسعر المقترح فقط
            proposed = _num(data.get('sell'))
            chk.note = str(data.get('note') or '').strip()[:200]
            chk.new_sell = round(proposed) if proposed and proposed == proposed and proposed > 0 else p.sell_price
            chk.save()
            StockCheckClaim.objects.filter(product=p).delete()
            pr = progress()
            return JsonResponse({'ok': True, 'cid': chk.pk, 'done': pr['done'], 'total': pr['total'], 'grey': pr['grey']})
        if action == 'ok':
            sell = _num(data.get('sell'))
            if sell is None:
                sell = p.sell_price or 0
            if sell != sell or sell <= 0:          # nan أو صفر
                return JsonResponse({'ok': False, 'error': 'اكتب سعر البيع أولاً'}, status=400)
            if abs(sell - (p.sell_price or 0)) > 0.5:
                # سعر عُدِّل يدوياً → يُقفل حتى لا تكتب فوقه إعادة التسعير التلقائي
                p.sell_price = round(sell)
                p.price_locked = True
            elif not ((p.price_usd or 0) > 0 or p.price_locked):
                # سعر بلا أساس دولاري أكّده من رأى المنتج → يُعتمد كما هو
                p.price_locked = True
            name = str(data.get('name') or '').strip()[:300]
            if name and name != p.name:
                chk.old_name, chk.new_name = p.name, name
                p.name = name
            p.reviewed = True
            p.needs_review = False
            p.verified_by = link.name[:60]
            p.verified_at = timezone.now()
        else:
            p.reviewed = False
        p.save()
        chk.new_sell = p.sell_price
        chk.save()
        StockCheckClaim.objects.filter(product=p).delete()
    StockCheckLink.objects.filter(pk=link.pk).update(last_used_at=timezone.now())
    if action == 'ok':
        # الاسم والسعر المؤكَّدان يصلان حاسبات الأوفلاين (إن اختلفا عنها)
        from .pos_sync import push_products_to_offline
        push_products_to_offline([p], user_name=link.name)
    pr = progress()
    return JsonResponse({'ok': True, 'cid': chk.pk, 'done': pr['done'], 'total': pr['total'], 'grey': pr['grey']})


@require_POST
def check_undo(request, token):
    link = _link_or_404(token)
    data = _json(request) or {}
    try:
        cid = int(data.get('cid'))
    except (TypeError, ValueError):
        return JsonResponse({'ok': False, 'error': 'لا شيء للتراجع'}, status=400)
    with transaction.atomic():
        chk = StockCheck.objects.select_for_update().filter(pk=cid, link=link, undone=False).first()
        if not chk:
            return JsonResponse({'ok': False, 'error': 'لا يمكن التراجع عن هذه'}, status=404)
        p = Product.objects.select_for_update().get(pk=chk.product_id)
        if chk.action == 'grey':
            # التأجيل لم يغيّر المنتج — نلغي التقليبة فقط
            chk.undone = True
            chk.save(update_fields=['undone'])
            _claim(link, [p])
            pr = progress()
            return JsonResponse({'ok': True, 'card': _card(p, _cat_paths()), 'done': pr['done'],
                                 'total': pr['total'], 'grey': pr['grey']})
        p.reviewed = chk.old_reviewed
        p.needs_review = chk.old_needs_review
        p.price_locked = chk.old_locked
        if chk.old_sell is not None:
            p.sell_price = chk.old_sell
        if chk.old_name:
            p.name = chk.old_name
        if chk.action == 'ok':
            p.verified_by = chk.old_verified_by
            p.verified_at = chk.old_verified_at
        p.save()
        chk.undone = True
        chk.save(update_fields=['undone'])
    _claim(link, [p])
    from .pos_sync import push_products_to_offline
    push_products_to_offline([p], user_name=link.name)
    pr = progress()
    grey = grey_checks().get(p.pk)
    return JsonResponse({'ok': True, 'card': _card(p, _cat_paths(), None, grey), 'done': pr['done'],
                         'total': pr['total'], 'grey': pr['grey']})


@require_POST
def check_photo(request, token):
    """صورة من كاميرا الهاتف لمنتج — تمرّ بنفس معالجة صور المنتجات (تصغير ومصغّرة)."""
    link = _link_or_404(token)
    try:
        pid = int(request.POST.get('id'))
    except (TypeError, ValueError):
        return JsonResponse({'ok': False, 'error': 'منتج غير معروف'}, status=400)
    upload = request.FILES.get('photo')
    if not upload or not (getattr(upload, 'content_type', '') or '').startswith('image/'):
        return JsonResponse({'ok': False, 'error': 'اختر صورة'}, status=400)
    if upload.size > 15 * 1024 * 1024:
        return JsonResponse({'ok': False, 'error': 'الصورة أكبر من 15 ميغابايت'}, status=400)
    p = Product.objects.filter(pk=pid, deleted_at__isnull=True).first()
    if not p:
        return JsonResponse({'ok': False, 'error': 'المنتج غير موجود'}, status=404)
    p.image = upload
    p.save()
    StockCheckLink.objects.filter(pk=link.pk).update(last_used_at=timezone.now())
    return JsonResponse({'ok': True, 'img': p.image.url if p.image else ''})
