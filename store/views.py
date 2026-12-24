import logging
import random
import re
import secrets
from django.conf import settings
from django.contrib.auth.models import User
from django.http import Http404, HttpResponse, JsonResponse
from django.utils import timezone


def _normalize_iraqi_phone(phone):
    """يحوّل الرقم لصيغة otpiq: 964 + الرقم بلا صفر بادئ. مثال 07815453320 -> 9647815453320"""
    digits = re.sub(r'\D', '', phone or '')
    if digits.startswith('00964'):
        digits = digits[5:]
    elif digits.startswith('964'):
        digits = digits[3:]
    if digits.startswith('0'):
        digits = digits[1:]
    return '964' + digits


def _send_otp_sms(phone, code):
    """يرسل رمز التحقق عبر otpiq. يُرجع (نجاح:bool، تفصيل:str)."""
    if not getattr(settings, 'OTPIQ_API_KEY', ''):
        return False, 'لا يوجد OTPIQ_API_KEY'
    try:
        import requests
        payload = {
            'phoneNumber': _normalize_iraqi_phone(phone),
            'smsType': 'verification',
            'verificationCode': str(code),
            'provider': getattr(settings, 'OTPIQ_PROVIDER', 'sms'),
        }
        sender_id = getattr(settings, 'OTPIQ_SENDER_ID', '')
        if sender_id:
            payload['senderId'] = sender_id
        resp = requests.post(
            getattr(settings, 'OTPIQ_API_URL', 'https://api.otpiq.com/api/sms'),
            headers={
                'Authorization': 'Bearer ' + settings.OTPIQ_API_KEY,
                'Content-Type': 'application/json',
            },
            json=payload,
            timeout=getattr(settings, 'OTPIQ_TIMEOUT', 15),
        )
        if 200 <= resp.status_code < 300:
            return True, ''
        detail = f'otpiq {resp.status_code}: {resp.text[:400]}'
        print(detail)
        return False, detail
    except Exception as e:
        detail = f'otpiq خطأ اتصال: {e}'
        print(detail)
        return False, detail


def _valid_iraqi_phone(phone):
    """رقم موبايل عراقي صحيح: بعد المفتاح 964 يكون 10 أرقام تبدأ بـ7."""
    d = re.sub(r'\D', '', phone or '')
    if d.startswith('00964'):
        d = d[5:]
    elif d.startswith('964'):
        d = d[3:]
    if d.startswith('0'):
        d = d[1:]
    return len(d) == 10 and d[0] == '7'


def _phone_display(norm):
    """9647815453320 -> 07815453320 للعرض."""
    d = re.sub(r'\D', '', norm or '')
    if d.startswith('964'):
        d = d[3:]
    return '0' + d if d else ''


OTP_SEND_WAIT = 4        # ثوانٍ ننتظر فيها نتيجة الإرسال، ثم نفتح صفحة الرمز والرسالة تكمل في الخلفية


def _send_otp_bounded(phone, code):
    """مزوّد الرسائل يتأخر أحياناً ~15 ثانية فيظن الزبون أن الزر لم يعمل ويضغط ثانية.
    ننتظر OTP_SEND_WAIT فقط: إن لم تصل النتيجة نعدّها «قيد الإرسال»، وإن فشلت لاحقاً
    يُبطَل الرمز في الخلفية (كما لو فشلت فوراً) فيطلب الزبون إعادة الإرسال."""
    import threading
    lock = threading.Lock()
    state = {'result': None, 'late': False}

    def run():
        result = _send_otp_sms(phone, code)
        with lock:
            state['result'] = result
            late = state['late']
        if late and not result[0] and not settings.SHOW_OTP:
            from django.db import connection
            try:
                PhoneOTP.objects.filter(phone=phone, code=code, is_used=False).update(is_used=True)
            finally:
                connection.close()

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(OTP_SEND_WAIT)
    with lock:
        if state['result'] is None:
            state['late'] = True
            return True, ''
        return state['result']


def _resume_recent_otp(request, phone, next_target, payment_method=None):
    """ضغطة ثانية خلال مهلة الإرسال: الرمز السابق ما زال صالحاً، فنفتح صفحة إدخاله
    بدل رسالة «انتظر» ودون إرسال رسالة جديدة. لا خطر: الصفحة تطلب الرمز الذي وصل لصاحب الرقم."""
    last = PhoneOTP.objects.filter(phone=phone, is_used=False).order_by('-created_at').first()
    if not last or not last.is_valid():
        return False
    request.session['otp_phone'] = phone
    request.session['otp_next'] = next_target
    if payment_method is not None:
        request.session['otp_payment'] = payment_method
    request.session.setdefault('otp_sms_sent', True)
    request.session.setdefault('dev_otp_code', '')
    return True


def _start_otp(request, phone, next_target, payment_method=None):
    """ينشئ رمزاً ويرسله ويضبط جلسة OTP. phone بصيغة 964..."""
    code = f"{secrets.randbelow(900000) + 100000:06d}"
    PhoneOTP.objects.filter(phone=phone, is_used=False).update(is_used=True)
    PhoneOTP.objects.create(phone=phone, code=code)
    request.session['otp_phone'] = phone
    request.session['otp_next'] = next_target
    if payment_method is not None:
        request.session['otp_payment'] = payment_method
    sms_sent, detail = _send_otp_bounded(phone, code)
    request.session['dev_otp_code'] = code if (settings.SHOW_OTP and not sms_sent) else ''
    request.session['otp_sms_sent'] = sms_sent
    request.session['otp_error'] = '' if sms_sent else detail
    if not sms_sent and not settings.SHOW_OTP:
        PhoneOTP.objects.filter(phone=phone, code=code, is_used=False).update(is_used=True)
    return sms_sent


def _login_customer(request, phone):
    """يحفظ تسجيل دخول الزبون لمدة شهر (لا يحتاج OTP عند كل زيارة)."""
    request.session['customer_phone'] = phone
    request.session.set_expiry(60 * 60 * 24 * 30)  # 30 يوماً


OTP_COOLDOWN = 60        # ثانية بين كل إرسال وآخر
OTP_MAX_PER_HOUR = 3     # أقصى عدد رسائل في الساعة


def _otp_wait_seconds(phone):
    """الثواني الواجب انتظارها قبل السماح بإرسال جديد (0 = مسموح الآن)."""
    now = timezone.now()
    last = PhoneOTP.objects.filter(phone=phone).order_by('-created_at').first()
    cooldown = 0
    if last:
        elapsed = (now - last.created_at).total_seconds()
        if elapsed < OTP_COOLDOWN:
            cooldown = int(OTP_COOLDOWN - elapsed) + 1
    hourly = 0
    hour_qs = PhoneOTP.objects.filter(phone=phone, created_at__gte=now - timezone.timedelta(hours=1))
    if hour_qs.count() >= OTP_MAX_PER_HOUR:
        oldest = hour_qs.order_by('created_at').first()
        if oldest:
            hourly = int(3600 - (now - oldest.created_at).total_seconds()) + 1
    return max(0, cooldown, hourly)
from django.db.models import Avg, Count, F, Q, Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_POST
from .models import (
    Category,
    Course,
    CourseRegistration,
    CourseReview,
    Customer,
    EducationalVideo,
    GraduationProject,
    Order,
    OrderItem,
    PhoneOTP,
    Product,
    ProjectHelpRequest,
    PushSubscription,
    Review,
    SiteSection,
    SiteSettings,
    TeamMember,
)


logger = logging.getLogger(__name__)

from .iraq_areas import AREAS, OTHER_AREA, PROVINCES  # noqa: E402  (المحافظات ومناطقها)


def _settings():
    return SiteSettings.load()


def _cart(request):
    return request.session.setdefault('cart', {})


def _cart_count(request):
    cart = request.session.get('cart', {})
    if not cart:
        return 0
    # نتجاهل (وننظّف) أي عنصر لمنتج لم يعد موجوداً حتى لا يعلق العدّاد
    try:
        valid_ids = set(Product.objects.storefront().filter(id__in=[int(pid) for pid in cart]).values_list('id', flat=True))
    except (TypeError, ValueError):
        valid_ids = set()
    removed = False
    for pid in list(cart.keys()):
        try:
            exists = int(pid) in valid_ids
        except (TypeError, ValueError):
            exists = False
        if not exists:
            del cart[pid]
            removed = True
    if removed:
        request.session['cart'] = cart
        request.session.modified = True
    return sum(int(item.get('qty', 0)) for item in cart.values())


def _cart_items(request):
    cart = request.session.get('cart', {})
    product_ids = []
    for pid in cart.keys():
        try:
            product_ids.append(int(pid))
        except (TypeError, ValueError):
            continue
    products = Product.objects.storefront().filter(id__in=product_ids)
    products_by_id = {str(p.id): p for p in products}
    items = []
    total = 0
    for pid, data in cart.items():
        product = products_by_id.get(pid)
        if not product:
            continue
        qty = max(1, int(data.get('qty', 1)))
        line_total = float(product.sell_price or 0) * qty
        total += line_total
        items.append({'product': product, 'qty': qty, 'line_total': line_total})
    return items, total


def _delivery_fee(items=None, province=None):
    """أجور التوصيل حسب المحافظة (الخاصة في الإعدادات وإلا العامة). سلة فارغة = 0."""
    if items is not None and not items:
        return 0
    try:
        return _settings().delivery_fee_for(province)
    except (TypeError, ValueError):
        return 0


def _totals_context(items, subtotal, province=None):
    s = _settings()
    fee = _delivery_fee(items, province)
    return {'total': subtotal, 'subtotal': subtotal, 'delivery_fee': fee,
            'grand_total': subtotal + fee, 'fee_province': province or '',
            'fee_note': f'إلى {province}' if province else _fee_note(s),
            'fee_map': {'default': s.delivery_fee_for(), **s.province_fees()}}


def _fee_note(s):
    """«النجف 4,000 · باقي المحافظات 6,000» قبل أن يختار الزبون محافظته."""
    special = s.province_fees()
    if not special:
        return 'لكل المحافظات'
    parts = [f'{name} {int(fee):,}' for name, fee in special.items()]
    return ' · '.join(parts + [f'باقي المحافظات {int(s.delivery_fee_for()):,}'])


def _customer_province(request):
    phone = request.session.get('customer_phone')
    if not phone:
        return None
    return Customer.objects.filter(phone=phone).values_list('province', flat=True).first() or None


def _address_from_post(request, customer=None):
    """حقول العنوان من الاستمارة: المحافظة إجبارية، المنطقة والنقطة الدالة اختياريتان."""
    def val(name, default=''):
        v = request.POST.get(name)
        return (v if v is not None else default or '').strip()
    province = val('province', getattr(customer, 'province', ''))
    district = val('district', getattr(customer, 'district', ''))[:100]
    if district == OTHER_AREA:
        district = ''
    return {
        'province': province if province in PROVINCES else '',
        'district': district,
        'address': val('address', getattr(customer, 'address', '')),
        'landmark': val('landmark', getattr(customer, 'landmark', ''))[:200],
    }


def _address_context():
    return {'provinces': PROVINCES, 'areas': AREAS, 'other_area': OTHER_AREA}


def category_tree():
    """شجرة التصنيفات المفعّلة كاملةً بأي عمق — مصدر واحد لكل قوائم الموقع.

    استعلام واحد ثم بناء الشجرة في الذاكرة، فلا فرق في الكلفة بين مستويين
    وخمسة. كل عقدة تحمل `subs` (أبناؤها) و`flat_subs` (كل ما تحتها مسطّحاً
    مع عمقه) لتستعملها القوائم المنسدلة.
    """
    nodes = list(Category.objects.filter(is_active=True).order_by('order', 'name'))
    by_parent = {}
    for node in nodes:
        by_parent.setdefault(node.parent_id, []).append(node)

    def build(parent_id, depth):
        branch = []
        for node in by_parent.get(parent_id, []):
            node.depth = depth
            node.subs = build(node.pk, depth + 1)
            node.flat_subs = []
            for child in node.subs:
                node.flat_subs.append(child)
                node.flat_subs.extend(child.flat_subs)
            branch.append(node)
        return branch

    return build(None, 0)


def _base_context(request):
    return {
        'settings': _settings(),
        'cart_count': _cart_count(request),
        # التصنيفات: الجذور ومعها أبناؤها مهما تعمّقت — تُستعمل في قائمة
        # الثلاث خطوط وفي شريط تصفية المنتجات معاً
        'categories': category_tree(),
        'sections': SiteSection.objects.filter(is_active=True),
        # الدردشة: إن كان للزائر محادثة نستطلع الردود بهدوء ونُظهر شارة على الزر
        'chat_has_thread': bool(request.session.get('chat_thread_id')),
        'pilot_chat_enabled': settings.PILOT_CHAT_ENABLED,
    }


PER_OPTIONS = [20, 50, 100]


def _smart_ordered_products(qs, per):
    """المميّزة أولاً (حسب الأولوية)، ثم البقية: 80% حسب الشعبية (مبيعات + مشاهدات) و20% عشوائي."""
    items = list(qs.annotate(sold=Sum('orderitem__quantity')))
    featured = sorted(
        (p for p in items if p.is_featured),
        key=lambda p: (-p.featured_priority, -(p.created_at.timestamp() if p.created_at else 0)),
    )
    rest = [p for p in items if not p.is_featured]
    max_pop = max(((p.sold or 0) + p.views_count for p in rest), default=0) or 1
    rest.sort(key=lambda p: -(0.8 * (((p.sold or 0) + p.views_count) / max_pop) + 0.2 * random.random()))
    return (featured + rest)[:per]


def home(request):
    try:
        per = int(request.GET.get('per', 20))
    except (TypeError, ValueError):
        per = 20
    if per not in PER_OPTIONS:
        per = 20
    search = request.GET.get('search', '').strip()
    category_id = request.GET.get('category', '').strip()
    sort = request.GET.get('sort', 'featured')
    products_qs = Product.objects.storefront().select_related('category')

    if category_id:
        # اختيار تصنيف يعرض منتجاته ومنتجات كل ما تحته مهما تعمّقت الفروع
        selected_cat = Category.objects.filter(id=category_id).first()
        if selected_cat:
            products_qs = products_qs.filter(category_id__in=selected_cat.descendant_ids())
        else:
            products_qs = products_qs.filter(category_id=category_id)

    ranked = None
    if search:
        from .local_search import rank
        rank_qs = products_qs.filter(is_offer=True) if sort == 'offers' else products_qs
        ranked = rank(search, rank_qs, per, sort)
        products_qs = products_qs.filter(Q(name__icontains=search) | Q(sku__icontains=search) | Q(description__icontains=search))

    related_products = False
    if ranked is not None:
        products, related_products = ranked
    elif sort == 'price_low':
        products = list(products_qs.order_by('sell_price')[:per])
    elif sort == 'price_high':
        products = list(products_qs.order_by('-sell_price')[:per])
    elif sort == 'best':
        products = list(products_qs.annotate(sold=Sum('orderitem__quantity')).order_by('-sold', '-created_at')[:per])
    elif sort == 'popular':
        products = list(products_qs.annotate(order_count=Count('orderitem')).order_by('-order_count', '-created_at')[:per])
    elif sort == 'offers':
        products = list(products_qs.filter(is_offer=True).order_by('-updated_at')[:per])
    elif sort == 'newest':
        products = list(products_qs.order_by('-created_at')[:per])
    else:
        # الافتراضي: ترتيب ذكي (مميّزة + 80% شعبية + 20% عشوائي)
        products = _smart_ordered_products(products_qs, per)

    # نتائج البحث تشمل الفيديوهات والدورات أيضاً (لا المنتجات فقط)
    search_videos = []
    search_courses = []
    if search:
        search_videos = list(EducationalVideo.objects.filter(is_active=True).filter(
            Q(title__icontains=search) | Q(description__icontains=search) | Q(components__icontains=search)
        ).order_by('-created_at')[:12])
        search_courses = list(Course.objects.filter(is_active=True).filter(
            Q(title__icontains=search) | Q(description__icontains=search) | Q(trainer__icontains=search)
        ).order_by('-created_at')[:8])

    context = _base_context(request)
    context.update({
        'products': products,
        'related_products': related_products,
        'search_videos': search_videos,
        'search_courses': search_courses,
        'per': per,
        'per_options': PER_OPTIONS,
        # بطاقات العرض في الرئيسية (صور مصغرة)
        'best': list(Product.objects.storefront().annotate(sold=Sum('orderitem__quantity')).order_by('-sold', '-created_at')[:4]),
        'popular': list(Product.objects.storefront().annotate(order_count=Count('orderitem')).order_by('-order_count', '-created_at')[:4]),
        'offers': list(Product.objects.storefront().filter(is_offer=True).order_by('-updated_at')[:4]),
        'newest': list(Product.objects.storefront().order_by('-created_at')[:4]),
        # الدورات والفيديوهات لعرضها في الرئيسية (بطاقات عرض + الدورات كمنتجات)
        'home_courses': list(Course.objects.filter(is_active=True).order_by('-created_at')[:8]),
        'home_videos': list(EducationalVideo.objects.filter(is_active=True).order_by('project_number')[:4]),
        'grad_projects': list(GraduationProject.objects.filter(is_active=True)[:8]),
        'visited_products': _visited_products(request),
        'search': search,
        'selected_category': category_id,
        'sort': sort,
    })
    return render(request, 'store/home.html', context)


def _can_preview_hidden(request):
    """معاينة منتج مخفي: للمدير المسجّل، أو لصاحب رابط تدقيق فعّال (?chk=الرمز)."""
    if request.user.is_authenticated and request.user.is_staff:
        return True
    token = (request.GET.get('chk') or '').strip()
    if token:
        from .models import StockCheckLink
        return StockCheckLink.objects.filter(token=token, is_active=True).exists()
    return False


def product_detail(request, pk):
    preview = False
    product = Product.objects.storefront().prefetch_related('gallery_images').filter(pk=pk).first()
    if product is None and _can_preview_hidden(request):
        product = get_object_or_404(
            Product.objects.filter(deleted_at__isnull=True).prefetch_related('gallery_images'), pk=pk)
        preview = True
    if product is None:
        raise Http404
    if not preview:
        _remember_product(request, product.id)
        Product.objects.filter(pk=product.pk).update(views_count=F('views_count') + 1)
    if product.category:
        # المشابه: إخوته في التصنيف نفسه، ثم أبناء عمومته تحت الأب إن قلّوا
        family = [product.category_id]
        if product.category.parent_id:
            family = product.category.parent.descendant_ids()
        similar = Product.objects.storefront().filter(
            category_id__in=family).exclude(pk=product.pk)[:6]
    else:
        similar = Product.objects.storefront().exclude(pk=product.pk).order_by('-created_at')[:6]
    reviews = product.reviews.filter(is_approved=True)
    stats = reviews.aggregate(avg=Avg('rating'), count=Count('id'))
    phone = request.session.get('customer_phone')
    has_purchased = _customer_has_purchased(phone, product)
    already_reviewed = bool(phone) and product.reviews.filter(phone=phone).exists()
    customer_name = ''
    if phone:
        cust = Customer.objects.filter(phone=phone).first()
        customer_name = cust.full_name if cust else ''
    context = _base_context(request)
    context.update({
        'product': product,
        'gallery_images': list(product.gallery_images.all()),
        'similar': similar,
        'visited_products': _visited_products(request, exclude_id=product.id),
        'reviews': reviews,
        'review_avg': round(stats['avg'] or 0, 1),
        'review_avg_int': int(round(stats['avg'] or 0)),
        'review_count': stats['count'],
        'review_ok': request.GET.get('review') == 'ok',
        'is_logged_in': bool(phone),
        'can_review': has_purchased and not already_reviewed,
        'has_purchased': has_purchased,
        'already_reviewed': already_reviewed,
        'customer_name': customer_name,
        'preview_hidden': preview,
    })
    response = render(request, 'store/product_detail.html', context)
    if preview:
        response['X-Robots-Tag'] = 'noindex, nofollow'
    return response


def _customer_has_purchased(phone, product):
    """هل اشترى صاحب هذا الرقم هذا المنتج فعلاً (طلب غير ملغى)؟"""
    if not phone:
        return False
    return OrderItem.objects.filter(
        order__phone=phone, product=product,
    ).exclude(order__status='cancelled').exists()


@require_POST
def submit_review(request, pk):
    product = get_object_or_404(Product, pk=pk)
    phone = request.session.get('customer_phone')
    # التقييم من حق من أكمل الشراء فقط
    if not _customer_has_purchased(phone, product):
        return redirect(product.get_absolute_url() + '?review=denied#reviews')
    if product.reviews.filter(phone=phone).exists():
        return redirect(product.get_absolute_url() + '?review=dup#reviews')
    name = (request.POST.get('name') or '').strip()[:120]
    comment = (request.POST.get('comment') or '').strip()[:2000]
    try:
        rating = int(request.POST.get('rating', 5))
    except (TypeError, ValueError):
        rating = 5
    rating = max(1, min(5, rating))
    if not name:
        cust = Customer.objects.filter(phone=phone).first()
        name = (cust.full_name if cust else '') or 'زبون'
    Review.objects.create(product=product, name=name, phone=phone, rating=rating, comment=comment)
    return redirect(product.get_absolute_url() + '?review=ok#reviews')


def _remember_product(request, product_id):
    visited = request.session.get('visited_products', [])
    product_id = int(product_id)
    visited = [pid for pid in visited if pid != product_id]
    visited.insert(0, product_id)
    request.session['visited_products'] = visited[:12]
    request.session.modified = True


def _visited_products(request, exclude_id=None):
    ids = request.session.get('visited_products', [])
    if exclude_id:
        ids = [pid for pid in ids if int(pid) != int(exclude_id)]
    products = Product.objects.storefront().filter(id__in=ids)
    by_id = {p.id: p for p in products}
    return [by_id[pid] for pid in ids if pid in by_id][:8]


def courses(request):
    context = _base_context(request)
    context.update({'courses': Course.objects.filter(is_active=True).order_by('-created_at')})
    return render(request, 'store/courses.html', context)


def _customer_registered_confirmed(phone, course):
    """هل سجّل صاحب هذا الرقم في الدورة وثُبّت تسجيله؟"""
    if not phone:
        return False
    return course.registrations.filter(phone=phone, status='confirmed').exists()


def course_detail(request, pk):
    course = get_object_or_404(Course, pk=pk, is_active=True)
    reviews = course.reviews.filter(is_approved=True)
    stats = reviews.aggregate(avg=Avg('rating'), count=Count('id'))
    phone = request.session.get('customer_phone')
    registration = course.registrations.filter(phone=phone).first() if phone else None
    is_confirmed = bool(registration and registration.status == 'confirmed')
    already_reviewed = bool(phone) and course.reviews.filter(phone=phone).exists()
    customer_name = ''
    if phone:
        cust = Customer.objects.filter(phone=phone).first()
        customer_name = cust.full_name if cust else ''
    context = _base_context(request)
    context.update({
        'course': course,
        'lectures': list(course.lectures.all()),
        'media': list(course.media.all()),
        'reviews': reviews,
        'review_avg': round(stats['avg'] or 0, 1),
        'review_avg_int': int(round(stats['avg'] or 0)),
        'review_count': stats['count'],
        'is_logged_in': bool(phone),
        'customer_name': customer_name,
        'registration_status': registration.status if registration else '',
        'is_confirmed': is_confirmed,
        'can_review': is_confirmed and not already_reviewed,
        'already_reviewed': already_reviewed,
        'review_ok': request.GET.get('review') == 'ok',
        'reg_ok': request.GET.get('reg') == 'ok',
        'more_courses': Course.objects.filter(is_active=True).exclude(pk=course.pk).order_by('-created_at')[:6],
    })
    return render(request, 'store/course_detail.html', context)


@require_POST
def register_course(request, pk):
    course = get_object_or_404(Course, pk=pk, is_active=True)
    full_name = (request.POST.get('full_name') or '').strip()[:120]
    phone = (request.POST.get('phone') or request.session.get('customer_phone') or '').strip()[:50]
    if not (full_name and phone):
        return redirect(course.get_absolute_url() + '?reg=err#register')
    reg = course.registrations.filter(phone=phone).first()
    if reg is None:
        CourseRegistration.objects.create(course=course, full_name=full_name, phone=phone)
    elif reg.status == 'cancelled':
        reg.status = 'pending'
        reg.full_name = full_name
        reg.save(update_fields=['status', 'full_name'])
    return redirect(course.get_absolute_url() + '?reg=ok#register')


@require_POST
def submit_course_review(request, pk):
    course = get_object_or_404(Course, pk=pk)
    phone = request.session.get('customer_phone')
    # التقييم من حق من ثبت تسجيله في الدورة فقط
    if not _customer_registered_confirmed(phone, course):
        return redirect(course.get_absolute_url() + '?review=denied#reviews')
    if course.reviews.filter(phone=phone).exists():
        return redirect(course.get_absolute_url() + '?review=dup#reviews')
    name = (request.POST.get('name') or '').strip()[:120]
    comment = (request.POST.get('comment') or '').strip()[:2000]
    try:
        rating = int(request.POST.get('rating', 5))
    except (TypeError, ValueError):
        rating = 5
    rating = max(1, min(5, rating))
    if not name:
        cust = Customer.objects.filter(phone=phone).first()
        name = (cust.full_name if cust else '') or 'زبون'
    CourseReview.objects.create(course=course, name=name, phone=phone, rating=rating, comment=comment)
    return redirect(course.get_absolute_url() + '?review=ok#reviews')


def videos(request):
    context = _base_context(request)
    context.update({'videos': EducationalVideo.objects.filter(is_active=True).order_by('project_number')})
    return render(request, 'store/videos.html', context)


def video_detail(request, pk):
    video = get_object_or_404(EducationalVideo, pk=pk, is_active=True)
    context = _base_context(request)
    context.update({
        'video': video,
        'linked_components': _linked_components(video.components_list),
        'more_videos': EducationalVideo.objects.filter(is_active=True).exclude(pk=video.pk).order_by('project_number')[:6],
    })
    return render(request, 'store/video_detail.html', context)


_AR_STOP = {'مع', 'الى', 'على', 'عبر', 'من', 'في', 'او', 'كل', 'ثم', 'اسلاك', 'توصيل'}


def _normalize_ar(text):
    """يوحّد النص العربي: يزيل التشكيل والهمزات ويوحّد الألف والتاء المربوطة والألف المقصورة."""
    text = (text or '').lower()
    text = re.sub(r'[ً-ْٰـ]', '', text)  # تشكيل + تطويل
    for a, b in (('أ', 'ا'), ('إ', 'ا'), ('آ', 'ا'), ('ؤ', 'و'), ('ئ', 'ي'), ('ء', ''), ('ة', 'ه'), ('ى', 'ي')):
        text = text.replace(a, b)
    return text


def _match_tokens(text):
    toks = re.findall(r'[a-z0-9ء-ي]+', _normalize_ar(text))
    return {t for t in toks if len(t) >= 3 and t not in _AR_STOP}


def _linked_components(components_list):
    """يربط كل مكوّن بأقرب منتج مطابق في المتجر (بأكثر الكلمات المشتركة) إن وُجد."""
    from django.urls import reverse
    products = [(p['id'], _match_tokens(p['name'])) for p in Product.objects.storefront().values('id', 'name')]
    result = []
    for line in components_list:
        line_tokens = _match_tokens(line)
        best_id, best_score = None, 0
        for pid, ptoks in products:
            score = len(line_tokens & ptoks)
            if score > best_score:
                best_score, best_id = score, pid
        result.append({
            'text': line,
            'url': reverse('product_detail', args=[best_id]) if best_id else None,
        })
    return result


def about(request):
    context = _base_context(request)
    context.update({'team': TeamMember.objects.filter(is_active=True)})
    return render(request, 'store/about.html', context)


def graduation_projects(request):
    """صفحة مساعدة مشاريع التخرّج: معرض مشاريع منجزة مصنّف + فورمة طلب مساعدة."""
    submitted = False
    form_error = ''
    form = {'full_name': '', 'phone': '', 'specialization': '', 'study_type': 'bachelor', 'details': ''}
    if request.method == 'POST':
        form = {
            'full_name': (request.POST.get('full_name') or '').strip(),
            'phone': (request.POST.get('phone') or '').strip(),
            'specialization': (request.POST.get('specialization') or '').strip(),
            'study_type': (request.POST.get('study_type') or 'bachelor').strip(),
            'details': (request.POST.get('details') or '').strip(),
        }
        valid_types = dict(ProjectHelpRequest.STUDY_CHOICES)
        if not (form['full_name'] and form['phone'] and form['specialization'] and form['details']):
            form_error = 'يرجى تعبئة جميع الحقول المطلوبة.'
        elif form['study_type'] not in valid_types:
            form_error = 'نوع الدراسة غير صحيح.'
        else:
            ProjectHelpRequest.objects.create(**form)
            submitted = True
            form = {'full_name': '', 'phone': '', 'specialization': '', 'study_type': 'bachelor', 'details': ''}

    active = list(GraduationProject.objects.filter(is_active=True))
    groups = []
    for key, label in GraduationProject.CATEGORY_CHOICES:
        items = [p for p in active if p.category == key]
        if items:
            groups.append({'key': key, 'label': label, 'items': items})

    context = _base_context(request)
    context.update({
        'project_groups': groups,
        'projects_count': len(active),
        'study_choices': ProjectHelpRequest.STUDY_CHOICES,
        'submitted': submitted,
        'form_error': form_error,
        'form': form,
    })
    return render(request, 'store/graduation_projects.html', context)


# أدوات تحليل المنافسين ومراقبة الأسعار — لا تجلب زبوناً. محركات البحث ومساعدات الذكاء الاصطناعي
# (Google وBing وChatGPT وClaude وPerplexity وغيرها) مرحّب بها كلها ولا تُذكر هنا عمداً.
COMPETITOR_BOTS = (
    'AhrefsBot', 'AhrefsSiteAudit', 'SemrushBot', 'SiteAuditBot', 'MJ12bot', 'DotBot', 'rogerbot',
    'DataForSeoBot', 'BLEXBot', 'serpstatbot', 'Barkrowler', 'SEOkicks', 'MegaIndex', 'linkdexbot',
    'spbot', 'Screaming Frog SEO Spider', 'Prisync', 'Price2Spy', 'Pricefy', 'PriceSpider', 'Competera',
    'Minderest', 'HTTrack',
)


def robots_txt(request):
    from django.http import HttpResponse
    base = f'https://{request.get_host()}'
    lines = [
        '# محركات البحث ومساعدات الذكاء الاصطناعي مرحّب بها',
        'User-agent: *',
        'Allow: /',
        'Disallow: /admin/',
        'Disallow: /account/',
        'Disallow: /cart/',
        'Disallow: /checkout/',
        'Disallow: /api/',
        'Disallow: /r/',
        'Disallow: /pos/',
        'Disallow: /invoice/',
        '',
        '# أدوات تحليل المنافسين ومراقبة الأسعار',
        *[f'User-agent: {bot}' for bot in COMPETITOR_BOTS],
        'Disallow: /',
        '',
        f'Sitemap: {base}/sitemap.xml',
        f'# دليل الموقع للمساعدات الذكية: {base}/llms.txt',
    ]
    return HttpResponse('\n'.join(lines) + '\n', content_type='text/plain')


def llms_txt(request):
    """دليل الموقع لمساعدات الذكاء الاصطناعي (معيار llms.txt): من نحن، كيف يُبحث عن منتج، والأقسام.
    بلا أسعار عمداً — المساعد يقرأ السعر المحدّث من صفحة المنتج، ولا نسهّل سحب قائمة الأسعار كاملة."""
    from django.http import HttpResponse
    site = SiteSettings.load() if hasattr(SiteSettings, 'load') else SiteSettings.objects.first()
    base = f'https://{request.get_host()}'
    name = getattr(site, 'site_name', '') or 'مركز آي تي للتطوير والتدريب'
    lines = [f'# {name} — IT Center ({request.get_host()})', '',
             '> متجر إلكترونيات في النجف، العراق: أردوينو وESP32 وراسبيري باي وحساسات ومحركات وقطع روبوت '
             'ومكونات إلكترونية، مع دورات تدريبية وفيديوهات مشاريع تعليمية، ومساعدة في مشاريع التخرج، '
             'ومنصة إنترنت أشياء لربط الأجهزة. Electronics store in Najaf, Iraq (Arduino, ESP32, sensors, '
             'robotics parts), training courses, project videos, graduation-project help and an IoT platform.', '']
    info = []
    if getattr(site, 'address', ''):
        info.append(f'- العنوان: {site.address} (العراق)')
    phones = [f'{getattr(site, "phone_label", "") or "د. أنور"} {site.phone}' if getattr(site, 'phone', '') else '',
              f'{getattr(site, "phone2_label", "") or "د. مهند"} {site.phone2}' if getattr(site, 'phone2', '') else '']
    phones = [p for p in phones if p]
    if phones:
        info.append('- الهاتف وواتساب: ' + '، '.join(phones))
    try:
        info.append(f'- التوصيل داخل العراق: {site.delivery_fee_text()}')
    except Exception:
        pass
    info += ['- العملة: الدينار العراقي (IQD). السعر والتوفر المحدّثان في صفحة كل منتج.',
             '- الطلب من الموقع مباشرة أو بالتواصل عبر الهاتف/واتساب، والدفع عند الاستلام متاح.']
    lines += ['## معلومات أساسية', *info, '']
    lines += ['## كيف تجد منتجاً',
              f'- البحث: {base}/?search=ESP32 (يقبل العربية والإنجليزية ورقم SKU)',
              f'- صفحة المنتج: {base}/product/<id>/ — الاسم والسعر والتوفر والمواصفات والصور',
              f'- كل المنتجات المتوفرة: {base}/sitemap.xml', '']
    cats = Category.objects.filter(is_active=True, parent__isnull=True).order_by('order', 'name')[:40]
    if cats:
        lines.append('## الأقسام')
        lines += [f'- [{c.name}]({base}/?view=electronics&category={c.id})' for c in cats]
        lines.append('')
    popular = (Product.objects.storefront().filter(quantity__gt=0)
               .order_by('-views_count', '-updated_at')[:40])
    if popular:
        lines.append('## منتجات مطلوبة')
        lines += [f'- [{p.name}]({base}{p.get_absolute_url()})' for p in popular]
        lines.append('')
    lines += ['## خدمات',
              f'- [الدورات التدريبية]({base}/courses/): أردوينو وإلكترونيات وبرمجة، حضورياً في النجف',
              f'- [فيديوهات تعليمية]({base}/videos/): مشاريع أردوينو مع المكونات وطريقة التوصيل والكود',
              f'- [مساعدة في مشاريع التخرج]({base}/graduation-projects/): أجهزة طبية، حاسبات، اتصالات، ميكاترونكس',
              f'- [منصة إنترنت الأشياء]({base}/iot/): ربط ESP32 وأردوينو بالإنترنت، لوحات وتنبيهات؛ '
              f'دليل البرمجة للمساعدات: {base}/iot/llms.txt',
              f'- [حول المركز]({base}/about/)', '']
    response = HttpResponse('\n'.join(lines), content_type='text/markdown; charset=utf-8')
    response['Cache-Control'] = 'public, max-age=3600'
    return response


def indexnow_key(request, key):
    """ملف التحقق لـ IndexNow (Bing وYandex وغيرها) — يثبت أن الموقع لنا قبل قبول إشعاراتنا."""
    from django.http import HttpResponse
    expected = getattr(settings, 'INDEXNOW_KEY', '')
    if not expected or key != expected:
        raise Http404
    return HttpResponse(expected, content_type='text/plain')


def install_app(request):
    """صفحة تعليمات تثبيت المتجر كتطبيق (Add to Home Screen) لكل نظام."""
    context = _base_context(request)
    return render(request, 'store/install.html', context)


def manifest(request):
    """ملف Web App Manifest ليصبح الموقع قابلاً للتثبيت كتطبيق."""
    site = _settings()
    name = site.site_name if site else 'متجر المركز'
    theme = (site.primary_color if site else '') or '#0B4EA2'
    icons = []
    if site and site.logo:
        icon_url = request.build_absolute_uri(site.logo.url)
        for size in ('192x192', '512x512'):
            icons.append({'src': icon_url, 'sizes': size, 'type': 'image/png', 'purpose': 'any'})
    data = {
        'name': name,
        'short_name': name[:12],
        'start_url': '/',
        'scope': '/',
        'display': 'standalone',
        'orientation': 'portrait',
        'background_color': '#ffffff',
        'theme_color': theme,
        'lang': 'ar',
        'dir': 'rtl',
        'icons': icons,
    }
    return JsonResponse(data, content_type='application/manifest+json')


def service_worker(request):
    """Service Worker مُعطَّل (kill-switch): يمسح الكاش ويُلغي نفسه لتنظيف الأجهزة القديمة."""
    js = r"""
self.addEventListener('install', function () { self.skipWaiting(); });
self.addEventListener('activate', function (e) {
  e.waitUntil((async function () {
    var keys = await caches.keys();
    await Promise.all(keys.map(function (k) { return caches.delete(k); }));
    try { await self.registration.unregister(); } catch (err) {}
    var cs = await self.clients.matchAll({ type: 'window' });
    cs.forEach(function (c) { c.navigate(c.url); });
  })());
});
// لا نعترض أي طلب — كل شيء عبر الشبكة العادية (لا كاش)
"""
    return HttpResponse(js, content_type='application/javascript')


# ================= إشعارات الويب للأدمن (Web Push) =================

def push_sw(request):
    """Service Worker مخصّص للإشعارات فقط — بلا أي تخزين (كاش) حتى لا تعود مشاكل العرض."""
    js = r"""
self.addEventListener('push', function (e) {
  var d = {};
  try { d = e.data ? e.data.json() : {}; } catch (err) { d = { body: e.data ? e.data.text() : '' }; }
  e.waitUntil(self.registration.showNotification(d.title || 'مركز آي تي', {
    body: d.body || '',
    icon: d.icon || '/static/icon.png',
    badge: d.badge || d.icon || '/static/icon.png',
    dir: 'rtl', lang: 'ar',
    tag: d.tag || undefined,
    renotify: !!d.tag,
    data: { url: d.url || '/admin/' },
    vibrate: [80, 40, 80]
  }));
});
self.addEventListener('notificationclick', function (e) {
  e.notification.close();
  var url = (e.notification.data && e.notification.data.url) || '/admin/';
  e.waitUntil(clients.matchAll({ type: 'window', includeUncontrolled: true }).then(function (list) {
    for (var i = 0; i < list.length; i++) { if ('focus' in list[i]) { list[i].navigate(url); return list[i].focus(); } }
    return clients.openWindow(url);
  }));
});
"""
    return HttpResponse(js, content_type='application/javascript')


SUPPORT_PUSH_LABEL = 'itcenter-support:'

def _can_subscribe_support(user):
    return (user.is_active and user.is_staff and
            (user.has_perm('store.view_chatthread') or user.has_perm('store.change_chatthread')))


def _support_push_endpoint(endpoint):
    from urllib.parse import urlsplit
    if not isinstance(endpoint, str) or len(endpoint) > 2048:
        return False
    try:
        url = urlsplit(endpoint)
        host = url.hostname or ''
        return (url.scheme == 'https' and url.netloc == host and
                (host == 'push.apple.com' or host.endswith('.push.apple.com') or
                 host == 'fcm.googleapis.com' or host == 'updates.push.services.mozilla.com') and
                bool(url.path) and not url.fragment)
    except ValueError:
        return False


@ensure_csrf_cookie
def push_page(request, support=False):
    """صفحة تفعيل الإشعارات — للأدمن (staff) فقط."""
    from django.contrib.auth.views import redirect_to_login
    if not request.user.is_authenticated or not request.user.is_staff:
        return redirect_to_login(request.get_full_path(), login_url='/admin/login/')
    if support and not _can_subscribe_support(request.user):
        return HttpResponse(status=403)
    if support:
        from django.contrib import admin
        context = admin.site.each_context(request)
    else:
        context = _base_context(request)
    context.update({
        'push_base': 'admin/base_site.html' if support else 'store/base.html',
        'title': 'إشعارات الدعم' if support else 'إشعارات الطلبات',
        'support_push': support,
        'vapid_public_key': getattr(settings, 'VAPID_PUBLIC_KEY', ''),
        'push_ready': bool(getattr(settings, 'VAPID_PUBLIC_KEY', '')),
        'subs_count': PushSubscription.objects.exclude(label__startswith=SUPPORT_PUSH_LABEL).count(),
    })
    return render(request, 'store/push.html', context)


@require_POST
def push_subscribe(request, support=False):
    """يحفظ اشتراك الإشعارات (للأدمن فقط)."""
    if not request.user.is_authenticated or not request.user.is_staff:
        return JsonResponse({'status': 'forbidden'}, status=403)
    import json
    try:
        data = json.loads(request.body.decode())
        keys = data.get('keys', {})
        endpoint = data['endpoint']
        p256dh = keys['p256dh']
        auth = keys['auth']
    except (ValueError, KeyError, TypeError):
        return JsonResponse({'status': 'bad_request'}, status=400)
    label = (request.user.get_username() or '')[:120]
    if support:
        if not _can_subscribe_support(request.user):
            return JsonResponse({'status': 'forbidden'}, status=403)
        if (not _support_push_endpoint(endpoint) or
            not all(isinstance(k, str) and 1 <= len(k) <= 255 for k in (p256dh, auth))):
            return JsonResponse({'status': 'bad_request'}, status=400)
        label = SUPPORT_PUSH_LABEL + str(request.user.pk)
    elif label.startswith(SUPPORT_PUSH_LABEL):
        label = 'device:' + label[:110]
    PushSubscription.objects.update_or_create(
        endpoint=endpoint, defaults={'p256dh': p256dh, 'auth': auth, 'label': label},
    )
    return JsonResponse({'status': 'ok'})


def _push_owner(sub):
    """صاحب الاشتراك: support → رقم المستخدم، وإلا اسم المستخدم. None إن تعذّر."""
    from django.contrib.auth import get_user_model
    label = sub.label or ''
    users = get_user_model().objects
    if label.startswith(SUPPORT_PUSH_LABEL):
        pk = label[len(SUPPORT_PUSH_LABEL):]
        return users.filter(pk=pk).first() if pk.isascii() and pk.isdigit() else None
    return users.filter(username=label).first() if label else None


def send_admin_push(title, body, url='/admin/', *, support_only=False, tag=''):
    """يرسل إشعاراً لأجهزة الموظفين المشتركة. آمن: لا يرفع استثناءً للمتصل.

    كل جهاز مُفعَّل (من صفحة الطلبات أو صفحة الدعم) يستلم النوعين حسب صلاحية صاحبه:
    الطلبات لكل موظف فعّال (والاشتراكات القديمة بلا صاحب معروف كما كانت)، والدردشة
    لمن له صلاحية صندوق المحادثات فقط. tag: يدمج الإشعار نفسه إن وصل الجهاز مرتين."""
    private_pem = getattr(settings, 'VAPID_PRIVATE_PEM', '')
    if not private_pem:
        return
    try:
        from pywebpush import webpush
        from py_vapid import Vapid
        # نمرّر كائن Vapid محمّلاً من PEM: تمرير نص PEM مباشرة يجعل py_vapid يحاول
        # فكّه كمفتاح خام/DER فيفشل كل إرسال بصمت ("ASN.1 parsing error").
        vapid = Vapid.from_pem(private_pem.encode())
    except Exception:
        logger.exception('web push: could not load VAPID key')
        return
    import json
    claims = {'sub': getattr(settings, 'VAPID_SUBJECT', 'mailto:admin@example.com')}
    payload = json.dumps({'title': title, 'body': body, 'url': url, 'tag': tag or ''})
    for sub in PushSubscription.objects.all():
        owner = _push_owner(sub)
        is_support_sub = (sub.label or '').startswith(SUPPORT_PUSH_LABEL)
        if support_only:
            if not owner or not _can_subscribe_support(owner) or not _support_push_endpoint(sub.endpoint):
                continue
        elif owner is not None:
            if not (owner.is_active and owner.is_staff):
                continue
        elif is_support_sub:
            continue
        try:
            webpush(
                subscription_info={'endpoint': sub.endpoint,
                                   'keys': {'p256dh': sub.p256dh, 'auth': sub.auth}},
                data=payload,
                vapid_private_key=vapid,
                vapid_claims=dict(claims),
                timeout=3,
            )
        except Exception as e:
            # اشتراك منتهٍ (404/410) → نحذفه
            status = getattr(getattr(e, 'response', None), 'status_code', None)
            if status in (404, 410):
                sub.delete()
            else:
                logger.warning('web push error for %s: %s', sub.pk, e)


def _safe_login_next(value):
    """وجهة ما بعد تسجيل الدخول — مسارات منصة إنترنت الأشياء فقط (لا روابط خارجية)."""
    value = str(value or '')
    return value if value.startswith('/iot/') and '//' not in value and '\\' not in value else ''


@ensure_csrf_cookie
def account(request):
    context = _base_context(request)
    phone = request.session.get('customer_phone')
    login_next = _safe_login_next(request.GET.get('next'))
    if login_next:
        request.session['login_next'] = login_next
    if phone and login_next:
        return redirect(login_next)
    if phone:
        customer = Customer.objects.filter(phone=phone).first()
        orders = (Order.objects.filter(phone=phone).prefetch_related('items')
                  .order_by('-created_at')[:30])
        context.update({
            'logged_in': True,
            'phone_display': _phone_display(phone),
            'customer': customer,
            'orders': orders,
        })
        return render(request, 'store/account.html', context)

    if request.method == 'POST':
        raw = request.POST.get('phone', '').strip()
        if not _valid_iraqi_phone(raw):
            context['error'] = 'أدخل رقم هاتف عراقي صحيح (10 أرقام تبدأ بـ7).'
        else:
            phone = _normalize_iraqi_phone(raw)
            wait = _otp_wait_seconds(phone)
            if wait > 0 and _resume_recent_otp(request, phone, 'account'):
                return redirect('checkout_otp')
            if wait > 0:
                context['error'] = f'لقد طلبت رمزاً مؤخراً. حاول بعد {wait} ثانية (بحد أقصى 3 رسائل في الساعة).'
            else:
                sms_sent = _start_otp(request, phone, 'account')
                if not sms_sent and not settings.SHOW_OTP:
                    context['error'] = 'تعذر إرسال رمز التحقق حاليا. تأكد من إعدادات OTPIQ ثم حاول مرة أخرى.'
                else:
                    return redirect('checkout_otp')
        context['form_phone'] = raw
    context['logged_in'] = False
    return render(request, 'store/account.html', context)


@ensure_csrf_cookie
def account_details(request):
    phone = request.session.get('customer_phone')
    if not phone:
        return redirect('account')

    user, _ = User.objects.get_or_create(username=phone)
    customer, _ = Customer.objects.get_or_create(phone=phone, defaults={'user': user})
    if not customer.user:
        customer.user = user
        customer.save(update_fields=['user'])

    context = _base_context(request)
    context.update({
        'customer': customer,
        'phone_display': _phone_display(phone),
    })
    context.update(_address_context())

    if request.method == 'POST':
        full_name = request.POST.get('full_name', '').strip()
        addr = _address_from_post(request)
        if len(full_name.split()) < 3:
            context['error'] = 'اكتب اسمك الثلاثي كاملاً.'
        elif not addr['province'] or not addr['address']:
            context['error'] = 'اختر المحافظة واكتب العنوان.'
        else:
            user.first_name = full_name
            user.save(update_fields=['first_name'])
            customer.full_name = full_name
            for k, v in addr.items():
                setattr(customer, k, v)
            customer.save()
            return redirect(request.POST.get('next') or 'account')

    return render(request, 'store/account_details.html', context)


def account_logout(request):
    for k in ('customer_phone', 'otp_phone', 'otp_next', 'otp_payment', 'otp_full_name',
              'otp_verified', 'dev_otp_code', 'otp_sms_sent'):
        request.session.pop(k, None)
    request.session.modified = True
    return redirect('account')


@require_POST
def cart_add(request, pk):
    product = get_object_or_404(Product, pk=pk)
    qty = max(1, int(request.POST.get('qty', 1)))
    cart = _cart(request)
    key = str(product.id)
    current = int(cart.get(key, {}).get('qty', 0))
    cart[key] = {'qty': current + qty}
    request.session.modified = True
    # طلب AJAX → نُضيف فقط دون انتقال، ونُعيد عدّاد السلة
    if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        return JsonResponse({
            'status': 'ok',
            'cart_count': _cart_count(request),
            'product_name': product.name,
        })
    next_url = request.POST.get('next') or 'cart'
    return redirect(next_url)


@require_POST
def cart_update(request, pk):
    cart = _cart(request)
    key = str(pk)
    try:
        qty = int(request.POST.get('qty', 1))
    except (TypeError, ValueError):
        qty = 1
    if qty <= 0:
        cart.pop(key, None)
    elif key in cart:
        cart[key] = {'qty': qty}
    request.session.modified = True
    return redirect('cart')


@require_POST
def cart_remove(request, pk):
    cart = _cart(request)
    cart.pop(str(pk), None)
    request.session.modified = True
    return redirect('cart')


@ensure_csrf_cookie
def cart_view(request):
    items, total = _cart_items(request)
    context = _base_context(request)
    context.update({'items': items})
    context.update(_totals_context(items, total, _customer_province(request)))
    return render(request, 'store/cart.html', context)


@ensure_csrf_cookie
def checkout_phone(request):
    items, total = _cart_items(request)
    if not items:
        return redirect('cart')
    context = _base_context(request)
    logged_phone = request.session.get('customer_phone')
    context.update(_totals_context(items, total, _customer_province(request)))
    context.update({'items': items, 'logged_phone': logged_phone,
                    'logged_phone_display': _phone_display(logged_phone) if logged_phone else ''})
    if request.method == 'POST':
        raw = request.POST.get('phone', '').strip()
        payment_method = request.POST.get('payment_method', 'cod')
        if not _valid_iraqi_phone(raw):
            context['error'] = 'أدخل رقم هاتف عراقي صحيح (10 أرقام تبدأ بـ7).'
            return render(request, 'store/checkout_phone.html', context)
        phone = _normalize_iraqi_phone(raw)
        request.session['otp_payment'] = payment_method
        # مسجّل خلال شهر بنفس الرقم؟ تجاوز OTP مباشرة
        if logged_phone and logged_phone == phone:
            request.session['otp_phone'] = phone
            request.session['otp_verified'] = True
            return redirect('checkout_details')
        wait = _otp_wait_seconds(phone)
        if wait > 0 and _resume_recent_otp(request, phone, 'checkout', payment_method):
            return redirect('checkout_otp')
        if wait > 0:
            context['error'] = f'لقد طلبت رمزاً مؤخراً. حاول بعد {wait} ثانية (بحد أقصى 3 رسائل في الساعة).'
            return render(request, 'store/checkout_phone.html', context)
        sms_sent = _start_otp(request, phone, 'checkout', payment_method)
        if not sms_sent and not settings.SHOW_OTP:
            context['error'] = 'تعذر إرسال رمز التحقق حاليا. تأكد من إعدادات OTPIQ ثم حاول مرة أخرى.'
            return render(request, 'store/checkout_phone.html', context)
        return redirect('checkout_otp')
    return render(request, 'store/checkout_phone.html', context)


@ensure_csrf_cookie
def checkout_otp(request):
    phone = request.session.get('otp_phone')
    if not phone:
        return redirect('account')
    context = _base_context(request)
    context.update({
        'phone': _phone_display(phone),
        'dev_otp_code': request.session.get('dev_otp_code'),
        'otp_sms_sent': request.session.get('otp_sms_sent', False),
        'otp_error': request.session.get('otp_error', '') if settings.DEBUG or settings.SHOW_OTP else '',
        'resend_after': _otp_wait_seconds(phone),
    })
    if request.method == 'POST':
        code = request.POST.get('code', '').strip()
        otp = PhoneOTP.objects.filter(phone=phone, code=code, is_used=False).order_by('-created_at').first()
        if otp and otp.is_valid():
            otp.is_used = True
            otp.save(update_fields=['is_used'])
            login_next = _safe_login_next(request.session.pop('login_next', ''))
            _login_customer(request, phone)   # تسجيل دخول لمدة شهر
            if request.session.get('otp_next') == 'checkout':
                request.session['otp_verified'] = True
                return redirect('checkout_details')
            cust, _ = Customer.objects.get_or_create(phone=phone)
            if login_next:
                return redirect(login_next)
            return redirect('account_details')
        context['error'] = 'رمز التحقق غير صحيح أو منتهي.'
    return render(request, 'store/checkout_otp.html', context)


@require_POST
def resend_otp(request):
    phone = request.session.get('otp_phone')
    if not phone:
        return redirect('account')
    if _otp_wait_seconds(phone) <= 0:
        _start_otp(request, phone, request.session.get('otp_next', 'account'),
                   request.session.get('otp_payment'))
    return redirect('checkout_otp')


@ensure_csrf_cookie
def checkout_details(request):
    if not request.session.get('otp_verified'):
        return redirect('checkout_phone')
    items, total = _cart_items(request)
    if not items:
        return redirect('cart')

    phone = request.session.get('otp_phone')
    customer = Customer.objects.filter(phone=phone).first()
    profile_complete = bool(customer and customer.full_name and customer.province and customer.address)
    editing_address = request.GET.get('edit') == '1' or not profile_complete
    context = _base_context(request)
    context.update(_totals_context(items, total, customer.province if customer else None))
    context.update(_address_context())
    context.update({
        'items': items,
        'phone': _phone_display(phone),
        'customer': customer,
        'payment_method': request.session.get('otp_payment', 'cod'),
        'profile_complete': profile_complete,
        'editing_address': editing_address,
    })

    if request.method == 'POST':
        full_name = (request.POST.get('full_name') or (customer.full_name if customer else '')).strip()
        addr = _address_from_post(request, customer)
        province, address = addr['province'], addr['address']
        payment_method = request.session.get('otp_payment', 'cod')
        if len(full_name.split()) < 3 or not province or not address:
            context['error'] = 'أكمل الاسم الثلاثي واختر المحافظة واكتب العنوان.'
            context['editing_address'] = True
            return render(request, 'store/checkout_details.html', context)

        user, _ = User.objects.get_or_create(username=phone, defaults={'first_name': full_name})
        customer, _ = Customer.objects.get_or_create(phone=phone, defaults={'user': user})
        customer.user = customer.user or user
        customer.full_name = full_name
        for k, v in addr.items():
            setattr(customer, k, v)
        customer.save()

        delivery_fee = _delivery_fee(items, province)
        order = Order.objects.create(
            customer=customer,
            full_name=full_name,
            phone=phone,
            province=province,
            district=addr['district'],
            address=address,
            landmark=addr['landmark'],
            payment_method=payment_method,
            status='pending',
            subtotal=total,
            delivery_fee=delivery_fee,
            total=total + delivery_fee,
        )
        for item in items:
            product = item['product']
            OrderItem.objects.create(
                order=order,
                product=product,
                product_sku=product.sku,
                product_name=product.name,
                price=product.sell_price,
                quantity=item['qty'],
                line_total=item['line_total'],
            )

        # كل طلب أونلاين يصبح حركة مخزون تصل للحاسبتين عند أول مزامنة،
        # فلا تُباع في المحل قطعة اشتراها زبون من الموقع.
        try:
            from .pos_sync import record_online_order_moves
            record_online_order_moves(order)
        except Exception:
            logger.exception('failed to record stock moves for order %s', order.id)

        request.session['cart'] = {}
        request.session['last_order_id'] = order.id
        # ننظّف مفاتيح OTP المؤقتة فقط؛ نُبقي customer_phone (تسجيل الدخول لشهر)
        for key in ('otp_phone', 'otp_payment', 'otp_next', 'otp_verified', 'dev_otp_code', 'otp_sms_sent'):
            request.session.pop(key, None)
        request.session.modified = True

        # إشعار الأدمن بطلب جديد
        try:
            send_admin_push(
                title='🛒 طلب جديد',
                body=f'{full_name} — {order.total:,.0f} د.ع ({len(items)} منتج)',
                url=f'/admin/store/order/{order.id}/change/', tag=f'order-{order.id}',
            )
        except Exception:
            pass

        if payment_method == 'card':
            return redirect('payment_redirect', order_id=order.id)
        return redirect('order_success', order_id=order.id)

    return render(request, 'store/checkout_details.html', context)


def _can_view_order(request, order):
    """صفحة الطلب تكشف العنوان والهاتف — لصاحب الطلب أو الأدمن فقط."""
    if request.user.is_authenticated and request.user.is_staff:
        return True
    if request.session.get('last_order_id') == order.id:
        return True
    return bool(request.session.get('customer_phone')) and request.session.get('customer_phone') == order.phone


def order_success(request, order_id):
    order = get_object_or_404(Order, id=order_id)
    if not _can_view_order(request, order):
        return redirect('account')
    context = _base_context(request)
    context.update({'order': order})
    return render(request, 'store/order_success.html', context)


def payment_redirect(request, order_id):
    order = get_object_or_404(Order, id=order_id)
    if not _can_view_order(request, order):
        return redirect('account')
    context = _base_context(request)
    context.update({'order': order})
    return render(request, 'store/payment_redirect.html', context)


CANCEL_REASONS = (
    'غيّرت رأيي',
    'طلبت بالخطأ أو أريد تعديل الطلب',
    'وجدت المنتج بسعر أفضل',
    'تأخّر التأكيد أو التوصيل',
    'سبب آخر',
)


def _owns_order(request, order):
    """الزبون صاحب الطلب (الرقم المسجّل دخوله أو الطلب الذي أنشأه للتو)."""
    if request.session.get('last_order_id') == order.id:
        return True
    phone = request.session.get('customer_phone')
    return bool(phone) and phone == order.phone


def order_detail(request, order_id):
    order = get_object_or_404(Order.objects.prefetch_related('items__product'), id=order_id)
    if not _can_view_order(request, order):
        return redirect('account')
    context = _base_context(request)
    context.update({
        'order': order,
        'items': list(order.items.all()),
        'can_cancel': order.customer_can_cancel and _owns_order(request, order),
        'cancel_reasons': CANCEL_REASONS,
        'phone_display': _phone_display(order.phone),
        'flash': request.session.pop('order_flash', ''),
    })
    return render(request, 'store/order_detail.html', context)


@require_POST
def order_cancel(request, order_id):
    order = get_object_or_404(Order, id=order_id)
    if not _owns_order(request, order):
        return redirect('account')
    reason = (request.POST.get('reason') or '').strip()
    other = (request.POST.get('other') or '').strip()
    if reason not in CANCEL_REASONS:
        reason = 'سبب آخر'
    if other:
        reason = f'{reason}: {other}'
    from django.db import transaction
    with transaction.atomic():
        locked = Order.objects.select_for_update().get(pk=order.pk)
        if not locked.customer_can_cancel:
            request.session['order_flash'] = ('تعذّر الإلغاء: الطلب جُهّز أو خرج للتوصيل. '
                                              'راسلنا وسنساعدك.')
            return redirect('order_detail', order_id=order.id)
        locked.status = 'cancelled'
        locked.cancelled_at = timezone.now()
        locked.cancelled_by = 'customer'
        locked.cancel_reason = reason[:300]
        locked.save(update_fields=['status', 'cancelled_at', 'cancelled_by', 'cancel_reason'])
    try:
        from .pos_sync import release_online_order_moves
        release_online_order_moves(locked, note_suffix=' (ألغاه الزبون)')
    except Exception:
        logger.exception('failed to release stock for cancelled order %s', order.id)
    try:
        send_admin_push(title='❌ زبون ألغى طلبه',
                        body=f'#{order.id} — {order.full_name} — {reason}'[:180],
                        url=f'/admin/store/order/{order.id}/change/')
    except Exception:
        pass
    request.session['order_flash'] = 'تم إلغاء طلبك ✅'
    return redirect('order_detail', order_id=order.id)


@require_POST
def order_reorder(request, order_id):
    """«اطلب مرة أخرى»: يضيف مواد الطلب المتوفرة حالياً إلى السلة."""
    order = get_object_or_404(Order, id=order_id)
    if not _owns_order(request, order):
        return redirect('account')
    ids = [i.product_id for i in order.items.all() if i.product_id]
    available = set(Product.objects.storefront().filter(id__in=ids).values_list('id', flat=True))
    cart = _cart(request)
    for item in order.items.all():
        if item.product_id in available:
            key = str(item.product_id)
            cart[key] = {'qty': int(cart.get(key, {}).get('qty', 0)) + max(1, int(item.quantity or 1))}
    request.session.modified = True
    return redirect('cart')


def order_invoice_public(request, order_uuid):
    """وصل الطلب للزبون (الرابط المرسل له على واتساب): بلا أرقام الحافظات ولا أسعار الشراء.
    الرابط فيه معرّف عشوائي طويل لا يُخمَّن، والصفحة لا تُفهرس."""
    order = get_object_or_404(Order.objects.prefetch_related('items'), uuid=order_uuid)
    site = _settings()
    items = list(order.items.all())
    phone = re.sub(r'\D', '', order.phone or '')[-10:]
    response = render(request, 'store/invoice_public.html', {
        'order': order, 'items': items, 'site': site,
        'qty_total': sum(int(i.quantity or 0) for i in items),
        'phone_masked': ('0' + phone[:3] + ' ••• ' + phone[-4:]) if len(phone) == 10 else '',
    })
    response['X-Robots-Tag'] = 'noindex, nofollow'
    return response
