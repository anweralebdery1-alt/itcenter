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
        r = self.client.post('/iot/app/pay/', {'plan': 'pro', 'months': 1, 'receipt': _png(), 'note': 'حوالة'})
        self.assertEqual(r.status_code, 302)
        pay = IotPayment.objects.get()
        self.assertEqual((pay.amount, pay.status), (15000, 'pending'))
        self.client.post('/iot/app/pay/', {'plan': 'pro', 'months': 1, 'receipt': _png()})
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
