# -*- coding: utf-8 -*-
"""MQTT لمنصة إنترنت الأشياء (وسيط Mosquitto على نفس السيرفر).

المواضيع (بأسلوب ThingSpeak):
  الجهاز ← المنصة:  channels/<id>/publish                 «field1=23.5&field2=60» أو JSON {"field1": 23.5}
                     channels/<id>/publish/fields/field<n>  القيمة وحدها
  المنصة ← الجهاز:  channels/<id>/subscribe/fields/field<n>  قيمة حقل التحكم (محفوظة retain)
  الحالة:           channels/<id>/status                    online / offline (وصية الجهاز LWT)
  البث اللحظي:      channels/<id>/live   {"ms":..,"dt":20,"field5":[..]} — لا يُخزَّن، يمر من الوسيط
                     إلى لوحات المتصفح مباشرة (WebSocket) للخطط ذات «بث لحظي» فقط.

الدخول: اسم المستخدم = رقم الجهاز، كلمة السر = مفتاح الكتابة. الصلاحيات بنمط %u في ملف ACL،
فكل جهاز لا يرى إلا مواضيعه. للبث اللحظي مستخدم مشاهدة للقراءة فقط: v<id> بكلمة سر = مفتاح القراءة. Django يكتب ملفي كلمات السر والصلاحيات كاملين من القاعدة،
وخدمة systemd تراقب الملف وتعيد تحميل الوسيط (SIGHUP) فوراً.
"""

import base64
import hashlib
import hmac
import json
import logging
import os
import secrets

from django.conf import settings

logger = logging.getLogger(__name__)

BRIDGE_USER = 'itc-bridge'


def enabled():
    return bool(getattr(settings, 'IOT_MQTT_ENABLED', False))


def topic_publish(channel_id):
    return f'channels/{channel_id}/publish'


def topic_control(channel_id, number):
    return f'channels/{channel_id}/subscribe/fields/field{number}'


def topic_status(channel_id):
    return f'channels/{channel_id}/status'


def topic_live(channel_id):
    return f'channels/{channel_id}/live'


def viewer_user(channel_id):
    """مستخدم المتصفح للبث اللحظي: يقرأ فقط (كلمة سره مفتاح القراءة)."""
    return f'v{channel_id}'


def ws_url():
    return getattr(settings, 'IOT_MQTT_WS_URL', '') if enabled() else ''


# ---------------------------------------------------------------- كلمات السر والصلاحيات
def hash_password(password, salt=None, iterations=101):
    """نفس صيغة mosquitto_passwd في Mosquitto 2.0: $7$<دورات>$<ملح>$<PBKDF2-SHA512>."""
    salt = salt or secrets.token_bytes(12)
    digest = hashlib.pbkdf2_hmac('sha512', password.encode(), salt, iterations, 64)
    return f'$7${iterations}${base64.b64encode(salt).decode()}${base64.b64encode(digest).decode()}'


ACL = """# يُولَّد تلقائياً من منصة إنترنت الأشياء — لا تعدّله يدوياً
user {bridge}
topic readwrite #

pattern write channels/%u/publish
pattern write channels/%u/publish/fields/+
pattern read channels/%u/subscribe/#
pattern readwrite channels/%u/status
"""

LIVE_ACL = """
user {pk}
topic write channels/{pk}/live
user v{pk}
topic read channels/{pk}/live
topic read channels/{pk}/status
topic read channels/{pk}/publish
"""


def _stable_hash(username, password):
    """ملح ثابت مشتق من المفتاح: الملف لا يتغيّر إلا إن تغيّرت الأجهزة أو مفاتيحها،
    فلا يُعاد تحميل الوسيط بلا داعٍ عند كل مزامنة دورية."""
    salt = hmac.new(settings.SECRET_KEY.encode(), f'{username}:{password}'.encode(), hashlib.sha256).digest()[:12]
    return hash_password(password, salt=salt)


def _atomic_write(path, text):
    tmp = f'{path}.tmp{os.getpid()}'
    with open(tmp, 'w', encoding='utf-8') as handle:
        handle.write(text)
    os.chmod(tmp, 0o640)
    os.replace(tmp, path)


def write_auth_files():
    """يكتب ملفي Mosquitto من القاعدة (الأجهزة الفعّالة في خططها فقط). آمن: لا يرفع استثناءً."""
    passwd_path = getattr(settings, 'IOT_MQTT_PASSWD_FILE', '')
    acl_path = getattr(settings, 'IOT_MQTT_ACL_FILE', '')
    if not passwd_path or not acl_path:
        return False
    try:
        from . import core
        from .models import IotAccount
        lines = [f'{BRIDGE_USER}:{_stable_hash(BRIDGE_USER, settings.IOT_MQTT_PASSWORD)}']
        live = []
        for account in IotAccount.objects.select_related('plan').prefetch_related('channels'):
            plan = account.effective_plan()
            active = set(core.active_channel_ids(account, plan))
            for channel in account.channels.all():
                if channel.pk in active:
                    lines.append(f'{channel.pk}:{_stable_hash(str(channel.pk), channel.write_key)}')
                    if plan.realtime:          # بث لحظي: كتابة للجهاز، ومشاهد للقراءة فقط
                        viewer = viewer_user(channel.pk)
                        lines.append(f'{viewer}:{_stable_hash(viewer, channel.read_key)}')
                        live.append(LIVE_ACL.format(pk=channel.pk))
        acl = ACL.format(bridge=BRIDGE_USER) + ''.join(live)
        passwd = '\n'.join(lines) + '\n'
        changed = False
        for path, text in ((acl_path, acl), (passwd_path, passwd)):   # كلمات السر أخيراً: تغييرها يُطلق إعادة التحميل
            try:
                with open(path, encoding='utf-8') as handle:
                    if handle.read() == text:
                        continue
            except (FileNotFoundError, PermissionError):
                pass        # غير موجود، أو كتبه مستخدم آخر (root) ← نستبدله (المجلد ملكنا)
            _atomic_write(path, text)
            changed = True
        return changed
    except Exception:
        logger.exception('iot: could not write mosquitto auth files')
        return False


# ---------------------------------------------------------------- النشر من المنصة
def publish(topic, payload, retain=True):
    """ينشر رسالة واحدة (قيمة تحكم من اللوحة أو الجدولة). آمن: لا يُفشل الطلب إن تعذّر."""
    if not enabled():
        return False
    try:
        from paho.mqtt import publish as mqtt_publish
        mqtt_publish.single(
            topic, payload=str(payload), qos=1, retain=retain,
            hostname=getattr(settings, 'IOT_MQTT_HOST', '127.0.0.1'),
            port=int(getattr(settings, 'IOT_MQTT_PORT', 1883)),
            auth={'username': BRIDGE_USER, 'password': settings.IOT_MQTT_PASSWORD},
            client_id=f'itc-web-{secrets.token_hex(4)}', keepalive=10)
        return True
    except Exception as error:
        logger.warning('iot: mqtt publish failed %s: %s', topic, error)
        return False


def push_control(channel_id, number, value, retain=True):
    """retain=False لزر الضغطة: حدث لحظي لا يُعاد تسليمه للجهاز عند كل إعادة اتصال."""
    return publish(topic_control(channel_id, number), value, retain=retain)


# ---------------------------------------------------------------- تفسير رسائل الأجهزة
def parse_payload(topic_rest, payload):
    """يرجع {رقم الحقل: نص القيمة} من رسالة نشر.
    topic_rest: '' لموضوع publish، أو 'fields/field3' لموضوع حقل واحد."""
    text = payload.decode('utf-8', 'replace').strip() if isinstance(payload, (bytes, bytearray)) else str(payload)
    out = {}
    if topic_rest.startswith('fields/field'):
        try:
            out[int(topic_rest[len('fields/field'):])] = text
        except ValueError:
            pass
        return out
    if text.startswith('{'):
        try:
            data = json.loads(text)
        except ValueError:
            data = {}
        items = data.items() if isinstance(data, dict) else []
    else:
        items = (part.split('=', 1) for part in text.split('&') if '=' in part)
    for key, value in items:
        key = str(key).strip()
        if key.startswith('field'):
            try:
                out[int(key[5:])] = value
            except ValueError:
                continue
    return out
