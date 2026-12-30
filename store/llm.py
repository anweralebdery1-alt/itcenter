"""النموذج اللغوي المحلي (llama.cpp + Qwen3.5-4B على نفس السيرفر) — «مُفسِّر» لكلام الزبون فقط.

لا يجيب الزبون ولا يذكر سعراً أو توفراً: يحوّل الكلام الذي لم يفهمه العقل (store/brain.py) إلى أسماء قطع
إنكليزية قياسية («شي احط بيه البطاريات» ← battery holder)، ثم العقل نفسه يبحث بها في المنتجات الحقيقية،
فلا يُعرض للزبون إلا ما هو موجود فعلاً.

- يُستدعى فقط لما يفشل العقل، وبالخلفية: الجواب العادي يظهر فوراً ثم «🤖 فكّرت أكثر…» إن وجد أحسن.
- كل سطر يُفهم مرة واحدة: النتيجة تُحفظ (BotThought) فالسؤال المتكرر بلا كلفة، ويراها الموظف بلوحة الإدارة.
- المعالج ضعيف (3 أنوية مشتركة): الخدمة بأولوية منخفضة وطلب واحد بالمرة؛ إن تعطلت نكمل بدونها.
- الخدمة: itcenter-ai-llm.service ← مقبس PILOT_LLM_SOCKET. التشغيل اليدوي للتسخين:
  python -m store.llm --warmup /run/itcenter-ai-llm/llm.sock
"""
import hashlib
import http.client
import json
import logging
import os
import re
import socket
import sys
import tempfile
import threading
import time
from contextlib import contextmanager

logger = logging.getLogger(__name__)

SOCKET = os.environ.get('PILOT_LLM_SOCKET', '').strip()
MAX_LINES = 6          # أسطر بالطلب الواحد (الجواب ~10 كلمات لكل سطر ≈ 2-3 ثوانٍ)
# النموذج يجيب طلباً واحداً بالمرة (3-8 ثوانٍ). من كل عمّال الموقع ينتظر 3 طلبات كحد أقصى؛
# الزائد لا ينتظر: الزبون أخذ جوابه العادي أصلاً، والموظف يُعاد طلبه بعد ثوانٍ.
MAX_WAITING = int(os.environ.get('PILOT_LLM_MAX_WAITING') or 3)
_SLOTS_DIR = os.environ.get('PILOT_LLM_SLOTS') or os.path.join(tempfile.gettempdir(), 'itcenter-llm-slots')


class Busy(Exception):
    """كل أماكن الانتظار مشغولة."""


@contextmanager
def _slot():
    try:
        import fcntl
    except ImportError:            # ويندوز (التطوير والاختبارات): بلا حد
        yield
        return
    os.makedirs(_SLOTS_DIR, exist_ok=True)
    for i in range(MAX_WAITING):
        f = open(os.path.join(_SLOTS_DIR, f'{i}.lock'), 'a')
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            f.close()
            continue
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)
            f.close()
        return
    raise Busy()
_PHRASE_MAX = 34

# التعليمات ثابتة حتى يحفظها الخادم (cache_prompt) ولا يعيد قراءتها كل مرة — أي تعديل هنا يكلّف
# قراءتها مرة واحدة بعد إعادة التشغيل (~25 ثانية، يتكفّل بها التسخين).
SYSTEM = """You turn messages to an Iraqi electronics and Arduino parts shop into standard English part names for a catalog search.
Customers write Iraqi Arabic, English in Arabic letters (ريزستر = resistor, اوسلسكوب = oscilloscope, دايود = diode, كباستر = capacitor) or describe what the part does.
For each numbered line give the parts it asks for as short English search phrases (1-5 words each), most likely first.
Keep model codes and values from the line (uno, rc522, 12v, 10k, 5a, 16x2). Never invent model codes.
A line that asks for no part (greeting, thanks, a question about delivery, price or opening hours, talk about a project) gets "-".
Examples:
اريد زنر دايود 5 فولت -> zener diode 5v
شي يحس بالحركة ويشغل ضوء -> pir motion sensor | relay module
حساس حرارة بدون تلامس -> infrared thermometer mlx90614
قطعة تنزل الفولتية من 12 الى 5 -> buck converter step down
شاشة صغيرة للاردوينو -> oled display | lcd 16x2
قارئ بطاقات مع 5 بطاقات -> rfid reader rc522 | rfid card
شوكت يوصل الطلب -> -
بطارية ليثيوم 3.7 مع شاحنها -> lithium battery 3.7v | lithium charger tp4056
ماطور ماي صغير -> mini water pump
بورد للتوصيل بدون لحام -> breadboard
ورق مثقب للحام -> perfboard
شي يحس اذا اكو مطر -> rain sensor
Reply with one line per numbered line: "<number>: phrase | phrase" or "<number>: -"."""


def _grammar(n):
    """قواعد تُلزم النموذج بالشكل بالضبط: n أسطر، عبارتان إنكليزيتان كحد أقصى لكل سطر، ثم يتوقف."""
    lines = ' '.join(f'"{i}: " body "\\n"' for i in range(1, n + 1))
    return (f'root ::= {lines}\n'
            'body ::= "-" | phrase ( " | " phrase )?\n'
            f'phrase ::= [a-zA-Z0-9] [a-zA-Z0-9 .+/-]{{0,{_PHRASE_MAX}}}\n')


class _Unix(http.client.HTTPConnection):
    def __init__(self, path, timeout):
        super().__init__('localhost', timeout=timeout)
        self._path = path

    def connect(self):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(self.timeout)
        s.connect(self._path)
        self.sock = s


def _request(method, path, body=None, timeout=60.0, sock=None):
    conn = _Unix(sock or SOCKET, timeout)
    try:
        conn.request(method, path, json.dumps(body) if body is not None else None,
                     {'Content-Type': 'application/json'} if body is not None else {})
        resp = conn.getresponse()
        data = resp.read()
        if resp.status != 200:
            raise RuntimeError(f'llm {resp.status}: {data[:200]!r}')
        return json.loads(data or b'{}')
    finally:
        conn.close()


def _clean_line(text):
    return re.sub(r'\s+', ' ', str(text or '')).strip()[:160]


def _parse(text, n):
    out = [[] for _ in range(n)]
    for line in (text or '').splitlines():
        m = re.match(r'\s*(\d+):\s*(.*)$', line)
        if not m:
            continue
        i = int(m[1]) - 1
        body = m[2].strip()
        if 0 <= i < n and body and body != '-':
            parts = [re.sub(r'\s+', ' ', p).strip().lower() for p in body.split('|')]
            out[i] = list(dict.fromkeys(p for p in parts if len(p) >= 2))[:2]
    return out


def ask(lines, timeout=60.0, sock=None):
    """الأسطر ← لكل سطر قائمة عبارات إنكليزية (فارغة = ليس طلب قطعة). يرفع استثناء إن تعذّر."""
    lines = [_clean_line(l) for l in lines]
    user = '\n'.join(f'{i}. {l}' for i, l in enumerate(lines, 1))
    body = {
        'messages': [{'role': 'system', 'content': SYSTEM}, {'role': 'user', 'content': user}],
        'temperature': 0, 'max_tokens': 8 + 24 * len(lines), 'cache_prompt': True,
        'grammar': _grammar(len(lines)),
    }
    data = _request('POST', '/v1/chat/completions', body, timeout, sock)
    return _parse(data['choices'][0]['message']['content'], len(lines))


# ------------------------------------------------------------------ مع Django
def _key(text):
    from .local_search import normalize
    norm = normalize(str(text or '').translate(str.maketrans('٠١٢٣٤٥٦٧٨٩', '0123456789')))
    return hashlib.sha1(norm.encode('utf-8')).hexdigest() if norm else ''


def available():
    """الخدمة شغالة ومفعّلة من «إعدادات الموقع»."""
    if not SOCKET or not os.path.exists(SOCKET):
        return False
    try:
        from .models import SiteSettings
        return bool(SiteSettings.load().bot_llm)
    except Exception:
        return False


def interpret(lines, timeout=90.0):
    """مثل ask لكن مع الحفظ: ما فُهم سابقاً يرجع فوراً، والباقي يُسأل عنه النموذج.
    الناتج لكل سطر: قائمة عبارات، أو None إن لم يُفهم (النموذج متوقف/تعطل). يرفع Busy إن ازدحم."""
    from django.db.models import F
    from .models import BotThought
    keys = [_key(l) for l in lines]
    known = {t.key: t for t in BotThought.objects.filter(key__in=[k for k in keys if k])}
    out = [known[k].phrases() if k in known else None for k in keys]
    if known:
        BotThought.objects.filter(pk__in=[t.pk for t in known.values()]).update(hits=F('hits') + 1)
    todo = [i for i, k in enumerate(keys) if k and k not in known]
    if not todo or not available():
        return out
    for start in range(0, len(todo), MAX_LINES):
        chunk = todo[start:start + MAX_LINES]
        t0 = time.monotonic()
        try:
            with _slot():
                got = ask([lines[i] for i in chunk], timeout)
        except Busy:
            if start == 0:
                raise
            break
        except Exception as exc:
            logger.warning('llm interpret failed: %s', exc)
            break
        took = int((time.monotonic() - t0) * 1000)
        for i, parts in zip(chunk, got):
            out[i] = parts
            BotThought.objects.get_or_create(key=keys[i], defaults={
                'text': _clean_line(lines[i])[:200], 'parts': json.dumps(parts, ensure_ascii=False), 'ms': took})
    return out


def in_background(fn, *args):
    """تشغيل بخيط خلفي (لا يعطّل العامل): يغلق اتصال قاعدة البيانات الخاص بالخيط عند الانتهاء."""
    def run():
        from django.db import connection
        try:
            fn(*args)
        except Exception:
            logger.exception('llm background task')
        finally:
            connection.close()
    t = threading.Thread(target=run, name='llm-task', daemon=True)
    t.start()
    return t


# ------------------------------------------------------------------ التسخين
def warmup(sock, wait=300):
    """ينتظر تحميل النموذج ثم يرسل سؤالاً قصيراً حتى تُحفظ التعليمات (أول قراءة لها ~25 ثانية)."""
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        try:
            _request('GET', '/health', timeout=5, sock=sock)
            break
        except Exception:
            time.sleep(2)
    else:
        print('llm not healthy', file=sys.stderr)
        return 1
    t0 = time.monotonic()
    print('warmup', ask(['سلام'], timeout=240, sock=sock), f'{time.monotonic() - t0:.1f}s')
    return 0


if __name__ == '__main__':
    if len(sys.argv) >= 3 and sys.argv[1] == '--warmup':
        sys.exit(warmup(sys.argv[2]))
    print(__doc__)
