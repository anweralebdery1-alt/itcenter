# -*- coding: utf-8 -*-
"""مزامنة نقاط البيع مع الموقع.

الموقع هو نقطة الالتقاء بين الحاسبتين: كل حاسبة ترفع ما عندها من أحداث،
وتسحب ما رفعته الأخرى. الأحداث تُخزَّن كما هي في PosEvent (وهي السجل الكامل
للنظام)، ثم يُطبَّق منها على المتجر ما يهمّ الزبون: المنتجات وحركات المخزون.

قواعد ثابتة:
- كل حدث له uuid فريد → إعادة إرساله لا تُكرّر أثره (مهم مع إنترنت متقطّع).
- المنتجات تُطابق بالـuuid حصراً، لا بالـSKU (الـSKU يجوز تكراره).
- لا حذف فيزيائي: نضع deleted_at.
- الكمية = مجموع الحركات، تُحسب ولا تُكتب.
"""

import json
import logging
import secrets

from django.db import transaction
from django.db.models import Sum
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from .models import AppRelease, Order, PosDevice, PosEvent, Product, StockMove


logger = logging.getLogger(__name__)

MAX_PULL_LIMIT = 500
MAX_PUSH_EVENTS = 1000
SUPPORTED_ENTITIES = {
    'product', 'stock_move', 'sale', 'withdrawal',
    'salary', 'expense', 'transfer', 'user',
    # مشاريع الأوفلاين: تُخزَّن وتُمرَّر بين الحاسبتين فقط (لا نموذج لها على السيرفر)
    'project', 'project_payment',
    # تغيير SKU وحده (إعادة ترتيب الحافظات) — لا يلمس الاسم ولا الأسعار
    'product_sku',
    # تجهيز/إلغاء طلب الموقع من البرنامج (يتحول لوصل بيع رسمي هناك)
    'online_order',
}

# الطلبات التي تنتظر التجهيز في المحل
OPEN_ORDER_STATUSES = ('pending', 'confirmed')


# ---------------------------------------------------------------- المصادقة

def _bearer_token(request):
    header = request.headers.get('Authorization', '')
    parts = header.split()
    if len(parts) == 2 and parts[0].lower() in {'token', 'bearer'}:
        return parts[1]
    return parts[-1] if parts else ''


def _authenticate(request):
    """يُرجع (device, error_response). لكل حاسبة رمزها الخاص فيمكن إيقاف واحدة وحدها."""
    token = _bearer_token(request)
    if not token:
        return None, JsonResponse({'status': 'error', 'error': 'missing token'}, status=401)

    for device in PosDevice.objects.filter(is_active=True):
        if secrets.compare_digest(device.token, token):
            return device, None
    return None, JsonResponse({'status': 'error', 'error': 'invalid token'}, status=401)


def _touch(device):
    PosDevice.objects.filter(pk=device.pk).update(last_seen=timezone.now())


# ---------------------------------------------------------------- تطبيق الأحداث

def _parse_ts(value):
    """يحوّل الطابع الزمني القادم من الحاسبة إلى نص قابل للمقارنة، أو '' إن كان فارغاً."""
    return str(value or '').strip()


def _apply_product(payload):
    """إنشاء/تحديث منتج. عند التعارض يفوز الأحدث حسب طابع نقطة البيع.
    ملاحظة: الكمية ليست هنا عمداً — المخزون يصل عبر الحركات فقط."""
    product_uuid = payload.get('uuid')
    if not product_uuid:
        return 'skipped: missing uuid'

    incoming_ts = _parse_ts(payload.get('updated_at'))
    product = Product.objects.filter(uuid=product_uuid).first()

    if product is None:
        product = _adopt_legacy_product(payload, product_uuid)

    if product and product.pos_updated_at and incoming_ts:
        if incoming_ts < product.pos_updated_at:
            return 'ignored: older than stored version'

    fields = {
        'name': str(payload.get('name') or 'بلا اسم')[:300],
        'sku': str(payload.get('sku') or '')[:100],
        'pos_updated_at': incoming_ts,
    }
    for source, target in (('buy_price', 'buy_price'), ('sell_price', 'sell_price')):
        try:
            fields[target] = float(payload.get(source) or 0)
        except (TypeError, ValueError):
            fields[target] = 0.0

    if payload.get('deleted_at'):
        fields['deleted_at'] = timezone.now()

    if product:
        # سعر عُدّل من الأوفلاين → يُقفل فلا تكتب إعادة التسعير التلقائي فوقه
        if (abs((product.buy_price or 0) - fields['buy_price']) > 0.01
                or abs((product.sell_price or 0) - fields['sell_price']) > 0.01):
            fields['price_locked'] = True
        for key, value in fields.items():
            setattr(product, key, value)
        # لا نلمس الوصف والصورة والتصنيف — هذه يديرها المالك من لوحة الإدارة
        product.save(update_fields=list(fields.keys()))
        return 'updated'

    Product.objects.create(uuid=product_uuid, quantity=0, **fields)
    return 'created'


def _adopt_legacy_product(payload, product_uuid):
    """يتبنّى منتجاً قديماً بدل إنشاء نسخة ثانية منه.

    المزامنة القديمة كانت تطابق بـlocal_id، والحديثة تطابق بـuuid. فمنتج
    وصل قديماً ثم عاد بمعرّف جديد كان يُنشئ صفاً ثانياً — ويضيع معه ما أضافه
    المالك من صورة ووصف وتصنيف.

    نتبنّاه بشرطين معاً حتى لا نخلط بين منتجين:
    - مطابقة تامة للاسم والـSKU.
    - وجود مرشّح واحد فقط لم تلمسه المزامنة الحديثة من قبل.
    """
    name = str(payload.get('name') or '').strip()
    sku = str(payload.get('sku') or '').strip()
    if not name:
        return None

    candidates = list(Product.objects.filter(
        name=name, sku=sku, deleted_at__isnull=True, pos_updated_at=''
    )[:2])
    if len(candidates) != 1:
        return None          # صفر أو أكثر من واحد → لا نخمّن

    adopted = candidates[0]
    adopted.uuid = product_uuid
    adopted.save(update_fields=['uuid'])
    logger.info('adopted legacy product %s as %s', adopted.pk, product_uuid)
    return adopted


def _apply_product_delete(payload):
    product_uuid = payload.get('uuid')
    if not product_uuid:
        return 'skipped: missing uuid'
    # الحذف بالـuuid فقط — منتج آخر بنفس الـSKU لا يتأثر إطلاقاً
    updated = Product.objects.filter(uuid=product_uuid, deleted_at__isnull=True).update(
        deleted_at=timezone.now())
    return 'deleted' if updated else 'already deleted'


def _apply_stock_move(payload):
    move_uuid = payload.get('uuid')
    product_uuid = payload.get('product_uuid')
    if not move_uuid or not product_uuid:
        return 'skipped: missing uuid'
    if StockMove.objects.filter(uuid=move_uuid).exists():
        return 'duplicate'

    try:
        delta = int(payload.get('delta') or 0)
    except (TypeError, ValueError):
        return 'skipped: bad delta'

    product = Product.objects.filter(uuid=product_uuid).first()
    StockMove.objects.create(
        uuid=move_uuid,
        product=product,
        product_uuid=product_uuid,
        delta=delta,
        reason=str(payload.get('reason') or 'adjust')[:30],
        ref_type=str(payload.get('ref_type') or '')[:20],
        ref_uuid=str(payload.get('ref_uuid') or '')[:64],
        note=str(payload.get('note') or '')[:250],
        device_id=str(payload.get('device_id') or '')[:64],
        created_at=_parse_ts(payload.get('created_at')),
    )
    recompute_product_quantity(product_uuid)
    return 'applied'


def recompute_product_quantity(product_uuid):
    """الكمية = مجموع الحركات. المنتجات المضافة من لوحة الإدارة (بلا حركات)
    تُترك بكميتها اليدوية ولا تُصفَّر."""
    product = Product.objects.filter(uuid=product_uuid).first()
    if not product:
        return None
    aggregate = StockMove.objects.filter(product_uuid=product_uuid).aggregate(total=Sum('delta'))
    if aggregate['total'] is None:
        return product.quantity
    Product.objects.filter(pk=product.pk).update(quantity=aggregate['total'])
    return aggregate['total']


def _materialize(event):
    """يطبّق الحدث على بيانات المتجر. الكيانات غير المذكورة تُخزَّن وتُمرَّر
    للحاسبة الأخرى فقط (المبيعات والحركات المالية شأن داخلي بين الحاسبتين)."""
    if event.entity == 'product':
        if event.op == 'delete':
            return _apply_product_delete(event.payload)
        return _apply_product(event.payload)
    if event.entity == 'stock_move' and event.op == 'insert':
        return _apply_stock_move(event.payload)
    if event.entity == 'product_sku':
        return _apply_product_sku(event.payload)
    if event.entity == 'online_order':
        return _apply_online_order(event.op, event.payload, event.device_id)
    return 'relayed'


def _apply_online_order(op, payload, device_id=''):
    """البرنامج جهّز الطلب (صار وصل بيع) أو ألغاه. المخزون:
    - التجهيز لا يحرّك المخزون هنا: الطلب خُصم عند إنشائه، وفروق الكمية
      يرسلها البرنامج حركات مستقلة.
    - الإلغاء يُرجع كميات الطلب مرة واحدة فقط."""
    order_uuid = payload.get('order_uuid')
    order = Order.objects.filter(uuid=order_uuid).first() if order_uuid else None
    if not order:
        return 'skipped: unknown order'
    if op == 'prepare':
        if order.status == 'cancelled':
            # أُلغي الطلب (غالباً من الزبون) بينما كان البرنامج يجهّزه وصدر وصل فعلاً:
            # الوصل هو الحقيقة — المواد خرجت، فنخصمها ثانية ونعيد الطلب «مجهّزاً».
            if order.stock_released:
                record_online_order_moves(order)
            order.stock_released = False
            order.cancelled_at = None
            order.cancelled_by = ''
            order.status = 'prepared'
            order.prepared_at = timezone.now()
            order.pos_receipt_no = str(payload.get('receipt_no') or '')[:30]
            order.save(update_fields=['status', 'prepared_at', 'pos_receipt_no', 'stock_released',
                                      'cancelled_at', 'cancelled_by'])
            try:
                from .views import send_admin_push
                send_admin_push(title='⚠️ طلب ملغي صدر له وصل',
                                body=f'الطلب #{order.id} أُلغي ثم جُهّز في البرنامج — راجع الزبون',
                                url=f'/admin/store/order/{order.id}/change/')
            except Exception:
                pass
            return 'prepared after cancel'
        order.status = 'prepared'
        order.prepared_at = timezone.now()
        order.pos_receipt_no = str(payload.get('receipt_no') or '')[:30]
        order.save(update_fields=['status', 'prepared_at', 'pos_receipt_no'])
        return 'prepared'
    if op == 'cancel':
        if order.status == 'prepared':
            return 'ignored: already prepared'
        if order.status != 'cancelled':
            order.status = 'cancelled'
            order.cancelled_at = timezone.now()
            order.cancelled_by = 'pos'
            order.save(update_fields=['status', 'cancelled_at', 'cancelled_by'])
        release_online_order_moves(order, note_suffix=f' (من البرنامج {device_id})')
        return 'cancelled'
    return 'skipped: unknown op'


def _apply_product_sku(payload):
    """يغيّر SKU المنتج فقط. حدث «product» الكامل يكتب الاسم والأسعار من الأوفلاين
    فوق أسماء الموقع المنقّحة — لذا لإعادة ترتيب الحافظات حدث مستقل ضيّق."""
    product_uuid = payload.get('uuid')
    if not product_uuid:
        return 'skipped: missing uuid'
    updated = Product.objects.filter(uuid=product_uuid).update(
        sku=str(payload.get('sku') or '')[:100])
    return 'updated' if updated else 'skipped: unknown product'


# ---------------------------------------------------------------- نقاط الاتصال

@csrf_exempt
@require_POST
def pos_push(request):
    """ترفع الحاسبة ما لديها من أحداث. مكرّر الإرسال آمن تماماً."""
    device, error = _authenticate(request)
    if error:
        return error

    try:
        body = json.loads(request.body.decode('utf-8'))
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({'status': 'error', 'error': 'invalid json'}, status=400)

    events = body.get('events') or []
    if not isinstance(events, list):
        return JsonResponse({'status': 'error', 'error': 'events must be a list'}, status=400)
    if len(events) > MAX_PUSH_EVENTS:
        return JsonResponse({'status': 'error', 'error': 'too many events'}, status=413)

    accepted, duplicates, failed = [], [], []
    for item in events:
        event_uuid = str(item.get('uuid') or '').strip()
        entity = str(item.get('entity') or '').strip()
        op = str(item.get('op') or '').strip()

        if not event_uuid or entity not in SUPPORTED_ENTITIES:
            failed.append({'uuid': event_uuid, 'error': 'unsupported entity'})
            continue

        if PosEvent.objects.filter(uuid=event_uuid).exists():
            duplicates.append(event_uuid)
            continue

        payload = item.get('payload')
        if not isinstance(payload, dict):
            failed.append({'uuid': event_uuid, 'error': 'payload must be an object'})
            continue

        try:
            with transaction.atomic():
                event = PosEvent.objects.create(
                    uuid=event_uuid,
                    entity=entity,
                    entity_uuid=str(item.get('entity_uuid') or '')[:64],
                    op=op,
                    payload=payload,
                    device_id=device.device_id,
                    user_name=str(item.get('user_name') or '')[:100],
                    created_at=_parse_ts(item.get('created_at')),
                )
                _materialize(event)
            accepted.append(event_uuid)
        except Exception as exc:
            logger.exception('pos_push failed for event %s', event_uuid)
            failed.append({'uuid': event_uuid, 'error': str(exc)[:200]})

    _touch(device)
    return JsonResponse({
        'status': 'ok',
        'accepted': accepted,
        'duplicates': duplicates,
        'failed': failed,
        'server_seq': PosEvent.objects.order_by('-seq').values_list('seq', flat=True).first() or 0,
    })


@require_GET
def pos_pull(request):
    """تسحب الحاسبة ما رفعته الحاسبة الأخرى (وأحداث الموقع) بعد مؤشرها."""
    device, error = _authenticate(request)
    if error:
        return error

    try:
        since = max(0, int(request.GET.get('since', 0)))
    except (TypeError, ValueError):
        since = 0
    try:
        limit = min(MAX_PULL_LIMIT, max(1, int(request.GET.get('limit', MAX_PULL_LIMIT))))
    except (TypeError, ValueError):
        limit = MAX_PULL_LIMIT

    # نتجاوز أحداث الجهاز نفسه — عنده أصلها. لكن المؤشر يتقدّم فوقها
    # وإلا بقيت الحاسبة تطلب نفس المدى إلى الأبد.
    window = list(PosEvent.objects.filter(seq__gt=since).order_by('seq')[:limit])
    outgoing = [event for event in window if event.device_id != device.device_id]
    next_since = window[-1].seq if window else since
    has_more = PosEvent.objects.filter(seq__gt=next_since).exists()

    _touch(device)
    return JsonResponse({
        'status': 'ok',
        'events': [
            {
                'seq': event.seq,
                'uuid': event.uuid,
                'entity': event.entity,
                'entity_uuid': event.entity_uuid,
                'op': event.op,
                'payload': event.payload,
                'device_id': event.device_id,
                'user_name': event.user_name,
                'created_at': event.created_at,
            }
            for event in outgoing
        ],
        'next_since': next_since,
        'has_more': has_more,
    })


@require_GET
def pos_version(request):
    """أحدث إصدار منشور من البرنامج. تسأل عنه كل حاسبة عند التشغيل."""
    device, error = _authenticate(request)
    if error:
        return error

    releases = [r for r in AppRelease.objects.filter(is_active=True).exclude(installer='')]
    if not releases:
        return JsonResponse({'status': 'ok', 'latest': None})

    latest = max(releases, key=lambda release: release.version_tuple)
    return JsonResponse({
        'status': 'ok',
        'latest': {
            'version': latest.version,
            'url': request.build_absolute_uri(latest.installer.url),
            'sha256': latest.sha256,
            'size_bytes': latest.size_bytes,
            'notes': latest.notes,
            'mandatory': latest.is_mandatory,
        },
    })


@require_GET
def pos_orders_count(request):
    """عدد طلبات الموقع المعلّقة — لشارة التنبيه في البرنامج."""
    device, error = _authenticate(request)
    if error:
        return error
    _touch(device)
    return JsonResponse({
        'status': 'ok',
        'pending_orders': Order.objects.filter(
            status__in=OPEN_ORDER_STATUSES, prepared_at__isnull=True).count(),
    })


@require_GET
def pos_orders(request):
    """طلبات الموقع التي تنتظر التجهيز — بموادها كاملة ليحوّلها البرنامج لوصل بيع."""
    device, error = _authenticate(request)
    if error:
        return error
    _touch(device)
    orders = (Order.objects.filter(status__in=OPEN_ORDER_STATUSES, prepared_at__isnull=True)
              .prefetch_related('items__product').order_by('created_at')[:100])
    out = []
    for order in orders:
        items = []
        for item in order.items.all():
            product = item.product
            items.append({
                'product_uuid': str(product.uuid) if product else '',
                'sku': (product.sku if product else item.product_sku) or '',
                'name': item.product_name,
                'price': float(item.price or 0),
                'qty': int(item.quantity or 0),
                'line_total': float(item.line_total or 0),
            })
        out.append({
            'id': order.id,
            'uuid': str(order.uuid),
            'full_name': order.full_name,
            'phone': order.phone,
            'province': order.province,
            'address': order.address_line,   # المنطقة + العنوان + النقطة الدالة (البرنامج يعرض حقلاً واحداً)
            'payment_method': order.get_payment_method_display(),
            'status': order.status,
            'status_label': order.get_status_display(),
            'subtotal': float(order.items_subtotal or 0),
            'delivery_fee': float(order.delivery_fee or 0),
            'total': float(order.total or 0),
            'created_at': timezone.localtime(order.created_at).strftime('%Y-%m-%d %H:%M'),
            'items': items,
        })
    return JsonResponse({'status': 'ok', 'orders': out})


@require_GET
def pos_ping(request):
    """فحص سريع للاتصال وصلاحية الرمز — يستعمله مؤشر الحالة في البرنامج."""
    device, error = _authenticate(request)
    if error:
        return error
    _touch(device)
    return JsonResponse({
        'status': 'ok',
        'device': device.name,
        'server_time': timezone.now().isoformat(),
        'server_seq': PosEvent.objects.order_by('-seq').values_list('seq', flat=True).first() or 0,
    })


# ---------------------------------------------------------------- طلبات الموقع

def release_online_order_moves(order, note_suffix=''):
    """إلغاء طلب → تُعاد كمياته للمخزون (حركة موجبة لكل مادة) وتصل للحاسبتين.
    مرة واحدة فقط لكل طلب (stock_released)."""
    import uuid as uuid_module

    with transaction.atomic():
        locked = Order.objects.select_for_update().filter(pk=order.pk, stock_released=False).first()
        if not locked:
            return []
        # نعيد فقط ما خُصم فعلاً عند إنشاء الطلب (ناقص ما أعاده الموقع سابقاً —
        # الطلب قد يُلغى ثم يُجهَّز ثم يُلغى ثانية)
        deducted = {}
        for move in StockMove.objects.filter(ref_type='order', ref_uuid=str(order.uuid),
                                             reason='online_order'):
            deducted[move.product_uuid] = deducted.get(move.product_uuid, 0) + int(move.delta or 0)
        for move in StockMove.objects.filter(ref_type='order', ref_uuid=str(order.uuid),
                                             reason='online_order_cancel', device_id='website'):
            deducted[move.product_uuid] = deducted.get(move.product_uuid, 0) + int(move.delta or 0)
        created = []
        now = timezone.now().isoformat(timespec='milliseconds').replace('+00:00', 'Z')
        for product_uuid, delta in deducted.items():
            if delta >= 0:
                continue
            product = Product.objects.filter(uuid=product_uuid).first()
            move_uuid = str(uuid_module.uuid4())
            note = f'إلغاء طلب الموقع رقم {order.id}{note_suffix}'[:250]
            StockMove.objects.create(
                uuid=move_uuid, product=product, product_uuid=product_uuid, delta=-delta,
                reason='online_order_cancel', ref_type='order', ref_uuid=str(order.uuid),
                note=note, device_id='website', created_at=now)
            recompute_product_quantity(product_uuid)
            PosEvent.objects.create(
                uuid=str(uuid_module.uuid4()), entity='stock_move', entity_uuid=move_uuid,
                op='insert', device_id='website', created_at=now,
                payload={'uuid': move_uuid, 'product_uuid': product_uuid, 'delta': -delta,
                         'reason': 'online_order_cancel', 'ref_type': 'order',
                         'ref_uuid': str(order.uuid), 'note': note,
                         'device_id': 'website', 'created_at': now})
            created.append(move_uuid)
        Order.objects.filter(pk=order.pk).update(stock_released=True)
    return created


def record_online_order_moves(order):
    """كل طلب من الموقع يصبح حركة مخزون تصل للحاسبتين عند أول مزامنة.
    هذا ما يمنع بيع قطعة في المحل بعد أن اشتراها زبون من الموقع.
    آمن: لا يُفشل إنشاء الطلب مهما حدث."""
    import uuid as uuid_module

    created = []
    try:
        for item in order.items.select_related('product'):
            product = item.product
            if not product:
                continue
            move_uuid = str(uuid_module.uuid4())
            now = timezone.now().isoformat(timespec='milliseconds').replace('+00:00', 'Z')
            StockMove.objects.create(
                uuid=move_uuid,
                product=product,
                product_uuid=str(product.uuid),
                delta=-int(item.quantity or 0),
                reason='online_order',
                ref_type='order',
                ref_uuid=str(order.uuid),
                note=f'طلب الموقع رقم {order.id}',
                device_id='website',
                created_at=now,
            )
            recompute_product_quantity(str(product.uuid))
            PosEvent.objects.create(
                uuid=str(uuid_module.uuid4()),
                entity='stock_move',
                entity_uuid=move_uuid,
                op='insert',
                payload={
                    'uuid': move_uuid,
                    'product_uuid': str(product.uuid),
                    'delta': -int(item.quantity or 0),
                    'reason': 'online_order',
                    'ref_type': 'order',
                    'ref_uuid': str(order.uuid),
                    'note': f'طلب الموقع رقم {order.id}',
                    'device_id': 'website',
                    'created_at': now,
                },
                device_id='website',
                created_at=now,
            )
            created.append(move_uuid)
    except Exception:
        logger.exception('failed to record stock moves for order %s', getattr(order, 'id', '?'))
    return created


# ---------------------------------------------------------------------------
# دفع تعديلات الموقع (الاسم/الحافظة/الأسعار) إلى حاسبات الأوفلاين
# ---------------------------------------------------------------------------
def offline_product_state(uuids=None):
    """حالة المنتجات كما تعرفها حاسبات الأوفلاين: آخر حدث «product» لكل منتج
    (+ تغييرات رقم الحافظة «product_sku») ← {uuid: payload}."""
    qs = PosEvent.objects.filter(entity__in=('product', 'product_sku'))
    if uuids is not None:
        qs = qs.filter(entity_uuid__in=list(uuids))
    state = {}
    for uid, entity, op, payload in qs.order_by('seq').values_list('entity_uuid', 'entity', 'op', 'payload'):
        payload = payload or {}
        if entity == 'product':
            if op == 'delete':
                state.setdefault(uid, {})['deleted_at'] = payload.get('deleted_at') or 'deleted'
            else:
                state[uid] = dict(payload)
        elif uid in state and 'sku' in payload:
            state[uid]['sku'] = payload.get('sku') or ''
    return state


def _differs(a, b):
    try:
        return abs(float(a or 0) - float(b or 0)) > 0.5
    except (TypeError, ValueError):
        return True


def push_products_to_offline(products, user_name='الموقع', keep_name=False, dry_run=False, report=None):
    """يرسل اسم المنتج ورقم حافظته وسعري الشراء والبيع إلى حاسبات الأوفلاين كحدث
    «product» من جهاز «website» — فقط للمنتجات الموجودة بالأوفلاين والتي تختلف عنه.

    • الحد الأدنى للمخزون يُؤخذ من نسخة الأوفلاين نفسها (الحدث الكامل يكتب فوقه).
    • الكمية لا تُرسل أبداً — المخزون يمشي بالحركات فقط.
    • keep_name: يُبقي اسم الأوفلاين (لإعادة التسعير الآلي: لا نغيّر اسماً لم يؤكده إنسان).
    dry_run + report (قائمة): يجمع (المنتج، نسخة الأوفلاين، الجديد) دون إرسال.
    آمن: لا يُفشل الحفظ مهما حدث. يرجع عدد المنتجات المُرسلة."""
    import uuid as uuid_module
    try:
        products = [p for p in products if p is not None and p.pk and p.deleted_at is None and p.uuid]
        if not products:
            return 0
        state = offline_product_state(str(p.uuid) for p in products)
        now = timezone.now()
        ts = now.isoformat(timespec='milliseconds').replace('+00:00', 'Z')
        sent = []
        for p in products:
            off = state.get(str(p.uuid))
            if not off or off.get('deleted_at'):
                continue        # غير موجود بالأوفلاين (أو محذوف هناك) → لا نُنشئه ولا نعيده
            name = (off.get('name') if keep_name and off.get('name') else p.name) or 'بلا اسم'
            payload = {
                'uuid': str(p.uuid),
                'name': str(name)[:300],
                'sku': str(p.sku or '')[:100],
                'buy_price': float(p.buy_price or 0),
                'sell_price': float(p.sell_price or 0),
                'min_stock': int(off.get('min_stock') or 0),
                'updated_at': ts,
                'deleted_at': None,
            }
            if (str(off.get('name') or '').strip() == payload['name'].strip()
                    and str(off.get('sku') or '') == payload['sku']
                    and not _differs(off.get('buy_price'), payload['buy_price'])
                    and not _differs(off.get('sell_price'), payload['sell_price'])):
                continue        # مطابق أصلاً
            if report is not None:
                report.append((p, off, payload))
            if dry_run:
                continue
            PosEvent.objects.create(
                uuid=str(uuid_module.uuid4()), entity='product', entity_uuid=str(p.uuid), op='update',
                payload=payload, device_id='website', user_name=str(user_name or 'الموقع')[:100], created_at=ts)
            sent.append(p.pk)
            p.pos_updated_at = ts
        if sent:
            # حدث أقدم قادم من حاسبة لا يكتب فوق تعديل الموقع (الطابع نص بنفس صيغة الحاسبات)
            Product.objects.filter(pk__in=sent).update(pos_updated_at=ts)
        return len(sent)
    except Exception:
        logger.exception('push_products_to_offline failed')
        return 0
