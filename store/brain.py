"""العقل الموحّد — يفهم كلام الزبون والموظف ويجد القطعة المقصودة.

نفس «التفكير» لبوت الموقع (الزبائن) ولمساعد القطع (لوحة الإدارة)، والفرق فقط بما يُبحث فيه:
- public: ما يراه الزبون بالموقع (المنتجات المعتمدة).
- admin: كل منتجات المحل غير المحذوفة، حتى المخفية عن الموقع (تُباع بالبيع المباشر والحاسبات).

طبقات الفهم — كلها محلية وخفيفة (لا نموذج لغوي كبير، ولا ذاكرة إضافية على السيرفر):
1. تطبيع الكتابة العراقية والأرقام العربية والعبارات (ماطور ماي ← مضخة، ستيب داون ← buck).
2. قاموس الأسماء الدارجة ↔ أسماء القطع، مع كلمات يعلّمها الموظف من لوحة الإدارة (BotWord).
3. الإنكليزي المكتوب بحروف عربية (فكشن جنريتر، ريزستر، اوسلسكوب) بمطابقة «صوتية» مع كلمات أسماء المنتجات.
4. القيم والموديلات: 220Ω، 10k، 100nF = 104، HC-SR04، «DHT 11»، و«5 أمبير / أكثر من 5 أمبير».
5. وصف الفائدة ← نوع القطعة («يشغّل جهاز 220» ← ريلي، «يعكس اتجاه الماطور» ← L298N، «رافع وخافض» ← الاثنين).
6. البحث بالمعنى (نموذج المتجهات المشترك الموجود أصلاً على السيرفر) دليلاً إضافياً.
7. التعلّم: القطعة التي يختارها الموظف بدل المقترحة، واختيار الزبون من القائمة المرقّمة (BotLesson).
"""
import difflib
import json
import re
import threading
import time
from dataclasses import dataclass, field

from . import local_search as ls

_DIGITS = str.maketrans('٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹٫', '01234567890123456789.')

# ------------------------------------------------------------------ المفردات
# وظيفة القطعة / اسمها الدارج ← أسماؤها بالإنكليزي (يكمل مرادفات local_search._SYNONYMS)
_FUNCTION_WORDS = (
    ('بصمه بصمات', 'fingerprint'), ('بطاقه بطاقات كارت', 'rfid rc522 nfc card'), ('لهب نار حريق', 'flame fire'),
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
    # إنكليزي مكتوب بحروف عربية (الشائع منه؛ والباقي تلتقطه المطابقة الصوتية)
    ('زنر زينر', 'zener'), ('دايود ديود دايودات ديودات', 'diode'), ('فكشن فنكشن', 'function'),
    ('جنريتر جنرتر جينريتر جنريتور مولد مولده', 'generator'), ('اشاره اشارات سگنال سگنل سيگنال', 'signal'),
    ('اوسلسكوب اوسلوسكوب اوسيلوسكوب راسم', 'oscilloscope dso'), ('ريزستر رزستر ريزيستر', 'resistor'),
    ('كباستر كاباستر كبستر كباسيتر', 'capacitor'), ('ترانسستر ترانزيستر ترانسيستر', 'transistor'),
    ('بوتنشوميتر بوتنشيوميتر بوتنشومتر فوليوم', 'potentiometer'), ('ريجليتر ريگليتر منظم', 'regulator'),
    ('سولينويد سولونويد سلونويد', 'solenoid'), ('قفل', 'lock'), ('انداكتر محث', 'inductor'),
    ('قارئ قاري', 'reader'), ('جنل جانل', 'channel'), ('مكبر', 'amplifier'), ('اوسيليتر', 'oscillator'),
    ('ذكر', 'male'), ('انثى انثي', 'female'), ('توصيل', 'connector'),
    ('كاميرا كاميره', 'camera'),
)
# وصف الفائدة ← نوع القطعة: (كلمات الفعل، كلمات الموضوع، أسماء القطعة). يكفي أن تظهر كلمة من
# كل مجموعة؛ مجموعة فارغة = لا شرط. كلمات الوصف نفسها تُحذف حتى لا تطغى على النتيجة.
# أكثر من فائدة بنفس السؤال («رافع وخافض») ← نبحث عن كل واحدة ونعرض الاثنين.
_INTENTS = (
    ('تشغل يشغل تشغيل اشغل اطفي اطفاء تطفي يطفي تحكم اتحكم يتحكم افصل يفصل فصل', '220 جهاز اجهزه كهرباء لمبه مصباح مكيف براد سخان', 'relay'),
    ('اتجاه اتجاهين يعكس عكس اعكس سرعه سرعت', 'ماطور محرك موتور ماطورات motor', 'l298n driver'),
    ('يخفض تخفيض اخفض انزل ينزل نزل تنزيل يقلل خافض خافضه', 'فولتيه فولت جهد volt voltage', 'buck stepdown lm2596 خافض'),
    ('يرفع رفع ارفع تعلي يعلي رافع رافعه', 'فولتيه فولت جهد volt voltage', 'boost stepup رافع'),
    ('شحن يشحن اشحن تشحن', 'بطاريه بطاريات ليثيوم 18650 lithium', 'tp4056 charging charger'),
    ('يعرض اعرض عرض تعرض اكتب يكتب', 'كتابه رقم ارقام قراءه قراءات نص', 'lcd oled display'),
    ('يصدر ينبه تنبيه اسمع يطلع', 'صوت صوته انذار', 'buzzer'),
    ('يحسب احسب عد يعد', 'اشخاص ناس داخلين الداخلين خطوات', 'ir pir counter'),
    ('', 'مستوى منسوب', 'level float'),
    ('تلامسي تلامس لاتلامسي ليزري حراري انفرارد بعد', 'حراره درجه', 'mlx90614 thermometer'),
    ('', 'شخص اشخاص انسان حرامي احد', 'pir sr501 motion'),
)
# عبارات دارجة من عدة كلمات ← رمز واحد
_PHRASES = (
    ('ال سي دي', 'lcd'), ('تي اف تي', 'tft'), ('نود ام سي يو', 'nodemcu'), ('يو اس بي', 'usb'),
    ('ستيب داون', 'buck'), ('ستب داون', 'buck'), ('ستيب اب', 'boost'), ('ستب اب', 'boost'),
    ('ار جي بي', 'rgb'), ('جي اس ام', 'gsm'), ('ار تي سي', 'rtc'), ('بي اي ار', 'pir'),
    ('دي سي', 'dc'), ('اي سي', 'ic'), ('اي ار', 'ir'), ('اس دي', 'sd'), ('ار اف', 'rf'),
    ('عن بعد', 'بعد'), ('لا تلامسي', 'لاتلامسي'), ('بدون تلامس', 'لاتلامسي'), ('بدون لمس', 'لاتلامسي'),
)
# عكس المرادفات: الإنكليزي ← العربي (قطع اسمها عربي فقط مثل «متسعة 104»)
_EN_TO_AR = {
    'capacitor': 'متسعه', 'resistor': 'مقاومه', 'potentiometer': 'مقاومه متغيره', 'pot': 'مقاومه متغيره',
    'wire': 'سلك اسلاك', 'battery': 'بطاريه', 'charger': 'شاحن', 'sensor': 'حساس', 'motor': 'محرك ماطور',
    'speaker': 'سماعه', 'switch': 'مفتاح', 'button': 'زر', 'holder': 'حاضنه حامل', 'screen': 'شاشه',
    'display': 'شاشه', 'module': 'مديول', 'board': 'بورد لوحه', 'buzzer': 'بزر طنان', 'crystal': 'كرستال',
    'trimmer': 'مقاومه متغيره', 'variable': 'متغيره', 'transformer': 'محوله', 'fan': 'مروحه', 'pump': 'مضخه',
    'lithium': 'ليثيوم', 'wheel': 'عجله عجلات', 'chassis': 'هيكل', 'oled': 'اوليد', 'generator': 'مولد',
    'inductor': 'محث', 'diode': 'دايود', 'transistor': 'ترانزستور',
    # من طلب camera طلب «كاميرا» أيضاً (لا تُحسب ملحقاً غير مطلوب). الكيبل يبقى ملحقاً:
    # «Arduino Uno (مع الكيبل)» تعني البورد نفسها لا كيبلها.
    'camera': 'كاميرا كاميره',
}
# كلمات عامة وصفات: تُحسب بوزن خفيف (لا تكفي وحدها للمطابقة، ولا تُسقط المطابقة إن لم توجد)
_GENERIC = set('module مديول موديول وحده board بورد لوحه sensor حساس kit طقم كت dc digital رقمي '
               'electronic الكتروني for with and the of new type original اصلي high quality '
               'صغير صغيره كبير كبيره رخيص رخيصه غالي زين جيد ممتاز قوي قويه جديد mini small big large توصيل'.split())
# الصفات ← كلمات تقرّب (صغيرة ← mini)
_SOFT_ALTS = {'صغير': {'mini', 'small'}, 'صغيره': {'mini', 'small'}, 'كبير': {'large', 'big'}, 'كبيره': {'large', 'big'}}
# كلمات لا معنى لها في سطر قائمة أو سؤال محادثة
_LINE_STOP = set('pcs pc piece pieces qty quantity no nos unit units each x عدد العدد قطعه قطع حبه حبات '
                 'الكميه كميه number item items بيس يقيس قياس يكشف كشف يحس يتحسس يستشعر يحدد يعرف تقيس تكشف '
                 'تحس احتاج نحتاج يحتاج ربطه ربطات باكيت باكت pack packet bundle ملحوم ملحومه جاهز جاهزه'.split())
_CHAT_STOP = set('الرجاء رجاء غدا باجر اليوم هسه هسا حاليا شكرا مشكور تسلم لطفا عاجل ضروري بسرعه اخ اخي عمي حجي '
                 'دكتور اريده اريدها اريدهم ابيه ابيها يكون تكون بنفس نفس الوقت وقت بس لكن بدل هيج هيچ جدا كلش '
                 'تعرف اعرف نعرف اذا لو حتى غرفه بالغرفه الغرفه بيت البيت بالبيت please need want have do you any'.split())
_ACCESSORY = ls._ACCESSORY | set('mount stand bracket heatsink cooling horn حامل قاعده تثبيت مبرد'.split())
# وحدات القيم: رقم ملتصق بها ليس رمز موديل
_UNIT_ONLY = re.compile(
    r'^\d+(?:\.\d+)?(?:v|vac|vdc|a|ma|mah|w|kw|hz|khz|mhz|ghz|mm|cm|m|uf|nf|pf|mf|k|r|ohm|kg|g|rpm|awg|pin|pins|p|ch|s|'
    r'mw|db|in|inch|deg|t|x)$')
_CODE_RX = re.compile(r'(?<![a-z0-9])[a-z0-9]+(?:[-_./][a-z0-9]+)*(?![a-z0-9])')
_RES_RX = re.compile(
    r'(?<![\d.])(\d+(?:\.\d+)?)\s*(?:(k|m)(?:\s*(?:ohm|ohms|اوم))?|(r|ohm|ohms|اوم)|(كيلو)(?:\s*اوم)?|(ميغا|ميكا|ميجا)\s*اوم)'
    r'(?![a-z0-9])')
_RES_4K7 = re.compile(r'(?<![\d.])(\d+)([kmr])(\d)(?![a-z0-9])')
_CAP_RX = re.compile(r'(?<![\d.])(\d+(?:\.\d+)?)\s*(pf|nf|uf|mf|مايكرو\s*فاراد|نانو\s*فاراد|بيكو\s*فاراد|مايكرو|مايكروفاراد)(?![a-z])')
_MERGE_RX = re.compile(r'(?<![a-z0-9])([a-z]{2,5})[\s-]+(\d{1,4}[a-z]?)(?![a-z0-9])')
# التيار/الجهد/القدرة: «5A»، «5 امبير»، «اكثر من 5 امبير»، «12 فولت»
_RATE_UNITS = (
    ('a', r'a|amp|amps|ampere|امبير|امبيرات|امبيريه|امپير'),
    ('v', r'v|volt|volts|فولت|فولط|فولتيه'),
    ('w', r'w|watt|watts|واط|وات'),
)
_RATE_UNIT_RX = '|'.join(f'(?P<{u}>{rx})' for u, rx in _RATE_UNITS)
_RATE_Q_RX = re.compile(
    r'(?:(?P<op>اكثر من|اكبر من|فوق|اعلى من|لا يقل عن|على الاقل|ما يقل عن|>=|>)\s*)?'
    r'(?<![\d.])(?P<num>\d+(?:\.\d+)?)\s*(?:' + _RATE_UNIT_RX + r')(?![a-z\u0600-\u06ff])'
    r'(?:\s*(?P<op2>او اكثر|واكثر|فما فوق|وفوق|او اعلى))?')
_RATE_P_RX = re.compile(r'(?<![\d.])(\d+(?:\.\d+)?)(?:\s*-\s*(\d+(?:\.\d+)?))?\s*(ma|a|v|w)(?![a-z])')
_RATE_WORDS = {'a': {'تيار', 'current', 'امبير', 'amp', 'ampere'}, 'v': {'جهد', 'فولتيه', 'voltage', 'volt', 'فولت'},
               'w': {'قدره', 'power', 'واط', 'watt'}}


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
    for w, alts in _SOFT_ALTS.items():
        syn.setdefault(w, set()).update(alts)
    # «step/up/down» وحدها تطابق أي شيء («up to 8MHz») — الرافع والخافض بـ boost/buck وstep-up/step-down
    for w, own in (('رافع', 'stepup'), ('خافض', 'stepdown')):
        syn.setdefault(w, set()).difference_update({'step', 'up', 'down'})
        syn[w].add(own)
    # خطوة واحدة عبر الإنكليزي: «كباستر» ← capacitor ← «متسعه» (قطع اسمها عربي فقط)
    ar_of = {_stem(en): {_stem(ls._kw_norm(w)) for w in ar.split()} for en, ar in _EN_TO_AR.items()}
    for w, alts in syn.items():
        for a in list(alts):
            if a in ar_of and a != w:
                alts |= ar_of[a] - {w}
    return syn


_SYN = _build_syn()
_STOP = ls._KW_STOP | _LINE_STOP | _CHAT_STOP


# ------------------------------------------------------------------ ما يعلّمه الموظف (من قاعدة البيانات)
_TAUGHT = {'at': 0.0, 'syn': None, 'lessons': {}}
_TAUGHT_LOCK = threading.Lock()
_TAUGHT_TTL = 60


def forget_cache():
    """تُستدعى بعد حفظ كلمة أو درس حتى يظهر أثره فوراً بهذه العملية (والباقي خلال دقيقة)."""
    with _TAUGHT_LOCK:
        _TAUGHT['at'] = 0.0


def _load_taught():
    now = time.monotonic()
    with _TAUGHT_LOCK:
        if _TAUGHT['syn'] is not None and now - _TAUGHT['at'] < _TAUGHT_TTL:
            return _TAUGHT['syn'], _TAUGHT['lessons']
    syn, lessons = _SYN, {}
    try:
        from .models import BotLesson, BotWord
        words = list(BotWord.objects.values_list('word', 'meaning'))
        if words:
            syn = {k: set(v) for k, v in _SYN.items()}
            for word, meaning in words:
                ar = {_stem(ls._kw_norm(w)) for w in str(word).split()} - {''}
                en = {_stem(w) for w in ls._kw_norm(_prep(meaning)).split()} - _STOP
                for w in ar:
                    syn.setdefault(w, set()).update(en | (ar - {w}))
        for key, pk, source, hits in BotLesson.objects.values_list('key', 'product_id', 'source', 'hits'):
            lessons.setdefault(key, []).append((pk, source, hits))
    except Exception:          # قبل الترحيل أو خطأ بقاعدة البيانات: نكمل بالقاموس الثابت
        syn, lessons = _SYN, {}
    with _TAUGHT_LOCK:
        _TAUGHT.update(at=now, syn=syn, lessons=lessons)
    return syn, lessons


def lesson_key(text):
    """بصمة السؤال: كلماته المفيدة (جذوراً) مرتّبة — «عندكم فكشن جنريتر؟» = «فكشن جنريتر»."""
    prepped = _prep(text)
    for phrase, token in _PHRASES:
        prepped = re.sub(r'(?<!\S)' + phrase + r'(?!\S)', token, prepped)
    roots = {_stem(w) for w in ls._kw_norm(prepped).split()}
    roots = {r for r in roots if len(r) >= 2 and r not in _STOP}
    return ' '.join(sorted(roots))[:190]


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
    """القيم الكهربائية بصيغة موحّدة: المقاومات والمتسعات ومعها رموز المتسعات."""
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


def _ratings(prepped):
    """تيار/جهد/قدرة القطعة من اسمها: {'a': [5.0], 'v': [(0.8, 30.0)], 'w': [75.0]}."""
    out = {}
    for m in _RATE_P_RX.finditer(prepped):
        unit = m[3]
        lo, hi = float(m[1]), float(m[2]) if m[2] else None
        if unit == 'ma':
            unit, lo, hi = 'a', lo / 1000, (hi / 1000 if hi is not None else None)
        out.setdefault(unit, []).append((lo, hi) if hi is not None else lo)
    return out


def _query_ratings(prepped):
    """«اكثر من 5 امبير» ← [('a', '>=', 5)]؛ «12 فولت» ← [('v', '=', 12)]. التيار والقدرة: الأكثر يكفي."""
    out = []
    for m in _RATE_Q_RX.finditer(prepped):
        unit = next(u for u, _ in _RATE_UNITS if m.group(u))
        op = '>=' if (m['op'] or m['op2'] or unit in ('a', 'w')) else '='
        out.append((unit, op, float(m['num']), m.span()))
    return out


def _rating_ok(rating, values):
    """None = القطعة لا تذكر هذه القيمة، True/False = تحققت أو لا."""
    unit, op, want = rating
    if not values:
        return None
    for v in values:
        lo, hi = (v if isinstance(v, tuple) else (v, v))
        if op == '>=' and hi >= want:
            return True
        if op == '=' and lo <= want <= hi:
            return True
    return False


def _rating_fit(rating, values):
    """الأقرب للمطلوب أولاً: من طلب 5 أمبير يأخذ 5A قبل 20A (أرخص وأصغر)."""
    unit, op, want = rating
    if op != '>=' or not want:
        return 0
    tops = [(v[1] if isinstance(v, tuple) else v) for v in values]
    best = min((t for t in tops if t >= want), default=0)
    ratio = best / want if best else 99
    return 2 if ratio <= 1.5 else 1 if ratio <= 3 else 0


def _prep(text):
    """نص بحروف صغيرة وأرقام لاتينية، وأوم/مايكرو موحّدة — قبل استخراج القيم والرموز."""
    text = str(text or '').translate(_DIGITS)
    text = text.replace('Ω', ' ohm ').replace('µ', 'u').replace('μ', 'u').replace('×', 'x').replace('✕', 'x')
    text = text.replace('أوم', 'اوم').replace('آوم', 'اوم').replace('أمبير', 'امبير').replace('أكثر', 'اكثر')
    text = text.replace('أعلى', 'اعلى').replace('أكبر', 'اكبر').replace('أو ', 'او ').replace('الأقل', 'الاقل')
    text = text.replace('فولتية', 'فولتيه').replace('امبيرية', 'امبيريه').replace('ة ', 'ه ')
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


# ------------------------------------------------------------------ المطابقة الصوتية (إنكليزي بحروف عربية)
_AR_PHONE = str.maketrans({
    'ا': '', 'أ': '', 'إ': '', 'آ': '', 'ٱ': '', 'ء': '', 'ئ': '', 'ؤ': '', 'ى': '', 'ي': '', 'و': '', 'ة': '', 'ع': '',
    'ه': 'h', 'ح': 'h', 'ب': 'b', 'پ': 'b', 'ت': 't', 'ط': 't', 'ث': 's', 'س': 's', 'ص': 's', 'ز': 's', 'ج': 'j',
    'گ': 'j', 'غ': 'j', 'خ': 'k', 'ق': 'k', 'ك': 'k', 'د': 'd', 'ذ': 'd', 'ض': 'd', 'ظ': 'd', 'ر': 'r', 'ش': 'S',
    'چ': 'S', 'ف': 'f', 'ڤ': 'f', 'ل': 'l', 'م': 'm', 'ن': 'n'})


def _phone_ar(word):
    word = word.rstrip('ه') if len(word) > 3 else word
    return re.sub(r'(.)\1+', r'\1', word.translate(_AR_PHONE))


def _phone_en(word):
    w = word.lower()
    w = re.sub(r'tion|sion', 'Sn', w)
    for a, b in (('sh', 'S'), ('ch', 'S'), ('ph', 'f'), ('ck', 'k'), ('qu', 'kw'), ('x', 'ks'), ('th', 't'), ('gh', '')):
        w = w.replace(a, b)
    w = re.sub(r'c(?=[eiy])', 's', w)
    w = w.translate(str.maketrans('cqzvpg', 'kksfbj'))
    w = re.sub(r'[aeiouyw]', '', w)
    return re.sub(r'(.)\1+', r'\1', w)


_PHONE_CACHE = {'sig': None, 'index': {}}


def _phone_index(vocab):
    """كلمات أسماء المنتجات الإنكليزية ← مفاتيحها الصوتية (تُبنى مرة لكل تغيير بالكلمات)."""
    words = sorted(w for w in vocab if w.isascii() and w.isalpha() and len(w) >= 4)
    sig = (len(words), hash(tuple(words[:50])), hash(tuple(words[-50:])))
    if _PHONE_CACHE['sig'] != sig:
        index = {}
        for w in words:
            key = _phone_en(w)
            if len(key) >= 3:
                index.setdefault(key, set()).add(w)
        _PHONE_CACHE.update(sig=sig, index=index)
    return _PHONE_CACHE['index']


def _sounds_like(word, index):
    """«فكشن» ← function، «جنريتر» ← generator، «اوسلسكوب» ← oscilloscope."""
    if not word or word.isascii() or len(word) < 3:
        return set()
    keys = {_phone_ar(word)}
    if word.startswith('ال') and len(word) > 4:
        keys.add(_phone_ar(word[2:]))
    out = set()
    for key in keys:
        if len(key) < 3:
            continue
        if key in index:
            out |= index[key]
        elif len(key) >= 4:
            for hit in difflib.get_close_matches(key, list(index), n=3, cutoff=0.84):
                out |= index[hit]
    return out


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
    rates: dict = field(default_factory=dict)      # تيار/جهد/قدرة من الاسم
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
    sig = (row['name'], row['sku'] or '', row.get('legacy_name') or '', len(row['description'] or ''),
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
    for tag in ('stepup', 'stepdown'):
        if re.search(tag[:4] + r'[\s-]*' + tag[4:], prepped):
            words.add(tag)
    desc = ' '.join(str(x) for x in (' '.join(compat), row['description'], row['category__name'] or '',
                                     row.get('legacy_name') or '',
                                     json.dumps(row['specifications'] or {}, ensure_ascii=False)))
    dprep = _prep(desc)
    text = {_stem(w) for w in ls._kw_norm(dprep).split()} | set(_codes(dprep)[0])
    feats = {
        'words': words, 'text': text, 'head': head, 'kind': kind,
        'compact': re.sub(r'[^a-z0-9]', '', prepped),
        # نفس الاسم لكن الكلمات مفصولة بمسافة: «18650 3.7V» لا تصير «186503.7v»
        'spaced': ' '.join(re.sub(r'[^a-z0-9]', '', t) for t in prepped.split()),
        'codes': codes, 'families': {_family(c) for c in codes} - {''},
        'res': res, 'cap': cap, 'rates': _ratings(prepped), 'nwords': len(ls._kw_norm(prepped).split()),
    }
    with _FEATURES_LOCK:
        _FEATURES[row['pk']] = (sig, feats)
    return feats


def catalog(scope='admin'):
    """المنتجات: الكمية والسعر يُقرآن طازجين في كل طلب، والكلمات تُخزَّن لكل منتج.
    admin = كل غير المحذوف (مع علامة التأكيد بالبطاقات)، public = ما يراه الزبون."""
    from .models import Product
    checked = set()
    if scope == 'admin':
        from .stock_check import card_verified_ids
        checked = card_verified_ids()
        qs = Product.objects.visible()
    else:
        qs = Product.objects.storefront()
    rows = qs.values('pk', 'uuid', 'name', 'sku', 'description', 'specifications', 'category__name', 'quantity',
                     'sell_price', 'reviewed', 'legacy_name')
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
    kind: str      # code | num | value | rating | intent | word | generic
    rating: tuple = ()
    guessed: bool = False      # فُهمت بالتقريب (خطأ إملائي أو مطابقة صوتية)
    joined: bool = False       # جاءت بعد «و» ملتصقة («حساس وريلي») — قد تكون قطعة ثانية


@dataclass
class Query:
    text: str
    groups: list
    res: set
    cap: set
    merges: list
    asked: set = field(default_factory=set)
    key: str = ''
    several: bool = False      # «الفرق بين…»، «او»، «حساس وريلي»: قد يطلب أكثر من قطعة

    @property
    def core(self):
        """ما يحدد القطعة نفسها (لا الصفات ولا القيم وحدها)."""
        return [g for g in self.groups if g.kind in ('code', 'num', 'value', 'intent', 'word')]

    @property
    def refinement(self):
        """«اريده تيار اكثر من 5 امبير»، «بس اصغر»: تكملة للسؤال السابق لا سؤال جديد."""
        return bool(self.groups) and not self.core


_WEIGHT = {'code': 8, 'intent': 8, 'num': 5, 'value': 6, 'rating': 6, 'word': 3, 'generic': 1}
_RESISTOR = {'resistor', 'مقاومه', 'ohm', 'اوم'}
_PLATFORMS = {'arduino', 'اردوينو', 'esp32', 'raspberry', 'راسبيري'}


def analyze(text):
    syn, _ = _load_taught()
    prepped = _prep(text)
    for phrase, token in _PHRASES:
        prepped = re.sub(r'(?<!\S)' + phrase + r'(?!\S)', token, prepped)
    ratings = _query_ratings(prepped)
    # كلمات التيار/الجهد صارت قيمة: تُحذف من النص حتى لا تطابق «حساس تيار»
    for *_, (a, b) in sorted(ratings, key=lambda r: -r[3][0]):
        prepped = prepped[:a] + ' ' + prepped[b:]
    rate_units = {r[0] for r in ratings}
    res, cap, extra = _values(prepped)
    codes, nums = _codes(prepped)
    groups, consumed = [], set()
    for unit, op, num, _ in ratings:
        groups.append(Group(f'{op}{num:g}{unit}', {f'{num:g}{unit}'}, 'rating', rating=(unit, op, num)))
    for key, tok in sorted(codes.items()):
        groups.append(Group(key, {key} | syn.get(key, set()), 'code'))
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
        groups.append(Group(n, {n} | syn.get(n, set()), 'num'))
        consumed.add(n)
    rate_words = set().union(*(_RATE_WORDS[u] for u in rate_units)) if rate_units else set()
    # الكلمات (بعد حذف القيم والرموز حتى لا تتكرر)
    for word in ls._kw_norm(words_src).split():
        if word in _STOP or len(word) < 2:
            continue
        root = _stem(word)
        if root in _STOP or root in consumed or root.isdigit() or root in rate_words:
            continue
        alts = {root} | syn.get(root, set())
        joined = False
        # حرف ملتصق: «ونانو»، «بسرعة»، «لماطور»
        if root[:1] in ('و', 'ب', 'ل') and len(root) >= 4 and root not in syn:
            rest = _stem(root[1:])
            if root[0] == 'و' or rest in syn:
                alts |= {rest} | syn.get(rest, set())
                joined = root[0] == 'و' and rest in syn
                if rest in syn:
                    root = rest
        if root in _STOP:
            continue
        short_code = len(root) <= 2 and any(c.isdigit() for c in root)      # R3، V2
        kind = 'generic' if root in _GENERIC or short_code else 'word'
        if all(alts != g.alts for g in groups):
            groups.append(Group(root, alts, kind, joined=joined))
    groups = _intent(groups)[:10]
    asked = set()
    for g in groups:
        asked |= g.alts | {g.root}
    several = bool(_SEVERAL_RX.search(' ' + ls._kw_norm(prepped) + ' ')) or any(g.joined for g in groups)
    return Query(text=text, groups=groups, res=res, cap=cap, merges=_merges(prepped), asked=asked,
                 key=lesson_key(text), several=several)


_SEVERAL_RX = re.compile(r'\s(?:الفرق|فرق|بين|مقارنه|او|ويا|مع|and|or|vs|versus)\s')


def _intent(groups):
    """وصف الفائدة ← مجموعة «نية» واحدة لكل فائدة مذكورة (قد تكون أكثر من واحدة)."""
    roots = {g.root for g in groups}
    found, used = [], set()
    for verbs, topics, tokens in _INTENTS:
        v = {_stem(ls._kw_norm(w)) for w in verbs.split()}
        t = {_stem(ls._kw_norm(w)) for w in topics.split()}
        hit_v, hit_t = roots & v, roots & t
        if (not v or hit_v) and hit_t and (hit_v | hit_t) - used:
            found.append(Group('~' + tokens.split()[0], {_stem(w) for w in tokens.split()}, 'intent'))
            used |= hit_v | hit_t
    if not found:
        return groups
    kept = [g for g in groups if g.root not in used]
    # «من الاردوينو» هنا يصف الاستعمال لا القطعة
    kept = [Group(g.root, g.alts, 'generic') if g.alts & _PLATFORMS else g for g in kept]
    return found + kept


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


def _vocab(entries):
    key = (len(entries), sum(e.pk for e in entries))
    if _VOCAB_CACHE.get('key') != key:
        names = set().union(*(e.words for e in entries)) if entries else set()
        texts = set().union(*(e.text for e in entries)) if entries else set()
        _VOCAB_CACHE.update(key=key, names=names, all=names | texts)
    return _VOCAB_CACHE['names'], _VOCAB_CACHE['all']


_VOCAB_CACHE = {}


def _typo_fix(query, entries):
    """كلمة لا توجد في أي اسم: أقرب كلمة إملائياً (حساص ← حساس، ardiuno ← arduino)،
    أو إنكليزي مكتوب بالعربي (فكشن ← function)."""
    names, everything = _vocab(entries)
    syn, _ = _load_taught()
    index = None
    for g in query.groups:
        if g.kind not in ('word', 'generic') or (g.alts & names):
            continue
        before = set(g.alts)
        # الإنكليزي المكتوب بالعربي أولاً (سبلاي ← supply)، ثم الخطأ الإملائي (حساص ← حساس)
        if g.kind == 'word' and not g.root.isascii():
            if index is None:
                index = _phone_index(names)
            g.alts |= _sounds_like(g.root, index)
        if g.alts == before and len(g.root) >= 4:
            for fix in difflib.get_close_matches(g.root, names, n=2, cutoff=0.74):
                g.alts |= {fix} | syn.get(fix, set())
        if g.alts != before:
            g.guessed = True
            query.asked |= g.alts


@dataclass
class Scored:
    entry: Entry
    score: float
    cover: float
    strict: bool     # كل الرموز مطابقة ولا تعارض بالقيمة
    family: bool     # من نفس عائلة الرمز المطلوب (DHT11 لمن طلب DHT22)
    name_hits: int
    accessory: bool = False   # ملحق لم يُطلب (علبة، كيبل، حامل…)
    taught: str = ''          # staff | customer — اختارها موظف/زبون لنفس السؤال سابقاً
    semantic: float = 0.0
    word_hits: int = 0        # كلمات/رموز (لا أرقام فقط) موجودة بالاسم
    kind_hit: bool = False    # من نفس نوع القطعة المطلوبة (متسعة لمن طلب متسعة)


def _in_compact(alt, e):
    if len(alt) < 3:
        return False
    if alt.isdigit():
        # 830 لا يطابق «0.8-30V»: الرقم يجب ألا يلتصق بأرقام أخرى
        return re.search(r'(?<!\d)' + alt + r'(?!\d)', e.spaced) is not None
    return alt in e.compact


def _score(e, q):
    score = got = total = 0.0
    strict, family, name_hits, word_hits, kind_hit = True, False, 0, 0, False
    for g in q.groups:
        w = _WEIGHT[g.kind]
        total += w
        if g.kind == 'rating':
            values = e.rates.get(g.rating[0])
            ok = _rating_ok(g.rating, values)
            if ok:
                score += w + 1 + _rating_fit(g.rating, values)
                got += w
            elif ok is False:
                strict = False
                score -= 3
            continue
        in_name = bool(g.alts & e.words)
        if not in_name and g.kind in ('code', 'num'):
            in_name = any(_in_compact(a, e) for a in g.alts)
        if in_name:
            score += (w + (1 if g.kind == 'word' and g.root in e.words else 0) + (1 if g.alts & e.head else 0)
                      + (2 if g.kind == 'word' and g.alts & e.kind else 0))
            got += w
            if g.kind != 'generic':
                name_hits += 1
            if g.kind in ('code', 'word', 'intent'):
                word_hits += 1
                kind_hit = kind_hit or bool(g.alts & (e.kind | e.head))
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
            elif g.kind == 'generic':
                got += w * 0.5            # الصفة غير المذكورة لا تُسقط القطعة
    if q.res and e.res and not (q.res & e.res):
        strict = False
    if q.cap and e.cap and not (q.cap & e.cap):
        strict = False
    extra_acc = (e.words & _ACCESSORY) - q.asked
    score -= 3 * len(extra_acc)
    if extra_acc:
        strict = False
    cover = got / total if total else 0.0
    return Scored(e, score, cover, strict, family, name_hits, bool(extra_acc), word_hits=word_hits, kind_hit=kind_hit)


def _order_key(s):
    e = s.entry
    return (s.taught == 'staff', round(s.cover, 2), s.score + s.semantic, e.quantity > 0, e.price > 0, e.reviewed,
            -e.nwords, -e.pk)


def rank_entries(q, entries):
    """كل المنتجات مرتّبة للطلب: (المطابقة، البدائل المحتملة)."""
    _apply_merges(q, entries)
    if not q.groups:
        return [], []
    _typo_fix(q, entries)
    scored = [_score(e, q) for e in entries]
    has_core = bool(q.core)
    matches = [s for s in scored if s.strict and s.cover >= 0.6 and s.score >= 3 and (s.name_hits or not has_core)]
    matches.sort(key=_order_key, reverse=True)
    # القريبة: تشترك بكلمة أو رمز (لا برقم فقط) — «US-100» ليست قريبة من «متسعة 100»
    wordy = any(g.kind in ('code', 'word', 'intent') for g in q.groups)
    matched = {id(s) for s in matches}
    near = [s for s in scored if id(s) not in matched and (s.word_hits or s.family or (s.name_hits and not wordy))
            and s.score >= 3]
    near.sort(key=lambda s: (not s.accessory, s.family, s.kind_hit, round(s.cover, 2), s.score,
                             s.entry.quantity > 0, -s.entry.nwords), reverse=True)
    return matches, near


def _split_intents(q, entries):
    """«رافع وخافض»: كل فائدة بحث منفصل، والنتيجة أفضل قطع كل واحدة (بالتناوب)."""
    intents = [g for g in q.groups if g.kind == 'intent']
    others = [g for g in q.groups if g.kind != 'intent']
    parts = []
    for g in intents:
        sub = Query(text=q.text, groups=[g] + [Group(o.root, set(o.alts), o.kind, o.rating, o.guessed) for o in others],
                    res=q.res, cap=q.cap, merges=[], asked=q.asked | g.alts, key=q.key)
        parts.append(rank_entries(sub, entries))
    matches, near, seen = [], [], set()
    for i in range(max((len(m) for m, _ in parts), default=0)):
        for m, _ in parts:
            if i < len(m) and m[i].entry.pk not in seen:
                seen.add(m[i].entry.pk)
                matches.append(m[i])
    for _, n in parts:
        near += [s for s in n[:4] if s.entry.pk not in seen]
    return matches, near


# ------------------------------------------------------------------ البحث بالمعنى (اختياري)
def _semantic(text, entries, scope):
    """درجات التشابه بالمعنى {رقم المنتج: الدرجة} من نموذج المتجهات المشترك — إن كان مفعّلاً."""
    from django.conf import settings
    if not getattr(settings, 'PILOT_SEARCH_ENABLED', False):
        return {}
    folder = getattr(settings, 'PILOT_SEARCH_MODEL', '')
    path = getattr(settings, 'PILOT_SEARCH_INDEX', '')
    if not folder or not path:
        return {}
    try:
        return ls._semantic(text[:220], str(folder), str(path), {e.pk for e in entries}) or {}
    except Exception:
        return {}


# ------------------------------------------------------------------ النتيجة
@dataclass
class Found:
    query: Query
    matches: list          # [Scored] مطابقة (الأولى أقرب)
    near: list             # [Scored] قريبة/بدائل
    missing: list          # رموز أو كلمات لم نجدها بأي قطعة
    split: bool = False    # أكثر من قطعة مطلوبة بالسؤال («رافع وخافض»)

    @property
    def strong(self):
        return [s for s in self.matches if s.cover >= 0.85 or s.taught == 'staff']

    @property
    def guessed(self):
        """فُهم السؤال بالتقريب فقط (خطأ إملائي/مطابقة صوتية لكلمة واحدة) — الأفضل أن نسأل «تقصد…؟»."""
        core = self.query.core
        return bool(core) and all(g.guessed for g in core)


def _taught(q, entries, scored_by_pk):
    """دروس سابقة لنفس السؤال: الموظف اختار قطعة ← تتقدّم؛ الزبائن اختاروها مراراً ← ترتفع."""
    _, lessons = _load_taught()
    rows = lessons.get(q.key) if q.key else None
    if not rows:
        return []
    by_pk = {e.pk: e for e in entries}
    out = []
    for pk, source, hits in rows:
        e = by_pk.get(pk)
        if e is None or (source == 'customer' and hits < 2):
            continue
        s = scored_by_pk.get(pk) or Scored(e, 0, 0, True, False, 1)
        s.taught = 'staff' if source == 'staff' else (s.taught or 'customer')
        if s.taught == 'customer':
            s.score += min(hits, 6)
        out.append(s)
    return out


def search(text, scope='admin', entries=None, semantic=True):
    """قلب العقل: السؤال ← القطع المطابقة والقريبة، بنفس الفهم للزبون والموظف."""
    entries = entries if entries is not None else catalog(scope)
    q = analyze(text)
    if sum(1 for g in q.groups if g.kind == 'intent') >= 2:
        matches, near = _split_intents(q, entries)
        split = True
    else:
        matches, near = rank_entries(q, entries)
        split = False
        # «حساس وريلي»، «الفرق بين اونو ونانو»: لا قطعة فيها الكل ← أفضل قطعة لكل كلمة
        if not matches and q.several and len(q.core) >= 2 and not any(g.kind in ('code', 'value', 'rating') for g in q.groups):
            best = []
            for g in q.core:
                if g.kind == 'num':
                    continue
                sub = Query(text=q.text, groups=[Group(g.root, set(g.alts), g.kind)], res=set(), cap=set(),
                            merges=[], asked=q.asked, key='')
                m, _ = rank_entries(sub, entries)
                top = [s for s in m if s.cover >= 0.85][:1]
                best += [s for s in top if s.entry.pk not in {b.entry.pk for b in best}]
            if len(best) >= 2:
                matches, split = best, True
    by_pk = {s.entry.pk: s for s in matches + near}
    taught = _taught(q, entries, by_pk)
    if taught:
        ids = {s.entry.pk for s in taught}
        matches = taught + [s for s in matches if s.entry.pk not in ids]
        near = [s for s in near if s.entry.pk not in ids]
        matches.sort(key=_order_key, reverse=True)
    sem = _semantic(text, entries, scope) if semantic and q.groups else {}
    if sem:
        for s in matches:
            s.semantic = max(0.0, sem.get(s.entry.pk, 0.0) - 0.84) * 25
        if not matches:
            # البحث بالمعنى يقترح فقط ما فيه دليل من كلام السائل، أو تشابه قوي واضح
            words = set().union(*(g.alts for g in q.groups))
            ordered = sorted(sem.items(), key=lambda kv: -kv[1])
            first, second = ordered[0][1], (ordered[1][1] if len(ordered) > 1 else 0.84)
            by_e = {e.pk: e for e in entries}
            extra = []
            for i, (pk, score) in enumerate(ordered[:8]):
                e = by_e.get(pk)
                if e and (words & (e.words | e.text) or (i == 0 and first >= 0.89 and first - second >= 0.015)):
                    extra.append(by_pk.get(pk) or Scored(e, 0, 0, False, False, 1, semantic=score))
            ids = {s.entry.pk for s in extra}
            near = extra + [s for s in near if s.entry.pk not in ids]
    missing = []
    for g in q.groups:
        if g.kind in ('code', 'word', 'intent') and not any(
                g.alts & s.entry.words or (g.kind == 'code' and any(_in_compact(a, s.entry) for a in g.alts))
                for s in matches[:6]):
            missing.append(g.root.upper() if g.kind == 'code' else g.root)
    return Found(q, matches, near, missing, split)


def find(text, scope='public', limit=6):
    """أقرب القطع كقائمة بسيطة (للبوت): المطابقة أولاً، وإن لم توجد فالقريبة."""
    f = search(text, scope)
    pool = [s.entry for s in (f.matches or f.near)]
    seen, out = set(), []
    for e in pool:
        if e.pk not in seen:
            seen.add(e.pk)
            out.append(e)
    return out[:limit]


# ------------------------------------------------------------------ التعلّم
def learn(text, product_id, source='staff', user=None):
    """اختيار موظف أو زبون لقطعة لهذا السؤال. الموظف يصحّح (اختياره يحلّ محل السابق)،
    والزبائن يُعدّون (القطعة التي يختارها أكثر من زبون لنفس السؤال ترتفع)."""
    from django.db.models import F
    from .models import BotLesson, Product
    key = lesson_key(text)
    if not key or not Product.objects.visible().filter(pk=product_id).exists():
        return False
    shown = str(text).strip()[:200]
    if source == 'staff':
        BotLesson.objects.filter(key=key, source='staff').exclude(product_id=product_id).delete()
        lesson, made = BotLesson.objects.get_or_create(
            key=key, product_id=product_id, defaults={'text': shown, 'source': 'staff', 'user': user})
        if not made:
            BotLesson.objects.filter(pk=lesson.pk).update(source='staff', text=shown, user=user, hits=F('hits') + 1)
    else:
        lesson, made = BotLesson.objects.get_or_create(
            key=key, product_id=product_id, defaults={'text': shown, 'source': 'customer'})
        if not made:
            BotLesson.objects.filter(pk=lesson.pk).update(hits=F('hits') + 1)
    forget_cache()
    return True


# ------------------------------------------------------------------ النموذج اللغوي (احتياط)
def rescue(lines, scope='admin', entries=None, timeout=90.0):
    """ما لم يفهمه العقل ← النموذج اللغوي المحلي يترجمه لأسماء قطع إنكليزية ← العقل نفسه يبحث بها،
    فلا يُقترح إلا ما هو موجود. لكل سطر: [(العبارة، Found)…] بترتيب النموذج، أو None إن لم يُفهم
    (النموذج متوقف)، أو [] إن قال إنه ليس طلب قطعة."""
    from . import llm
    understood = llm.interpret([str(l) for l in lines], timeout)
    if all(u is None for u in understood):
        return understood
    entries = entries if entries is not None else catalog(scope)

    def look(phrase):
        found = search(phrase, scope, entries, semantic=False)
        bare = ' '.join(w for w in phrase.split() if w not in _RESCUE_DROP)
        if not found.matches and bare and bare != phrase:
            found = search(bare, scope, entries, semantic=False)    # «arduino camera module» ← camera module
        if found.guessed:
            # عبارة النموذج إنكليزية سليمة: تصحيحها الإملائي («solderless» ← solder) يعطي قطعاً خطأ
            return Found(found.query, [], [], found.missing, found.split)
        # القطعة يجب أن تحمل كلمة من الوصف لا الموديل وحده: «rain sensor dht11» (موديل اخترعه النموذج)
        # لا تعني DHT11 — نعيد البحث بلا الموديلات («rain sensor»)
        words = [g for g in found.query.groups if g.kind in ('word', 'intent')]
        if words and found.matches:
            keep = [m for m in found.matches if any(g.alts & m.entry.words for g in words)]
            if not keep:
                plain = ' '.join(w for w in phrase.split() if not (re.search(r'\d', w) and re.search(r'[a-z]', w)))
                if plain and plain != phrase:
                    return look(plain)
            found = Found(found.query, keep, found.near, found.missing, found.split)
        return found
    return [None if phrases is None else [(ph, look(ph)) for ph in phrases] for phrases in understood]


_RESCUE_DROP = {'arduino', 'for', 'compatible'}
