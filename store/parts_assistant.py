"""مساعد القطع في لوحة الإدارة — نفس عقل بوت الموقع (store/brain.py) لكن للموظف.

الفهم واحد مع بوت الزبائن (الكلمات الدارجة، الإنكليزي بحروف عربية، القيم والموديلات، وصف الفائدة،
البحث بالمعنى، وما تعلّمه من اختياراتكم). الفرق هنا:
- يبحث في كل منتجات المحل غير المحذوفة، حتى المخفية عن الموقع (مع تأشيرها)،
  لأن المحل يبيعها بالحاسبات والهاتف.
- قائمة مواد بأعدادها ← لكل سطر: القطعة المطابقة، متوفرة أو لا، سعرها والمجموع، وبدائل متوفرة
  قريبة لما لا يتوفر — جاهزة للنسخ إلى الزبون أو الطباعة، أو «تجهيز» البيع بالهاتف بضغطة.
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
        found = brain.search(name, 'admin', entries, semantic=False)
        matches, near = list(found.matches), list(found.near)
        if not matches:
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
            confidence = 'high' if (top.cover >= 0.85 or top.taught == 'staff') else 'low'
        candidates = [item(s.entry, 'high' if (s.cover >= 0.85 or s.taught == 'staff') else 'low') for s in matches[:6]]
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
                    'api_url': reverse('parts_assistant_api'), 'pos_enabled': pos_enabled(request.user),
                    'learn_url': reverse('parts_assistant_learn'), 'teach_url': reverse('parts_assistant_teach'),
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
