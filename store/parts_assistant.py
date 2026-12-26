"""مساعد القطع في لوحة الإدارة — نسخة الموظف من بوت الموقع.

يستعمل نفس محرّك البحث (الكلمات والمرادفات الدارجة + البحث بالمعنى) لكن للموظف:
- سؤال أو وصف («شي يقيس المسافة»، «DHT22 متوفر؟») ← اقتراحات مع الكمية بالمخزن والسعر.
- قائمة مواد بأعدادها ← لكل سطر: القطعة المطابقة، متوفرة أو لا، سعرها والمجموع،
  وبدائل متوفرة قريبة لما لا يتوفر — جاهزة للنسخ إلى الزبون أو الطباعة.

يبحث في كل منتجات المحل غير المحذوفة، حتى المخفية عن الموقع (مع تأشيرها)،
لأن المحل يبيعها بالحاسبات والهاتف.
"""
import json
import re
import threading
from dataclasses import dataclass, field

from django.contrib import admin
from django.http import HttpResponseForbidden, JsonResponse
from django.template.response import TemplateResponse
from django.urls import reverse
from django.views.decorators.http import require_POST

from . import local_search as ls
from .models import Product, SiteSettings

MAX_LINES = 150
_DIGITS = str.maketrans('٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹٫', '01234567890123456789.')

# ------------------------------------------------------------------ المفردات
# وظيفة القطعة ← أسماؤها (يكمل مرادفات بوت الموقع: «شي يقرا البطاقة»، «يكشف النار»…)
_FUNCTION_WORDS = (
    ('بصمه بصمات', 'fingerprint'), ('بطاقه كارت', 'rfid rc522 nfc card'), ('لهب نار حريق', 'flame fire'),
    ('خط مسار', 'line tracking tcrt5000'), ('لون الوان', 'color colour tcs3200 tcs230'),
    ('وزن', 'load cell hx711 weight'), ('دوران', 'encoder rotary'), ('ذاكره', 'sd card memory'),
    ('موبايل تلفون هاتف', 'bluetooth wifi hc05 esp32'), ('شمسي شمسيه', 'solar'), ('ليزر', 'laser'),
    ('معادن معدن', 'metal'), ('ميلان تسارع جيروسكوب', 'mpu6050 gyroscope accelerometer tilt'),
    ('ضغط', 'pressure bmp280 bmp180'), ('هواء', 'air mq135'), ('كحول', 'alcohol mq3'),
    ('عضلات عضله', 'emg muscle'), ('قلب', 'heart pulse max30100 ad8232'), ('اكسجين', 'spo2 oximeter max30100 max30102'),
    ('سرعه', 'speed'), ('سرعت', 'speed'), ('اشعه انفرارد', 'ir infrared'), ('كهرباء', 'relay power'),
    ('تغذيه باور', 'power supply'), ('بلوتوث', 'bluetooth hc05 hc06'), ('صوتي', 'sound'),
    ('مقياس', 'meter'), ('عجله عجلات تاير', 'wheel'), ('روبوت', 'robot'), ('سياره', 'car'),
    ('ترانسفورمر محوله', 'transformer'), ('فيوز', 'fuse'), ('مفتاح سويج سويچ', 'switch'),
    ('حاضنه', 'holder'), ('قاعده', 'base holder'), ('شريحه', 'chip ic'), ('ايسي', 'ic'),
    ('اتجاه اتجاهين يعكس عكس', 'l298n bridge driver'), ('درايفر', 'driver'),
    ('اوليد اولد', 'oled'), ('ليثيوم', 'lithium li ion lipo'), ('موسفت', 'mosfet'), ('كرستال كريستال', 'crystal'),
    ('انكودر', 'encoder'), ('جايروسكوب جيرو', 'mpu6050 gyroscope gyro'), ('قصدير', 'solder tin'),
    ('هيكل شاسيه', 'chassis'), ('نيوبكسل', 'ws2812 neopixel'), ('لوكس', 'lux bh1750'),
)
# وصف الفائدة ← نوع القطعة: (كلمات الفعل، كلمات الموضوع، أسماء القطعة). يكفي أن تظهر كلمة من
# كل مجموعة؛ مجموعة فارغة = لا شرط. كلمات الوصف نفسها تُحذف حتى لا تطغى على النتيجة.
_INTENTS = (
    ('تشغل يشغل تشغيل اشغل اطفي اطفاء تطفي يطفي تحكم اتحكم يتحكم افصل يفصل فصل', '220 جهاز اجهزه كهرباء لمبه مصباح مكيف براد سخان', 'relay'),
    ('اتجاه اتجاهين يعكس عكس اعكس سرعه سرعت', 'ماطور محرك موتور ماطورات motor', 'l298n driver'),
    ('يخفض تخفيض اخفض انزل ينزل نزل تنزيل يقلل', 'فولتيه فولت جهد volt voltage', 'buck lm2596 down'),
    ('يرفع رفع ارفع تعلي يعلي', 'فولتيه فولت جهد volt voltage', 'boost up'),
    ('شحن يشحن اشحن تشحن', 'بطاريه بطاريات ليثيوم 18650 lithium', 'tp4056 charging charger'),
    ('يعرض اعرض عرض تعرض اكتب يكتب', 'كتابه رقم ارقام قراءه قراءات نص', 'lcd oled display'),
    ('يصدر ينبه تنبيه اسمع يطلع', 'صوت صوته انذار', 'buzzer'),
    ('يحسب احسب عد يعد', 'اشخاص ناس داخلين الداخلين خطوات', 'ir pir counter'),
    ('', 'مستوى منسوب', 'level float'),
)
# عبارات دارجة من عدة كلمات ← رمز واحد (تُطبّق على سؤال الموظف فقط)
_PHRASES = (
    ('ال سي دي', 'lcd'), ('تي اف تي', 'tft'), ('نود ام سي يو', 'nodemcu'), ('يو اس بي', 'usb'),
    ('ستيب داون', 'buck'), ('ستب داون', 'buck'), ('ستيب اب', 'boost'), ('ستب اب', 'boost'),
    ('ار جي بي', 'rgb'), ('جي اس ام', 'gsm'), ('ار تي سي', 'rtc'), ('بي اي ار', 'pir'),
    ('دي سي', 'dc'), ('اي سي', 'ic'), ('اي ار', 'ir'), ('اس دي', 'sd'), ('ار اف', 'rf'),
)
# عكس المرادفات: الإنكليزي ← العربي (قطع اسمها عربي فقط مثل «متسعة 104»)
_EN_TO_AR = {
    'capacitor': 'متسعه', 'resistor': 'مقاومه', 'potentiometer': 'مقاومه متغيره', 'pot': 'مقاومه متغيره',
    'wire': 'سلك اسلاك', 'battery': 'بطاريه', 'charger': 'شاحن', 'sensor': 'حساس', 'motor': 'محرك ماطور',
    'speaker': 'سماعه', 'switch': 'مفتاح', 'button': 'زر', 'holder': 'حاضنه حامل', 'screen': 'شاشه',
    'display': 'شاشه', 'module': 'مديول', 'board': 'بورد لوحه', 'buzzer': 'بزر طنان', 'crystal': 'كرستال',
    'trimmer': 'مقاومه متغيره', 'variable': 'متغيره', 'transformer': 'محوله', 'fan': 'مروحه', 'pump': 'مضخه',
    'lithium': 'ليثيوم', 'wheel': 'عجله عجلات', 'chassis': 'هيكل', 'oled': 'اوليد',
}
# كلمات عامة: تُحسب بوزن خفيف (لا تكفي وحدها للمطابقة)
_GENERIC = set('module مديول موديول وحده board بورد لوحه sensor حساس kit طقم كت dc digital رقمي '
               'electronic الكتروني for with and the of new type original اصلي high quality'.split())
# كلمات لا معنى لها في سطر قائمة
_LINE_STOP = set('pcs pc piece pieces qty quantity no nos unit units each x عدد العدد قطعه قطع حبه حبات '
                 'الكميه كميه number item items بيس يقيس قياس يكشف كشف يحس يتحسس يستشعر يحدد يعرف تقيس تكشف '
                 'تحس احتاج نحتاج يحتاج'.split())
_HEADER_WORDS = set('no sno s.no # item items component components part parts name description qty quantity '
                    'price total unit amount ت تسلسل المواد الماده ماده المكون المكونات القطعه القطع اسم '
                    'الكميه العدد السعر المجموع الوصف قائمه مواد'.split())
_ACCESSORY = ls._ACCESSORY | set('mount stand bracket heatsink cooling حامل قاعده تثبيت مبرد'.split())
# وحدات القيم: رقم ملتصق بها ليس رمز موديل
_UNIT_ONLY = re.compile(
    r'^\d+(?:\.\d+)?(?:v|vac|vdc|a|ma|mah|w|kw|hz|khz|mhz|ghz|mm|cm|m|uf|nf|pf|mf|k|r|ohm|kg|g|rpm|awg|pin|pins|p|ch|s|'
    r'mw|db|in|inch|deg|t|x)$')
_CODE_RX = re.compile(r'(?<![a-z0-9])[a-z0-9]+(?:[-_./][a-z0-9]+)*(?![a-z0-9])')
_RES_RX = re.compile(
    r'(?<![\d.])(\d+(?:\.\d+)?)\s*(?:(k|m)(?:\s*(?:ohm|ohms|اوم))?|(r|ohm|ohms|اوم)|(كيلو)(?:\s*اوم)?|(ميغا|ميكا|ميجا)\s*اوم)'
    r'(?![a-z0-9])')
_RES_4K7 = re.compile(r'(?<![\d.])(\d+)([kmr])(\d)(?![a-z0-9])')
_CAP_RX = re.compile(r'(?<![\d.])(\d+(?:\.\d+)?)\s*(pf|nf|uf|mf|مايكرو\s*فاراد|نانو\s*فاراد|بيكو\s*فاراد)(?![a-z])')
_MERGE_RX = re.compile(r'(?<![a-z0-9])([a-z]{2,5})[\s-]+(\d{1,4}[a-z]?)(?![a-z0-9])')


def _stem(word):
    word = ls._root(word)
    if word.isascii() and len(word) > 3 and word.endswith('s') and not word.endswith('ss'):
        word = word[:-1]
    return word


def _build_syn():
    syn = {}

    def add(ar_words, en_words):
        ar = {_stem(ls._kw_norm(w)) for w in ar_words.split()}
        en = {_stem(w) for w in ls._kw_norm(en_words).split()}
        for w in ar:
            syn.setdefault(w, set()).update(en, ar - {w})
    for ar, en in ls._SYNONYMS:
        add(ar, en)
    for ar, en in _FUNCTION_WORDS:
        add(ar, en)
    for en, ar in _EN_TO_AR.items():
        syn.setdefault(_stem(en), set()).update(_stem(ls._kw_norm(w)) for w in ar.split())
    return syn


_SYN = _build_syn()


# ------------------------------------------------------------------ القيم والرموز
def _canon_ohms(value):
    if value >= 1e6:
        return f'{value / 1e6:g}m'
    if value >= 1e3:
        return f'{value / 1e3:g}k'
    return f'{value:g}r'


def _cap_code(pf):
    """قيمة المتسعة بالبيكوفاراد ← رمزها المطبوع (100nF ← 104)."""
    if pf < 10:
        return None
    digits = f'{pf:.0f}'
    if len(digits) > 11:
        return None
    return digits[:2] + str(len(digits) - 2)


def _values(text):
    """القيم الكهربائية بصيغة موحّدة: {'res': {...}, 'cap': {...}} ومعها رموز المتسعات."""
    raw = text
    res, cap, extra = set(), set(), set()
    for m in _RES_4K7.finditer(raw):
        mult = {'k': 1e3, 'm': 1e6, 'r': 1}[m[2]]
        res.add(_canon_ohms(float(f'{m[1]}.{m[3]}') * mult))
    for m in _RES_RX.finditer(raw):
        num = float(m[1])
        if m[2]:
            # «10m» بدون أوم = عشرة أمتار؛ الميغا تحتاج M كبيرة أو كلمة أوم
            if m[2] == 'm' and 'ohm' not in m[0] and 'اوم' not in m[0]:
                continue
            num *= 1e3 if m[2] == 'k' else 1e6
        elif m[4]:
            num *= 1e3
        elif m[5]:
            num *= 1e6
        res.add(_canon_ohms(num))
    for m in _CAP_RX.finditer(raw):
        unit = m[2].replace(' ', '')
        mult = {'pf': 1, 'nf': 1e3, 'uf': 1e6, 'mf': 1e6}.get(unit[:2], 0)
        if not mult:
            mult = 1e6 if unit.startswith('مايكرو') else 1e3 if unit.startswith('نانو') else 1
        pf = float(m[1]) * mult
        cap.add(f'{pf / 1e6:g}uf' if pf >= 1e6 else f'{pf / 1e3:g}nf' if pf >= 1e3 else f'{pf:g}pf')
        code = _cap_code(pf)
        if code:
            extra.add(code)
    return res, cap, extra


def _prep(text):
    """نص بحروف صغيرة وأرقام لاتينية، وأوم/مايكرو موحّدة — قبل استخراج القيم والرموز."""
    text = str(text or '').translate(_DIGITS)
    text = text.replace('Ω', ' ohm ').replace('µ', 'u').replace('μ', 'u').replace('×', 'x').replace('✕', 'x')
    text = text.replace('أوم', 'اوم').replace('آوم', 'اوم')
    # «1M» بحرف كبير = ميغا أوم (حرف m الصغير غالباً متر)
    text = re.sub(r'(?<![\d.])(\d+(?:\.\d+)?)\s*M(?![a-zA-Z])', r'\1 m ohm', text)
    return text.lower()


def _code_key(token):
    return re.sub(r'[^a-z0-9]', '', token)


def _codes(prepped):
    """رموز الموديلات (HC-SR04، DHT22، 16x2) والأرقام الطويلة (18650، 1602).
    يرجع (الرموز {المفتاح: النص الأصلي}، الأرقام)."""
    codes, nums = {}, set()
    for m in _CODE_RX.finditer(prepped):
        tok = m.group()
        key = _code_key(tok)
        if len(key) < 3 or _UNIT_ONLY.match(key) or _UNIT_ONLY.match(tok):
            continue
        has_alpha = any(c.isalpha() for c in key)
        has_digit = any(c.isdigit() for c in key)
        if has_alpha and has_digit:
            codes.setdefault(key, tok)
        elif has_digit and key.isdigit() and 3 <= len(key) <= 6:
            nums.add(key)
    return codes, nums


_NOT_PREFIX = set('to and for of in on ohm pcs pc with qty no led lcd usb pin pins type x mm cm'.split())


_COUNT_RX = re.compile(r'(?<![a-z0-9.])(\d{1,2})[\s-]*(channels?|ch|ways?|pins?|keys?|digits?|ports?|bits?|axis|cells?|gangs?|slots?|buttons?)(?![a-z])')


def _merges(prepped):
    """«DHT 11»، «HC 05»، «1 channel» مكتوبة بمسافة: (الرمز المدموج، جزء، جزء) — تُعتمد إن وُجدت بمنتج."""
    out = []
    for m in _MERGE_RX.finditer(prepped):
        if m[1] in _NOT_PREFIX or _UNIT_ONLY.match(m[2]):
            continue
        out.append((m[1] + m[2], m[1], m[2]))
    for m in _COUNT_RX.finditer(prepped):
        word = m[2][:-1] if m[2].endswith('s') and m[2] not in ('axis',) else m[2]
        out.append((m[1] + word, word, m[1]))
    return out


def _family(code):
    m = re.match(r'[a-z]+', code)
    return m.group() if m and len(m.group()) >= 2 else ''


# ------------------------------------------------------------------ فهرس المنتجات
@dataclass
class Entry:
    pk: int
    name: str
    sku: str
    quantity: int
    price: float
    reviewed: bool
    uuid: str = ''
    checked: bool = False                          # مؤكَّد يدوياً ببطاقات التدقيق
    words: set = field(default_factory=set)       # كلمات الاسم (جذور) + القيم + الرموز
    head: set = field(default_factory=set)        # أول كلمات الاسم
    kind: set = field(default_factory=set)        # نوع القطعة (آخر كلمة إنكليزية/أول كلمة عربية)
    text: set = field(default_factory=set)        # كلمات الوصف والمواصفات والتصنيف
    compact: str = ''                              # الاسم حروفاً وأرقاماً متصلة
    spaced: str = ''                               # الاسم بلا رموز والكلمات مفصولة
    codes: set = field(default_factory=set)
    families: set = field(default_factory=set)
    res: set = field(default_factory=set)
    cap: set = field(default_factory=set)
    nwords: int = 0


_FEATURES = {}
_FEATURES_LOCK = threading.Lock()


_FOR_AR = re.compile(r'(?:^|\s)(?:لل|ل)(?:اردوينو|اردينو|راسبيري|راسبري|نانو|اونو|ميكا)(?=\s|$)')


def _split_for(part):
    """«Case for Arduino Uno» ← (Case، for Arduino Uno): ما بعد «for/لأردوينو» توافق لا هوية."""
    m = re.search(r'\sfor\s', part) or _FOR_AR.search(part)
    if not m:
        return part, ''
    return part[:m.start()], part[m.start():]


def _kind_words(part):
    """نوع القطعة: آخر كلمة إنكليزية (… Li-ion Battery) وأول كلمة عربية (بطارية …)."""
    part = re.sub(r'\([^)]*\)', ' ', part)
    part = re.split(r'\s[-–—]\s|,', part)[0]
    words = [_stem(w) for w in ls._kw_norm(part).split()]
    arabic = [w for w in words if any('\u0600' <= c <= '\u06ff' for c in w)]
    latin = [w for w in words if w.isascii() and not any(c.isdigit() for c in w) and len(w) > 1]
    out = set()
    if arabic:
        out.add(arabic[0])
    if latin:
        out.add(latin[-1])
    return out


def _features(row):
    sig = (row['name'], row['sku'] or '', row['legacy_name'] or '', len(row['description'] or ''),
           row['category__name'] or '')
    with _FEATURES_LOCK:
        hit = _FEATURES.get(row['pk'])
    if hit and hit[0] == sig:
        return hit[1]
    own, compat = [], []
    head, kind = set(), set()
    for part in str(row['name']).split(' | ')[:2]:
        hp = _prep(part)
        hp = hp.replace('ة', 'ه').replace('أ', 'ا').replace('إ', 'ا').replace('آ', 'ا')
        mine, other = _split_for(hp)
        own.append(mine)
        compat.append(other)
        hw = [_stem(w) for w in ls._kw_norm(mine).split()]
        head |= set(hw[:3]) | set(_codes(' '.join(mine.split()[:3]))[0])
        kind |= _kind_words(mine)
    prepped = ' | '.join(own)
    res, cap, extra = _values(prepped)
    codes, nums = _codes(prepped)
    codes = set(codes)
    words = {_stem(w) for w in ls._kw_norm(prepped).split()} | res | cap | extra | codes | nums
    desc = ' '.join(str(x) for x in (' '.join(compat), row['description'], row['category__name'] or '',
                                     row['legacy_name'] or '',
                                     json.dumps(row['specifications'] or {}, ensure_ascii=False)))
    dprep = _prep(desc)
    text = {_stem(w) for w in ls._kw_norm(dprep).split()} | set(_codes(dprep)[0])
    feats = {
        'words': words, 'text': text, 'head': head, 'kind': kind,
        'compact': re.sub(r'[^a-z0-9]', '', prepped),
        # نفس الاسم لكن الكلمات مفصولة بمسافة: «18650 3.7V» لا تصير «186503.7v»
        'spaced': ' '.join(re.sub(r'[^a-z0-9]', '', t) for t in prepped.split()),
        'codes': codes, 'families': {_family(c) for c in codes} - {''},
        'res': res, 'cap': cap, 'nwords': len(ls._kw_norm(prepped).split()),
    }
    with _FEATURES_LOCK:
        _FEATURES[row['pk']] = (sig, feats)
    return feats


def catalog():
    """كل المنتجات غير المحذوفة: الكمية والسعر يُقرآن طازجين في كل طلب، والكلمات تُخزَّن."""
    from .stock_check import card_verified_ids
    checked = card_verified_ids()
    rows = Product.objects.visible().values(
        'pk', 'uuid', 'name', 'sku', 'description', 'specifications', 'category__name', 'quantity', 'sell_price',
        'reviewed', 'legacy_name')
    out = []
    for r in rows:
        out.append(Entry(pk=r['pk'], name=r['name'], sku=r['sku'] or '', quantity=r['quantity'] or 0,
                         price=float(r['sell_price'] or 0), reviewed=bool(r['reviewed']),
                         uuid=str(r['uuid'] or ''), checked=r['pk'] in checked, **_features(r)))
    return out


# ------------------------------------------------------------------ تحليل الطلب
@dataclass
class Group:
    root: str
    alts: set
    kind: str      # code | num | value | word | generic


@dataclass
class Query:
    text: str
    groups: list
    res: set
    cap: set
    merges: list
    asked: set = field(default_factory=set)


_WEIGHT = {'code': 8, 'intent': 8, 'num': 5, 'value': 6, 'word': 3, 'generic': 1}
_RESISTOR = {'resistor', 'مقاومه', 'ohm', 'اوم'}


def analyze(text):
    prepped = _prep(text)
    for phrase, token in _PHRASES:
        prepped = re.sub(r'(?<!\S)' + phrase + r'(?!\S)', token, prepped)
    res, cap, extra = _values(prepped)
    codes, nums = _codes(prepped)
    groups, consumed = [], set()
    for key, tok in sorted(codes.items()):
        groups.append(Group(key, {key} | _SYN.get(key, set()), 'code'))
        consumed |= set(re.findall(r'[a-z0-9]+', tok)) | {key}
    words_src = _RES_RX.sub(' ', _CAP_RX.sub(' ', prepped))
    plain = {_stem(w) for w in ls._kw_norm(words_src).split()}
    # «Resistor 220» بلا وحدة = 220 أوم
    if not res and plain & _RESISTOR:
        for n in list(nums):
            res.add(_canon_ohms(float(n)))
            nums.discard(n)
    for v in sorted(res):
        groups.append(Group(v, {v}, 'value'))
    for v in sorted(cap):
        groups.append(Group(v, {v} | extra, 'value'))
    for n in sorted(nums):
        if n in extra or n in consumed:
            continue
        groups.append(Group(n, {n} | _SYN.get(n, set()), 'num'))
        consumed.add(n)
    # الكلمات (بعد حذف القيم والرموز حتى لا تتكرر)
    for word in ls._kw_norm(words_src).split():
        if word in ls._KW_STOP or word in _LINE_STOP or len(word) < 2:
            continue
        root = _stem(word)
        if root in ls._KW_STOP or root in _LINE_STOP or root in consumed or root.isdigit():
            continue
        alts = {root} | _SYN.get(root, set())
        # حرف ملتصق: «ونانو»، «بسرعة»، «لماطور»
        if root[:1] in ('و', 'ب', 'ل') and len(root) >= 4 and root not in _SYN:
            rest = _stem(root[1:])
            if root[0] == 'و' or rest in _SYN:
                alts |= {rest} | _SYN.get(rest, set())
                if rest in _SYN:
                    root = rest
        short_code = len(root) <= 2 and any(c.isdigit() for c in root)      # R3، V2
        kind = 'generic' if root in _GENERIC or short_code else 'word'
        if all(alts != g.alts for g in groups):
            groups.append(Group(root, alts, kind))
    groups = _intent(groups)[:10]
    asked = set()
    for g in groups:
        asked |= g.alts | {g.root}
    return Query(text=text, groups=groups, res=res, cap=cap, merges=_merges(prepped), asked=asked)


_PLATFORMS = {'arduino', 'اردوينو', 'esp32', 'raspberry', 'راسبيري'}


def _intent(groups):
    roots = {g.root for g in groups}
    for verbs, topics, tokens in _INTENTS:
        v = {_stem(ls._kw_norm(w)) for w in verbs.split()}
        t = {_stem(ls._kw_norm(w)) for w in topics.split()}
        hit_v, hit_t = roots & v, roots & t
        if (not v or hit_v) and hit_t:
            alts = {_stem(w) for w in tokens.split()}
            kept = [g for g in groups if g.root not in hit_v | hit_t]
            # «من الاردوينو» هنا يصف الاستعمال لا القطعة
            kept = [Group(g.root, g.alts, 'generic') if g.alts & _PLATFORMS else g for g in kept]
            return [Group('~' + tokens.split()[0], alts, 'intent')] + kept
    return groups


def _apply_merges(q, entries):
    """«DHT 11» ← رمز DHT11 إن كان موجوداً بأحد المنتجات (وإلا تبقى الكلمتان كما هما)."""
    for key, letters, digits in q.merges:
        if any(g.kind == 'code' and g.root == key for g in q.groups):
            continue
        if any(key in e.words or key in e.compact for e in entries):
            q.groups = [g for g in q.groups if g.root not in (letters, digits)]
            q.groups.insert(0, Group(key, {key}, 'code'))
            q.asked.add(key)
        elif not any(digits in g.alts for g in q.groups):
            # «Raspberry Pi 4» وما عندنا Pi 4: الرقم يبقى شرطاً حتى لا تُطابق ملحقات الراسبيري
            q.groups.append(Group(digits, {key}, 'num'))


def _typo_fix(query, vocab):
    """كلمة لا توجد في أي اسم: أقرب كلمة إملائياً (حساص ← حساس، ardiuno ← arduino)."""
    import difflib
    for g in query.groups:
        if g.kind in ('word', 'generic') and not (g.alts & vocab) and len(g.root) >= 4:
            for fix in difflib.get_close_matches(g.root, vocab, n=2, cutoff=0.74):
                g.alts |= {fix} | _SYN.get(fix, set())


@dataclass
class Scored:
    entry: Entry
    score: float
    cover: float
    strict: bool     # كل الرموز مطابقة ولا تعارض بالقيمة
    family: bool     # من نفس عائلة الرمز المطلوب (DHT11 لمن طلب DHT22)
    name_hits: int
    accessory: bool = False   # ملحق لم يُطلب (علبة، كيبل، حامل…)


def _score(e, q):
    score = got = total = 0.0
    strict, family, name_hits = True, False, 0
    for g in q.groups:
        w = _WEIGHT[g.kind]
        total += w
        in_name = bool(g.alts & e.words)
        if not in_name and g.kind in ('code', 'num'):
            in_name = any(_in_compact(a, e) for a in g.alts)
        if in_name:
            score += (w + (1 if g.kind == 'word' and g.root in e.words else 0) + (1 if g.alts & e.head else 0)
                      + (2 if g.kind == 'word' and g.alts & e.kind else 0))
            got += w
            if g.kind != 'generic':
                name_hits += 1
        elif g.alts & e.text:
            score += 1
            got += w * 0.35
            if g.kind == 'code':
                strict = False
        else:
            if g.kind == 'code':
                strict = False
                if _family(g.root) and _family(g.root) in e.families:
                    family = True
                    score += 3
            elif g.kind in ('value', 'intent'):
                strict = False
    if q.res and e.res and not (q.res & e.res):
        strict = False
    if q.cap and e.cap and not (q.cap & e.cap):
        strict = False
    extra_acc = (e.words & _ACCESSORY) - q.asked
    score -= 3 * len(extra_acc)
    if extra_acc:
        strict = False
    cover = got / total if total else 0.0
    return Scored(e, score, cover, strict, family, name_hits, bool(extra_acc))


def _in_compact(alt, e):
    if len(alt) < 3:
        return False
    if alt.isdigit():
        # 830 لا يطابق «0.8-30V»: الرقم يجب ألا يلتصق بأرقام أخرى
        return re.search(r'(?<!\d)' + alt + r'(?!\d)', e.spaced) is not None
    return alt in e.compact


def _order_key(s):
    e = s.entry
    return (round(s.cover, 2), s.score, e.quantity > 0, e.price > 0, e.reviewed, -e.nwords, -e.pk)


def rank_entries(q, entries):
    """كل المنتجات مرتّبة للطلب: (المطابقة، البدائل المحتملة)."""
    _apply_merges(q, entries)
    if not q.groups:
        return [], []
    vocab = set().union(*(e.words for e in entries)) if entries else set()
    _typo_fix(q, vocab)
    scored = [_score(e, q) for e in entries]
    has_core = any(g.kind != 'generic' for g in q.groups)
    matches = [s for s in scored if s.strict and s.cover >= 0.6 and s.score >= 3 and (s.name_hits or not has_core)]
    matches.sort(key=_order_key, reverse=True)
    near = [s for s in scored if s not in matches and (s.name_hits or s.family) and s.score >= 3]
    near.sort(key=lambda s: (not s.accessory, s.family, round(s.cover, 2), s.score, s.entry.quantity > 0,
                             -s.entry.nwords), reverse=True)
    return matches, near


def _semantic(text, entries):
    """بحث بالمعنى من محرك الموقع (يفهم الوصف «شي يحسب الناس الداخلين») — إن كان مفعّلاً."""
    try:
        found = ls.rank(text, Product.objects.visible(), 6, 'featured')
    except Exception:
        return []
    if not found:
        return []
    by_pk = {e.pk: e for e in entries}
    return [by_pk[p.pk] for p in found[0] if p.pk in by_pk]


# ------------------------------------------------------------------ الإخراج
def _label(name):
    """الجزء الإنكليزي من «English | عربي» (أو الاسم كله)."""
    parts = [p.strip() for p in str(name).split(' | ')]
    return parts[0] if parts and parts[0] else str(name)


def _ar(name):
    parts = [p.strip() for p in str(name).split(' | ')]
    return parts[1] if len(parts) > 1 else ''


def item(e, confidence=''):
    return {
        'id': e.pk, 'uuid': e.uuid, 'name': _label(e.name), 'ar': _ar(e.name), 'full': e.name, 'sku': e.sku,
        'stock': e.quantity, 'price': int(round(e.price)) if e.price > 0 else 0, 'hidden': not e.reviewed,
        'checked': e.checked,
        'url': reverse('product_detail', args=[e.pk]),
        'admin': reverse('admin:store_product_change', args=[e.pk]),
        'confidence': confidence,
    }


def _dedupe(entries, limit):
    seen, out = set(), []
    for e in entries:
        if e.pk not in seen:
            seen.add(e.pk)
            out.append(e)
    return out[:limit]


def _alternatives(matches, near, chosen, limit=3):
    """قطع متوفرة قريبة: نسخ أخرى من نفس القطعة أولاً، ثم نفس العائلة/الوظيفة."""
    pool = [s.entry for s in matches if s.entry.pk != (chosen.pk if chosen else None)]
    pool += [s.entry for s in near]
    return [e for e in _dedupe(pool, 30) if e.quantity > 0][:limit]


# ------------------------------------------------------------------ قائمة المواد
_BULLET = re.compile(r'^\s*(?:[-–—•*▪●○·]+|\(?\d{1,3}\s*[).\-–:]\s+|\d{1,3}\s*[)\]]\s*|[a-z]\s*[).]\s+)')
_QTY_PATTERNS = (
    re.compile(r'(?:^|\s)(?:x|×|\*)\s*(\d{1,4})\s*$'),                                  # … x2
    re.compile(r'(?:^|\s)(\d{1,4})\s*(?:x|×|\*)\s+'),                                     # 2 x …
    re.compile(r'^(\d{1,4})\s*(?:x|×|\*)(?=[^\d\s])'),                                     # 2x…
    re.compile(r'\s(\d{1,4})\s*(?:pcs|pc|pieces|piece|nos|units|قطعه|قطعة|قطع|حبه|حبة|حبات|عدد)\s*$'),
    re.compile(r'(?:^|\s)(?:qty|quantity|عدد|العدد|الكميه|الكمية|كميه|كمية)\s*[:=\-]?\s*(\d{1,4})\b'),
    re.compile(r'\(\s*(\d{1,4})\s*(?:pcs|pc|قطعه|قطعة|قطع|حبه|حبة)?\s*\)\s*$'),
    re.compile(r'\s[-–:=]\s*(\d{1,4})\s*$'),                                               # … - 2
    re.compile(r'^(\d{1,4})\s*(?:pcs|pc|قطعه|قطعة|قطع|حبه|حبة|حبات)\s+'),               # 2 pcs …
)
_LEAD_QTY = re.compile(r'^(\d{1,3})\s+(?=\S)')
_UNIT_AFTER = re.compile(r'^\s*-?\s*(?:v|a|ma|mah|w|mm|cm|m|k|r|ohm|uf|nf|pf|kg|g|hz|mhz|rpm|awg|pins?|x\d|inch|"|channels?|ch|ways?|keys?|'
                         r'digits?|ports?|bits?|axis|cells?|gangs?|slots?|buttons?|اوم|فولت|فولط|امبير|واط|ملم|سم|متر|كيلو|'
                         r'غرام|انج|انش|قناه|قناة|قنوات)\b', re.I)


def _strip_bullet(line):
    return _BULLET.sub('', line, count=1).strip()


def parse_line(raw):
    """سطر من القائمة ← (الاسم، العدد). العدد الافتراضي 1."""
    line = raw.translate(_DIGITS).strip().strip('\u200f\u200e')
    if '\t' in line or line.count('|') >= 2:
        cells = [c.strip() for c in re.split(r'\t|\|', line) if c.strip()]
        texts = [c for c in cells if not re.fullmatch(r'[\d.,]+\s*(?:د\.?ع|iqd|\$)?', c, re.I)]
        nums = [c for c in cells if re.fullmatch(r'\d{1,4}', c)]
        if texts:
            name = max(texts, key=len)
            qty = 1
            if nums:
                # عمود التسلسل أولاً عادة؛ العدد بعد الاسم
                after = cells[cells.index(name) + 1:]
                after_nums = [c for c in after if re.fullmatch(r'\d{1,4}', c)]
                qty = int(after_nums[0]) if after_nums else (int(nums[-1]) if len(nums) == 1 and cells[0] != nums[-1] else 1)
            return _strip_bullet(name), max(qty, 1)
    line = _strip_bullet(line)
    for rx in _QTY_PATTERNS:
        m = rx.search(line)
        if m:
            qty = int(m[1])
            name = (line[:m.start()] + ' ' + line[m.end():]).strip(' -–:،,')
            if name and 0 < qty <= 5000:
                return name, qty
    m = _LEAD_QTY.match(line)
    if m and not _UNIT_AFTER.match(line[m.end():]) and int(m[1]) > 0:
        return line[m.end():].strip(), int(m[1])
    return line, 1


_HEADER_NORM = {ls._kw_norm(w) for w in _HEADER_WORDS}


def _is_header(text):
    words = set(ls._kw_norm(text).split())
    return bool(words) and words <= _HEADER_NORM


def split_lines(text):
    text = (text or '').replace('\r', '')
    lines = [l for l in text.split('\n') if l.strip()]
    if len(lines) == 1:
        one = lines[0]
        parts = [p for p in re.split(r'\s*[،,;؛+]\s*', one) if p.strip()]
        if len(parts) >= 3 or (len(parts) == 2 and all(len(p) < 40 for p in parts)):
            return parts
    return lines


def looks_like_list(text):
    lines = split_lines(text)
    return len(lines) >= 2


def match_list(text, entries=None):
    entries = entries if entries is not None else catalog()
    out, skipped = [], 0
    for raw in split_lines(text)[:MAX_LINES]:
        name, qty = parse_line(raw)
        if not name or _is_header(name) or _is_header(raw) or (name.endswith(':') and len(name) < 60):
            skipped += 1
            continue
        q = analyze(name)
        matches, near = rank_entries(q, entries)
        if not matches:
            sem = _semantic(name, entries)
            if sem:
                near = [Scored(e, 0, 0, False, False, 1) for e in sem] + near
        # بين المطابقات الكاملة: المتوفرة بالعدد المطلوب أولاً (نانو متوفرة أحسن من نانو نافدة)
        full = [m for m in matches if m.cover >= 0.85] or matches[:1]
        enough = [m for m in full if m.entry.quantity >= qty]
        some = [m for m in full if m.entry.quantity > 0]
        best = (enough or some or full or [None])[0]
        if best is not None:
            matches = [best] + [m for m in matches if m is not best]
        chosen = best.entry if best is not None else None
        if chosen is None:
            status = 'missing'
        elif chosen.quantity >= qty:
            status = 'ok'
        elif chosen.quantity > 0:
            status = 'partial'
        else:
            status = 'out'
        confidence = ''
        if matches:
            top = matches[0]
            confidence = 'high' if top.cover >= 0.85 else 'low'
        candidates = [item(s.entry, 'high' if s.cover >= 0.85 else 'low') for s in matches[:6]]
        # بدائل لما لا يكفي، ولكل سطر غير واثق أيضاً
        alts = []
        if status in ('missing', 'out', 'partial') or confidence == 'low':
            alts = [item(e) for e in _alternatives(matches, near, chosen)]
        out.append({
            'raw': raw.strip(), 'name': name, 'qty': qty, 'status': status, 'confidence': confidence,
            'match': item(chosen, confidence) if chosen else None,
            'candidates': candidates, 'alternatives': alts,
        })
    return {'type': 'list', 'lines': out, 'skipped': skipped, 'truncated': len(split_lines(text)) > MAX_LINES}


# ------------------------------------------------------------------ السؤال
def answer(text, entries=None):
    text = (text or '').strip()
    entries = entries if entries is not None else catalog()
    norm = ls.normalize(text.translate(_DIGITS))
    if not norm:
        return {'type': 'search', 'note': 'اكتب اسم القطعة أو وصفها، أو الصق قائمة مواد.', 'items': []}
    # أجرة التوصيل (نفس جواب بوت الموقع)
    try:
        from .pilot_chat import _shipping
        ship = _shipping(norm, '')
    except Exception:
        ship = None
    if ship:
        return {'type': 'search', 'note': ship, 'items': []}
    # رقم المادة (SKU)
    sku = text.translate(_DIGITS).strip()
    if sku.isdigit() and len(sku) <= 12:
        hits = [e for e in entries if e.sku.strip() == sku]
        if hits:
            hits.sort(key=lambda e: (-e.quantity, e.name))
            return {'type': 'search', 'note': f'رقم المادة {sku}: {len(hits)} قطعة.',
                    'items': [item(e, 'high') for e in hits[:12]]}
    q = analyze(text)
    matches, near = rank_entries(q, entries)
    strong = [s.entry for s in matches if s.cover >= 0.85]
    weak = [s.entry for s in matches if s.cover < 0.85]
    sem = _semantic(text, entries)
    missing_codes = [g.root.upper() for g in q.groups if g.kind == 'code'
                     and not any(g.root in s.entry.words or g.root in s.entry.compact for s in matches)]
    if strong:
        ordered = strong + sem + weak
        note = f'لگيت {len(strong)} قطعة مطابقة.' if len(strong) > 1 else 'لگيت القطعة.'
    elif sem or weak:
        ordered = sem + weak + [s.entry for s in near]
        note = 'هاي أقرب القطع لطلبك:'
    else:
        ordered = [s.entry for s in near]
        note = 'ما لگيت هالقطعة — هاي قطع قريبة منها:' if ordered else 'ما لگيت شي قريب بالمحل. جرّب اسم ثاني أو رقم الموديل.'
    if missing_codes and not strong:
        note = f'ما عندنا {"، ".join(missing_codes)} بالضبط. ' + ('هاي أقرب البدائل:' if ordered else '')
    picked = _dedupe(ordered, 10)
    conf = {e.pk: 'high' for e in strong}
    items = [item(e, conf.get(e.pk, 'low')) for e in picked]
    if items:
        in_stock = sum(1 for i in items if i['stock'] > 0)
        if in_stock < len(items):
            note += f' (المتوفر منها: {in_stock})'
    return {'type': 'search', 'note': note.strip(), 'items': items}


# ------------------------------------------------------------------ الصفحات
def _allowed(user):
    return bool(user.is_active and user.is_staff and (
        user.has_perm('store.view_product') or user.has_perm('store.view_productreview')))


def page(request):
    if not _allowed(request.user):
        return HttpResponseForbidden('غير مسموح')
    conf = SiteSettings.load()
    context = admin.site.each_context(request)
    from .templatetags.panel_tags import pos_enabled
    context.update({'title': 'مساعد القطع', 'store_name': conf.site_name,
                    'api_url': reverse('parts_assistant_api'), 'pos_enabled': pos_enabled(request.user)})
    return TemplateResponse(request, 'admin/store/parts_assistant.html', context)


@require_POST
def api(request):
    if not _allowed(request.user):
        return JsonResponse({'ok': False, 'error': 'غير مسموح'}, status=403)
    try:
        data = json.loads(request.body.decode('utf-8') or '{}')
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({'ok': False, 'error': 'طلب غير صالح'}, status=400)
    text = str(data.get('text') or '')[:20000]
    mode = data.get('mode') or 'auto'
    if not text.strip():
        return JsonResponse({'ok': False, 'error': 'اكتب سؤالك أو الصق القائمة'}, status=400)
    entries = catalog()
    if mode == 'list' or (mode == 'auto' and looks_like_list(text)):
        result = match_list(text, entries)
    else:
        result = answer(text, entries)
    return JsonResponse({'ok': True, **result})
