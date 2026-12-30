"""مساعد القطع في لوحة الإدارة — نفس عقل بوت الموقع (store/brain.py) لكن للموظف.

الفهم واحد مع بوت الزبائن (الكلمات الدارجة، الإنكليزي بحروف عربية، القيم والموديلات، وصف الفائدة،
البحث بالمعنى، وما تعلّمه من اختياراتكم). الفرق هنا:
- يبحث في كل منتجات المحل غير المحذوفة، حتى المخفية عن الموقع (مع تأشيرها)،
  لأن المحل يبيعها بالحاسبات والهاتف.
- قائمة مواد بأعدادها ← لكل سطر: القطعة المطابقة، متوفرة أو لا، سعرها والمجموع، وبدائل متوفرة
  قريبة لما لا يتوفر — جاهزة للنسخ إلى الزبون أو الطباعة، أو «تجهيز» البيع المباشر بضغطة.
- اختيار الموظف لقطعة غير المقترحة يُعلّم العقل (يستفيد منه بوت الزبائن أيضاً).
"""
import json
import re

from django.contrib import admin
from django.http import HttpResponseForbidden, JsonResponse
from django.template.response import TemplateResponse
from django.urls import reverse
from django.views.decorators.http import require_POST

from . import brain
from . import local_search as ls
from .brain import Scored, analyze, catalog as _catalog, rank_entries  # noqa: F401  (يستعملها الاختبار)
from .models import SiteSettings

BRAIN = True
MAX_LINES = 150
_DIGITS = brain._DIGITS
_HEADER_WORDS = set('no sno s.no # item items component components part parts name description qty quantity '
                    'price total unit amount ت تسلسل المواد الماده ماده المكون المكونات القطعه القطع اسم '
                    'الكميه العدد السعر المجموع الوصف قائمه مواد'.split())


def catalog():
    return _catalog('admin')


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


# ------------------------------------------------------------------ أكثر من قطعة بنفس السطر
# «Breadboard + أسلاك جمبر (ربطة Male-Male وربطة Male-Female)»، «جرس + LED أخضر وأحمر + مقاومتين 220 أوم»:
# يُفصل السطر إلى قطع، كل قطعة تُطابق بقاموس المنتجات (أسماؤها الإنكليزية والعربية + المرادفات + ما علّمتموه).
_SEPS = '+＋;؛&'
_ATTR = {ls._kw_norm(w) for w in (
    'احمر أحمر اخضر أخضر ازرق أزرق اصفر أصفر ابيض أبيض اسود أسود برتقالي بنفسجي وردي '
    'red green blue yellow white black orange purple pink warm cold '
    'ذكر انثى أنثى انثي male female').split()}
_NUM_WORDS = {ls._kw_norm(w): n for w, n in (
    ('اثنين', 2), ('ثنين', 2), ('زوج', 2), ('ثلاث', 3), ('ثلاثه', 3), ('ثلاثة', 3), ('اربع', 4), ('اربعه', 4),
    ('أربعة', 4), ('خمس', 5), ('خمسه', 5), ('خمسة', 5), ('ست', 6), ('سته', 6), ('ستة', 6), ('عشر', 10),
    ('عشره', 10), ('عشرة', 10))}


def _split_top(text):
    """يفصل على + ; & خارج الأقواس فقط («(ملحوم جاهز + 5 بطاقات)» تبقى ملاحظة)."""
    out, cur, depth = [], '', 0
    for ch in text:
        if ch in '([{':
            depth += 1
        elif ch in ')]}':
            depth = max(0, depth - 1)
        if depth == 0 and ch in _SEPS:
            out.append(cur)
            cur = ''
        else:
            cur += ch
    out.append(cur)
    return [p.strip(' -–،,.') for p in out if p.strip(' -–،,.')]


def _attr_like(text):
    """بديل داخل قوس يحدد نوعاً: لون، ذكر/أنثى، قيمة (12V، 220 اوم) أو رمز إنكليزي (Male-Male)."""
    norm = ls._kw_norm(text.translate(_DIGITS).replace('-', ' '))
    words = norm.split()
    return bool(words) and len(words) <= 4 and (
        bool(set(words) & _ATTR) or re.search(r'\d', norm) is not None or re.search(r'[a-z]{2,}', norm) is not None)


def _paren_variants(seg):
    """«أسلاك جمبر (ذكر-ذكر وذكر-أنثى)» ← «أسلاك جمبر ذكر-ذكر» و«أسلاك جمبر ذكر-أنثى»."""
    for m in re.finditer(r'\(([^()]*)\)', seg):
        alts = [a.strip() for a in re.split(r'\s+و(?=\S)|\s*[،,/]\s*|\s+(?:او|أو|or)\s+', m[1]) if a.strip()]
        if len(alts) >= 2 and all(_attr_like(a) for a in alts):
            base = (seg[:m.start()] + ' ' + seg[m.end():]).strip()
            return [f'{base} {a}'.strip() for a in alts]
    return None


def _attr_pair(seg):
    """«LED أخضر وأحمر» / «red and green LED» ← قطعتان بنفس الاسم واللون مختلف."""
    words = seg.split()
    norm = [ls._kw_norm(w) for w in words]
    for i in range(1, len(words)):
        n = norm[i]
        if n.startswith('و') and n[1:] in _ATTR and norm[i - 1] in _ATTR:
            first = words[:i] + words[i + 1:]
            second = words[:i - 1] + [words[i][1:]] + words[i + 1:]
            return [' '.join(first), ' '.join(second)]
        if n in ('and', 'or', 'او', 'أو') and 0 < i < len(words) - 1 and norm[i - 1] in _ATTR and norm[i + 1] in _ATTR:
            first = words[:i] + words[i + 2:]
            second = words[:i - 1] + words[i + 1:]
            return [' '.join(first), ' '.join(second)]
    return None


def _noun_pair(seg, entries):
    """«اردوينو اونو وسيرفو»: كل جزء قطعة معروفة بقاموس المنتجات، والكل ليس قطعة واحدة ← قطعتان.
    «حساس حرارة ورطوبة» تبقى واحدة لأن عندنا قطعة اسمها هكذا."""
    words = seg.split()
    _, vocab = brain._vocab(entries)
    cuts = [i for i, w in enumerate(words) if i > 0 and len(ls._kw_norm(w)) >= 4 and ls._kw_norm(w).startswith('و')
            and brain._stem(ls._kw_norm(w)[1:]) in vocab]
    if not cuts:
        return None
    whole = brain.search(seg, 'admin', entries, semantic=False)
    if whole.strong:
        return None
    parts, start = [], 0
    for i in cuts:
        parts.append(' '.join(words[start:i]))
        words[i] = words[i][1:]
        start = i
    parts.append(' '.join(words[start:]))
    tops = []
    for p in parts:
        f = brain.search(p, 'admin', entries, semantic=False)
        if not f.strong:
            return None
        tops.append(f.strong[0].entry.pk)
    return parts if len(set(tops)) == len(tops) else None


def _count_words(seg):
    """«مقاومتين 220 أوم» ← («مقاومة 220 أوم»، 2)، «ليدين» ← ليد ×2، «ثلاث مقاومات» ← ×3."""
    words, mult = seg.split(), 1
    for i, w in enumerate(words):
        n = ls._kw_norm(w)
        if n in _NUM_WORDS and len(words) > 1:
            mult = _NUM_WORDS[n]
            del words[i]
            break
        if len(n) >= 6 and n.endswith('تين'):
            words[i], mult = n[:-3] + 'ه', 2
            break
        if len(n) >= 5 and n.endswith('ين') and not n.startswith('ال'):
            stem = n[:-2]
            if stem in _DUAL_OK:
                words[i], mult = stem, 2
                break
    return ' '.join(words), mult


_DUAL_OK = {ls._kw_norm(w) for w in 'حساس ليد ماطور محرك سيرفو بطاريه زر مفتاح ريلي سلك كيبل مروحه بورد'.split()}


def split_parts(name, entries):
    """سطر ← [(نص القطعة، مضاعف العدد)]. سطر بقطعة واحدة يرجع كما هو."""
    out = []
    for seg in _split_top(name) or [name]:
        pieces = _paren_variants(seg) or [seg]
        more = []
        for piece in pieces:
            more += _attr_pair(piece) or [piece]
        for piece in more:
            for p in (_noun_pair(piece, entries) or [piece]):
                out.append(_count_words(p))
    return out or [(name, 1)]


def looks_like_list(text):
    lines = split_lines(text)
    return len(lines) >= 2


# رسالة زبون منسوخة كما هي: تحية ومقدمة وشكر حول القائمة — تُعرض كملاحظة ولا تُحسب قطعاً
_MARKED = re.compile(r'^\s*(?:\(?\d{1,3}\s*[).\-–:]|[-–—•*▪●○·]+)\s*\S')
_PROSE_WORDS = {ls.normalize(w) for w in (
    'احنا إحنا انا أنا اني نحن طلاب طالب طالبة طالبه مرحلة مرحله المرحلة المرحله اولى أولى ثانية ثانيه ثالثة رابعة '
    'قسم كلية كليه جامعة جامعه هندسة هندسه تقنيات المعهد معهد مشروع مشروعنا مشروعي مشاريع تخرج التخرج نظام '
    'محتاجين محتاجه نحتاج احتاج نريد اريد أريد نرجو ارجو أرجو ممكن تجهيز تجهزون تجهزولنا جهزولنا تجهيزها '
    'عدنا عندنا عدنه هذا وهذا هاي هذي اول أول القطع المواد التالية التاليه الآتية الاتيه كامله كاملة '
    'التوصيل توصيل توصلون توصلوها داخل الى إلى لو سمحت الرجاء رجاء شكرا شكراً وشكرا وشكراً مشكورين ممنونين '
    'كم شكد السعر الكلي المجموع المبلغ يكلف تكلف وياكم منكم لكم عليكم يعطيكم العافية العافيه الله').split()}
_THANKS = {ls.normalize(w) for w in (
    'شكرا شكراً وشكرا وشكراً جزيلا جزيلاً مشكورين مشكور تسلم تسلمون تسلمو ممنونين ممنون الله يعطيكم يعطيك '
    'العافية العافيه يخليكم بارك فيكم ورحمة ورحمه وبركاته تحية تحيه طيبة طيبه مع التقدير').split()}


def _line_role(raw, structured):
    """item = سطر قطعة · greeting = تحية/شكر · context = كلام حول القائمة (مقدمة، طلب، سؤال)."""
    from .pilot_chat import GREET_WORDS, _is_greeting
    norm = ls.normalize(raw.translate(_DIGITS))
    words = norm.split()
    if not words:
        return 'skip'
    if _is_greeting(norm) or (len(words) <= 8 and set(words) <= (GREET_WORDS | _THANKS)):
        return 'greeting'
    marked = bool(_MARKED.match(raw))
    prose = sum(1 for w in words if w in _PROSE_WORDS)
    if not marked and len(words) <= 8 and ('التوصيل' in words or _mentions_province(norm)):
        return 'context'                     # «مع التوصيل للنجف»، «التوصيل داخل كربلاء»
    ends = raw.rstrip().endswith((':', '：', '؟', '?'))
    if marked:
        return 'item'
    if structured and (len(words) >= 5 or ends or prose >= 2):
        return 'context'                     # قائمة مرقّمة: السطر غير المرقّم الطويل كلام لا قطعة
    if ends and len(words) >= 3:
        return 'context'                     # «محتاجين هاي القطع:»، «شكد المجموع؟»
    if len(words) >= 3 and prose / len(words) >= 0.6:
        return 'context'                     # «التوصيل داخل النجف»
    if prose >= 3 and len(words) >= 6:
        return 'context'
    return 'item'


def _mentions_province(norm):
    from .pilot_chat import SHIPPING, _province
    from .views import _settings
    return bool(SHIPPING.search(norm) and _province(norm, _settings()))


def _delivery(context_lines, entries):
    """«مع التوصيل داخل النجف» ← سطر أجرة التوصيل بأجرة المحافظة من الإعدادات."""
    from .pilot_chat import SHIPPING, _province
    from .views import _settings
    text = ls.normalize(' '.join(context_lines).translate(_DIGITS))
    if not text or not SHIPPING.search(text):
        return None
    conf = _settings()
    province = _province(text, conf)
    fee = conf.delivery_fee_for(province)
    product = next((e for e in entries if ls.normalize(_ar(e.name) or e.name) in ('اجور توصيل', 'اجره توصيل', 'اجور التوصيل')), None)
    return {'province': province or '', 'fee': int(round(fee or 0)), 'product': product}


def _match_line(raw, name, qty, entries, found=None, ai=''):
    """سطر واحد ← القطعة المختارة، حالتها، المرشحات والبدائل (found جاهز من النموذج اللغوي إن وُجد)."""
    found = found if found is not None else brain.search(name, 'admin', entries, semantic=False)
    matches, near = list(found.matches), list(found.near)
    if not matches and not ai:
        sem = brain._semantic(name, entries, 'admin')
        if sem:
            by_pk = {e.pk: e for e in entries}
            near = [Scored(by_pk[k], 0, 0, False, False, 1) for k, _ in
                    sorted(sem.items(), key=lambda kv: -kv[1])[:4] if k in by_pk] + near
    # بين المطابقات الكاملة: المتوفرة بالعدد المطلوب أولاً (نانو متوفرة أحسن من نانو نافدة)
    taught = [m for m in matches if m.taught == 'staff']
    full = taught or [m for m in matches if m.cover >= 0.85] or matches[:1]
    enough = [m for m in full if m.entry.quantity >= qty]
    some = [m for m in full if m.entry.quantity > 0]
    best = (taught[:1] or enough or some or full or [None])[0]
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
        confidence = 'high' if ((top.cover >= 0.85 and not ai and not found.split) or top.taught == 'staff') else 'low'
    candidates = [item(s.entry, 'high' if (s.cover >= 0.85 or s.taught == 'staff') else 'low') for s in matches[:6]]
    # بدائل لما لا يكفي، ولكل سطر غير واثق أيضاً
    alts = []
    if status in ('missing', 'out', 'partial') or confidence == 'low':
        alts = [item(e) for e in _alternatives(matches, near, chosen)]
    line = {
        'raw': raw.strip(), 'name': name, 'qty': qty, 'status': status, 'confidence': confidence,
        'match': item(chosen, confidence) if chosen else None,
        'candidates': candidates, 'alternatives': alts,
    }
    if ai:
        line['ai'] = ai
    return line


def match_list(text, entries=None):
    from . import llm
    entries = entries if entries is not None else catalog()
    raws = split_lines(text)[:MAX_LINES]
    structured = sum(1 for r in raws if _MARKED.match(r)) >= 2
    out, skipped, context = [], 0, []
    for raw in raws:
        name, qty = parse_line(raw)
        role = _line_role(raw, structured)
        if role in ('greeting', 'context'):
            context.append(raw.strip())
            continue
        if not name or role == 'skip' or _is_header(name) or _is_header(raw) or (name.endswith(':') and len(name) < 60):
            skipped += 1
            if name and role != 'skip' and not _is_header(name):
                context.append(raw.strip())
            continue
        parts = split_parts(name, entries)
        for part, mult in parts:
            line = _match_line(raw, part, qty * mult, entries)
            if len(parts) > 1:
                line['part_of'] = name             # جزء من سطر فيه أكثر من قطعة
            out.append(line)
    result = {'type': 'list', 'lines': out, 'skipped': skipped, 'context': context,
              'truncated': len(split_lines(text)) > MAX_LINES}
    ship = _delivery(context, entries) if context else None
    if ship:
        result['delivery'] = {'province': ship['province'], 'fee': ship['fee']}
        e = ship['product']
        if e is not None and ship['fee'] > 0:
            it = item(e, 'high')
            it['price'] = ship['fee']
            it['stock'] = max(it['stock'], 1)
            where = f' — {ship["province"]}' if ship['province'] else ''
            out.append({'raw': 'التوصيل' + where, 'name': 'أجرة التوصيل' + where, 'qty': 1, 'status': 'ok',
                        'confidence': 'high', 'match': it, 'candidates': [], 'alternatives': [], 'extra': 'delivery'})
    # الأسطر غير الموجودة: يفكّر بها النموذج اللغوي بالخلفية (الصفحة تطلبها من «think» بعد العرض)
    if llm.available():
        result['rethink'] = [i for i, l in enumerate(out)
                             if not l.get('extra') and (l['status'] == 'missing' or l['confidence'] == 'low')][:12]
    return result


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
    found = brain.search(text, 'admin', entries)
    matches, near = found.matches, found.near
    strong = [s.entry for s in found.strong]
    strong_ids = {e.pk for e in strong}
    weak = [s.entry for s in matches if s.entry.pk not in strong_ids]
    missing_codes = [m for m in found.missing if m.isascii() and any(c.isdigit() for c in m)]
    if found.split and matches:
        ordered = [s.entry for s in matches] + [s.entry for s in near]
        note = 'طلبك فيه أكثر من قطعة — هاي أقرب قطعة لكل وحدة:'
        strong = [s.entry for s in matches]
    elif strong:
        ordered = strong + weak
        note = f'لگيت {len(strong)} قطعة مطابقة.' if len(strong) > 1 else 'لگيت القطعة.'
        if any(s.taught == 'staff' for s in matches[:1]):
            note += ' (حسب اختياركم السابق لنفس الطلب)'
    elif weak:
        ordered = weak + [s.entry for s in near]
        note = 'هاي أقرب القطع لطلبك:'
    else:
        ordered = [s.entry for s in near]
        lost = [m for m in found.missing if not m.startswith('~')]
        if ordered:
            note = (f'ما لگيت «{" ".join(lost[:3])}» بالضبط — هاي قطع قريبة:' if lost else 'ما لگيت هالقطعة — هاي قطع قريبة منها:')
        else:
            note = 'ما لگيت شي قريب بالمحل. جرّب اسم ثاني أو رقم الموديل — أو علّمني هالكلمة من «🎓 علّم المساعد».'
    if missing_codes and not strong:
        note = f'ما عندنا {"، ".join(missing_codes)} بالضبط. ' + ('هاي أقرب البدائل:' if ordered else '')
    picked = _dedupe(ordered, 10)
    conf = {e.pk: 'high' for e in strong}
    items = [item(e, conf.get(e.pk, 'low')) for e in picked]
    if items:
        in_stock = sum(1 for i in items if i['stock'] > 0)
        if in_stock < len(items):
            note += f' (المتوفر منها: {in_stock})'
    result = {'type': 'search', 'note': note.strip(), 'items': items}
    from . import llm
    if not found.strong and not found.split and llm.available():
        result['think'] = True          # الصفحة تسأل «think» بالخلفية: النموذج اللغوي يحاول يفهمها
    return result


def think_query(text, entries=None):
    """سؤال لم يفهمه العقل جيداً ← النموذج اللغوي ← قطع موجودة (أو لا شيء)."""
    entries = entries if entries is not None else catalog()
    got = brain.rescue([text], 'admin', entries)[0]
    if got is None:
        return {'type': 'search', 'items': [], 'note': '', 'ai': None}
    phrases = [ph for ph, _ in got]
    conf = {s.entry.pk: 'high' for _, f in got for s in f.strong[:4]}
    # المطابقات القوية لكل العبارات أولاً، ثم التقريبية
    picked = _dedupe([s.entry for _, f in got for s in f.strong[:4]] +
                     [s.entry for _, f in got for s in f.matches[:2]], 8)
    if not phrases:
        note = ''
    elif picked:
        note = '🤖 فكّرت بطلبك أكثر — فهمته: «' + ' / '.join(phrases) + '». الموجود عندنا:'
    else:
        note = '🤖 فهمته: «' + ' / '.join(phrases) + '» — لكن ما عندنا قطعة بهالاسم.'
    return {'type': 'search', 'note': note, 'items': [item(e, conf.get(e.pk, 'low')) for e in picked], 'ai': phrases}


def think_lines(lines, entries=None):
    """أسطر القائمة غير الموجودة ← النموذج اللغوي ← نفس شكل سطر القائمة (مع ai) أو None إن لم يُفهم."""
    entries = entries if entries is not None else catalog()
    rows = [(str(l.get('raw') or l.get('name') or ''), str(l.get('name') or ''), max(1, int(l.get('qty') or 1)),
             l.get('had')) for l in lines]
    got = brain.rescue([name for _, name, _, _ in rows], 'admin', entries)
    out = []
    for (raw, name, qty, had), res in zip(rows, got):
        if not res:
            out.append({'ai_none': True} if res == [] else None)
            continue
        strong = next(((ph, f) for ph, f in res if f.strong), None)
        if had:
            # سطر له قطعة تقريبية: لا نبدّلها إلا بمطابقة قوية لقطعة أخرى
            keep = not strong or had in {m.entry.pk for m in strong[1].strong}
            out.append(None if keep else _match_line(raw, name, qty, entries, found=strong[1], ai=strong[0]))
            continue
        hit = strong or next(((ph, f) for ph, f in res if f.matches), None)
        if hit:
            out.append(_match_line(raw, name, qty, entries, found=hit[1], ai=hit[0]))
        else:
            ph, f = res[0]
            line = _match_line(raw, name, qty, entries, found=f, ai=ph)
            line['status'] = 'missing'
            out.append(line)
    return out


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
                    'api_url': reverse('parts_assistant_api'), 'pos_enabled': pos_enabled(request.user),
                    'learn_url': reverse('parts_assistant_learn'), 'teach_url': reverse('parts_assistant_teach'),
                    'think_url': reverse('parts_assistant_think'),
                    'words_json': json.dumps(_words(), ensure_ascii=False)})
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


@require_POST
def think(request):
    """النموذج اللغوي المحلي (بالخلفية بعد عرض الجواب): {q} سؤال واحد، أو {lines:[{raw,name,qty}]} أسطر قائمة."""
    from . import llm
    if not _allowed(request.user):
        return JsonResponse({'ok': False, 'error': 'غير مسموح'}, status=403)
    try:
        data = json.loads(request.body.decode('utf-8') or '{}')
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({'ok': False, 'error': 'طلب غير صالح'}, status=400)
    if not llm.available():
        return JsonResponse({'ok': False, 'error': 'النموذج اللغوي غير مفعّل'})
    entries = catalog()
    try:
        if isinstance(data.get('lines'), list):
            lines = [l for l in data['lines'] if isinstance(l, dict)][:12]
            return JsonResponse({'ok': True, 'lines': think_lines(lines, entries)})
        text = str(data.get('q') or '').strip()[:300]
        if not text:
            return JsonResponse({'ok': False, 'error': 'طلب فارغ'}, status=400)
        return JsonResponse({'ok': True, **think_query(text, entries)})
    except llm.Busy:
        return JsonResponse({'ok': False, 'busy': True, 'error': 'النموذج مشغول بطلبات أخرى'})


@require_POST
def learn(request):
    """الموظف اختار قطعة لهذا السؤال (بدّلها بالجدول أو أضافها للبيع) ← يتعلّمها العقل."""
    if not _allowed(request.user):
        return JsonResponse({'ok': False, 'error': 'غير مسموح'}, status=403)
    try:
        data = json.loads(request.body.decode('utf-8') or '{}')
        pid = int(data.get('id'))
    except (ValueError, TypeError, UnicodeDecodeError):
        return JsonResponse({'ok': False, 'error': 'طلب غير صالح'}, status=400)
    text = str(data.get('q') or '').strip()[:200]
    if len(text) < 2:
        return JsonResponse({'ok': False, 'error': 'السؤال قصير'}, status=400)
    return JsonResponse({'ok': brain.learn(text, pid, 'staff', request.user)})


@require_POST
def teach(request):
    """«🎓 علّم المساعد»: كلمة الزبون ← معناها بأسماء القطع (يفهمها البوت والمساعد فوراً)."""
    from .models import BotWord
    if not _allowed(request.user):
        return JsonResponse({'ok': False, 'error': 'غير مسموح'}, status=403)
    try:
        data = json.loads(request.body.decode('utf-8') or '{}')
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({'ok': False, 'error': 'طلب غير صالح'}, status=400)
    if data.get('delete'):
        BotWord.objects.filter(pk=data.get('delete')).delete()
        brain.forget_cache()
        return JsonResponse({'ok': True, 'words': _words()})
    word = re.sub(r'\s+', ' ', str(data.get('word') or '')).strip()[:60]
    meaning = re.sub(r'\s+', ' ', str(data.get('meaning') or '')).strip()[:200]
    if word and meaning:
        BotWord.objects.update_or_create(word=word, defaults={'meaning': meaning, 'created_by': request.user})
        brain.forget_cache()
    elif word or meaning:
        return JsonResponse({'ok': False, 'error': 'اكتب الكلمة ومعناها'}, status=400)
    return JsonResponse({'ok': True, 'words': _words()})


def _words():
    from .models import BotWord
    return [{'id': w.pk, 'word': w.word, 'meaning': w.meaning} for w in BotWord.objects.order_by('-updated_at')[:60]]
