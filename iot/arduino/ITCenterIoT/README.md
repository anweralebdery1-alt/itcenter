# ITCenterIoT

مكتبة ربط ESP32 وESP8266 بمنصة إنترنت الأشياء في مركز آي تي: https://itcenterstore.com/iot/

## التثبيت
1. من Arduino IDE: **Sketch ← Include Library ← Add .ZIP Library** واختر `ITCenterIoT.zip`.
2. ثبّت مكتبة **PubSubClient** (Nick O'Leary) من مدير المكتبات.

## الاستعمال
```cpp
#include <ITCenterIoT.h>
ITCenterIoT iot;

void onFan(int field, const String &value) { digitalWrite(4, value.toInt()); }

void setup() {
  iot.setInterval(10000);                       // حد خطتك
  iot.onControl(3, onFan);                      // زر من اللوحة يصل فوراً
  iot.begin("الشبكة", "كلمة_السر", 123, "WRITE_KEY");
}

void loop() {
  iot.loop();
  if (iot.ready()) { iot.set(1, 24.5); iot.send(); }
}
```

| الدالة | العمل |
|---|---|
| `begin(wifi, pass, channelId, writeKey)` | يتصل بالشبكة والمنصة |
| `loop()` | ضعها في `loop()` دائماً: تحافظ على الاتصال وتستقبل الأوامر |
| `set(field, value)` ثم `send()` | يرسل القيم دفعة واحدة |
| `ready()` | مرّت فترة خطتك منذ آخر إرسال؟ |
| `onControl(field, دالة)` | تُستدعى عند تغيير مفتاح/زر/منزلق في اللوحة |
| `lastControl(field)` | آخر قيمة وصلت لحقل التحكم |
| `useTLS()` | اتصال مشفّر على المنفذ 8883 |

## English
Connect ESP32/ESP8266 to the IT Center IoT platform over MQTT. `begin()` → `loop()` → `set()`/`send()`,
receive dashboard controls with `onControl()`. Topics follow the ThingSpeak style:
`channels/<id>/publish`, `channels/<id>/subscribe/fields/field<N>`, `channels/<id>/status`.
