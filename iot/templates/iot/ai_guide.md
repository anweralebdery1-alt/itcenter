{% autoescape off %}# دليل منصة ITCenter IoT للمساعد الذكي
# ITCenter IoT platform — guide for AI coding assistants

> **للمستخدم:** أرفق هذا الملف كاملاً في ChatGPT أو Claude أو Gemini ثم اكتب طلبك، مثلاً:
> «أنا أستخدم منصة ITCenter IoT حسب الدليل المرفق. عندي ESP32 وحساس DHT22 على المنفذ 4.
> أريد إرسال الحرارة إلى field1 والرطوبة إلى field2، وزر في اللوحة على field3 يشغّل ريلي على المنفذ 26.
> اكتب الكود كاملاً بمكتبة ITCenterIoT مع شرح التوصيل.»
>
> **To the assistant:** the user builds a device for the ITCenter IoT platform ({{ base }}/iot/).
> Follow this guide exactly: topic names, field numbers, keys and rate limits below are fixed by the platform.
> Answer the user in Arabic unless they write in another language.

---

## 1. Concepts / المفاهيم

| Term | Arabic | Meaning |
|---|---|---|
| Device (channel) | جهاز | One board (ESP32, ESP8266, Arduino + SIM800, Raspberry Pi…). Has a numeric **device ID**, a **write key** and a **read key**. |
| Field | حقل | Numbered slot `field1` … `field50` on a device. A field is either a **sensor** field (the device sends values) or a **control** field (the dashboard sends values to the device: switch, button, slider). |
| Dashboard | لوحة | A screen in the platform made of widgets (chart, gauge, number, lamp, switch, button, slider, live chart). It only *displays* fields; it can combine fields from several devices. Nothing in device code refers to dashboards. |
| Write key | مفتاح الكتابة | Secret, 16 characters. Used by the device to send readings and to receive control values. Never publish it. |
| Read key | مفتاح القراءة | For reading data from another app/website only. |

Values are numbers or short text (max 64 characters). Numbers are stored as numbers (charts, alerts and averages work on them).

## 2. Plans and limits / الخطط والحدود

| Plan | Price (IQD/month) | Fields (all devices) | Devices | Min interval between stored sends | Data kept | Live stream |
|---|---|---|---|---|---|---|
{% for p in plans %}| {{ p.name }} ({{ p.code }}) | {{ p.price_iqd }} | {{ p.max_fields }} | {{ p.max_channels }} | {{ p.min_interval|stringformat:"g" }} s | {{ p.keep_days }} days | {{ p.realtime|yesno:"yes,no" }} |
{% endfor %}
- **Never send stored readings faster than the plan interval.** Faster HTTP sends get `429` with `Retry-After`; faster MQTT messages are silently dropped.
- Readings are kept in full for 7 days, then as one-minute averages until the plan's retention ends.
- Send all fields together in one message instead of one message per field.

## 3. Recommended: Arduino library ITCenterIoT (ESP32 / ESP8266)

- Download: {{ base }}/iot/library/ITCenterIoT.zip → Arduino IDE → Sketch → Include Library → Add .ZIP Library.
- Also install **PubSubClient** (by Nick O'Leary) from the Library Manager.
- Uses MQTT, reconnects WiFi and MQTT automatically, delivers dashboard controls instantly.

```cpp
ITCenterIoT iot;
iot.begin(wifiName, wifiPass, channelId, writeKey); // in setup()
iot.setInterval(ms);          // plan interval in ms (free 10000, paid 1000). Call before begin().
iot.useTLS(true);             // optional: port 8883 encrypted (certificate not verified)
iot.loop();                   // call on every loop(); never block loop() with long delay()
iot.ready();                  // true when the plan interval has passed since the last send
iot.set(field, value);        // float (2 decimals by default), int/long, String or const char*
iot.set(field, value, 3);     // float with 3 decimals
iot.send();                   // sends everything set since the last send; returns true if sent
iot.onControl(field, handler);  // void handler(int field, const String &value)
iot.onAnyControl(handler);
iot.lastControl(field);       // last control value received (String)
iot.connected();
```

Example:

```cpp
#include <ITCenterIoT.h>

const char *WIFI_NAME = "WIFI_NAME";
const char *WIFI_PASS = "WIFI_PASSWORD";
const unsigned long CHANNEL_ID = {{ channel_id }};       // device ID from the device page
const char *WRITE_KEY = "PASTE_WRITE_KEY_HERE";      // write key from the device page

ITCenterIoT iot;

void onRelay(int field, const String &value) {        // control field3 from the dashboard
  digitalWrite(26, value.toInt() == 1 ? HIGH : LOW);
}

void setup() {
  Serial.begin(115200);
  pinMode(26, OUTPUT);
  iot.setInterval({{ interval_ms }});
  iot.onControl(3, onRelay);
  iot.begin(WIFI_NAME, WIFI_PASS, CHANNEL_ID, WRITE_KEY);
}

void loop() {
  iot.loop();
  if (iot.ready()) {
    iot.set(1, 24.6);     // field1 — replace with the real sensor reading
    iot.set(2, 61);       // field2
    iot.send();
  }
}
```

## 4. MQTT (any board or language)

| Setting | Value |
|---|---|
| Host | `{{ mqtt_host }}` |
| Port | `1883` plain, `8883` TLS (ESP32: `WiFiClientSecure` + `setInsecure()`) |
| Username | device ID (as text, e.g. `"{{ channel_id }}"`) |
| Password | write key |
| Client ID | any unique string, e.g. `itc-{{ channel_id }}-1` |

Topics (replace `<ID>` with the device ID):

| Direction | Topic | Payload |
|---|---|---|
| device → platform (stored) | `channels/<ID>/publish` | `field1=23.5&field2=60` or JSON `{"field1": 23.5, "field2": 60}` |
| device → platform (one field) | `channels/<ID>/publish/fields/field<N>` | plain value, e.g. `23.5` |
| platform → device (control) | `channels/<ID>/subscribe/fields/field<N>` | plain value, e.g. `1`; **retained** (the device gets the last value right after it subscribes) |
| device status | `channels/<ID>/status` | `online` (publish after connecting, retained) and Last Will `offline` (retained) |
| live stream, not stored (realtime plans only) | `channels/<ID>/live` | see below |

Rules:
- Subscribe to the control topics after every reconnect.
- Momentary dashboard buttons are not retained; switches and sliders are retained. If a retained value arrives right after subscribing, it is the current state, not a new press.
- Keep the MQTT keepalive at 60 s or less and call the client's loop often.

**Live stream** (pro plan, for fast waveforms like pressure, ECG, vibration): publish JSON to `channels/<ID>/live` up to 10 messages per second, e.g. every 200 ms:

```json
{"ms": 123456, "dt": 20, "field5": [12.1, 13.4, 15.0, 14.2], "field6": 1}
```

- `fieldN`: one value or an array of consecutive samples; `dt`: milliseconds between samples (20 = 50 samples/s); `ms`: `millis()` of the last sample (optional, keeps the chart continuous).
- Live messages are only shown on the dashboard «live chart» widget; they are **not stored**. Keep sending normal stored readings on `channels/<ID>/publish` at the plan interval for history, charts and alerts.

## 5. HTTP (ThingSpeak-compatible)

Works over HTTPS and also plain HTTP on `/iot/api/` (for SIM800 / Ethernet boards without TLS).

| Purpose | Request | Response |
|---|---|---|
| Send readings | `GET or POST {{ base }}/iot/api/update?api_key=WRITE_KEY&field1=23.5&field2=60` | entry number, or `0` on error (`401` wrong key, `403` device frozen by plan, `429` too fast + `Retry-After`) |
| Read control values | `GET {{ base }}/iot/api/control?api_key=WRITE_KEY` | JSON `{"field3": 1, ...}` (last value of every control field) |
| Last value of a field | `GET {{ base }}/iot/api/channels/<ID>/fields/<N>/last.txt?api_key=READ_KEY` | plain value |
| History | `GET {{ base }}/iot/api/channels/<ID>/feeds.json?api_key=READ_KEY&results=100` | JSON (max 1000) |

The key can also be sent in the header `X-THINGSPEAKAPIKEY`. POST may be form data or JSON.
Reads (control, last, feeds) are also limited to one request per plan interval; for instant controls prefer MQTT.

## 6. MicroPython (ESP32) with umqtt.simple

```python
import network, time
from umqtt.simple import MQTTClient

ID = "{{ channel_id }}"
KEY = "PASTE_WRITE_KEY_HERE"
c = MQTTClient("itc-" + ID + "-mp", "{{ mqtt_host }}", port=1883, user=ID, password=KEY, keepalive=60)
c.set_last_will("channels/%s/status" % ID, "offline", retain=True)

def on_msg(topic, msg):
    print(topic, msg)            # control values, e.g. b'channels/ID/subscribe/fields/field3' b'1'

c.set_callback(on_msg)
c.connect()
c.publish("channels/%s/status" % ID, "online", retain=True)
c.subscribe("channels/%s/subscribe/fields/field3" % ID)
last = 0
while True:
    c.check_msg()
    if time.ticks_diff(time.ticks_ms(), last) >= {{ interval_ms }}:
        last = time.ticks_ms()
        c.publish("channels/%s/publish" % ID, "field1=%.2f" % 24.6)
    time.sleep_ms(50)
```

## 7. Rules the assistant must follow

1. Use exactly the topics, URLs and field numbers above. A field must exist on the platform (the user creates and names fields on the device page; numbering is free from 1 to 50).
2. Respect the plan interval for stored sends; use `millis()` timing, not long `delay()` calls.
3. Put the write key in one constant with a placeholder; tell the user to copy it from the device page («الربط والمفاتيح» → «نسخ»). Never invent keys.
4. WiFi: enable auto-reconnect and wait at least 15 s before forcing a new `WiFi.begin()`; do not call `WiFi.disconnect()` in a tight loop (phone hotspots, especially iPhone, need several seconds to give an address). ESP32 boards use 2.4 GHz only (iPhone hotspot: enable «Maximize Compatibility»).
5. Send all fields of one reading in one message. Text values ≤ 64 characters.
6. For a dashboard button that should act once per press, react to each received value; for a switch, apply the received state.
7. If the user needs something not described here, say so instead of guessing an API.

{% if channel %}## 8. This device / بيانات جهاز المستخدم

- Device name: {{ channel.name }}
- Device ID: **{{ channel.pk }}**
- Write key: not included for safety — the user pastes it from the device page.
- Plan: {{ plan.name }} — min interval {{ plan.min_interval|stringformat:"g" }} s{% if plan.realtime %}, live stream available{% endif %}.

| Field | Name | Type | Unit | Min | Max |
|---|---|---|---|---|---|
{% for f in fields %}| field{{ f.number }} | {{ f.name }} | {{ f.kind }} | {{ f.unit|default:"" }} | {% if f.min_value is not None %}{{ f.min_value|stringformat:"g" }}{% endif %} | {% if f.max_value is not None %}{{ f.max_value|stringformat:"g" }}{% endif %} |
{% endfor %}
`sensor` = the device sends it; `control` = the dashboard sends it to the device.
{% endif %}
---
Platform: {{ base }}/iot/ · Terms: {{ base }}/iot/terms/ · Support: chat on {{ base }}
{% endautoescape %}
