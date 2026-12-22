# -*- coding: utf-8 -*-
"""جسر MQTT ← قاعدة البيانات (خدمة systemd: itcenter-iot-mqtt).

يشترك بمواضيع الأجهزة كلها بحساب الجسر، ويحفظ القراءات بنفس حدود الخطة، ويحدّث حالة
الاتصال، وكل 20 ثانية يفحص الانقطاع وينفّذ الجدولة ويزامن كلمات سر الوسيط.
"""

import logging
import time

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import close_old_connections

from iot import bridge, mqtt

logger = logging.getLogger(__name__)
TICK = 20


class Command(BaseCommand):
    help = 'جسر MQTT لمنصة إنترنت الأشياء'

    def handle(self, *args, **opts):
        import paho.mqtt.client as paho

        client = paho.Client(paho.CallbackAPIVersion.VERSION2, client_id='itc-bridge', clean_session=True)
        client.username_pw_set(mqtt.BRIDGE_USER, settings.IOT_MQTT_PASSWORD)
        client.reconnect_delay_set(1, 30)

        def on_connect(cli, userdata, flags, reason, properties=None):
            self.stdout.write(f'connected: {reason}')
            cli.subscribe([('channels/+/publish', 0), ('channels/+/publish/fields/+', 0), ('channels/+/status', 0)])

        def on_message(cli, userdata, msg):
            if msg.topic.endswith('/status') and msg.retain:
                pass            # الحالة المحفوظة عند اشتراكنا تُطبَّق أيضاً (تُصحّح حالة الأجهزة بعد إعادة التشغيل)
            close_old_connections()
            try:
                bridge.handle(msg.topic, msg.payload)
            except Exception:
                logger.exception('bridge failed on %s', msg.topic)

        client.on_connect = on_connect
        client.on_message = on_message
        mqtt.write_auth_files()
        time.sleep(1)
        client.connect_async(settings.IOT_MQTT_HOST, int(settings.IOT_MQTT_PORT), keepalive=30)
        client.loop_start()
        try:
            while True:
                time.sleep(TICK)
                close_old_connections()
                try:
                    bridge.periodic()
                except Exception:
                    logger.exception('bridge periodic failed')
        finally:
            client.loop_stop()
