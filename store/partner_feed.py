"""الربط مع المتاجر الشريكة (مثل شمس العراق) — كتالوج منتجاتنا لمن يعرضها.

الفكرة:
  1) كل منتج ظاهر في متجرنا له «بصمة» لبياناته التي يراها الشريك (الاسم، الوصف، السعر،
     التوفر، الصور، التصنيف). عند تغيّر البصمة يأخذ المنتج رقم إصدار جديداً أكبر من كل ما قبله.
  2) الشريك يسحب: GET /api/partner/v1/products/?since_version=N ← كل ما تغيّر بعد N (مع المحذوف).
  3) ونحن ندفع: كل دقيقة نرسل للشريك (webhook موقَّع HMAC) كل ما لم يستلمه بعد، ونعيد
     المحاولة تلقائياً إن تعطّل موقعه — فلا يضيع تغيير.
"""
import hashlib
import hmac
import json
import logging
import time
from datetime import timedelta

from django.db import transaction
from django.db.models import Max
from django.http import JsonResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.http import require_GET

from .models import Category, PartnerFeedItem, PartnerStore, Product, SiteSettings

logger = logging.getLogger(__name__)

SITE = 'https://itcenterstore.com'
API_VERSION = 'v1'
PAGE_LIMIT = 200
PUSH_BATCH = 100
PUSH_MAX_BATCHES = 10


# ------------------------------------------------------------ بيانات المنتج

def _abs(url):
    if not url:
        return ''
    return url if url.startswith('http') else SITE + url


def _category_paths():
    rows = {c['id']: c for c in Category.objects.values('id', 'name', 'parent_id')}

    def path(cid, depth=0):
        c = rows.get(cid)
        if not c or depth > 8:
            return []
        return (path(c['parent_id'], depth + 1) if c['parent_id'] else []) + [c['name']]
    return {cid: path(cid) for cid in rows}


def _images(p):
    out = []
    try:
        if p.image:
            out.append(_abs(p.image.url))
    except Exception:
        pass
    for g in sorted(p.gallery_images.all(), key=lambda g: (g.position, g.pk)):
        try:
            out.append(_abs(g.image.url))
        except Exception:
            continue
    return out


def is_published(p):
    """ما يُعرض للشركاء = ما يراه زبون متجرنا: غير محذوف، معتمد، وله سعر بيع."""
    return p.deleted_at is None and p.reviewed and (p.sell_price or 0) > 0


def product_data(p, cats):
    """بيانات المنتج كما يراها الشريك (بلا سعر الشراء أو أي بيانات داخلية)."""
    images = _images(p)
    try:
        thumb = _abs(p.list_image_url or '')
    except Exception:
        thumb = images[0] if images else ''
    path = cats.get(p.category_id, []) if p.category_id else []
    return {
        'id': str(p.uuid),
        'number': p.pk,
        'sku': p.sku or '',
        'name': p.name or '',
        'description': p.description or '',
        'specifications': p.specifications if isinstance(p.specifications, dict) else {},
        'category': {'id': p.category_id, 'name': path[-1] if path else '', 'path': path},
        'price': int(round(p.sell_price or 0)),
        'currency': 'IQD',
        'available': (p.quantity or 0) > 0,
        'quantity': max(0, int(p.quantity or 0)),
        'images': images,
        'images_hash': hashlib.sha1('\n'.join(images).encode()).hexdigest()[:16],
        'thumbnail': thumb,
        'url': f'{SITE}/product/{p.pk}/',
    }


def _digest(data):
    raw = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()


def partner_price(price, partner):
    pct = max(0.0, min(90.0, float(partner.discount_pct or 0)))
    if not pct:
        return price
    return SiteSettings.load().round_sell(price * (1 - pct / 100.0))


def for_partner(item, data, partner):
    """ما يُرسل للشريك عن منتج: البيانات + الإصدار، أو «أُزيل» إن لم يعد منشوراً."""
    base = {'id': item.product_uuid, 'version': item.version,
            'changed_at': item.changed_at.isoformat().replace('+00:00', 'Z')}
    if not item.active or data is None:
        return dict(base, active=False)
    out = dict(data, **base, active=True)
    out['partner_price'] = partner_price(data['price'], partner)
    return out


# ------------------------------------------------------------ تحديث الإصدارات

def refresh_feed():
    """يقارن بصمة كل منتج بآخر ما نُشر ويعطي المتغيّر رقم إصدار جديداً.
    يرجع عدد المنتجات المتغيّرة. آمن للتشغيل المتكرر (كل دقيقة)."""
    cats = _category_paths()
    now = timezone.now()
    changed = 0
    with transaction.atomic():
        # قفل بسيط حتى لا يعمل تحديثان معاً (المهمة الدورية + زر «مزامنة الآن»)
        SiteSettings.objects.select_for_update().filter(pk=SiteSettings.load().pk).first()
        items = {fi.product_uuid: fi for fi in PartnerFeedItem.objects.all()}
        top = PartnerFeedItem.objects.aggregate(m=Max('version'))['m'] or 0
        products = (Product.objects.select_related('category').prefetch_related('gallery_images')
                    .order_by('pk'))
        for p in products:
            uid = str(p.uuid)
            fi = items.pop(uid, None)
            if is_published(p):
                digest = _digest(product_data(p, cats))
                active = True
            else:
                digest, active = 'removed', False
            if fi is None:
                if not active:
                    continue          # لم يُنشر قط — لا داعي لإبلاغ أحد
                top += 1
                PartnerFeedItem.objects.create(product=p, product_uuid=uid, version=top, digest=digest,
                                               active=True, changed_at=now)
                changed += 1
            elif fi.digest != digest:
                top += 1
                fi.product, fi.version, fi.digest, fi.active, fi.changed_at = p, top, digest, active, now
                fi.save()
                changed += 1
        # منتجات حُذفت من قاعدة البيانات نهائياً
        for fi in items.values():
            if fi.active:
                top += 1
                fi.version, fi.digest, fi.active, fi.changed_at = top, 'removed', False, now
                fi.save()
                changed += 1
    return changed


def latest_version():
    return PartnerFeedItem.objects.aggregate(m=Max('version'))['m'] or 0


def feed_page(partner, since, limit=PAGE_LIMIT):
    """صفحة من التغييرات بعد الإصدار since، بترتيب الإصدار."""
    items = list(PartnerFeedItem.objects.filter(version__gt=since).order_by('version')[:limit + 1])
    more = len(items) > limit
    items = items[:limit]
    ids = [fi.product_id for fi in items if fi.active and fi.product_id]
    products = {p.pk: p for p in Product.objects.filter(pk__in=ids)
                .select_related('category').prefetch_related('gallery_images')}
    cats = _category_paths() if ids else {}
    out = []
    for fi in items:
        p = products.get(fi.product_id)
        data = product_data(p, cats) if (p and fi.active and is_published(p)) else None
        out.append(for_partner(fi, data, partner))
    return out, more


# ------------------------------------------------------------ الإشعار (webhook)

def sign(secret, timestamp, body):
    return hmac.new(secret.encode(), timestamp.encode() + b'.' + body, hashlib.sha256).hexdigest()


def _post(partner, payload, event):
    import requests
    body = json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    ts = str(int(time.time()))
    headers = {
        'Content-Type': 'application/json; charset=utf-8',
        'User-Agent': 'itcenterstore-partner-feed/1',
        'X-ITC-Event': event,
        'X-ITC-Timestamp': ts,
        'X-ITC-Signature': 'sha256=' + sign(partner.webhook_secret, ts, body),
    }
    r = requests.post(partner.webhook_url, data=body, headers=headers, timeout=20)
    if not (200 <= r.status_code < 300):
        raise RuntimeError(f'HTTP {r.status_code}: {r.text[:200]}')
    return r


def _backoff_ok(partner, now):
    """بعد الفشل نتباطأ: دقيقتان، 4، 8 … حتى ساعة — ثم نعود فور النجاح."""
    if not partner.fail_count or not partner.last_attempt_at:
        return True
    wait = min(3600, 60 * (2 ** min(partner.fail_count, 6)))
    return now - partner.last_attempt_at >= timedelta(seconds=wait)


def deliver(partner, force=False):
    """يرسل للشريك كل ما لم يستلمه بعد (دفعات). يرجع (عدد المُرسَل، الخطأ أو '')."""
    if not (partner.is_active and partner.webhook_url):
        return 0, ''
    now = timezone.now()
    if not force and not _backoff_ok(partner, now):
        return 0, 'انتظار قبل إعادة المحاولة'
    sent = 0
    for _ in range(PUSH_MAX_BATCHES):
        products, more = feed_page(partner, partner.last_delivered_version, PUSH_BATCH)
        if not products:
            break
        top = products[-1]['version']
        payload = {'event': 'products.changed', 'source': 'itcenterstore', 'api': API_VERSION,
                   'version': top, 'latest_version': latest_version(), 'more': more, 'products': products}
        partner.last_attempt_at = timezone.now()
        try:
            _post(partner, payload, 'products.changed')
        except Exception as exc:
            partner.fail_count += 1
            partner.last_error = f'{timezone.localtime().strftime("%Y-%m-%d %H:%M")} — {exc}'[:500]
            partner.save(update_fields=['fail_count', 'last_error', 'last_attempt_at'])
            return sent, partner.last_error
        sent += len(products)
        partner.last_delivered_version = top
        partner.last_delivery_at = timezone.now()
        partner.fail_count = 0
        partner.last_error = ''
        partner.save(update_fields=['last_delivered_version', 'last_delivery_at', 'fail_count',
                                    'last_error', 'last_attempt_at'])
        if not more:
            break
    return sent, ''


def send_ping(partner):
    """إشعار تجريبي للتأكد أن موقع الشريك يستلم ويتحقق من التوقيع."""
    payload = {'event': 'ping', 'source': 'itcenterstore', 'api': API_VERSION,
               'latest_version': latest_version(), 'sent_at': timezone.now().isoformat()}
    _post(partner, payload, 'ping')


def sync_all(force=False):
    """المهمة الدورية: تحديث الإصدارات ثم إشعار كل الشركاء."""
    changed = refresh_feed()
    report = []
    for partner in PartnerStore.objects.filter(is_active=True).exclude(webhook_url=''):
        n, err = deliver(partner, force=force)
        report.append((partner.name, n, err))
    return changed, report


# ------------------------------------------------------------ واجهة السحب للشريك

def _partner_from_request(request):
    auth = request.headers.get('Authorization', '')
    key = auth[7:].strip() if auth.lower().startswith('bearer ') else request.headers.get('X-API-Key', '').strip()
    if not key:
        return None
    return PartnerStore.objects.filter(api_key=key, is_active=True).first()


def _deny():
    return JsonResponse({'ok': False, 'error': 'مفتاح الربط غير صحيح أو موقوف'}, status=401)


def _touch(partner):
    PartnerStore.objects.filter(pk=partner.pk).update(last_pull_at=timezone.now())


@require_GET
def api_status(request):
    partner = _partner_from_request(request)
    if not partner:
        return _deny()
    _touch(partner)
    return JsonResponse({
        'ok': True, 'partner': partner.name, 'api': API_VERSION, 'latest_version': latest_version(),
        'products_published': PartnerFeedItem.objects.filter(active=True).count(),
        'discount_pct': partner.discount_pct, 'webhook_url': partner.webhook_url,
        'last_delivered_version': partner.last_delivered_version,
    })


@require_GET
def api_products(request):
    partner = _partner_from_request(request)
    if not partner:
        return _deny()
    try:
        since = max(0, int(request.GET.get('since_version') or 0))
        limit = max(1, min(PAGE_LIMIT, int(request.GET.get('limit') or PAGE_LIMIT)))
    except ValueError:
        return JsonResponse({'ok': False, 'error': 'since_version و limit أرقام'}, status=400)
    products, more = feed_page(partner, since, limit)
    _touch(partner)
    return JsonResponse({
        'ok': True, 'latest_version': latest_version(), 'more': more,
        'next_since_version': products[-1]['version'] if products else since,
        'count': len(products), 'products': products,
    }, json_dumps_params={'ensure_ascii': False})


@require_GET
def api_product(request, product_uuid):
    partner = _partner_from_request(request)
    if not partner:
        return _deny()
    fi = PartnerFeedItem.objects.filter(product_uuid=str(product_uuid)).first()
    if not fi:
        return JsonResponse({'ok': False, 'error': 'منتج غير منشور'}, status=404)
    p = fi.product
    data = product_data(p, _category_paths()) if (p and fi.active and is_published(p)) else None
    return JsonResponse({'ok': True, 'product': for_partner(fi, data, partner)},
                        json_dumps_params={'ensure_ascii': False})


@require_GET
def api_categories(request):
    partner = _partner_from_request(request)
    if not partner:
        return _deny()
    cats = _category_paths()
    rows = [{'id': c['id'], 'name': c['name'], 'parent_id': c['parent_id'], 'path': cats.get(c['id'], [])}
            for c in Category.objects.filter(is_active=True).values('id', 'name', 'parent_id')]
    return JsonResponse({'ok': True, 'categories': rows}, json_dumps_params={'ensure_ascii': False})


def api_docs(request):
    """توثيق الربط (بلا أسرار) — يُعطى لمطوّر الموقع الشريك."""
    return render(request, 'store/partner_docs.html', {'site': SITE, 'limit': PAGE_LIMIT, 'batch': PUSH_BATCH})
