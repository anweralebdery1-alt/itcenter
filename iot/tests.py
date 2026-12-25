# -*- coding: utf-8 -*-
import io
import json
from datetime import timedelta

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone
from PIL import Image

from store.models import Customer

from .models import (Channel, ChannelField, Dashboard, Entry, IotAccount, IotPayment, IotPlan, MinuteEntry,
                     Widget)

PLAIN = override_settings(STATICFILES_STORAGE='django.contrib.staticfiles.storage.StaticFilesStorage')


def _png():
    buf = io.BytesIO()
    Image.new('RGB', (20, 20), 'white').save(buf, 'PNG')
    return SimpleUploadedFile('r.png', buf.getvalue(), content_type='image/png')


@PLAIN
class IotBase(TestCase):
    def setUp(self):
        self.customer = Customer.objects.create(phone='9647700000001', full_name='طالب')
        self.account = IotAccount.objects.create(customer=self.customer)
        self.channel = Channel.objects.create(account=self.account, name='غرفة')
        self.temp = ChannelField.objects.create(channel=self.channel, number=1, name='حرارة', unit='°C')
        self.led = ChannelField.objects.create(channel=self.channel, number=2, name='ضوء', kind=ChannelField.CONTROL,
                                               min_value=0, max_value=1)

    def login(self):
        session = self.client.session
        session['customer_phone'] = self.customer.phone
        session.save()

    def write(self, **fields):
        q = '&'.join(f'{k}={v}' for k, v in fields.items())
        return self.client.get(f'/iot/api/update?api_key={self.channel.write_key}&{q}')

    def rewind(self, seconds=20, field='last_write_at'):
        Channel.objects.filter(pk=self.channel.pk).update(**{field: timezone.now() - timedelta(seconds=seconds)})


class DeviceApiTests(IotBase):
    def test_write_rate_limit_and_unknown_fields(self):
        r = self.write(field1='23.5', field9='5')
        self.assertEqual((r.status_code, r.content), (200, b'1'))
        e = Entry.objects.get()
        self.assertEqual(e.values, {'1': 23.5})
        # الخطة المجانية: 10 ثوانٍ
        r = self.write(field1='24')
        self.assertEqual(r.status_code, 429)
        self.assertTrue(int(r['Retry-After']) >= 9)
        self.rewind()
        self.assertEqual(self.write(field1='24').content, b'2')
        self.assertEqual(self.client.get('/iot/api/update?api_key=WRONG&field1=1').status_code, 401)
        # POST JSON وترويسة ThingSpeak
        self.rewind()
        r = self.client.post('/iot/api/update', data=json.dumps({'field1': 30}), content_type='application/json',
                             HTTP_X_THINGSPEAKAPIKEY=self.channel.write_key)
        self.assertEqual(r.content, b'3')

    def test_read_endpoints_and_control(self):
        self.write(field1='21')
        ch = self.channel
        r = self.client.get(f'/iot/api/channels/{ch.pk}/feeds.json?api_key={ch.read_key}&results=5')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()['feeds'][0]['field1'], '21')
        self.assertEqual(r.json()['channel']['field1'], 'حرارة')
        self.assertEqual(self.client.get(f'/iot/api/channels/{ch.pk}/feeds.json?api_key=NOPE').status_code, 401)
        # التحكم من اللوحة ← الجهاز يقرأ
        self.login()
        d = self.client.post(f'/iot/app/field/{self.led.pk}/set/', data=json.dumps({'value': 5}),
                             content_type='application/json').json()
        self.assertEqual(d['value'], 1)          # محصور بأعلى قيمة
        self.rewind(field='last_read_at')
        r = self.client.get(f'/iot/api/channels/{ch.pk}/fields/2/last.txt?api_key={ch.write_key}')
        self.assertEqual(r.content, b'1')
        self.rewind(field='last_read_at')
        self.assertEqual(self.client.get(f'/iot/api/control?api_key={ch.write_key}').json(), {'field2': 1})
        # حقل القراءة لا يُكتب من اللوحة
        r = self.client.post(f'/iot/app/field/{self.temp.pk}/set/', data=json.dumps({'value': 1}),
                             content_type='application/json')
        self.assertEqual(r.status_code, 400)


class PlanLimitTests(IotBase):
    def test_free_limits_block_extra_fields_and_devices(self):
        self.login()
        ChannelField.objects.create(channel=self.channel, number=3, name='رطوبة')
        r = self.client.post(f'/iot/app/channel/{self.channel.pk}/', {'action': 'field', 'number': 4, 'name': 'زائد'})
        self.assertEqual(self.channel.fields.count(), 3)
        self.client.post('/iot/app/', {'action': 'new_channel', 'name': 'ثاني'})
        self.assertEqual(self.account.channels.count(), 1)

    def test_paid_plan_then_expiry_freezes_extra_fields(self):
        basic = IotPlan.objects.get(code='basic')
        pay = IotPayment.objects.create(account=self.account, plan=basic, months=2, amount=10000, receipt=_png())
        pay.approve(by='انور')
        self.account.refresh_from_db()
        self.assertEqual(self.account.effective_plan().code, 'basic')
        self.assertAlmostEqual((self.account.plan_expires_at - timezone.now()).days, 59, delta=1)
        for n in (3, 4, 5):
            ChannelField.objects.create(channel=self.channel, number=n, name=f'f{n}')
        # سرعة ثانية واحدة في الأساسية
        self.write(field1=1)
        self.rewind(seconds=1.2)
        self.assertEqual(self.write(field5=7).status_code, 200)
        # انتهى الاشتراك ← المجانية: أول 3 حقول فقط فعّالة، والبيانات باقية
        IotAccount.objects.filter(pk=self.account.pk).update(plan_expires_at=timezone.now() - timedelta(days=1))
        self.rewind()
        self.write(field1=2, field5=9)
        self.assertEqual(Entry.objects.order_by('-id').first().values, {'1': 2})
        self.assertEqual(ChannelField.objects.filter(channel__account=self.account).count(), 5)

    def test_renewal_extends_from_current_expiry(self):
        basic = IotPlan.objects.get(code='basic')
        IotPayment.objects.create(account=self.account, plan=basic, months=1, amount=5000, receipt=_png()).approve()
        self.account.refresh_from_db()
        first = self.account.plan_expires_at
        IotPayment.objects.create(account=self.account, plan=basic, months=1, amount=5000, receipt=_png()).approve()
        self.account.refresh_from_db()
        self.assertEqual((self.account.plan_expires_at - first).days, 30)


class ConsoleTests(IotBase):
    def test_login_required_and_next_redirect(self):
        r = self.client.get('/iot/app/')
        self.assertEqual(r.status_code, 302)
        self.assertIn('/account/?next=/iot/app/', r['Location'])
        self.login()
        r = self.client.get('/account/?next=/iot/app/')
        self.assertEqual(r['Location'], '/iot/app/')
        self.assertEqual(self.client.get('/account/?next=https://evil.com/').status_code, 200)

    def test_pages_render(self):
        self.login()
        self.write(field1=22)
        for url in ('/iot/', '/iot/app/', f'/iot/app/channel/{self.channel.pk}/', '/iot/app/plans/',
                    '/iot/app/pay/?plan=basic&months=3'):
            r = self.client.get(url)
            self.assertEqual(r.status_code, 200, url)
        page = self.client.get(f'/iot/app/channel/{self.channel.pk}/')
        self.assertContains(page, self.channel.write_key)
        self.assertContains(page, 'INTERVAL_MS = 10000')
        self.assertContains(self.client.get('/iot/app/pay/?plan=basic&months=3'), '15,000')
        self.assertContains(self.client.get('/'), 'منصة إنترنت الأشياء')

    def test_dashboard_widgets_and_data(self):
        self.login()
        d = Dashboard.objects.create(account=self.account, name='بيتي')
        url = f'/iot/app/d/{d.pk}/'
        add = lambda **b: self.client.post(url, data=json.dumps(dict(action='add', **b)), content_type='application/json').json()
        self.assertTrue(add(field=self.temp.pk, kind='chart', minutes=60)['ok'])
        self.assertFalse(add(field=self.temp.pk, kind='switch')['ok'])     # التحكم يحتاج حقل تحكم
        self.assertTrue(add(field=self.led.pk, kind='switch', on=1, off=0)['ok'])
        self.write(field1=20)
        chart = Widget.objects.get(kind='chart')
        data = self.client.get(f'{url}data/?series={chart.pk}').json()
        rows = {w['id']: w for w in data['widgets']}
        self.assertEqual(rows[chart.pk]['value'], 20)
        self.assertEqual(rows[chart.pk]['series'][0][1], 20)
        self.assertEqual(data['interval'], 10)
        self.assertEqual(self.client.get(url).status_code, 200)

    def test_payment_upload_and_admin_approve(self):
        from django.contrib.auth.models import User
        self.login()
        # بلا موافقة على الشروط ← لا يُقبل الطلب
        self.client.post('/iot/app/pay/', {'plan': 'pro', 'months': 1, 'receipt': _png()})
        self.assertFalse(IotPayment.objects.exists())
        page = self.client.get('/iot/app/pay/?plan=pro&months=1')
        self.assertContains(page, 'name="agree"')
        self.assertContains(page, '/iot/terms/')
        r = self.client.post('/iot/app/pay/', {'plan': 'pro', 'months': 1, 'receipt': _png(), 'note': 'حوالة',
                                               'agree': '1'})
        self.assertEqual(r.status_code, 302)
        pay = IotPayment.objects.get()
        self.assertEqual((pay.amount, pay.status), (15000, 'pending'))
        self.assertIsNotNone(pay.terms_at)
        self.client.post('/iot/app/pay/', {'plan': 'pro', 'months': 1, 'receipt': _png(), 'agree': '1'})
        self.assertEqual(IotPayment.objects.count(), 1)                    # طلب واحد بانتظار التأييد
        boss = User.objects.create_superuser('boss', 'b@x.com', 'pw-12345678')
        self.client.force_login(boss)
        self.assertContains(self.client.get(f'/admin/iot/iotpayment/{pay.pk}/change/'), 'تأييد الدفع')
        self.client.post(f'/admin/iot/iotpayment/{pay.pk}/decide/approve/')
        self.account.refresh_from_db()
        self.assertEqual(self.account.effective_plan().code, 'pro')


class CompactTests(IotBase):
    def test_old_readings_fold_into_minutes_and_expire(self):
        now = timezone.now()
        old = (now - timedelta(days=8)).replace(second=0, microsecond=0)
        for i, v in enumerate((10, 20, 30)):
            Entry.objects.create(channel=self.channel, entry_id=i + 1, created_at=old + timedelta(seconds=i * 10),
                                 values={'1': v})
        Entry.objects.create(channel=self.channel, entry_id=4, created_at=now, values={'1': 5})
        MinuteEntry.objects.create(channel=self.channel, minute=now - timedelta(days=40), values={'1': 1}, count=1)
        call_command('iot_compact', stdout=io.StringIO())
        self.assertEqual(Entry.objects.count(), 1)                           # الحديثة تبقى تفصيلية
        m = MinuteEntry.objects.get()
        self.assertEqual((m.values['1'], m.count), (20, 3))                 # المتوسط، والأقدم من شهر حُذف


class PlainHttpTests(IotBase):
    @override_settings(SECURE_SSL_REDIRECT=True)
    def test_device_api_works_over_http_but_pages_redirect(self):
        r = self.write(field1=5)
        self.assertEqual((r.status_code, r.content), (200, b'1'))
        self.assertEqual(self.client.get('/iot/').status_code, 301)
        self.assertEqual(self.client.get('/').status_code, 301)


# ================================================================ المرحلة الثانية: MQTT والتنبيهات والجدولة
from unittest import mock  # noqa: E402

from . import alerts as alerts_mod  # noqa: E402
from . import bridge, mqtt  # noqa: E402
from .models import AlertLog, AlertRule, CustomerPush, Schedule  # noqa: E402


class MqttHelpersTests(IotBase):
    def test_parse_payload_forms(self):
        self.assertEqual(mqtt.parse_payload('', b'field1=23.5&field2=60&status=x'), {1: '23.5', 2: '60'})
        self.assertEqual(mqtt.parse_payload('', b'{"field3": 1, "x": 2}'), {3: 1})
        self.assertEqual(mqtt.parse_payload('fields/field4', b' 7 '), {4: '7'})

    def test_password_hash_matches_mosquitto_passwd(self):
        import base64
        # سطر أنشأه mosquitto_passwd 2.0.11 على السيرفر لكلمة السر SECRETKEY123
        line = '$7$101$sEPO+r7mLvSKZhOF$8UvHpxmoNRDk6koAyRnGLn1D/mNRF/YCZjkfQYJKeOQmsegLk2C53/ZgbNuCofLnP5a9H4jTO8B7rMIlqYLJQA=='
        salt = base64.b64decode(line.split('$')[3])
        self.assertEqual(mqtt.hash_password('SECRETKEY123', salt=salt), line)

    def test_auth_files_only_active_devices_and_stable(self):
        import os
        import tempfile
        d = tempfile.mkdtemp()
        other = Channel.objects.create(account=self.account, name='ثانٍ')      # خارج حد المجانية (جهاز واحد)
        with override_settings(IOT_MQTT_PASSWD_FILE=os.path.join(d, 'passwd'), IOT_MQTT_ACL_FILE=os.path.join(d, 'acl'),
                               IOT_MQTT_PASSWORD='bridge-pw'):
            self.assertTrue(mqtt.write_auth_files())
            users = [l.split(':')[0] for l in open(os.path.join(d, 'passwd')).read().split()]
            self.assertEqual(users, ['itc-bridge', str(self.channel.pk)])
            self.assertNotIn(str(other.pk), users)
            self.assertIn('pattern read channels/%u/subscribe/#', open(os.path.join(d, 'acl')).read())
            self.assertFalse(mqtt.write_auth_files())       # لا تغيير ← لا إعادة تحميل للوسيط


class BridgeTests(IotBase):
    def setUp(self):
        super().setUp()
        bridge.forget()

    def test_publish_records_with_plan_limits(self):
        t = f'channels/{self.channel.pk}/publish'
        self.assertEqual(bridge.handle(t, b'field1=21.5&field9=3'), 'recorded')
        self.assertEqual(Entry.objects.get().values, {'1': 21.5})
        self.assertEqual(bridge.handle(t, b'field1=22'), 'rate-limited')       # المجانية: 10 ثوانٍ
        self.rewind()
        self.assertEqual(bridge.handle(f'channels/{self.channel.pk}/publish/fields/field2', b'1'), 'recorded')
        self.channel.refresh_from_db()
        self.assertEqual(self.channel.mqtt_status, 'online')
        self.assertEqual(bridge.handle('channels/99999/publish', b'field1=1'), 'inactive')

    def test_status_online_offline(self):
        bridge.handle(f'channels/{self.channel.pk}/status', b'offline')
        self.channel.refresh_from_db()
        self.assertFalse(self.channel.is_online())
        bridge.handle(f'channels/{self.channel.pk}/status', b'online')
        self.channel.refresh_from_db()
        self.assertTrue(self.channel.is_online())

    @mock.patch.object(mqtt, 'publish', return_value=True)
    def test_schedule_runs_for_pro_only(self, publish):
        from datetime import time as dtime
        now = timezone.now()
        local = timezone.localtime(now)
        sc = Schedule.objects.create(account=self.account, field=self.led, at=dtime(local.hour, local.minute),
                                     days='0123456', value='1')
        self.assertEqual(bridge.run_schedules(now), 0)          # المجانية: بلا جدولة
        pro = IotPlan.objects.get(code='pro')
        IotAccount.objects.filter(pk=self.account.pk).update(plan=pro, plan_expires_at=now + timedelta(days=30))
        self.assertEqual(bridge.run_schedules(now), 1)
        self.assertEqual(bridge.run_schedules(now), 0)          # مرة واحدة في دقيقتها
        publish.assert_called_with(f'channels/{self.channel.pk}/subscribe/fields/field2', 1, retain=True)
        self.channel.refresh_from_db()
        self.assertEqual(self.channel.last_values['2'], 1)
        sc.refresh_from_db()
        self.assertIsNotNone(sc.last_run_at)


class AlertTests(IotBase):
    def setUp(self):
        super().setUp()
        self.rule = AlertRule.objects.create(account=self.account, channel=self.channel, field=self.temp,
                                             kind=AlertRule.ABOVE, threshold=30, cooldown=15)

    @mock.patch.object(alerts_mod, '_send_async')
    def test_fires_on_transition_only(self, send):
        from . import core
        core.record(self.channel, {1: 25})
        core.record(self.channel, {1: 35})
        core.record(self.channel, {1: 36})                     # ما زال مرتفعاً: لا تنبيه ثانٍ
        self.assertEqual(send.call_count, 1)
        self.assertIn('35', AlertLog.objects.get().message)
        core.record(self.channel, {1: 20})                     # انخفض ← يُعاد التسليح
        core.record(self.channel, {1: 40})                     # لكن فترة الهدوء 15 دقيقة لم تمر
        self.assertEqual(send.call_count, 1)
        AlertRule.objects.filter(pk=self.rule.pk).update(last_fired_at=timezone.now() - timedelta(minutes=20))
        core.record(self.channel, {1: 20})
        core.record(self.channel, {1: 41})
        self.assertEqual(send.call_count, 2)

    @mock.patch.object(alerts_mod, 'send_push', return_value=1)
    def test_offline_rule(self, send):
        AlertRule.objects.create(account=self.account, channel=self.channel, kind=AlertRule.OFFLINE, threshold=5)
        Channel.objects.filter(pk=self.channel.pk).update(last_write_at=timezone.now() - timedelta(minutes=10))
        self.assertEqual(alerts_mod.check_offline(), 1)
        self.assertEqual(alerts_mod.check_offline(), 0)          # مرة واحدة حتى يعود الجهاز
        self.assertIn('offline', send.call_args[0][2])

    def test_rule_limits_and_push_endpoints(self):
        self.login()
        r = self.client.post(f'/iot/app/channel/{self.channel.pk}/', {'action': 'add_alert', 'kind': 'below',
                                                                      'field': self.temp.pk, 'threshold': 5})
        self.assertEqual(AlertRule.objects.count(), 1)           # المجانية: تنبيه واحد
        self.assertFalse(self.client.post('/iot/app/push/test/').json()['ok'])
        sub = {'endpoint': 'https://web.push.apple.com/abc', 'keys': {'p256dh': 'k', 'auth': 'a'}}
        d = self.client.post('/iot/app/push/subscribe/', data=json.dumps(sub), content_type='application/json').json()
        self.assertEqual(d['count'], 1)
        bad = dict(sub, endpoint='https://evil.example.com/x')
        self.assertEqual(self.client.post('/iot/app/push/subscribe/', data=json.dumps(bad),
                                          content_type='application/json').status_code, 400)
        self.assertEqual(CustomerPush.objects.get().account, self.account)

    @mock.patch.object(mqtt, 'publish', return_value=True)
    def test_dashboard_control_is_pushed_over_mqtt(self, publish):
        self.login()
        with override_settings(IOT_MQTT_ENABLED=True):
            self.client.post(f'/iot/app/field/{self.led.pk}/set/', data=json.dumps({'value': 1}),
                             content_type='application/json')
        publish.assert_called_with(f'channels/{self.channel.pk}/subscribe/fields/field2', 1, retain=True)


class LibraryTests(IotBase):
    def test_zip_and_channel_page_snippets(self):
        import zipfile
        r = self.client.get('/iot/library/ITCenterIoT.zip')
        names = zipfile.ZipFile(io.BytesIO(r.content)).namelist()
        self.assertIn('ITCenterIoT/src/ITCenterIoT.h', [n.replace('\\', '/') for n in names])
        self.assertIn('ITCenterIoT/library.properties', [n.replace('\\', '/') for n in names])
        self.login()
        page = self.client.get(f'/iot/app/channel/{self.channel.pk}/')
        self.assertContains(page, f'CHANNEL_ID = {self.channel.pk}')
        self.assertContains(page, 'iot.onControl(2, on_field2)')
        self.assertContains(page, f'channels/{self.channel.pk}/subscribe/fields/+')
        self.assertEqual(self.client.get('/iot/sw.js').status_code, 200)



class LocalizedNumberTests(IotBase):
    def test_field_range_round_trips_without_arabic_comma(self):
        self.login()
        ChannelField.objects.filter(pk=self.temp.pk).update(min_value=0.5, max_value=50)
        page = self.client.get(f'/iot/app/channel/{self.channel.pk}/').content.decode()
        self.assertIn('value="50"', page)
        self.assertIn('value="0.5"', page)
        self.assertNotIn('value="50,0"', page)
        from .views import _num
        self.assertEqual((_num('12,5'), _num('1,250'), _num('1,250.5'), _num('50')), (12.5, 1250.0, 1250.5, 50.0))


class LiveStreamTests(IotBase):
    """البث اللحظي: صلاحيات الوسيط للخطط ذات realtime فقط، وإعداد اللوحة، وزر الضغطة بلا retain."""

    def make_pro(self):
        pro = IotPlan.objects.get(code='pro')
        self.assertTrue(pro.realtime)
        self.account.plan = pro
        self.account.plan_expires_at = timezone.now() + timedelta(days=30)
        self.account.save()
        return pro

    def auth_files(self):
        import os
        import tempfile
        d = tempfile.mkdtemp()
        with override_settings(IOT_MQTT_PASSWD_FILE=os.path.join(d, 'passwd'), IOT_MQTT_ACL_FILE=os.path.join(d, 'acl'),
                               IOT_MQTT_PASSWORD='bridge-pw'):
            mqtt.write_auth_files()
            passwd = open(os.path.join(d, 'passwd')).read()
            acl = open(os.path.join(d, 'acl')).read()
        return [l.split(':')[0] for l in passwd.split()], passwd, acl

    def test_free_plan_has_no_live_permissions(self):
        users, _, acl = self.auth_files()
        self.assertNotIn(f'v{self.channel.pk}', users)
        self.assertNotIn('/live', acl)

    def test_pro_plan_gets_device_write_and_read_only_viewer(self):
        self.make_pro()
        users, passwd, acl = self.auth_files()
        pk = self.channel.pk
        self.assertIn(f'v{pk}', users)
        self.assertIn(f'user {pk}\ntopic write channels/{pk}/live\n', acl)
        self.assertIn(f'user v{pk}\ntopic read channels/{pk}/live\ntopic read channels/{pk}/status\n'
                      f'topic read channels/{pk}/publish\n', acl)
        self.assertNotIn(f'topic write channels/{pk}/publish', acl)       # المشاهد لا يكتب شيئاً
        import base64
        line = next(l for l in passwd.split() if l.startswith(f'v{pk}:'))
        salt = base64.b64decode(line.split('$')[3])
        self.assertEqual(mqtt.hash_password(self.channel.read_key, salt=salt), line.split(':', 1)[1])

    def test_dashboard_live_config_and_widget_rules(self):
        self.login()
        dash = Dashboard.objects.create(account=self.account, name='لوحة')
        url = f'/iot/app/d/{dash.pk}/'
        add = lambda: self.client.post(url, data=json.dumps({'action': 'add', 'field': self.temp.pk, 'kind': 'live',
                                                             'seconds': 30}), content_type='application/json')
        self.assertEqual(add().status_code, 400)                      # المجانية: لا رسم لحظي
        with override_settings(IOT_MQTT_ENABLED=True):
            self.assertNotContains(self.client.get(url), 'wss://')
        self.make_pro()
        r = add()
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()['widget']['options'], {'seconds': 30})
        with override_settings(IOT_MQTT_ENABLED=True, IOT_MQTT_WS_URL='wss://example.test/iot/ws'):
            page = self.client.get(url)
        self.assertContains(page, 'wss://example.test/iot/ws')
        self.assertContains(page, self.channel.read_key)
        self.assertNotContains(page, self.channel.write_key)          # مفتاح الكتابة لا يظهر في اللوحة
        with override_settings(IOT_MQTT_ENABLED=False):
            self.assertNotContains(self.client.get(url), self.channel.read_key)

    @mock.patch.object(mqtt, 'publish', return_value=True)
    def test_momentary_button_is_not_retained(self, publish):
        self.login()
        with override_settings(IOT_MQTT_ENABLED=True):
            self.client.post(f'/iot/app/field/{self.led.pk}/set/', data=json.dumps({'value': 1, 'momentary': True}),
                             content_type='application/json')
        publish.assert_called_with(f'channels/{self.channel.pk}/subscribe/fields/field2', 1, retain=False)

    def test_live_topic_is_ignored_by_bridge(self):
        from . import bridge
        self.assertEqual(bridge.handle(f'channels/{self.channel.pk}/live', b'{"field1":[1,2,3]}'), 'ignored')
        self.assertFalse(Entry.objects.exists())

    def test_cash_payment_without_receipt(self):
        pay = IotPayment.objects.create(account=self.account, plan=IotPlan.objects.get(code='pro'), months=1,
                                        amount=15000, note='نقداً في المحل')
        pay.approve(by='admin')
        self.account.refresh_from_db()
        self.assertEqual(self.account.effective_plan().code, 'pro')


class LifecycleTests(IotBase):
    """انتهاء الاشتراك: فترة سماح للقراءات، تذكيرات، وأرشفة الحساب الخامل وإعادة تفعيله."""

    def make_paid(self, code='pro', expires_in_days=30):
        self.account.plan = IotPlan.objects.get(code=code)
        self.account.plan_expires_at = timezone.now() + timedelta(days=expires_in_days)
        self.account.save()

    def test_grace_keeps_paid_retention_then_free(self):
        self.make_paid('pro', expires_in_days=-5)          # انتهى قبل 5 أيام (المجانية 30 يوماً، الاحترافية 90)
        self.account.refresh_from_db()
        self.assertEqual(self.account.effective_plan().code, 'free')
        self.assertTrue(self.account.in_grace())
        self.assertEqual(self.account.retention_plan().code, 'pro')
        now = timezone.now()
        MinuteEntry.objects.create(channel=self.channel, minute=now - timedelta(days=60), values={'1': 1}, count=1)
        call_command('iot_compact', stdout=io.StringIO())
        self.assertEqual(MinuteEntry.objects.count(), 1)                 # محفوظة في فترة السماح
        IotAccount.objects.filter(pk=self.account.pk).update(plan_expires_at=now - timedelta(days=31))
        call_command('iot_compact', stdout=io.StringIO())
        self.assertEqual(MinuteEntry.objects.count(), 0)                 # بعد السماح ← مدة المجانية

    def test_expiry_reminders_once_per_stage(self):
        from . import lifecycle
        self.make_paid('basic', expires_in_days=6)
        with mock.patch.object(alerts_mod, 'send_push', return_value=1) as push:
            self.assertEqual(lifecycle.remind_expiring(), 1)
            self.assertEqual(lifecycle.remind_expiring(), 0)             # لا تكرار لنفس المرحلة
            self.assertIn('in 6 days', push.call_args[0][2])
            IotAccount.objects.filter(pk=self.account.pk).update(plan_expires_at=timezone.now() + timedelta(hours=5))
            self.assertEqual(lifecycle.remind_expiring(), 1)             # قبل يوم
            IotAccount.objects.filter(pk=self.account.pk).update(plan_expires_at=timezone.now() - timedelta(hours=1))
            self.assertEqual(lifecycle.remind_expiring(), 1)             # انتهى
            self.assertIn('Free plan', push.call_args[0][2])
            self.assertEqual(lifecycle.remind_expiring(), 0)
            # تجديد ← تاريخ انتهاء جديد فتبدأ المراحل من جديد لاحقاً
            IotAccount.objects.filter(pk=self.account.pk).update(plan_expires_at=timezone.now() + timedelta(days=3))
            self.assertEqual(lifecycle.remind_expiring(), 1)
        self.assertEqual(AlertLog.objects.filter(account=self.account).count(), 4)

    def test_idle_account_archived_and_reactivated(self):
        import os
        import tempfile
        from . import lifecycle
        old = timezone.now() - timedelta(days=200)
        IotAccount.objects.filter(pk=self.account.pk).update(created_at=old)
        Channel.objects.filter(pk=self.channel.pk).update(last_write_at=old)
        d = tempfile.mkdtemp()
        files = dict(IOT_MQTT_PASSWD_FILE=os.path.join(d, 'passwd'), IOT_MQTT_ACL_FILE=os.path.join(d, 'acl'),
                     IOT_MQTT_PASSWORD='bridge-pw')
        with override_settings(**files), mock.patch.object(alerts_mod, 'send_push', return_value=0):
            self.assertEqual(lifecycle.archive_idle(), [self.account.pk])
            self.assertEqual(lifecycle.archive_idle(), [])
            users = [l.split(':')[0] for l in open(files['IOT_MQTT_PASSWD_FILE']).read().split()]
        self.assertNotIn(str(self.channel.pk), users)                    # الجهاز لا يتصل بالوسيط
        self.assertEqual(self.write(field1=5).status_code, 403)          # ولا يكتب عبر HTTP
        self.assertTrue(self.channel.fields.exists())                    # الإعدادات باقية
        self.login()
        page = self.client.get('/iot/app/')
        self.assertContains(page, 'Your account is archived')
        self.client.post('/iot/app/', {'action': 'unarchive'})
        self.account.refresh_from_db()
        self.assertIsNone(self.account.archived_at)
        self.assertIsNotNone(self.account.last_seen_at)
        self.assertEqual(self.write(field1=5).status_code, 200)

    def test_active_or_paid_accounts_not_archived(self):
        from . import lifecycle
        old = timezone.now() - timedelta(days=200)
        IotAccount.objects.filter(pk=self.account.pk).update(created_at=old)
        Channel.objects.filter(pk=self.channel.pk).update(last_write_at=timezone.now() - timedelta(days=3))
        self.assertEqual(lifecycle.archive_idle(), [])                   # جهاز أرسل مؤخراً
        Channel.objects.filter(pk=self.channel.pk).update(last_write_at=old)
        self.make_paid('basic', expires_in_days=10)
        IotAccount.objects.filter(pk=self.account.pk).update(created_at=old)
        self.assertEqual(lifecycle.archive_idle(), [])                   # مشترك ساري

    def test_payment_approval_unarchives(self):
        IotAccount.objects.filter(pk=self.account.pk).update(archived_at=timezone.now())
        pay = IotPayment.objects.create(account=self.account, plan=IotPlan.objects.get(code='basic'), months=1, amount=5000)
        pay.approve(by='admin')
        self.account.refresh_from_db()
        self.assertIsNone(self.account.archived_at)

    def test_terms_page_and_grace_banner(self):
        r = self.client.get('/iot/terms/')
        self.assertContains(r, 'Terms of use')
        self.assertContains(r, 'grace period')
        self.make_paid('pro', expires_in_days=-2)
        self.login()
        self.assertContains(self.client.get('/iot/app/'), 'Your older readings are kept until')


class HistoryTests(IotBase):
    """سجل القراءات لأي فترة: رسم حقل بإحصاء، جدول بصفحات، وتصدير يشمل متوسطات الدقائق."""

    def setUp(self):
        super().setUp()
        self.now = timezone.now().replace(microsecond=0)
        for i, v in enumerate((10, 20, 30, 'on')):
            Entry.objects.create(channel=self.channel, entry_id=i + 1, created_at=self.now - timedelta(minutes=10 - i),
                                 values={'1': v, '2': 1})
        MinuteEntry.objects.create(channel=self.channel, minute=self.now - timedelta(days=20), values={'1': 5.5}, count=4)

    def fmt(self, dt):
        return timezone.localtime(dt).strftime('%Y-%m-%dT%H:%M')

    def test_chart_stats_and_rows(self):
        self.login()
        page = self.client.get(f'/iot/app/channel/{self.channel.pk}/history/')
        self.assertContains(page, 'Oldest stored reading')
        url = f'/iot/app/channel/{self.channel.pk}/history/data/'
        d = self.client.get(url, {'from': self.fmt(self.now - timedelta(days=30)), 'to': self.fmt(self.now + timedelta(minutes=1)),
                                  'field': 1}).json()
        stats = d['chart']['stats']
        self.assertEqual((stats['min'], stats['max']), (5.5, 30))       # النص «on» يُتجاهل في الرسم
        self.assertEqual(stats['count'], 3 + 4)                          # 3 قراءات + دقيقة فيها 4
        self.assertEqual(len(d['rows']), 5)
        self.assertEqual(d['rows'][0]['v']['1'], 'on')                   # الأحدث أولاً
        self.assertEqual(d['rows'][-1]['avg'], 4)                        # الأقدم متوسط دقيقة
        self.assertFalse(d['more'])
        # فترة ضيقة: آخر 15 دقيقة فقط
        d = self.client.get(url, {'from': self.fmt(self.now - timedelta(minutes=15)), 'to': self.fmt(self.now + timedelta(minutes=1)),
                                  'part': 'rows'}).json()
        self.assertEqual(len(d['rows']), 4)
        self.assertNotIn('chart', d)

    def test_rows_pagination(self):
        from . import core
        for i in range(150):
            Entry.objects.create(channel=self.channel, entry_id=100 + i, created_at=self.now - timedelta(hours=2, seconds=i),
                                 values={'1': i})
        start, end = self.now - timedelta(days=1), self.now + timedelta(minutes=1)
        rows, more = core.history_rows(self.channel, start, end)
        self.assertEqual((len(rows), more), (100, True))
        rows2, more2 = core.history_rows(self.channel, start, end, before=rows[-1][0])
        self.assertEqual((len(rows2), more2), (54, False))
        self.assertTrue(rows2[0][0] < rows[-1][0])

    def test_other_account_cannot_read_history(self):
        other = Customer.objects.create(phone='9647700000002')
        session = self.client.session
        session['customer_phone'] = other.phone
        session.save()
        self.assertEqual(self.client.get(f'/iot/app/channel/{self.channel.pk}/history/data/').status_code, 404)

    def test_history_api_with_read_key(self):
        """لوحة HTML خارجية تقرأ السجل بمفتاح القراءة (بلا تسجيل دخول)، مع CORS وحد الطلبات."""
        url = f'/iot/api/channels/{self.channel.pk}/history.json'
        span = {'from': (self.now - timedelta(days=30)).isoformat(), 'to': (self.now + timedelta(minutes=1)).isoformat()}
        r = self.client.get(url, {**span, 'api_key': self.channel.read_key, 'field': 1})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r['Access-Control-Allow-Origin'], '*')
        d = r.json()
        self.assertEqual((d['chart']['stats']['min'], d['chart']['stats']['max']), (5.5, 30))
        self.assertEqual(len(d['rows']), 5)
        self.assertEqual(d['fields']['1'], {'name': 'حرارة', 'unit': '°C', 'kind': 'sensor'})
        # طلب ثانٍ فوراً ← 429 (ثانيتان على الأقل)، ثم يُقبل
        self.assertEqual(self.client.get(url, {**span, 'api_key': self.channel.read_key}).status_code, 429)
        self.rewind(field='last_read_at')
        d = self.client.get(url, {**span, 'api_key': self.channel.read_key, 'part': 'rows'}).json()
        self.assertNotIn('chart', d)
        self.assertEqual(d['rows'][0]['v'], {'1': 'on', '2': 1})
        # بلا حقل: أول حقل قراءة (لا التحكم)
        self.rewind(field='last_read_at')
        self.assertEqual(self.client.get(url, {**span, 'api_key': self.channel.read_key, 'part': 'chart'}).json()['field'], 1)
        self.rewind(field='last_read_at')
        self.assertEqual(self.client.get(url, {'api_key': 'WRONG'}).status_code, 401)

    def test_export_includes_minute_averages_and_range(self):
        self.account.plan = IotPlan.objects.get(code='basic')
        self.account.plan_expires_at = timezone.now() + timedelta(days=30)
        self.account.save()
        self.login()
        r = self.client.get(f'/iot/app/channel/{self.channel.pk}/export.csv')
        text = b''.join(r.streaming_content).decode('utf-8-sig')
        lines = text.strip().splitlines()
        self.assertEqual(len(lines), 1 + 5)
        self.assertIn('minute avg (4)', lines[1])                         # الأقدم أولاً ومعه متوسط الدقيقة
        r = self.client.get(f'/iot/app/channel/{self.channel.pk}/export.csv',
                            {'from': self.fmt(self.now - timedelta(minutes=15))})
        lines = b''.join(r.streaming_content).decode('utf-8-sig').strip().splitlines()
        self.assertEqual(len(lines), 1 + 4)


class HelpAndAiGuideTests(IotBase):
    """دليل الاستخدام خلف زر، ودليل المساعد الذكي: عام، وبيانات الجهاز لصاحبه فقط، ولا مفاتيح أبداً."""

    def test_help_page_and_nav_button(self):
        self.login()
        self.assertContains(self.client.get('/iot/app/'), '/iot/app/help/')
        r = self.client.get('/iot/app/help/')
        self.assertContains(r, 'The basics')
        self.assertContains(r, f'/iot/ai-guide.md?channel={self.channel.pk}')
        self.assertNotContains(r, self.channel.write_key)

    def test_public_guide_has_no_device_data(self):
        r = self.client.get('/iot/ai-guide.md', {'channel': self.channel.pk})
        self.assertEqual(r['Content-Type'], 'text/markdown; charset=utf-8')
        text = r.content.decode()
        self.assertIn('channels/<ID>/publish', text)
        self.assertNotIn('## 8.', text)                       # غير مسجّل ← لا بيانات جهاز
        self.assertNotIn(self.channel.write_key, text)
        self.assertEqual(self.client.get('/iot/llms.txt').status_code, 200)

    def test_owner_guide_has_fields_but_no_keys(self):
        self.login()
        r = self.client.get('/iot/ai-guide.md', {'channel': self.channel.pk, 'download': 1})
        text = r.content.decode()
        self.assertIn('attachment', r['Content-Disposition'])
        self.assertIn(f'Device ID: **{self.channel.pk}**', text)
        self.assertIn('| field1 | حرارة | sensor | °C |', text)
        self.assertNotIn(self.channel.write_key, text)
        self.assertNotIn(self.channel.read_key, text)
        other = Customer.objects.create(phone='9647700000003')
        session = self.client.session
        session['customer_phone'] = other.phone
        session.save()
        self.assertNotIn('## 8.', self.client.get('/iot/ai-guide.md', {'channel': self.channel.pk}).content.decode())

    def test_code_guide_folded_on_device_page(self):
        self.login()
        r = self.client.get(f'/iot/app/channel/{self.channel.pk}/')
        self.assertContains(r, '<details class="panel fold mt-3" id="codeGuide">')
        self.assertContains(r, 'AI guide')


class EnglishPlatformTests(IotBase):
    """المنصة بالإنجليزية: لغة Django إنجليزية تحت /iot/ فقط، والمحتوى من اليسار لليمين، وبقية المتجر عربي."""

    def test_iot_pages_are_english_and_store_stays_arabic(self):
        from django.utils import translation
        r = self.client.get('/iot/')
        self.assertEqual(r['Content-Language'], 'en')
        self.assertContains(r, 'class="iot-wrap iot-en" dir="ltr" lang="en"')
        self.assertContains(r, 'Start free')
        self.assertEqual(IotPlan.free().name, 'Free')                 # أسماء الخطط بعد الترحيل
        self.login()
        page = self.client.get('/iot/app/')
        self.assertContains(page, 'My IoT')
        self.assertContains(page, 'Plan limit reached')
        self.assertNotIn('Content-Language', self.client.get('/about/'))
        self.assertEqual(translation.get_language(), 'ar')            # لا تسرّب اللغة بعد الطلب

    def test_floats_render_with_a_dot(self):
        self.login()
        self.channel.fields.filter(pk=self.temp.pk).update(min_value=12.5)
        page = self.client.get(f'/iot/app/channel/{self.channel.pk}/')
        self.assertContains(page, 'value="12.5"')
        self.assertNotContains(page, '12,5')

