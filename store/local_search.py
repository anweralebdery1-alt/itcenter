"""Local-only product search, enabled only when a pilot index is configured."""
import hashlib
import json
import os
import re
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from functools import lru_cache
from pathlib import Path

from django.conf import settings

_STOP = set("اريد اريدلي ابي ابحث على عن في من لي عندكم مال شي شيء قطعة قطعه شغلة شغله يكون يعمل يشتغل".split())
_ALIASES = (
    (r'\b(?:ماطور|موتور|محرك)\b', 'motor محرك'),
    (r'\bاردوينو\b', 'arduino اردوينو'),
    (r'\b(?:لد|ليد|ليدات)\b', 'led ليد'),
    (r'\b(?:بردبورد|بريدبورد|لوحة تجارب)\b', 'breadboard لوحة تجارب'),
    (r'\b(?:التراسونك|الترا سونيك|موجات فوق صوتية)\b', 'ultrasonic مسافة'),
)
_LOCK = threading.BoundedSemaphore(1)
_POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix='catalog-search')


def normalize(text):
    text = re.sub(r'[\u0640\u064b-\u065f\u0670]', '', str(text).casefold())
    text = text.translate(str.maketrans('أإآٱىکگ', 'اااايكك'))
    return ' '.join(re.findall(r'[^\W_]+', text, flags=re.UNICODE))


def expanded(text):
    text = normalize(text)
    for pattern, replacement in _ALIASES:
        text = re.sub(pattern, replacement, text)
    return text


def tokens(text):
    terms = set(expanded(text).split()) - _STOP
    terms = {t[2:] if t.startswith('ال') and len(t) > 4 else t for t in terms}
    return {'ضوء' if t in ('الضوء', 'ضوء', 'نور', 'النور') else t for t in terms}


def encode_document(row):
    fields = [row['name'], row['sku'], row.get('category__name') or '', row['description'],
              json.dumps(row['specifications'], ensure_ascii=False, sort_keys=True)]
    return ' '.join(str(v) for v in fields if v)[:4000]


@lru_cache(maxsize=2)
def _model(folder):
    import onnxruntime as ort
    from tokenizers import Tokenizer
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = 1
    opts.inter_op_num_threads = 1
    opts.log_severity_level = 3
    tokenizer = Tokenizer.from_file(str(Path(folder) / 'tokenizer.json'))
    tokenizer.enable_padding()
    tokenizer.enable_truncation(max_length=128)
    session = ort.InferenceSession(str(Path(folder) / 'model.onnx'), sess_options=opts,
                                   providers=['CPUExecutionProvider'])
    return tokenizer, session


def _socket_encode(texts, socket_path, timeout=1.5):
    """يطلب المتجهات من خدمة النموذج المشتركة (store/embed_server.py) بدل تحميله هنا."""
    import base64
    import socket

    import numpy as np
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(timeout)
        conn.connect(socket_path)
        conn.sendall(json.dumps({'texts': list(texts)}).encode('utf-8') + b'\n')
        buf = b''
        while not buf.endswith(b'\n'):
            chunk = conn.recv(65536)
            if not chunk:
                break
            buf += chunk
    data = json.loads(buf.decode('utf-8'))
    if 'error' in data:
        raise RuntimeError(data['error'])
    return np.frombuffer(base64.b64decode(data['vectors']), dtype='float32').reshape(len(texts), data['dim'])


def encode(texts, folder):
    import numpy as np
    socket_path = getattr(settings, 'PILOT_EMBED_SOCKET', '')
    if socket_path:
        return _socket_encode(texts, socket_path)
    tokenizer, session = _model(str(folder))
    batch = tokenizer.encode_batch(texts)
    arrays = {
        'input_ids': np.array([x.ids for x in batch], dtype=np.int64),
        'attention_mask': np.array([x.attention_mask for x in batch], dtype=np.int64),
        'token_type_ids': np.array([x.type_ids for x in batch], dtype=np.int64),
    }
    hidden = session.run(None, {item.name: arrays[item.name] for item in session.get_inputs()})[0]
    mask = arrays['attention_mask'][..., None]
    vectors = (hidden * mask).sum(axis=1) / mask.sum(axis=1).clip(min=1)
    return (vectors / np.linalg.norm(vectors, axis=1, keepdims=True).clip(min=1e-12)).astype('float32')


def fingerprint(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def build(rows, folder, path):
    import numpy as np
    path = Path(path)
    entries = [(int(row['pk']), encode_document(row)) for row in rows]
    previous = {}
    valid_empty_index = False
    if path.exists():
        try:
            with np.load(path, allow_pickle=False) as data:
                valid_empty_index = data['vectors'].shape == (0, 384) and not len(data['ids'])
                previous = {int(k): (str(h), v) for k, h, v in zip(data['ids'], data['hashes'], data['vectors'])}
        except (OSError, ValueError, KeyError):
            pass
    changed = [(k, t) for k, t in entries if k not in previous or previous[k][0] != fingerprint(t)]
    if not changed and len(previous) == len(entries) and path.exists() and (entries or valid_empty_index):
        return len(entries), 0
    for start in range(0, len(changed), 16):
        batch = changed[start:start + 16]
        for (key, text), vector in zip(batch, encode(['passage: ' + t for _, t in batch], folder)):
            previous[key] = (fingerprint(text), vector)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, suffix='.npz', delete=False) as f:
        temp = Path(f.name)
        try:
            np.savez(f, ids=np.array([k for k, _ in entries], dtype=np.int64),
                     hashes=np.array([previous[k][0] for k, _ in entries], dtype='U64'),
                     vectors=np.vstack([previous[k][1] for k, _ in entries]) if entries else np.empty((0, 384), dtype='float32'))
        except BaseException:
            f.close()
            temp.unlink(missing_ok=True)
            raise
    try:
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)
    return len(entries), len(changed)


@lru_cache(maxsize=2)
def _index(path, version):
    import numpy as np
    with np.load(path, allow_pickle=False) as data:
        return data['ids'], data['vectors']


def _score(query, folder, index_path, visible_ids):
    path = Path(index_path)
    ids, vectors = _index(str(path), path.stat().st_mtime_ns)
    if not len(ids):
        return {}
    vector = encode(['query: ' + expanded(query)], folder)[0]
    scores = vectors @ vector
    floor = float(getattr(settings, 'PILOT_SEARCH_MIN_SIMILARITY', 0.84))
    return dict(sorted(
        ((int(pid), float(score)) for pid, score in zip(ids, scores) if int(pid) in visible_ids and score >= floor),
        key=lambda item: (-item[1], item[0]),
    )[:30])


def _semantic(query, folder, path, visible_ids):
    if getattr(settings, 'PILOT_EMBED_SOCKET', ''):
        # الخدمة المشتركة سريعة (عشرات الأجزاء من الثانية) — نطلبها مباشرة مع مهلة المقبس
        try:
            return _score(query, folder, path, visible_ids)
        except Exception:
            return None
    if not _LOCK.acquire(blocking=False):
        return None
    try:
        job = _POOL.submit(_score, query, folder, path, visible_ids)
    except Exception:
        _LOCK.release()
        return None
    job.add_done_callback(lambda _: _LOCK.release())
    try:
        return job.result(timeout=0.25)
    except (TimeoutError, OSError, ImportError, ValueError, RuntimeError):
        return None
    except Exception:
        return None


# ------------------------------------------------------------------ البحث بالكلمات
# أسماء دارجة ↔ أسماء القطع: يفهم «ماطور» و«حساس حرارة» و«سيرفو» حتى لو كتب الزبون بالعربي
# واسم القطعة بالإنكليزي. كل سطر: كلمات الزبون ← كلمات تبحث في أسماء المنتجات.
_SYNONYMS = (
    ('ماطور موتور محرك ماتور', 'motor'), ('سيرفو سيرفوموتور', 'servo'), ('ستيبر ستبر خطوي', 'stepper'),
    ('حساس حساسات سنسر سينسر', 'sensor'), ('حراره درجه', 'temperature temp dht11 dht22 ds18b20 lm35 ntc thermistor max6675'),
    ('رطوبه', 'humidity dht11 dht22'), ('مسافه', 'ultrasonic distance sr04'), ('حركه', 'pir motion sr501'),
    ('شاشه عرض', 'lcd oled tft display'), ('بطاريه', 'battery 18650 lipo'), ('شاحن شحن', 'charger charging tp4056'),
    ('ريلي ريلاي مرحل', 'relay'), ('ليد لد ليدات', 'led'), ('مقاومه', 'resistor'), ('متسعه مكثف', 'capacitor'),
    ('ترانزستور', 'transistor'), ('دايود', 'diode'), ('بزر صفاره جرس', 'buzzer'), ('كاميرا كامره', 'camera'),
    ('وايفاي', 'wifi esp8266 esp32'), ('بلوتوث', 'bluetooth hc05 hc06'), ('جيبياس', 'gps neo'),
    ('مضخه', 'pump'), ('مروحه', 'fan'), ('سماعه', 'speaker'), ('مايك مايكروفون', 'microphone'),
    ('بريدبورد بردبورد', 'breadboard'), ('جمبر اسلاك سلك', 'jumper wire cable'),
    ('راسبيري راسبري رازبيري', 'raspberry'), ('باي', 'pi'), ('زيرو', 'zero'), ('بيكو', 'pico'),
    ('اردوينو اردينو ارديونو', 'arduino'), ('اونو', 'uno'), ('نانو', 'nano'), ('ميكا ميغا ميجا', 'mega'),
    ('كاويه لحام', 'soldering solder'), ('ملتيميتر افوميتر', 'multimeter'), ('رافع', 'boost step up'),
    ('خافض', 'buck step down lm2596'), ('ريموت', 'remote ir'), ('كيباد', 'keypad'), ('جويستك', 'joystick'),
    ('ميزان', 'load cell hx711'), ('غاز دخان', 'gas smoke mq'), ('مطر', 'rain'), ('تربه', 'soil'),
    ('ضوء ضو نور', 'ldr light'), ('صوت', 'sound'), ('نبض', 'pulse heart'), ('لمس', 'touch ttp223'),
    ('قلاب', 'switch'), ('زر ازرار', 'button'), ('محول', 'converter adapter'), ('ماي ماء مي', 'water'),
    ('سيم', 'sim gsm'), ('شيلد', 'shield'), ('مديول موديول', 'module'), ('ساعه', 'rtc clock ds3231'),
    ('بوصله', 'compass'), ('اهتزاز', 'vibration'), ('مغناطيس', 'magnetic hall reed'), ('تيار', 'current acs712'),
    ('فولتيه جهد', 'voltage'), ('16x2', '1602'), ('1602', '16x2'), ('20x4', '2004'), ('2004', '20x4'),
)
_PHRASES = (('جي بي اس', 'جيبياس'), ('واي فاي', 'وايفاي'), ('لوحه تجارب', 'بريدبورد'), ('ار اف', 'rf'),
            ('ماطور ماي', 'مضخه'), ('ماطور مي', 'مضخه'), ('ماطور ماء', 'مضخه'), ('مضخه ماي', 'مضخه'))
_KW_STOP = set("""
عندكم عدكم اكو هل يوجد موجود موجوده متوفر متوفره شكد كم سعر سعره سعرها سعرهم بكم وين الكه القى القا ممكن اعرف لو
سمحت رجاء ابي اريد ابغى احتاج نريد اريدلي شنو شني ايش هذا هذه هاي هذي بيه بيها مال نوع انواع افضل احسن مو لا نعم زين
السلام عليكم هلا مرحبا كيف شلون يا اخي اخوي استاذ حبيبي على عن في من الى لي شي شيء قطعه قطع شغله شغلات اي
الفرق فرق بين مقارنه وش او ويا مع
""".split()) | _STOP
# كلمات القطع الملحقة: لا نقدّمها على القطعة نفسها ما لم يذكرها الزبون (علبة الراسبيري قبل الراسبيري)
_ACCESSORY = set('علبه علب كاميرا شيلد غطاء حامل كيبل case cover holder shield cable camera enclosure'.split())


def _kw_norm(text):
    text = normalize(str(text).replace('×', 'x').replace('✕', 'x')).replace('ة', 'ه')
    for phrase, token in _PHRASES:
        text = (' ' + text + ' ').replace(' ' + phrase + ' ', ' ' + token + ' ').strip()
    return text


def _root(word):
    for prefix in ('بال', 'وال', 'فال', 'لل', 'ال'):
        if word.startswith(prefix) and len(word) - len(prefix) >= 3:
            word = word[len(prefix):]
            break
    if len(word) > 5 and word.endswith('ات'):
        word = word[:-2]
    return word


_SYN_MAP = {}
for _ar, _en in _SYNONYMS:
    _arabic = {_root(_kw_norm(w)) for w in _ar.split()}
    for _w in _arabic:
        _SYN_MAP.setdefault(_w, set()).update(_kw_norm(_en).split(), _arabic - {_w})


def _query_groups(query):
    """كل كلمة مفيدة في سؤال الزبون ← (الكلمة نفسها، مجموعة بدائلها مع مرادفاتها)."""
    groups = []
    for word in _kw_norm(query).split():
        if word in _KW_STOP or len(word) < 2:
            continue
        root = _root(word)
        if root in _KW_STOP:
            continue
        alts = {root} | _SYN_MAP.get(root, set())
        # «ونانو»، «وريلي»: الواو العاطفة ملتصقة
        if root.startswith('و') and len(root) >= 4 and root not in _SYN_MAP:
            rest = _root(root[1:])
            alts |= {rest} | _SYN_MAP.get(rest, set())
        if all(alts != g[1] for g in groups):
            groups.append((root, alts))
    return groups[:6]


def keyword_search(query, qs, limit=6):
    """بحث بالكلمات والمرادفات وتسامح مع الأخطاء الإملائية — لا يحتاج النموذج ولا ذاكرة.
    يرجع [(منتج، غطّى كل كلمات السؤال؟)] مرتّبة بالأقرب."""
    import difflib
    import math
    groups = _query_groups(query)
    if not groups:
        return []
    asked = {r for r, _ in groups}
    rows = list(qs.values('pk', 'name', 'sku', 'description', 'specifications', 'category__name', 'quantity'))
    docs = []
    vocab = set()
    for r in rows:
        name_norm = _kw_norm(r['name'])
        name_words = {_root(w) for w in name_norm.split()} | {_kw_norm(r['sku'] or '')}
        text = _kw_norm(' '.join(str(x) for x in (r['description'], r['category__name'] or '',
                                                   json.dumps(r['specifications'], ensure_ascii=False))))
        docs.append((r, name_words, name_norm, {_root(w) for w in text.split()}))
        vocab |= name_words
    # كلمة لا توجد في أي اسم: نجرّب أقرب كلمة إملائياً (حساص ← حساس، سيرفوا ← سيرفو)
    for _, alts in groups:
        if not any(a in vocab for a in alts):
            for a in list(alts):
                if len(a) >= 4:
                    alts.update(difflib.get_close_matches(a, vocab, n=2, cutoff=0.74))

    def name_hit(alts, name_words, name_norm):
        if alts & name_words:
            return True
        # رموز فيها أرقام قد تلتصق بغيرها في الاسم: lcd1602 ← 1602
        return any(len(a) >= 3 and any(c.isdigit() for c in a) and a in name_norm for a in alts)

    need = max(1, math.ceil(len(groups) * 0.6))
    scored, partial = [], {}
    for r, name_words, name_norm, text_words in docs:
        cover = name_cover = score = 0
        for root, alts in groups:
            if name_hit(alts, name_words, name_norm):
                cover += 1
                name_cover += 1
                score += 4 if root in name_words else 3
                partial.setdefault(root, []).append((4 if root in name_words else 3, r['quantity'] > 0, -r['pk'], r['pk']))
            elif alts & text_words:
                cover += 1
                score += 1
        score -= 2 * len((name_words & _ACCESSORY) - asked)
        if cover >= need:
            scored.append((cover, name_cover, score, r['quantity'] > 0, -r['pk'], r['pk']))
    if not scored:
        # «الفرق بين اونو ونانو»، «اريد حساس وريلي»: أفضل قطعة لكل كلمة على حدة
        if len(groups) >= 2 and partial:
            ids = []
            for root, _ in groups:
                if partial.get(root):
                    best = sorted(partial[root], reverse=True)[0][3]
                    if best not in ids:
                        ids.append(best)
            by_id = qs.in_bulk(ids)
            return [(by_id[i], False) for i in ids if i in by_id][:limit]
        return []
    scored.sort(reverse=True)
    best = scored[0][:2]
    picked = [x for x in scored if x[:2] == best][:limit]
    by_id = qs.in_bulk([x[5] for x in picked])
    return [(by_id[x[5]], x[0] == len(groups)) for x in picked if x[5] in by_id]


def _intent_tokens(query):
    rules = (
        (('مسافه', 'مسافة', 'البعد', 'المسافه', 'المسافة', 'بعد الجسم', 'يبعد', 'مسافة الجدار'),
         ('hc-sr04', 'ultrasonic', 'ألتراسونك')),
        (('مرور', 'يمر', 'حركه', 'حركة', 'يتحرك'), ('hc-sr501', 'pir')),
        (('يعكس', 'عكس', 'اتجاه'), ('l298n', 'h bridge', 'h-bridge')),
        (('رطوبه', 'رطوبة', 'الرطوبه', 'الرطوبة', 'رطب', 'رطبة'), ('dht11', 'dht22', 'sht31')),
        (('شده الضوء', 'شدة الضوء', 'مقاومه ضوئيه', 'مقاومة ضوئية'), ('ldr', 'photoresistor')),
    )
    padded = ' ' + query + ' '
    matches = [terms for aliases, terms in rules if any(' ' + normalize(a) + ' ' in padded for a in aliases)]
    return matches[0] if len(matches) == 1 else ()


def _intent_filter(terms):
    from django.db.models import Q
    condition = Q()
    for term in terms:
        condition |= Q(name__icontains=term) | Q(sku__iexact=term)
    return condition


def rank(query, qs, per, sort):
    folder = getattr(settings, 'PILOT_SEARCH_MODEL', '')
    path = getattr(settings, 'PILOT_SEARCH_INDEX', '')
    query = query[:220]
    norm = normalize(query)
    if not getattr(settings, "PILOT_SEARCH_ENABLED", False) or not norm:
        return None
    # Model numbers and SKU are not interchangeable.
    exact_name = list(qs.filter(name__iexact=query)[:per])
    if exact_name:
        return exact_name, False
    exact_sku = list(qs.filter(sku__iexact=query).order_by('name', 'pk')[:per])
    if exact_sku:
        return exact_sku, False
    from django.db.models import Q
    direct = qs.filter(Q(name__icontains=query) | Q(sku__icontains=query) | Q(description__icontains=query))
    model_like = bool(re.search(r'[a-z][0-9]|[0-9][a-z]|\b[a-z]{1,5} [0-9]{2,}\b', norm))
    if model_like:
        compact = norm.replace(' ', '')
        matches = [pk for pk, name in qs.order_by('pk').values_list('pk', 'name').iterator() if compact in normalize(name).replace(' ', '')]
        if matches:
            selected = matches[:per]
            by_id = qs.in_bulk(selected)
            return [by_id[k] for k in selected if k in by_id], False
        return None
    if qs.filter(name__istartswith=query).exists():
        return None

    qtokens = tokens(query)
    if not qtokens or (len(qtokens) < 2 and direct.exists()):
        return None
    ids = set(qs.values_list('pk', flat=True))
    scores = _semantic(query, str(folder), str(path), ids) if folder and path else None
    # Offline domain vocabulary supports hand-picked common intents, never guesses a model.
    intent = _intent_tokens(norm)
    if intent:
        matches = list(qs.filter(_intent_filter(intent)).values_list('pk', flat=True)[:80])
        if matches:
            scores = {key: 1.01 for key in matches}
    elif scores:
        # Cosine scores alone are not confidence. Require domain word evidence
        # or an unusually strong, well-separated first hit.
        generic = set('يكشف كشف يقيس قياس جهاز حساس مادة عنصر نوع يشتغل يعرف بدون مطلوب يساعد اجد'.split())
        evidence = qtokens - generic
        ordered = list(scores.items())
        verified = {}
        for row in qs.filter(pk__in=scores).values(
            'pk', 'name', 'sku', 'description', 'specifications', 'category__name'
        ):
            key = row['pk']
            if evidence & tokens(encode_document(row)):
                verified[key] = scores[key]
        first, high = ordered[0]
        second = ordered[1][1] if len(ordered) > 1 else 0.84
        if high >= 0.89 and high - second >= 0.015:
            verified[first] = high
        scores = verified
    if not scores and not direct.exists():
        found = keyword_search(query, qs, per)
        if found:
            return [p for p, _ in found], not all(full for _, full in found)
    if scores is None:
        return None
    direct_ids = list(direct.values_list('pk', flat=True)[:per])
    related = sorted((key for key in scores if key not in direct_ids), key=lambda k: (-scores[k], k))
    selected = (direct_ids + related)[:per * 3]
    if not related:
        return None
    result_qs = qs
    if sort == 'offers':
        result_qs = qs.filter(is_offer=True)
    found = result_qs.in_bulk(selected)
    result = [found[k] for k in selected if k in found]
    if sort in ('price_low', 'price_high'):
        result.sort(key=lambda p: p.sell_price, reverse=(sort == 'price_high'))
    elif sort == 'newest':
        result.sort(key=lambda p: p.created_at, reverse=True)
    return result[:per], any(p.pk not in direct_ids for p in result[:per])


