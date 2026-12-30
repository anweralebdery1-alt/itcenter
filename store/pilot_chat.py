import logging
import math
import re
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import F, Q
from django.urls import reverse

from . import brain
from .local_search import normalize
from .models import ChatMessage, ChatThread, Course, Product

logger = logging.getLogger(__name__)

TRANSFER = 'بلّغت فريق الدعم وراح يردّون عليك هنا أول ما يتوفرون. وبالأثناء تگدر تسألني عن أي قطعة 🤖'
CLARIFY = ('ما گدرت أعرف القطعة من كلامك 🤔 اكتب اسمها (عربي أو إنكليزي) أو رقم الموديل مثل DHT11 أو HC-SR04، '
           'أو گلي شنو تريد تسوي بيها، أو اضغط «👤 موظف».')
STOP = re.compile(r'\b(موظف|بشري|انسان|الدعم|دعم|مشكلة|مشكله|شكوى|استرجاع|استبدال|الغاء|ضمان|طلباتي|طلبي)\b')
TECH = re.compile(r'\b(?:يصلح|توافق|يتوافق|التركيب|تحترق|يحترق|فولتيته|فولتيتها|(?:شكد|كم|اي) فولتي(?:ة|ه)|فولتية التشغيل|فولتيه التشغيل|شلون اربط|شلون اوصل|شلون اشبك|الربط|(?:ت|ي)شتغل (?:ويه|ويا|مع|على))\b')
SHIPPING = re.compile(r'\b(?:التوصيل|التوصيله|توصيل|توصلون|يصل الطلب|الشحن|تشحنون)\b')
TRAINING = re.compile(r'\b(?:دوره|دورة|دورات|كورس|كورسات|تدريب|اسجل|التسجيل)\b')
SKU = re.compile(r'\b(?:(?:sku|كود|رمز|رقم)(?:\s+(?:الماده|المادة|القطعه|القطعة|الصنف|المنتج))?\s+)([0-9]{1,12})\b')
GREET = {'السلام عليكم','سلام عليكم','هلا','هلو','مرحبا','صباح الخير','مساء الخير','اهلا'}
GREET_WORDS = set('السلام سلام عليكم وعليكم هلا هلو هلاو مرحبا مرحبتين اهلا اهلين صباح مساء الخير النور شلونك شلونكم '
                  'هاي hi hello يا اخي اخوي استاذ'.split())
# أسئلة المحل العامة — أجوبتها من «إعدادات الموقع» (فارغة ← يحوّل للموظف)
HOURS = re.compile(r'(?:اوقات|وقت|اوكات|ساعات)\s*(?:ال)?(?:دوام|فتح|عمل|شغل)|(?:^|\s)(?:الدوام|دوامكم|تداومون)(?:\s|$)|'
                   r'(?:شوكت|متى|امتى|اي ساعه|اي ساعة)\s*(?:تفتحون|تفتح|يفتح|تسدون|تغلقون|تبطلون|تسكرون)|'
                   r'(?:^|\s)(?:فاتحين|مفتوحين|مفتوح|فاتح)(?:\s|$)')
WHERE = re.compile(r'(?:وين|شنو|اين)\s*(?:مكانكم|محلكم|المحل|موقعكم|متجركم|عنوانكم|عنوان المحل|موقع المحل|مكان المحل|انتم)|'
                   r'(?:^|\s)(?:عنوانكم|لوكيشن|لوكيشنكم)(?:\s|$)')
DELIVERY_TIME = re.compile(r'(?:شوكت|متى|امتى|كم يوم|كم من الوقت|شكد وقت|شكد ياخذ|شكد يطول|شكد يحتاج|شكد تاخذ|بيش يوم)'
                           r'\D{0,25}?(?:يوصل|توصل|يصل|تصل|الوصول|الوص|توصلون|الطلب|الطلبيه|الطلبية|الغرض|المواد|الاغراض)|'
                           r'(?:يوصل|توصل|يصل)\s*(?:الطلب\s*)?(?:اليوم|باجر|غدا|غدوه)')
FEE_WORDS = re.compile(r'(?:^|\s)(?:اجور|اجوره|اجرة|اجره|اجرت|كلفة|كلفه|سعر|شكد|كم|بكم|مجاني|مجانا|مجانية|مجانيه|اسعار)(?:\s|$)')
YES = {'نعم','اي','اي نعم','صح','صحيح','هذا هو','هي نفسها','تمام هاي'}
FOLLOW_WORDS = set('زين تمام اي نعم اوكي ها هاي هذي هذا هو هي وهو وهي بعد بعده بعدها اكو بعدكم هسه هسا حاليا اليوم شكد كم بكم السعر سعر سعرها سعره سعرهم متوفر متوفره متوفرة متوافر متوافره موجود موجودة موجوده موجودين عندكم منها منه المبلغ'.split())
PRICE_STOCK = set('شكد كم بكم السعر سعر سعرها سعره سعرهم المبلغ متوفر متوفره متوفرة متوافر متوافره موجود موجودة موجوده موجودين اكو'.split())
PROJECT = re.compile(r'(?:^|\s)(?:مشروع|مشاريع|مشروعي|مشروعنا|تخرج|التخرج)(?:\s|$)')
PROJECT_HELP = ('نساعدك بمشروعك 👍 بلّغت فريقنا الفني حتى يتواصل وياك بخصوص القطع والتنفيذ. '
                'وتگدر تشوف مشاريع التخرج اللي ننفذها وتطلب مساعدة من هنا:\n/graduation-projects/')
NO_MORE = re.compile(r'\b(?:ما اعرف|ما ادري|ما عندي اسم ثاني|ما عندي رقم ثاني|بس هذا الرقم)\b')
ASCII_CODE = re.compile(r'(?<![A-Za-z0-9-])[A-Za-z0-9]+(?:[-_][A-Za-z0-9]+)*(?![A-Za-z0-9-])')
PROVINCES = {
    'النجف': ('النجف','نجف'), 'بغداد': ('بغداد',), 'البصرة': ('البصرة','بصرة','البصره','بصره'),
    'كربلاء': ('كربلاء','كربلا'), 'بابل': ('بابل','الحلة','الحله'), 'ذي قار': ('ذي قار','الناصرية','الناصريه'),
    'واسط': ('واسط','الكوت'), 'القادسية': ('القادسية','القادسيه','الديوانية','الديوانيه'),
    'المثنى': ('المثنى','السماوة','السماوه'), 'ميسان': ('ميسان','العمارة','العماره'),
    'الأنبار': ('الانبار','الرمادي','الفلوجة'), 'صلاح الدين': ('صلاح الدين','تكريت'), 'ديالى': ('ديالى','بعقوبة'),
    'نينوى': ('نينوى','الموصل'), 'كركوك': ('كركوك',), 'أربيل': ('اربيل','هولير'), 'دهوك': ('دهوك',),
    'السليمانية': ('السليمانية','السليمانيه'), 'حلبجة': ('حلبجة','حلبجه'),
}
QUERY_PREFIX = re.compile(r'^(?:هلا |السلام عليكم |عندكم |اكو |عدكم |هل عندكم |اريد |ممكن |وين الكه |دورلي على |كم سعر |شكد سعر |شكد |سعر |متوفر |ممكن اعرف سعر |اقصد |زين )+')
QUERY_SUFFIX = re.compile(r'\s+(?:شكد سعره|شكد سعرها|شكد|متوفر|متوفره|موجود|موجوده|بكم|كم سعره|كم سعرها|لو لا)$')


def _public():
    return Product.objects.storefront()


def _label(p):
    return p.name.rsplit(' | ', 1)[-1].strip()[:110]


def _stock(p):
    return 'متوفرة هسّه' if p.quantity > 0 else 'مو متوفرة هسّه'


def _short_facts(p):
    price = p.sell_price
    price_text = f'{price:,.0f} د.ع.' if price and math.isfinite(price) and price > 0 else 'السعر مو معروض هسّه'
    return f'{_label(p)}: {_stock(p)}، {price_text}'


def _facts(p):
    price = p.sell_price
    price_text = f'السعر المعروض بالموقع {price:,.0f} د.ع.' if price and math.isfinite(price) and price > 0 else 'السعر مو معروض هسّه. اكتب «أريد الدعم» حتى يتأكد الموظف.'
    return f'{_label(p)}: {_stock(p)}. {price_text}\n{p.get_absolute_url()}'


def _present(thread, items, note=None):
    """قطعة واحدة ← تفاصيلها. أكثر ← قائمة مرقّمة بالسعر والتوفر يختار منها الزبون برقمها."""
    if len(items) == 1:
        return (note + '\n' if note else '') + _facts(items[0]), 'bot', items[0].pk, False
    items = items[:4]
    thread._new_choices = ','.join(str(p.pk) for p in items)
    lines = [f'{i}) {_short_facts(p)}' for i, p in enumerate(items, 1)]
    return ((note or 'لگيت هاي القطع:') + '\n' + '\n'.join(lines) +
            '\nاكتب رقم القطعة حتى أعطيك تفاصيلها ورابطها.'), 'bot', None, True


def _excerpt(p):
    desc = re.sub(r'\s+', ' ', p.description or '').strip()
    if desc:
        return desc[:230] + ('…' if len(desc) > 230 else '')
    specs = p.specifications if isinstance(p.specifications, dict) else {}
    return '؛ '.join(f'{k}: {v}' for k, v in list(specs.items())[:4])


def _products(scored, limit=6):
    ids = []
    for s in scored:
        if s.entry.pk not in ids:
            ids.append(s.entry.pk)
    found = _public().in_bulk(ids[:limit])
    return [found[k] for k in ids[:limit] if k in found]


def _find(query, raw=''):
    """أقرب القطع لكلام الزبون — نفس عقل مساعد الإدارة (store/brain.py) على منتجات الموقع."""
    first = list(_public().filter(Q(name__iexact=query) | Q(sku__iexact=query)).order_by('name', 'pk')[:4])
    if first:
        return first
    found = brain.search(query, 'public')
    return _products(found.matches or found.near)


def _search_reply(thread, query, previous=''):
    """البحث الرئيسي: مطابقة ← القائمة؛ لا مطابقة ← نقول بصراحة ما لگينا ونعرض الأقرب.
    «اريده تيار اكثر من 5 امبير» بعد سؤال سابق ← تكملة له لا سؤال جديد."""
    first = list(_public().filter(Q(name__iexact=query) | Q(sku__iexact=query)).order_by('name', 'pk')[:4])
    if first:
        return _present(thread, first)
    found = brain.search(query, 'public')
    if found.query.refinement and previous:
        found = brain.search(previous + ' ' + query, 'public')
    if not found.matches and len(query) >= 3:
        # العقل ما فهمها: نجيب الآن كالمعتاد، والنموذج اللغوي يفكّر بالخلفية ويضيف رسالة إن وجد أحسن
        thread._llm_query = (query, [])
    if found.matches:
        items = _products(found.matches, 4)
        note = None
        if found.split:
            note = 'طلبك فيه أكثر من قطعة، هاي أقرب قطعة لكل وحدة:'
        elif found.guessed:
            note = 'أظن تقصد:' if len(items) > 1 else 'أظن تقصد هاي:'
        return _present(thread, items, note) if items else None
    if found.near:
        items = _products(found.near, 3)
        lost = [m for m in found.missing if not m.startswith('~')]
        what = f'«{" ".join(lost[:3])}»' if lost else 'هالقطعة'
        note = f'ما لگيت {what} بالضبط بالمتجر. أقرب شي عندنا:'
        reply = _present(thread, items, note) if items else None
        if reply:
            if getattr(thread, '_llm_query', None):
                thread._llm_query = (query, [p.pk for p in items])
            return (reply[0] + '\nإذا تريدها بالضبط اضغط «👤 موظف» حتى نتأكد لك.',) + reply[1:]
    # فهمنا القطعة (اسم معروف أو موديل) لكنها غير موجودة: نقولها بصراحة بدل «ما فهمت»
    core = found.query.core
    if core and any(len(g.alts) > 1 or g.kind in ('code', 'intent') for g in core):
        lost = [m for m in found.missing if not m.startswith('~')] or [g.root for g in core]
        return (f'ما لگيت «{" ".join(lost[:3])}» بالمتجر حالياً. إذا تريد نتأكد لك أو نوفرها اضغط «👤 موظف».',
                'bot', None, True)
    return None


LLM_NOTE = '🤖 فكّرت بطلبك أكثر — إذا قصدك «{}»، هذا الموجود عندنا:'


def _llm_followup(thread_id, after_id, query, shown):
    """بالخلفية بعد جواب البوت: النموذج اللغوي المحلي يترجم كلام الزبون لأسماء قطع، والعقل يبحث بها.
    إن وجد قطعاً جديدة يضيف رسالة «🤖 فكّرت بطلبك أكثر…» — إلا إذا كتب الزبون بعدها أو استلم الموظف."""
    from . import llm
    try:
        got = brain.rescue([query], 'public')[0]
    except llm.Busy:
        return None                  # مزدحم: الزبون أخذ جوابه العادي، لا داعي للانتظار
    if not got:
        return None
    phrases, items = [], []
    for phrase, found in got:
        hits = _products(found.matches, 3)
        if hits:
            phrases.append(phrase)
            items += [p for p in hits if p.pk not in {i.pk for i in items}]
    if not items or {p.pk for p in items} <= set(shown):
        return None
    items.sort(key=lambda p: p.quantity <= 0)      # المتوفر أولاً
    with transaction.atomic():
        thread = ChatThread.objects.select_for_update().get(pk=thread_id)
        if thread.messages.filter(sender='customer', id__gt=after_id).exists() or public_mode(thread) == 'human':
            return None
        text, _, product_id, clarified = _present(thread, items[:4], LLM_NOTE.format(' / '.join(phrases)))
        msg = ChatMessage.objects.create(thread=thread, sender='admin', text=text)
        ChatThread.objects.filter(pk=thread_id).update(
            bot_product_id=product_id, bot_clarified=clarified, bot_choices=getattr(thread, '_new_choices', ''),
            last_message_at=msg.created_at, customer_unread=F('customer_unread') + 1)
    return msg


def _schedule_llm(thread_id, after_id, job):
    from . import llm
    if llm.available():
        llm.in_background(_llm_followup, thread_id, after_id, job[0], job[1])


def _tech_answer(raw, q, thread):
    """سؤال فني عن قطعة («يشتغل مع…»، «فولتيته؟»): نجيب من وصفها ومواصفاتها بدل التحويل فوراً."""
    query = TECH.sub(' ', QUERY_SUFFIX.sub('', QUERY_PREFIX.sub('', q))).strip()
    items = []
    groups = _model_mentions(raw, q)
    if len(groups) == 1 and len(groups[0][1]) == 1:
        items = groups[0][1]
    elif query:
        items = _find(query)[:1]
    if not items and thread.bot_product_id:
        items = list(_public().filter(pk=thread.bot_product_id)[:1])
    if not items:
        return None
    p = items[0]
    excerpt = _excerpt(p)
    text = (f'{_label(p)}: {_stock(p)}، ' + (f'{p.sell_price:,.0f} د.ع.' if p.sell_price else 'السعر مو معروض هسّه.') +
            (f'\n{excerpt}' if excerpt else '') +
            '\nللتوافق وطريقة الربط بالتفصيل اضغط «👤 موظف» ويرد عليك فني.\n' + p.get_absolute_url())
    return text, 'bot', p.pk, False


def _clean_query(text):
    """رسالة زبون سابقة ← كلمات البحث فقط (بلا سطر «📌 استفسار عن» ولا «عندكم/شكد سعره»)."""
    text = text.split('\n', 1)[-1] if text.startswith('📌') else text
    q = normalize(text.translate(str.maketrans('٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹', '01234567890123456789')))
    return QUERY_SUFFIX.sub('', QUERY_PREFIX.sub('', q)).strip()


def _past_question(thread):
    recent = list(thread.messages.filter(sender='customer').order_by('-id').values_list('text',flat=True)[:2])
    return recent[1] if len(recent)>1 else ''


def _sku(q):
    q = q.translate(str.maketrans('٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹','01234567890123456789'))
    m = SKU.search(q)
    if m:
        return m[1]
    return q if q.isascii() and q.isdecimal() and len(q)<=12 else None


def _sku_products(sku):
    return list(_public().filter(sku__iexact=sku).order_by('-quantity','name','pk')[:6])


def _province(q, conf):
    aliases = {key:list(v) for key,v in PROVINCES.items()}
    configured = {normalize(key):key for key in conf.province_fees()}
    for key in conf.province_fees():
        aliases.setdefault(key,[]).append(key)
    padded=' '+q+' '
    for label, vals in aliases.items():
        for alias in vals:
            n=normalize(alias)
            variants=[n,'ب'+n,'ل'+n]+(['لل'+n[2:]] if n.startswith('ال') else [])
            if any(' '+v+' ' in padded for v in variants):
                return configured.get(normalize(label),label)
    return None


def _shipping(q, previous):
    if not SHIPPING.search(q) and not SHIPPING.search(previous):
        return None
    from .views import _settings
    conf=_settings()
    province=_province(q,conf)
    if not SHIPPING.search(q) and not province:
        return None
    # «اسلاك توصيل ذكر انثى»، «بورد توصيل»: اسم قطعة لا سؤال عن التوصيل
    if SHIPPING.search(q) and not province and not FEE_WORDS.search(' '+q+' ') and brain.analyze(SHIPPING.sub(' ', q)).core:
        return None
    if not province:
        return 'لأي محافظة تريد التوصيل؟ اكتب اسم المحافظة حتى أگلك الأجرة.'
    amount=conf.delivery_fee_for(province)
    fee=f'{amount:,.0f} د.ع.' if amount else 'مجانية'
    return f'أجرة التوصيل إلى {province}: {fee} المبلغ النهائي يبين بعد ما تختار المحافظة وتدخل عنوانك.'


def _course(q):
    if not TRAINING.search(q):
        return None
    qs=Course.objects.filter(is_active=True).order_by('pk')
    if 'اردوينو' in q or 'arduino' in q:
        qs=qs.filter(Q(title__icontains='اردوينو')|Q(title__icontains='أردوينو')|Q(title__icontains='Arduino'))
    else:
        return 'تگدر تشوف الدورات وطريقة التسجيل من صفحة الدورات.\n'+reverse('courses')
    hits=list(qs[:2])
    if len(hits)!=1:
        return 'هاي صفحة الدورات المنشورة. اختار الدورة حتى تشوف تفاصيلها وطريقة التسجيل.\n'+reverse('courses')
    course=hits[0]
    return f'موجودة بالموقع «{course.title}». افتح صفحتها حتى تشوف العمر المناسب والتفاصيل وتقدّم طلب التسجيل.\n{course.get_absolute_url()}'


def _code_key(code):
    return re.sub('[^a-z0-9]','',code.lower())


def _model_mentions(raw,q):
    codes={}
    for m in ASCII_CODE.finditer(raw):
        v=m.group()
        if len(v)>=3 and any(c.isalpha() for c in v) and any(c.isdigit() for c in v) and not re.fullmatch(r'[0-9]+(?:v|a|ma|mah|w|hz|khz|mhz|mm|cm|uf|nf|kohm)',v,re.I):
            codes.setdefault(_code_key(v),v)
    groups=[]
    for key,literal in list(codes.items())[:4]:
        items=[]
        for p in _public().filter(Q(name__icontains=literal)|Q(sku__iexact=literal)).order_by('pk')[:40]:
            labels={_code_key(x.group()) for x in ASCII_CODE.finditer(p.name)}
            if key in labels or key==_code_key(p.sku):
                items.append(p)
        for english,arabic in (('nano','نانو'),('uno','اونو'),('mega','ميكا')):
            if any(w in q.split() for w in (english,arabic)):
                items=[p for p in items if english in normalize(p.name).split() or arabic in normalize(p.name).split()]
                break
        groups.append((literal,items))
    return groups


def _handle_sku(sku,clarified):
    items=_sku_products(sku)
    if not items:
        if clarified:
            return TRANSFER,'waiting',None,False
        return f'ما لگيت قطعة برقم {sku} بالمتجر. تگدر تكتب اسمها أو تراجع الرقم؟','bot',None,True
    if len(items)==1:
        return _facts(items[0]),'bot',items[0].pk,False
    options='؛ '.join(f'{_label(p)} ({_stock(p)})' for p in items[:4])
    return f'الرقم {sku} مستخدم لأكثر من قطعة: {options}. شنو الموديل اللي تقصده؟','bot',None,True


def _pinned(question, page):
    """«📌 استفسار عن: …» من زر صفحة المنتج ← المنتج نفسه."""
    if not question.startswith('📌 '):
        return None
    m = re.fullmatch(r'/product/([1-9][0-9]{0,9})/', page or '')
    if m:
        p = _public().filter(pk=int(m[1])).first()
        if p:
            return p
    name = question.split('\n', 1)[0].split(':', 1)[-1].strip()
    return _public().filter(name=name).first() if name else None


def _is_greeting(q):
    words = q.split()
    return bool(words) and len(words) <= 6 and set(words) <= GREET_WORDS


def _faq(q, conf=None):
    """أوقات الدوام، مدة الوصول، عنوان المحل — من إعدادات الموقع."""
    from .views import _settings
    conf = conf or _settings()
    if DELIVERY_TIME.search(q):
        when = (conf.delivery_time or '').strip()
        if not when:
            return TRANSFER
        province = _province(q, conf)
        fee = ''
        if province:
            amount = conf.delivery_fee_for(province)
            fee = f' وأجرة التوصيل إلى {province}: ' + (f'{amount:,.0f} د.ع.' if amount else 'مجانية.')
        return f'{when.rstrip(".")}.{fee}\nإذا طلبك مستعجل اكتب «موظف» حتى نتابعه وياك.'
    if HOURS.search(q):
        hours = (conf.work_hours or '').strip()
        if not hours:
            return TRANSFER
        where = f'\nالعنوان: {conf.address}' if conf.address else ''
        return f'أوقات دوام المحل: {hours}.{where}\nوالطلب من الموقع متاح بأي وقت 🛒'
    if WHERE.search(q):
        if not conf.address:
            return TRANSFER
        hours = f'\nأوقات الدوام: {conf.work_hours}' if conf.work_hours else ''
        return f'عنوان المحل: {conf.address}{hours}'
    return None


def _choose(thread,question,page=''):
    raw=question.split('\n',1)[-1] if question.startswith('📌 ') else question
    raw=raw.translate(str.maketrans('٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹','01234567890123456789'))
    q=normalize(raw)
    if raw.strip() in {'#','＃','♯'}:
        return TRANSFER,'waiting',None,False
    pick = raw.strip()
    if getattr(thread, 'bot_choices', '') and pick.isdigit() and 1 <= int(pick) <= 6:
        ids = [int(x) for x in thread.bot_choices.split(',') if x.isdigit()]
        if int(pick) <= len(ids):
            p = _public().filter(pk=ids[int(pick) - 1]).first()
            if p:
                # الزبون اختار من القائمة ← درس صغير للعقل (يرتفع إن اختاره أكثر من زبون)
                asked = _clean_query(_past_question(thread))
                if asked:
                    try:
                        brain.learn(asked, p.pk, 'customer')
                    except Exception:
                        logger.exception('bot lesson')
                return _facts(p), 'bot', p.pk, False
    pinned = _pinned(question, page)
    if pinned and (not q or _is_greeting(q) or q in YES):
        hello = 'هلا بيك! ' if _is_greeting(q) else ''
        return hello + _facts(pinned), 'bot', pinned.pk, False
    if re.search(r'\b(?:بالجملة|بالجمله|الجملة|الجمله|جملة|جمله|المخزون|مخزون|مخزونكم|كمية|كميه|الكمية|الكميه|كم قطعة|كم قطعه|شكد قطعة|شكد باقي|كم باقي)\b|(?<![-\w])[0-9]{1,6}\s*(?:قطعة|قطعه|قطع|حبة|حبه|حبات|بيس)\b', q):
        return 'حوّلت استفسارك لفريق الدعم حتى يتابعون وياك تفاصيل الطلب.','waiting',None,False
    if STOP.search(q):
        return TRANSFER,'waiting',None,False
    if TECH.search(q):
        return _tech_answer(raw, q, thread) or (TRANSFER, 'waiting', None, False)
    if q in GREET or _is_greeting(q):
        return 'هلا بيك! آني مساعد المتجر الآلي. شنو تدور عليه؟','bot',thread.bot_product_id,thread.bot_clarified
    faq=_faq(q)
    if faq:
        return (faq,'waiting',None,False) if faq == TRANSFER else (faq,'bot',None,False)
    previous=normalize(_past_question(thread)) if thread.bot_clarified or any(normalize(n) in q for n in PROVINCES) else ''
    shipping=_shipping(q,previous)
    if shipping:
        return shipping,'bot',None,shipping.startswith('لأي محافظة')
    course=_course(q)
    if course:
        return course,'bot',None,False
    if thread.bot_clarified and NO_MORE.search(q):
        return TRANSFER,'waiting',None,False
    sku=_sku(q)
    if sku:
        return _handle_sku(sku,thread.bot_clarified)
    if ('متوفر' in q or 'موجود' in q) and _sku(previous):
        hits=[p for p in _sku_products(_sku(previous)) if p.quantity>0]
        if len(hits)==1:
            return _facts(hits[0]),'bot',hits[0].pk,False
    words=set(q.split())
    followup=q in YES or (bool(words & PRICE_STOCK) and words<=FOLLOW_WORDS)
    if (thread.bot_product_id or pinned) and followup:
        p=pinned or _public().filter(pk=thread.bot_product_id).first()
        if p:
            return _facts(p),'bot',p.pk,False
    product_page=re.fullmatch(r'/product/([1-9][0-9]{0,9})/',page)
    if product_page and q in {'هل هذا المنتج متوفر','هذا المنتج متوفر','هل هذا متوفر','كم سعر هذا المنتج','شكد سعر هذا المنتج'}:
        p=_public().filter(pk=int(product_page[1])).first()
        if p:
            return _facts(p),'bot',p.pk,False
    groups=_model_mentions(raw,q)
    if groups:
        if len(groups)==1 and len(groups[0][1])==1:
            p=groups[0][1][0]
            return _facts(p),'bot',p.pk,False
        if len(groups)==1 and not groups[0][1]:
            alt = _find(QUERY_SUFFIX.sub('',QUERY_PREFIX.sub('',q)).strip())
            if alt:
                return _present(thread, alt[:4], f'ما عندنا {groups[0][0]} بالضبط. أقرب البدائل:')
            if thread.bot_clarified:
                return TRANSFER,'waiting',None,False
            return f'ما لگيت الموديل {groups[0][0]} بالمتجر. راجعلي الكود أو اكتب اسم القطعة.','bot',None,True
        lines=[]
        for code,items in groups:
            if len(items)==1:
                lines.append(_short_facts(items[0]))
            elif items:
                lines.append(code+': '+'، '.join(_label(p) for p in items[:3]))
            else:
                lines.append(f'{code}: ما لگيت هذا الموديل')
        return '\n'.join(lines)+'\nإذا تقصد نسخة معيّنة، اكتب اسمها.','bot',None,True
    query=QUERY_SUFFIX.sub('',QUERY_PREFIX.sub('',q)).strip()
    if query:
        light=bool(words & {'ضو','الضو','ضوء','الضوء','ظلام','الظلام','مظلمة','مظلمه','مظلم'})
        if light and words & {'الغرفة','الغرفه','يقيس','اعرف','يعرف','يحس','حساس'}:
            p=_public().filter(name__icontains='photoresistor').filter(name__icontains='LDR').order_by('pk').first()
            if p and not thread.bot_clarified:
                return f'أقرب قطعة لهالشي هي المقاومة الضوئية LDR. تقصد هاي؟\n{p.get_absolute_url()}','bot',p.pk,True
        if PROJECT.search(' '+q+' '):
            parts=re.sub(r'(?:^|\s)(?:مشروع|مشاريع|مشروعي|مشروعنا|تخرج|التخرج|لمشروع|بمشروع)(?=\s|$)',' ',query).strip()
            items=_find(parts, raw) if parts else []
            if not items:
                return PROJECT_HELP,'waiting',None,False
            if items:
                return _present(thread, items)
        else:
            previous = _clean_query(_past_question(thread))
            reply = _search_reply(thread, query, previous)
            if reply:
                return reply
    if thread.bot_clarified:
        return TRANSFER,'waiting',None,False
    return CLARIFY,'bot',None,True



def _signal(thread_id, text=''):
    if not getattr(settings, 'PILOT_CHAT_WEB_PUSH', False):
        return
    from .views import send_admin_push
    send_admin_push(
        title='🙋 زبون ينتظر موظفاً',
        body=(text[:120] + '\n' if text else '') + 'افتح صندوق المحادثات حتى ترد على الزبون.',
        support_only=True, tag=f'chat-{thread_id}',
        url=reverse('admin:store_chatthread_changelist') + f'?t={thread_id}',
    )


def _notify_message(thread_id, who, text, title):
    """رسالة واردة: محادثة جديدة (حتى لو البوت يجيب) أو رد زبون بانتظار الموظف."""
    if not getattr(settings, 'PILOT_CHAT_WEB_PUSH', False):
        return
    try:
        from .views import send_admin_push
        send_admin_push(title=title, body=f'{who}: {text[:120]}', support_only=True, tag=f'chat-{thread_id}',
                        url=reverse('admin:store_chatthread_changelist') + f'?t={thread_id}')
    except Exception:
        logger.exception('chat message push failed')


# ------------------------------------------------------------ البوت والموظف
# الحالات: bot = البوت يجيب · waiting = حُوّلت للموظف ولم يرد بعد · human = الموظف يرد.
# التحويل نوعان (handoff_by):
#   customer — الزبون طلب موظفاً: يسكت البوت حتى يرد الموظف، أو تمرّ «مدة الانتظار» فيعود يساعد.
#   bot      — البوت لم يفهم أو السؤال يحتاج موظفاً: يُبلَّغ الموظف لكن البوت يبقى يجيب ما يقدر عليه.

EXPLICIT_HUMAN = re.compile(r'(?:^|\s)(?:موظف|بشري|انسان|اريد الدعم|الدعم الفني|كلمني|اكلم|احجي ويا|احچي ويا|ابي اكلم|تواصل مع)(?:\s|$)')
RESUMED_NOTE = 'موظف الدعم ما رد بعد — لحد ما يتوفر أحاول أساعدك 🤖 (تگدر ترجع للموظف من زر «👤 موظف»).'
TO_HUMAN = 'تمام، حوّلتك لموظف الدعم 👤 — يرد عليك هنا أول ما يتوفر. إذا تحب ترجع للبوت اضغط «🤖 البوت».'
TO_BOT = 'رجعت وياك 🤖 تفضّل اسأل عن أي قطعة، سعرها، توفرها أو التوصيل.'


def explicit_human(question):
    raw = question.strip()
    if raw in {'#', '＃', '♯'}:
        return True
    return bool(EXPLICIT_HUMAN.search(' ' + normalize(raw) + ' '))


def _last_staff_at(thread):
    return (ChatMessage.objects.filter(thread=thread, sender='admin', admin_user__isnull=False)
            .order_by('-id').values_list('created_at', flat=True).first())


def bot_turn(thread, now, conf):
    """هل يجيب البوت على رسالة الزبون الآن؟ يرجع (نعم/لا، ملاحظة تسبق الجواب)."""
    from datetime import timedelta
    state = thread.support_state
    if state == 'bot':
        return True, ''
    if state == 'waiting':
        if thread.handoff_by != 'customer' or not thread.handoff_at:
            return True, ''
        if now - thread.handoff_at >= timedelta(minutes=conf.bot_wait_minutes or 0):
            return True, RESUMED_NOTE
        return False, ''
    # human: الموظف رد — نسكت ما دام حاضراً
    last = _last_staff_at(thread)
    if last is None or now - last >= timedelta(minutes=conf.bot_staff_idle_minutes or 0):
        return True, ''
    return False, ''


def public_mode(thread):
    """ما يراه الزبون على الزر: bot أو human."""
    if thread.support_state == 'human' or (thread.support_state == 'waiting' and thread.handoff_by == 'customer'):
        return 'human'
    return 'bot'


@transaction.atomic
def record_message(thread_id, question, page=''):
    from django.utils import timezone

    from .models import SiteSettings
    # Locks the thread on PostgreSQL so a staff reply and bot reply cannot race.
    thread = ChatThread.objects.select_for_update().get(pk=thread_id)
    now = timezone.now()
    conf = SiteSettings.load()
    # محادثة جديدة = أول رسالة، أو عودة بعد إنهائها، أو بعد سكوت نصف ساعة
    fresh = (thread.is_closed or not thread.last_message_at
             or now - thread.last_message_at > timedelta(minutes=30)
             or not thread.messages.filter(sender='customer').exists())
    unread_before = thread.admin_unread
    message = ChatMessage.objects.create(thread=thread, sender='customer', text=question)
    messages = [message]
    updates = {'last_message_at': message.created_at, 'is_closed': False}
    if thread.is_closed:
        # محادثة أُنهيت ثم عاد الزبون: تبدأ من جديد مع البوت
        thread.support_state, thread.handoff_by, thread.handoff_at = 'bot', '', None
        thread.bot_product_id, thread.bot_clarified = None, False
        updates.update(support_state='bot', handoff_by='', handoff_at=None, bot_product_id=None, bot_clarified=False)
    state = thread.support_state
    signalled = False
    answer, note = bot_turn(thread, now, conf)
    if answer:
        text, new_state, product_id, clarified = _choose(thread, question, page)
        if new_state == 'waiting':
            by = 'customer' if explicit_human(question) else 'bot'
            if state != 'waiting' or by == 'customer':
                updates.update(handoff_at=now, handoff_by=by)
                signalled = True
                transaction.on_commit(lambda: _signal(thread_id, question))
            if by == 'customer':
                text = TO_HUMAN
            final = 'waiting'
        else:
            # الموظف ما زال مطالَباً بالرد إن كان الزبون قد طلبه — نُبقي العلامة
            final = 'waiting' if state == 'waiting' else 'bot'
            if note:
                updates['handoff_by'] = 'bot'     # عاد البوت يساعد؛ الموظف يبقى مُبلَّغاً
        if note:
            text = note + '\n' + text
        updates.update(support_state=final, bot_product_id=product_id, bot_clarified=clarified,
                       bot_choices=getattr(thread, '_new_choices', ''))
        messages.append(ChatMessage.objects.create(thread=thread, sender='admin', text=text))
        job = getattr(thread, '_llm_query', None)
        if job and final == 'bot':
            transaction.on_commit(lambda: _schedule_llm(thread_id, message.id, job))
    else:
        final = state
    if final in ('waiting', 'human'):
        updates['admin_unread'] = F('admin_unread') + 1
    if len(messages) == 2:
        updates['last_message_at'] = messages[-1].created_at
    ChatThread.objects.filter(pk=thread_id).update(**updates)
    who = thread.name or thread.phone or 'زائر'
    if not signalled:
        if final in ('waiting', 'human') and (unread_before == 0 or fresh):
            transaction.on_commit(lambda: _notify_message(thread_id, who, question, f'💬 رسالة من {who}'))
        elif fresh:
            transaction.on_commit(lambda: _notify_message(
                thread_id, who, question, '💬 زبون يراسل المتجر (البوت يجيبه)'))
    return messages


@transaction.atomic
def switch_mode(thread_id, mode):
    """زر الزبون: human = أريد موظفاً، bot = أرجع للبوت. يرجع رسائل التأكيد."""
    from django.utils import timezone
    thread = ChatThread.objects.select_for_update().get(pk=thread_id)
    now = timezone.now()
    if mode == 'human':
        if public_mode(thread) == 'human':
            return []
        msg = ChatMessage.objects.create(thread=thread, sender='admin', text=TO_HUMAN)
        ChatThread.objects.filter(pk=thread_id).update(
            support_state='waiting', handoff_at=now, handoff_by='customer', is_closed=False,
            admin_unread=F('admin_unread') + 1, last_message_at=msg.created_at)
        transaction.on_commit(lambda: _signal(thread_id, 'ضغط زر «موظف»'))
        return [msg]
    if public_mode(thread) == 'bot' and thread.support_state == 'bot':
        return []
    msg = ChatMessage.objects.create(thread=thread, sender='admin', text=TO_BOT)
    ChatThread.objects.filter(pk=thread_id).update(
        support_state='bot', handoff_at=None, handoff_by='', bot_clarified=False, is_closed=False,
        last_message_at=msg.created_at)
    return [msg]
