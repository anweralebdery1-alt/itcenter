# -*- coding: utf-8 -*-
"""البيع المباشر (/pos/) — من الهاتف أو الحاسبة: بيع ووصل، الوصولات، طلبات الموقع، الزبائن، والمشاريع.

لا جداول جديدة للوصولات والمشاريع على السيرفر: الهاتف يكتب أحداثاً بنفس صيغة
برنامج الأوفلاين تماماً (sale · stock_move · project · project_payment) في
PosEvent، فتسحبها الحاسبتان وتطبّقها كأنها من جهاز ثالث. والقراءة كذلك تُبنى
من السجل نفسه — هو مصدر الحقيقة الكامل للنظام.
"""

import json
import uuid as uuid_module
from datetime import date

from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import Http404, HttpResponseForbidden, JsonResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.clickjacking import xframe_options_sameorigin
from django.views.decorators.http import require_GET, require_POST

from .models import MobilePosProfile, Order, PosDevice, PosEvent, Product, SiteSettings
from .pos_sync import OPEN_ORDER_STATUSES, _materialize

LOGIN_URL = '/admin/login/'

# نفس حقول المشروع في البرنامج (db_core.PROJECT_FIELDS)
PROJECT_FIELDS = (
    'name', 'person', 'phone', 'practical_details', 'practical_price',
    'materials_cost', 'theory_details', 'theory_price', 'theory_owner',
    'theory_share_pct', 'note', 'status', 'year', 'archived_at',
    'duration',          # مدة الإنجاز — البرنامج v1.9.1
)
PROJECT_MONEY_FIELDS = ('practical_price', 'materials_cost', 'theory_price', 'theory_share_pct')
PAYMENT_KINDS = ('client', 'theory_payout')


# ---------------------------------------------------------------- أدوات

def _utc_now_iso():
    """نفس طابع البرنامج: 2026-08-10T12:34:56.789Z"""
    return timezone.now().isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def _new_uuid():
    return str(uuid_module.uuid4())


def _clean_phone(phone):
    """نفس توحيد البرنامج: أرقام فقط بصيغة 07XXXXXXXXX."""
    digits = ''.join(ch for ch in str(phone or '') if ch.isdigit())
    if digits.startswith('00964'):
        digits = '0' + digits[5:]
    elif digits.startswith('964'):
        digits = '0' + digits[3:]
    return digits[:15]


def _num(value, default=0.0):
    try:
        return float(str(value).replace(',', '').strip() or default)
    except (TypeError, ValueError):
        return default


def _money(value):
    """نفس صيغة وصل البرنامج: 10,000.00"""
    return f'{_num(value):,.2f}'


def _sale_date(value):
    """تاريخ الوصل بصيغة البرنامج «2026-11-21 15:04». يُقبل من الهاتف (قابل للتعديل
    كما في نافذة الوصل في البرنامج) وإلا فالآن بتوقيت بغداد."""
    from datetime import datetime
    text = str(value or '').strip().replace('T', ' ')[:16]
    try:
        return datetime.strptime(text, '%Y-%m-%d %H:%M').strftime('%Y-%m-%d %H:%M')
    except ValueError:
        return timezone.localtime().strftime('%Y-%m-%d %H:%M')


def _profile(request):
    profile = MobilePosProfile.objects.filter(user=request.user, is_active=True).first()
    return profile


def _profile_required(view):
    """دخول بحساب لوحة الإدارة + حساب بيع مباشر مفعّل."""
    @login_required(login_url=LOGIN_URL)
    def wrapper(request, *args, **kwargs):
        profile = _profile(request)
        if not profile:
            if request.path.startswith('/pos/api/'):
                return JsonResponse({'ok': False, 'error': 'لا يوجد حساب بيع مباشر لهذا المستخدم'},
                                    status=403)
            return HttpResponseForbidden(
                'لا يوجد حساب بيع مباشر لهذا المستخدم. أضفه من لوحة الإدارة ← حسابات البيع المباشر.')
        request.pos_profile = profile
        return view(request, *args, **kwargs)
    wrapper.__name__ = view.__name__
    return wrapper


def _body(request):
    try:
        return json.loads(request.body.decode('utf-8') or '{}')
    except (ValueError, UnicodeDecodeError):
        return {}


def _emit(profile, entity, entity_uuid, op, payload, now):
    """يسجّل حدثاً كأنه من جهاز البرنامج، ويطبّق أثره على المتجر (المخزون)."""
    event = PosEvent.objects.create(
        uuid=_new_uuid(), entity=entity, entity_uuid=entity_uuid, op=op,
        payload=payload, device_id=profile.device_id,
        user_name=profile.pos_username, created_at=now)
    _materialize(event)
    return event


# ---------------------------------------------------------------- بناء الحالة من السجل

def _sales_state():
    """الوصولات كما تراها الحاسبتان: آخر نسخة لكل وصل، مع الحذف."""
    sales = {}
    deleted = set()
    for entity_uuid, op, payload, user_name, device_id in (
            PosEvent.objects.filter(entity='sale').order_by('seq')
            .values_list('entity_uuid', 'op', 'payload', 'user_name', 'device_id')):
        payload = payload or {}
        key = payload.get('uuid') or entity_uuid
        if not key:
            continue
        if op == 'delete':
            deleted.add(key)
            continue
        current = sales.get(key)
        if current and not payload.get('items'):
            current.update({k: v for k, v in payload.items() if k != 'items'})
        else:
            first = ({'_seller': current['_seller'], '_device': current['_device']} if current
                     else {'_seller': user_name or '', '_device': device_id or ''})
            sales[key] = dict(payload, **first)
    return {k: v for k, v in sales.items() if k not in deleted}


def _sale_state(sale_uuid):
    """وصل واحد كما تراه الحاسبتان (آخر نسخة)، أو None إن لم يوجد أو أُلغي."""
    sale = None
    for op, payload, user_name, device_id in (
            PosEvent.objects.filter(entity='sale', entity_uuid=str(sale_uuid)).order_by('seq')
            .values_list('op', 'payload', 'user_name', 'device_id')):
        payload = payload or {}
        if op == 'delete':
            return None
        if sale and not payload.get('items'):
            sale.update({k: v for k, v in payload.items() if k != 'items'})
        else:
            first = ({'_seller': sale['_seller'], '_device': sale['_device']} if sale
                     else {'_seller': user_name or '', '_device': device_id or ''})
            sale = dict(payload, **first)
    if sale is not None:
        sale.setdefault('uuid', str(sale_uuid))
    return sale


def _is_uuid(value):
    try:
        uuid_module.UUID(str(value))
        return True
    except (TypeError, ValueError):
        return False


def _parse_lines(lines):
    """[{u, q, p}] → {product_uuid: {qty, price}} أو رسالة خطأ."""
    wanted = {}
    for line in lines or []:
        product_uuid = str(line.get('u') or '')
        qty = int(_num(line.get('q')))
        price = _num(line.get('p'))
        if not product_uuid or qty <= 0:
            return None, 'كمية غير صحيحة'
        if price < 0:
            return None, 'سعر غير صحيح'
        entry = wanted.setdefault(product_uuid, {'qty': 0, 'price': price})
        entry['qty'] += qty
    if not wanted:
        return None, 'السلة فارغة'
    return wanted, ''


def _receipt_context(request, sale, public=False):
    """بيانات قالب الوصل (للبائع أو صفحة الزبون العامة)."""
    items = []
    for item in sale.get('items') or []:
        price = _num(item.get('price'))
        qty = int(_num(item.get('quantity')))
        items.append({'name': item.get('name') or '', 'qty': qty,
                      'price_s': _money(price), 'total_s': _money(price * qty)})
    total = _num(sale.get('total'))
    discount = _num(sale.get('discount'))
    net = total - discount
    quote = bool(sale.get('is_quote'))
    kind = 'عرض سعر' if quote else 'وصل'
    site = SiteSettings.load()
    phone = str(sale.get('phone') or '')
    link = request.build_absolute_uri(f"/r/{sale.get('uuid')}/")
    lines = [f"{kind} رقم {sale.get('receipt_no')} — مركز آي تي للتطوير والتدريب", str(sale.get('date') or '')]
    lines += [f"• {i['name']} × {i['qty']} = {i['total_s']}" for i in items]
    if discount:
        lines.append(f'الخصم: {_money(discount)} د.ع')
    lines.append(f'الصافي: {_money(net)} د.ع')
    if quote:
        lines.append('هذا عرض سعر وليس وصل بيع — الأسعار والتوفّر قابلة للتغيير.')
    lines.append(f'تفاصيل {kind}: {link}')
    lines.append('شكراً لتعاملكم معنا')
    return {
        'sale': sale, 'items': items, 'total_s': _money(total), 'discount_s': _money(discount),
        'net_s': _money(net), 'quote': quote, 'kind': kind, 'public': public,
        'logo_url': site.logo.url if getattr(site, 'logo', None) else '',
        'wa_phone': ('964' + phone[1:]) if phone.startswith('07') else '',
        'seller': '' if public else _seller_label(sale, _device_names()),
        'wa_text': '\n'.join(lines), 'public_link': link,
    }


def _device_names():
    """اسم مقروء لكل جهاز: الحاسبات من «أجهزة نقاط البيع»، والهواتف من حساباتها."""
    names = dict(PosDevice.objects.values_list('device_id', 'name'))
    names.update({p.device_id: 'البيع المباشر' for p in MobilePosProfile.objects.all()})
    names['website'] = 'الموقع'
    return names


def _seller_label(sale, names):
    """«انور · هاتف انور»: البائع (مستخدم البرنامج) والجهاز الذي صدر منه الوصل."""
    seller = sale.get('_seller') or ''
    device = names.get(sale.get('_device') or '', '')
    return ' · '.join(x for x in (seller, device) if x) or '—'


def _projects_state():
    """المشاريع ودفعاتها: الأحدث (updated_at) يفوز، والحذف منطقي — كالبرنامج."""
    projects, payments = {}, {}
    for entity, op, payload in (PosEvent.objects.filter(entity__in=('project', 'project_payment'))
                                .order_by('seq').values_list('entity', 'op', 'payload')):
        payload = payload or {}
        row_uuid = payload.get('uuid')
        if not row_uuid:
            continue
        if entity == 'project':
            if op == 'delete':
                if row_uuid in projects:
                    projects[row_uuid]['deleted_at'] = payload.get('deleted_at') or 'x'
                continue
            current = projects.get(row_uuid)
            # الأحداث مرتّبة بالتسلسل: عند تساوي الطابع (تعديلان في نفس الجزء من الثانية) يفوز الأحدث
            if current and str(payload.get('updated_at') or '') < str(current.get('updated_at') or ''):
                continue
            projects[row_uuid] = dict(payload)
        else:
            if op == 'delete':
                if row_uuid in payments:
                    payments[row_uuid]['deleted_at'] = payload.get('deleted_at') or 'x'
                continue
            payments.setdefault(row_uuid, dict(payload))
    return projects, payments


def _project_financials(row, paid_client=0.0, paid_theory=0.0):
    """نسخة من db_core.project_financials — مصدر الحساب نفسه."""
    practical_price = _num(row.get('practical_price'))
    materials_cost = _num(row.get('materials_cost'))
    theory_price = _num(row.get('theory_price'))
    share_pct = row.get('theory_share_pct')
    share_pct = 80.0 if share_pct in (None, '') else _num(share_pct, 80.0)
    total_fees = practical_price + theory_price
    theory_owner_share = theory_price * share_pct / 100.0
    our_theory_share = theory_price - theory_owner_share
    return {
        'total_fees': total_fees,
        'practical_profit': practical_price - materials_cost,
        'theory_owner_share': theory_owner_share,
        'our_theory_share': our_theory_share,
        'our_income': practical_price - materials_cost + our_theory_share,
        'client_remaining': total_fees - paid_client,
        'theory_owner_remaining': theory_owner_share - paid_theory,
        'paid_client': paid_client,
        'paid_theory': paid_theory,
    }


# ---------------------------------------------------------------- الصفحات

@_profile_required
def pos_home(request):
    profile = request.pos_profile
    return render(request, 'store/mobile_pos.html', {
        'profile': profile,
        'today': date.today().isoformat(),
        'next_receipt': f'{profile.receipt_prefix}-{profile.last_receipt_no + 1}',
    })


@xframe_options_sameorigin          # صفحة البيع تصنع منه PDF بإطار مخفي من نفس الموقع
@_profile_required
def pos_receipt(request, sale_uuid):
    sale = _sale_state(sale_uuid)
    if not sale:
        raise Http404('الوصل غير موجود')
    return render(request, 'store/mobile_receipt.html', _receipt_context(request, sale))


def public_receipt(request, sale_uuid):
    """صفحة الوصل أو عرض السعر للزبون (رابط واتساب من البرنامج أو الهاتف).
    الرابط uuid لا يُخمَّن، ولا يُعرض فيه هاتف الزبون ولا البائع."""
    sale = _sale_state(sale_uuid)
    if not sale:
        return render(request, 'store/mobile_receipt.html', {'missing': True, 'public': True}, status=404)
    response = render(request, 'store/mobile_receipt.html', _receipt_context(request, sale, public=True))
    response['X-Robots-Tag'] = 'noindex, nofollow'
    return response


# ---------------------------------------------------------------- واجهات البيانات

@require_GET
@_profile_required
def api_products(request):
    """كل منتجات البرنامج — الظاهرة في الموقع والمخفية — عدا المحذوفة.
    v = مؤكَّد يدوياً ببطاقات التدقيق، id = لفتح صفحة تعديله في لوحة الإدارة."""
    from .stock_check import card_verified_ids
    verified = card_verified_ids()
    rows = []
    for p in Product.objects.filter(deleted_at__isnull=True).only(
            'pk', 'uuid', 'name', 'sku', 'sell_price', 'quantity', 'image'):
        rows.append({
            'id': p.pk, 'u': str(p.uuid), 'n': p.name, 's': p.sku or '',
            'p': float(p.sell_price or 0), 'q': int(p.quantity or 0),
            'i': p.image.url if p.image else '', 'v': 1 if p.pk in verified else 0,
        })
    return JsonResponse({'ok': True, 'products': rows})


@require_POST
@_profile_required
def api_sale(request):
    """بيعة كاملة بنفس منطق db_core.record_sale: وصل + عناصره + حركات مخزون."""
    profile = request.pos_profile
    data = _body(request)
    buyer = str(data.get('buyer') or '').strip()[:200]
    phone = _clean_phone(data.get('phone'))
    discount = max(0.0, _num(data.get('discount')))
    sale_date = _sale_date(data.get('date'))
    quote = bool(data.get('quote'))       # عرض سعر: بلا حركات مخزون ولا يُحسب في المبيعات
    wanted, error = _parse_lines(data.get('items'))
    if error:
        return JsonResponse({'ok': False, 'error': error}, status=400)
    order_uuid = str(data.get('order_uuid') or '').strip()
    if order_uuid and quote:
        return JsonResponse({'ok': False, 'error': 'طلب الموقع لا يُصدر كعرض سعر'}, status=400)

    with transaction.atomic():
        profile = MobilePosProfile.objects.select_for_update().get(pk=profile.pk)
        # طلب من الموقع يُجهَّز (كبرنامج الأوفلاين): كمياته خُصمت لحظة الطلب، فنخصم الزيادة فقط
        # ونُرجع ما نقص أو حُذف. المحجوز يُحسب من الطلب نفسه على السيرفر لا من الهاتف.
        order, reserved = None, {}
        if order_uuid:
            order = (Order.objects.select_for_update().filter(uuid=order_uuid).first()
                     if _is_uuid(order_uuid) else None)
            if not order or order.status not in OPEN_ORDER_STATUSES or order.prepared_at:
                return JsonResponse({'ok': False, 'error': 'الطلب غير موجود أو جُهّز/أُلغي مسبقاً'}, status=400)
            for item in order.items.select_related('product'):
                if item.product_id and not order.stock_released:
                    key = str(item.product.uuid)
                    reserved[key] = reserved.get(key, 0) + int(item.quantity or 0)
        products = {str(p.uuid): p for p in Product.objects.select_for_update().filter(
            uuid__in=list(wanted), deleted_at__isnull=True)}
        for product_uuid, entry in wanted.items():
            product = products.get(product_uuid)
            if not product:
                return JsonResponse({'ok': False, 'error': 'منتج غير موجود (ربما حُذف)'}, status=400)
            need = entry['qty'] - reserved.get(product_uuid, 0)
            if not quote and need > 0 and int(product.quantity or 0) < need:
                return JsonResponse({'ok': False, 'error':
                                     f'الكمية المتوفرة للمنتج {product.name} أقل من المطلوب '
                                     f'(المتوفر {int(product.quantity or 0)})'}, status=400)
            if entry['price'] < 0:
                return JsonResponse({'ok': False, 'error': 'سعر غير صحيح'}, status=400)

        profile.last_receipt_no += 1
        profile.save(update_fields=['last_receipt_no'])
        receipt_no = f'{profile.receipt_prefix}-{profile.last_receipt_no}'

        now = _utc_now_iso()
        sale_uuid = _new_uuid()
        total = 0.0
        payload_items = []
        left = dict(reserved)
        for product_uuid, entry in wanted.items():
            product = products[product_uuid]
            total += entry['price'] * entry['qty']
            payload_items.append({
                'uuid': _new_uuid(), 'product_uuid': product_uuid,
                'sku': product.sku or '', 'name': product.name,
                'price': float(entry['price']), 'quantity': int(entry['qty']),
            })
            if quote:
                continue
            delta = left.pop(product_uuid, 0) - int(entry['qty'])
            if delta < 0:
                _move(profile, product_uuid, delta, 'sale', sale_uuid, None, now)
            elif delta > 0:
                _move(profile, product_uuid, delta, 'online_order_cancel', sale_uuid,
                      f'نقص عن طلب الموقع #{order.id}', now)
        for product_uuid, qty in left.items():          # مواد الطلب التي لم يأخذها الزبون
            if qty > 0:
                _move(profile, product_uuid, qty, 'online_order_cancel', sale_uuid,
                      f'حُذف من طلب الموقع #{order.id}', now)

        payload = {
            'uuid': sale_uuid, 'receipt_no': receipt_no, 'buyer': buyer,
            'total': total, 'discount': discount, 'date': sale_date,
            'phone': phone, 'device_id': profile.device_id, 'updated_at': now,
            'items': payload_items,
        }
        if quote:
            payload['is_quote'] = True
        if order:
            payload['online_order_uuid'] = str(order.uuid)
            payload['online_order_id'] = order.id
        _emit(profile, 'sale', sale_uuid, 'insert', payload, now)
        if order:
            # نفس حدث البرنامج: يصبح الطلب «تم التجهيز» بالموقع وتسحبه الحاسبتان
            _emit(profile, 'online_order', str(order.uuid), 'prepare', {
                'order_uuid': str(order.uuid), 'order_id': order.id, 'sale_uuid': sale_uuid,
                'receipt_no': receipt_no, 'prepared_at': now, 'device_id': profile.device_id,
            }, now)

    return JsonResponse({'ok': True, 'uuid': sale_uuid, 'receipt_no': receipt_no})


def _move(profile, product_uuid, delta, reason, sale_uuid, note, now):
    move_uuid = _new_uuid()
    _emit(profile, 'stock_move', move_uuid, 'insert', {
        'uuid': move_uuid, 'product_uuid': product_uuid, 'delta': int(delta),
        'reason': reason, 'ref_type': 'sale', 'ref_uuid': sale_uuid,
        'note': note, 'device_id': profile.device_id, 'created_at': now,
    }, now)


@require_GET
@_profile_required
def api_sale_get(request, sale_uuid):
    """وصل محفوظ لفتحه في سلة تعديل."""
    sale = _sale_state(sale_uuid)
    if not sale:
        return JsonResponse({'ok': False, 'error': 'الوصل غير موجود أو أُلغي'}, status=404)
    lines = {}
    for item in sale.get('items') or []:
        key = str(item.get('product_uuid') or '')
        if not key:
            continue
        line = lines.setdefault(key, {'u': key, 'n': item.get('name') or '', 's': item.get('sku') or '',
                                      'p': _num(item.get('price')), 'q': 0})
        line['q'] += int(_num(item.get('quantity')))
    total = _num(sale.get('total'))
    discount = _num(sale.get('discount'))
    ctx = _receipt_context(request, sale)
    return JsonResponse({'ok': True, 'sale': {
        'uuid': sale.get('uuid'), 'no': sale.get('receipt_no') or '', 'buyer': sale.get('buyer') or '',
        'phone': sale.get('phone') or '', 'discount': discount, 'total': total, 'net': total - discount,
        'date': str(sale.get('date') or '').replace(' ', 'T')[:16], 'date_s': str(sale.get('date') or ''),
        'quote': bool(sale.get('is_quote')), 'lines': list(lines.values()),
        'seller': ctx['seller'], 'edited': bool(sale.get('edited_at')),
        'online': sale.get('online_order_id') or '', 'link': ctx['public_link'],
        'wa_phone': ctx['wa_phone'], 'wa_text': ctx['wa_text'],
    }})


@require_POST
@_profile_required
def api_sale_edit(request):
    """تعديل وصل كامل — نفس منطق db_core.update_sale في البرنامج: حركة مخزون بالفرق فقط،
    وتحويل عرض سعر ↔ بيع، ثم حدث «sale update» بكل العناصر."""
    profile = request.pos_profile
    data = _body(request)
    sale_uuid = str(data.get('uuid') or '')
    wanted, error = _parse_lines(data.get('items'))
    if error:
        return JsonResponse({'ok': False, 'error': error}, status=400)
    buyer = str(data.get('buyer') or '').strip()[:200]
    phone = _clean_phone(data.get('phone'))
    discount = max(0.0, _num(data.get('discount')))
    sale_date = _sale_date(data.get('date'))
    quote = bool(data.get('quote'))

    with transaction.atomic():
        MobilePosProfile.objects.select_for_update().get(pk=profile.pk)   # تسلسل التعديلات
        old = _sale_state(sale_uuid)
        if not old:
            return JsonResponse({'ok': False, 'error': 'الوصل غير موجود أو أُلغي'}, status=404)
        old_quote = bool(old.get('is_quote'))
        old_items = {}
        for item in old.get('items') or []:
            key = str(item.get('product_uuid') or '')
            if key:
                entry = old_items.setdefault(key, {'qty': 0, 'name': item.get('name') or '',
                                                   'sku': item.get('sku') or ''})
                entry['qty'] += int(_num(item.get('quantity')))
        products = {str(p.uuid): p for p in Product.objects.select_for_update().filter(
            uuid__in=list(set(wanted) | set(old_items)))}
        old_qty = {} if old_quote else {k: v['qty'] for k, v in old_items.items()}
        new_qty = {} if quote else {k: v['qty'] for k, v in wanted.items()}
        for key in wanted:
            if key not in products and key not in old_items:
                return JsonResponse({'ok': False, 'error': 'منتج غير موجود (ربما حُذف)'}, status=400)
        for key, qty in new_qty.items():
            increase = qty - old_qty.get(key, 0)
            product = products.get(key)
            available = int(product.quantity or 0) if product else 0
            if increase > 0 and increase > available:
                name = product.name if product else old_items.get(key, {}).get('name', '')
                return JsonResponse({'ok': False, 'error':
                                     f'لا توجد كمية كافية للمنتج {name} (الزيادة {increase} والمتوفر {available})'},
                                    status=400)
        now = _utc_now_iso()
        receipt_no = old.get('receipt_no') or ''
        note = (f'تحويل عرض السعر {receipt_no} إلى بيع' if old_quote and not quote
                else f'تحويل الوصل {receipt_no} إلى عرض سعر' if quote and not old_quote
                else f'تعديل وصل {receipt_no}')
        for key in set(old_qty) | set(new_qty):
            delta = old_qty.get(key, 0) - new_qty.get(key, 0)
            if delta:
                _move(profile, key, delta, 'adjust', sale_uuid, note, now)
        total = 0.0
        payload_items = []
        for key, entry in wanted.items():
            product = products.get(key)
            total += entry['price'] * entry['qty']
            payload_items.append({
                'uuid': _new_uuid(), 'product_uuid': key,
                'sku': (product.sku if product else old_items[key]['sku']) or '',
                'name': product.name if product else old_items[key]['name'],
                'price': float(entry['price']), 'quantity': int(entry['qty']),
            })
        _emit(profile, 'sale', sale_uuid, 'update', {
            'uuid': sale_uuid, 'receipt_no': receipt_no, 'buyer': buyer, 'total': total,
            'discount': discount, 'date': sale_date, 'phone': phone,
            'device_id': old.get('device_id') or old.get('_device') or '', 'updated_at': now,
            'edited_at': now, 'is_quote': quote, 'items': payload_items,
        }, now)
    return JsonResponse({'ok': True, 'uuid': sale_uuid, 'receipt_no': receipt_no})


@require_POST
@_profile_required
def api_sale_void(request):
    """إلغاء وصل (أو حذف عرض سعر) — نفس db_core.void_sale: حركات معاكسة ثم حذف منطقي."""
    profile = request.pos_profile
    sale_uuid = str(_body(request).get('uuid') or '')
    with transaction.atomic():
        MobilePosProfile.objects.select_for_update().get(pk=profile.pk)
        sale = _sale_state(sale_uuid)
        if not sale:
            return JsonResponse({'ok': False, 'error': 'الوصل غير موجود أو أُلغي مسبقاً'}, status=404)
        now = _utc_now_iso()
        if not sale.get('is_quote'):
            for item in sale.get('items') or []:
                key = str(item.get('product_uuid') or '')
                qty = int(_num(item.get('quantity')))
                if key and qty:
                    _move(profile, key, qty, 'sale_void', sale_uuid, 'إلغاء وصل', now)
        _emit(profile, 'sale', sale_uuid, 'delete', {'uuid': sale_uuid, 'deleted_at': now}, now)
    return JsonResponse({'ok': True})


@require_GET
@_profile_required
def api_sales(request):
    """الوصولات (من الحاسبتين والهاتف) — الأحدث أولاً."""
    query = str(request.GET.get('q') or '').strip()
    day = str(request.GET.get('day') or '')
    kind = str(request.GET.get('kind') or '')          # quote = عروض الأسعار فقط · sale = المبيعات فقط
    names = _device_names()
    rows = []
    for sale in _sales_state().values():
        if query:
            haystack = ' '.join([str(sale.get('receipt_no') or ''), str(sale.get('buyer') or ''),
                                 str(sale.get('phone') or '')]
                                + [str(i.get('name') or '') for i in sale.get('items') or []])
            if query.lower() not in haystack.lower():
                continue
        total = _num(sale.get('total'))
        discount = _num(sale.get('discount'))
        rows.append({
            'uuid': sale.get('uuid'), 'no': sale.get('receipt_no') or '',
            'buyer': sale.get('buyer') or '', 'phone': sale.get('phone') or '',
            'date': sale.get('date') or '', 'net': total - discount,
            'count': sum(int(_num(i.get('quantity'))) for i in sale.get('items') or []),
            'online': bool(sale.get('online_order_id')),
            'quote': bool(sale.get('is_quote')),
            'seller': _seller_label(sale, names),
        })
    rows.sort(key=lambda r: r['date'], reverse=True)
    from datetime import timedelta
    now_local = timezone.localtime()
    today = now_local.strftime('%Y-%m-%d')
    # عروض الأسعار ليست مبيعات
    today_total = sum(r['net'] for r in rows if r['date'].startswith(today) and not r['quote'])
    if day in ('today', 'yesterday', 'week', 'month'):
        start = {'today': now_local, 'yesterday': now_local - timedelta(days=1),
                 'week': now_local - timedelta(days=6), 'month': now_local - timedelta(days=29)}[day]
        first = start.strftime('%Y-%m-%d')
        last = first if day == 'yesterday' else today
        rows = [r for r in rows if first <= r['date'][:10] <= last]
    if kind == 'quote':
        rows = [r for r in rows if r['quote']]
    elif kind == 'sale':
        rows = [r for r in rows if not r['quote']]
    sold = [r for r in rows if not r['quote']]
    return JsonResponse({'ok': True, 'sales': rows[:200], 'today_total': today_total,
                         'count': len(rows), 'sum': sum(r['net'] for r in sold), 'sold': len(sold)})


@require_GET
@_profile_required
def api_customers(request):
    """قاعدة الزبائن من الوصولات (كبرنامج الأوفلاين): لكل رقم آخر اسم، عدد المشتريات ومجموعها.
    للإكمال التلقائي بالسلة ولقائمة «الزبائن» (نسخ الأرقام للإعلانات)."""
    people = {}
    for sale in _sales_state().values():
        phone = str(sale.get('phone') or '').strip()
        if not phone:
            continue
        row = people.setdefault(phone, {'phone': phone, 'name': '', 'count': 0, 'spent': 0.0, 'last': ''})
        date_s = str(sale.get('date') or '')
        if sale.get('buyer') and date_s >= row['last']:
            row['name'] = str(sale.get('buyer'))
        if sale.get('is_quote'):
            continue
        row['count'] += 1
        row['spent'] += _num(sale.get('total')) - _num(sale.get('discount'))
        row['last'] = max(row['last'], date_s)
    rows = sorted(people.values(), key=lambda r: (r['count'], r['spent']), reverse=True)
    return JsonResponse({'ok': True, 'customers': rows})


@require_GET
@_profile_required
def api_orders(request):
    """طلبات الموقع التي تنتظر التجهيز — «تجهيز» يفتحها نافذة بيع (كبرنامج الأوفلاين)."""
    orders = (Order.objects.filter(status__in=OPEN_ORDER_STATUSES, prepared_at__isnull=True)
              .prefetch_related('items__product').order_by('created_at')[:100])
    out = []
    for order in orders:
        items = []
        for item in order.items.all():
            product = item.product
            items.append({
                'u': str(product.uuid) if product and not product.deleted_at else '',
                's': (product.sku if product else item.product_sku) or '', 'n': item.product_name,
                'p': float(item.price or 0), 'q': int(item.quantity or 0),
            })
        out.append({
            'id': order.id, 'uuid': str(order.uuid), 'name': order.full_name, 'phone': _clean_phone(order.phone),
            'province': order.province, 'address': order.address_line,
            'payment': order.get_payment_method_display(), 'status': order.get_status_display(),
            'subtotal': float(order.items_subtotal or 0), 'delivery_fee': float(order.delivery_fee or 0),
            'total': float(order.total or 0), 'note': getattr(order, 'notes', '') or '',
            'date': timezone.localtime(order.created_at).strftime('%Y-%m-%d %H:%M'),
            'admin': f'/admin/store/order/{order.id}/change/', 'items': items,
        })
    return JsonResponse({'ok': True, 'orders': out})


@require_GET
@_profile_required
def api_projects(request):
    projects, payments = _projects_state()
    paid = {}
    by_project = {}
    for pay in payments.values():
        if pay.get('deleted_at'):
            continue
        key = pay.get('project_uuid')
        sums = paid.setdefault(key, {'client': 0.0, 'theory_payout': 0.0})
        sums[pay.get('kind') if pay.get('kind') in sums else 'client'] += _num(pay.get('amount'))
        by_project.setdefault(key, []).append({
            'kind': pay.get('kind'), 'amount': _num(pay.get('amount')),
            'date': pay.get('date') or '', 'note': pay.get('note') or ''})
    show_archived = request.GET.get('archived') == '1'
    rows = []
    for project_uuid, project in projects.items():
        if project.get('deleted_at'):
            continue
        if project.get('archived_at') and not show_archived:
            continue
        sums = paid.get(project_uuid, {'client': 0.0, 'theory_payout': 0.0})
        row = {k: project.get(k) for k in PROJECT_FIELDS}
        row['uuid'] = project_uuid
        row['created_at'] = project.get('created_at') or ''
        row['fin'] = _project_financials(project, sums['client'], sums['theory_payout'])
        row['payments'] = sorted(by_project.get(project_uuid, []), key=lambda p: p['date'])
        rows.append(row)
    rows.sort(key=lambda r: r['created_at'], reverse=True)
    return JsonResponse({'ok': True, 'projects': rows})


@require_POST
@_profile_required
def api_project_save(request):
    """إضافة مشروع أو تعديله — حدث كامل بنفس payload البرنامج (_project_payload)."""
    profile = request.pos_profile
    data = _body(request)
    name = str(data.get('name') or '').strip()
    if not name:
        return JsonResponse({'ok': False, 'error': 'اسم المشروع مطلوب'}, status=400)

    values = {}
    for key in PROJECT_FIELDS:
        if key in ('status', 'year', 'archived_at'):
            continue
        if key in PROJECT_MONEY_FIELDS:
            values[key] = _num(data.get(key))
        else:
            values[key] = str(data.get(key) or '').strip()
    if str(data.get('theory_share_pct') or '').strip() == '':
        values['theory_share_pct'] = 80.0
    values['phone'] = _clean_phone(values['phone']) or values['phone']

    now = _utc_now_iso()
    project_uuid = str(data.get('uuid') or '').strip()
    with transaction.atomic():
        if project_uuid:
            projects, _ = _projects_state()
            existing = projects.get(project_uuid)
            if not existing or existing.get('deleted_at'):
                return JsonResponse({'ok': False, 'error': 'المشروع غير موجود'}, status=404)
            payload = dict(existing)
            payload.update(values)
            payload['updated_at'] = now
            op = 'update'
        else:
            project_uuid = _new_uuid()
            payload = dict(values)
            payload.update({'status': 'open', 'year': date.today().year, 'archived_at': None,
                            'uuid': project_uuid, 'device_id': profile.device_id,
                            'created_at': now, 'updated_at': now, 'deleted_at': None})
            op = 'insert'
        _emit(profile, 'project', project_uuid, op, payload, now)
        first_pay = _num(data.get('first_pay'))
        if op == 'insert' and first_pay > 0:
            # دفعة أولى (عربون) مع الإضافة — كما في نموذج البرنامج
            payment_uuid = _new_uuid()
            _emit(profile, 'project_payment', payment_uuid, 'insert', {
                'project_uuid': project_uuid, 'kind': 'client', 'amount': first_pay,
                'date': date.today().isoformat(), 'note': 'دفعة أولى',
                'uuid': payment_uuid, 'device_id': profile.device_id, 'created_at': now,
            }, now)
    return JsonResponse({'ok': True, 'uuid': project_uuid})


@require_POST
@_profile_required
def api_project_payment(request):
    """دفعة زبون أو تسليم لصاحب النظري — بنفس payload البرنامج."""
    profile = request.pos_profile
    data = _body(request)
    project_uuid = str(data.get('project_uuid') or '').strip()
    kind = str(data.get('kind') or 'client')
    amount = _num(data.get('amount'))
    if kind not in PAYMENT_KINDS or amount <= 0:
        return JsonResponse({'ok': False, 'error': 'المبلغ أو النوع غير صحيح'}, status=400)
    projects, _ = _projects_state()
    project = projects.get(project_uuid)
    if not project or project.get('deleted_at'):
        return JsonResponse({'ok': False, 'error': 'المشروع غير موجود'}, status=404)
    pay_date = str(data.get('date') or '').strip()[:10] or date.today().isoformat()
    now = _utc_now_iso()
    payment_uuid = _new_uuid()
    with transaction.atomic():
        _emit(profile, 'project_payment', payment_uuid, 'insert', {
            'project_uuid': project_uuid, 'kind': kind, 'amount': amount,
            'date': pay_date, 'note': str(data.get('note') or '').strip(),
            'uuid': payment_uuid, 'device_id': profile.device_id, 'created_at': now,
        }, now)
    return JsonResponse({'ok': True, 'uuid': payment_uuid})


def pos_manifest(request):
    """تثبيت صفحة البيع على الشاشة الرئيسية كتطبيق مستقل يفتح على /pos/."""
    site = SiteSettings.load()
    icons = []
    if getattr(site, 'logo', None):
        url = request.build_absolute_uri(site.logo.url)
        icons = [{'src': url, 'sizes': s, 'type': 'image/png', 'purpose': 'any'}
                 for s in ('192x192', '512x512')]
    return JsonResponse({
        'name': 'البيع المباشر — مركز آي تي', 'short_name': 'بيع مباشر',
        'start_url': '/pos/', 'scope': '/pos/', 'display': 'standalone',
        'orientation': 'portrait', 'background_color': '#ffffff',
        'theme_color': '#0B4EA2', 'lang': 'ar', 'dir': 'rtl', 'icons': icons,
    }, content_type='application/manifest+json')
