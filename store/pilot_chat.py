import math
import re

from django.conf import settings
from django.db import transaction
from django.db.models import F, Q
from django.urls import reverse

from .local_search import normalize, rank
from .models import ChatMessage, ChatThread, Course, Product

TRANSFER = 'حوّلت رسالتك لفريق الدعم. يردّون عليك هنا أول ما يتوفرون.'
CLARIFY = 'تگدر تكتب اسم القطعة أو رقمها، أو تگلي شنو تريد تسوي بيها؟'
STOP = re.compile(r'\b(موظف|بشري|انسان|الدعم|دعم|مشكلة|مشكله|شكوى|استرجاع|استبدال|الغاء|ضمان|طلباتي|طلبي)\b')
TECH = re.compile(r'\b(?:يصلح|توافق|يتوافق|التركيب|تحترق|يحترق|فولتية|فولتيه|شلون اربط|شلون اوصل|شلون اشبك|الربط|(?:ت|ي)شتغل (?:ويه|ويا|مع|على))\b')
SHIPPING = re.compile(r'\b(?:التوصيل|التوصيله|توصيل|توصلون|يصل الطلب|الشحن|تشحنون)\b')
TRAINING = re.compile(r'\b(?:دوره|دورة|دورات|كورس|كورسات|تدريب|اسجل|التسجيل)\b')
SKU = re.compile(r'\b(?:(?:sku|كود|رمز|رقم)(?:\s+(?:الماده|المادة|القطعه|القطعة|الصنف|المنتج))?\s+)([0-9]{1,12})\b')
GREET = {'السلام عليكم','سلام عليكم','هلا','هلو','مرحبا','صباح الخير','مساء الخير','اهلا'}
YES = {'نعم','اي','اي نعم','صح','صحيح','هذا هو','هي نفسها','تمام هاي'}
FOLLOW_WORDS = set('زين تمام اي نعم اوكي ها هاي هذي هذا هو هي وهو وهي بعد بعده بعدها اكو بعدكم هسه هسا حاليا اليوم شكد كم بكم السعر سعر سعرها سعره سعرهم متوفر متوفره متوفرة متوافر متوافره موجود موجودة موجوده موجودين عندكم منها منه المبلغ'.split())
PRICE_STOCK = set('شكد كم بكم السعر سعر سعرها سعره سعرهم المبلغ متوفر متوفره متوفرة متوافر متوافره موجود موجودة موجوده موجودين اكو'.split())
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


def _choose(thread,question,page=''):
    raw=question.split('\n',1)[-1] if question.startswith('📌 ') else question
    raw=raw.translate(str.maketrans('٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹','01234567890123456789'))
    q=normalize(raw)
    if raw.strip() in {'#','＃','♯'}:
        return TRANSFER,'waiting',None,False
    if re.search(r'\b(?:بالجملة|بالجمله|الجملة|الجمله|جملة|جمله|المخزون|مخزون|مخزونكم|كمية|كميه|الكمية|الكميه|كم قطعة|كم قطعه|شكد قطعة|شكد باقي|كم باقي)\b|(?<![-\w])[0-9]{1,6}\s*(?:قطعة|قطعه|قطع|حبة|حبه|حبات|بيس)\b', q):
        return 'حوّلت استفسارك لفريق الدعم حتى يتابعون وياك تفاصيل الطلب.','waiting',None,False
    if STOP.search(q) or TECH.search(q):
        return TRANSFER,'waiting',None,False
    if q in GREET:
        return 'هلا بيك! آني مساعد المتجر الآلي. شنو تدور عليه؟','bot',thread.bot_product_id,thread.bot_clarified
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
    if thread.bot_product_id and followup:
        p=_public().filter(pk=thread.bot_product_id).first()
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
        first=list(_public().filter(Q(name__iexact=query)|Q(sku__iexact=query)).order_by('name','pk')[:4])
        ranked=rank(query,_public(),4,'featured') if not first else (first,False)
        if ranked:
            items,related=ranked
            if len(items)==1 and not related:
                return _facts(items[0]),'bot',items[0].pk,False
            if len(items)==1 and not thread.bot_clarified:
                p=items[0]
                return f'أقرب قطعة لكلامك هي {_label(p)}. تقصد هاي القطعة؟\n{p.get_absolute_url()}','bot',p.pk,True
            if len(items)>1 and not thread.bot_clarified:
                choices='، '.join(_label(p) for p in items[:3])
                return f'لگيت أكثر من قطعة: {choices}. شنو الموديل اللي تقصده؟','bot',None,True
    if thread.bot_clarified:
        return TRANSFER,'waiting',None,False
    return CLARIFY,'bot',None,True



def _signal(thread_id):
    if not getattr(settings, 'PILOT_CHAT_WEB_PUSH', False):
        return
    from .views import send_admin_push
    send_admin_push(
        title='دردشة المتجر: زبون ينتظر الدعم',
        body='افتح صندوق المحادثات حتى ترد على الزبون.',
        support_only=True,
        url=reverse('admin:store_chatthread_changelist') + f'?t={thread_id}',
    )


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
    message = ChatMessage.objects.create(thread=thread, sender='customer', text=question)
    messages = [message]
    updates = {'last_message_at': message.created_at, 'is_closed': False}
    if thread.is_closed:
        # محادثة أُنهيت ثم عاد الزبون: تبدأ من جديد مع البوت
        thread.support_state, thread.handoff_by, thread.handoff_at = 'bot', '', None
        thread.bot_product_id, thread.bot_clarified = None, False
        updates.update(support_state='bot', handoff_by='', handoff_at=None, bot_product_id=None, bot_clarified=False)
    state = thread.support_state
    answer, note = bot_turn(thread, now, conf)
    if answer:
        text, new_state, product_id, clarified = _choose(thread, question, page)
        if new_state == 'waiting':
            by = 'customer' if explicit_human(question) else 'bot'
            if state != 'waiting' or by == 'customer':
                updates.update(handoff_at=now, handoff_by=by)
                transaction.on_commit(lambda: _signal(thread_id))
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
        updates.update(support_state=final, bot_product_id=product_id, bot_clarified=clarified)
        messages.append(ChatMessage.objects.create(thread=thread, sender='admin', text=text))
    else:
        final = state
    if final in ('waiting', 'human'):
        updates['admin_unread'] = F('admin_unread') + 1
    if len(messages) == 2:
        updates['last_message_at'] = messages[-1].created_at
    ChatThread.objects.filter(pk=thread_id).update(**updates)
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
        transaction.on_commit(lambda: _signal(thread_id))
        return [msg]
    if public_mode(thread) == 'bot' and thread.support_state == 'bot':
        return []
    msg = ChatMessage.objects.create(thread=thread, sender='admin', text=TO_BOT)
    ChatThread.objects.filter(pk=thread_id).update(
        support_state='bot', handoff_at=None, handoff_by='', bot_clarified=False, is_closed=False,
        last_message_at=msg.created_at)
    return [msg]
