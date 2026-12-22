/*
  ITCenterIoT — ربط ESP32 / ESP8266 بمنصة إنترنت الأشياء في مركز آي تي (itcenterstore.com/iot)
  Connect ESP32 / ESP8266 to the IT Center IoT platform over MQTT.

  الاستعمال:
    ITCenterIoT iot;
    iot.begin("اسم_الشبكة", "كلمة_السر", رقم_الجهاز, "مفتاح_الكتابة");
    iot.onControl(3, onFan);          // زر/منزلق من اللوحة يصل فوراً
    void loop() { iot.loop(); if (iot.ready()) { iot.set(1, temp); iot.send(); } }

  تحتاج مكتبة PubSubClient (Nick O'Leary) من مدير المكتبات.
*/
#ifndef ITCENTER_IOT_H
#define ITCENTER_IOT_H

#include <Arduino.h>
#if defined(ESP32)
  #include <WiFi.h>
  #include <WiFiClientSecure.h>
#elif defined(ESP8266)
  #include <ESP8266WiFi.h>
  #include <WiFiClientSecure.h>
#else
  #error "ITCenterIoT: ESP32 or ESP8266 only. For other boards use the HTTP example on the platform."
#endif
#include <PubSubClient.h>

#define ITC_DEFAULT_HOST "itcenterstore.com"
#define ITC_MAX_CONTROLS 16

typedef void (*ITCControlHandler)(int field, const String &value);

class ITCenterIoT {
 public:
  ITCenterIoT();

  // الاتصال بالشبكة والمنصة. channelId = رقم الجهاز، writeKey = مفتاح الكتابة (من صفحة الجهاز)
  void begin(const char *wifiName, const char *wifiPass, unsigned long channelId, const char *writeKey);
  void setServer(const char *host, uint16_t port = 1883);
  void useTLS(bool enable = true);              // منفذ 8883 مشفّر (بلا تحقق من الشهادة)
  void setInterval(unsigned long ms);           // أقل فترة بين إرسالين — حسب خطتك (المجانية 10000)

  void loop();                                  // ضعها في loop(): تحافظ على الاتصال وتستقبل الأوامر
  bool connected();

  // تجهيز القيم ثم إرسالها دفعة واحدة
  void set(int field, float value, int decimals = 2);
  void set(int field, double value, int decimals = 2) { set(field, (float)value, decimals); }
  void set(int field, long value);
  void set(int field, int value) { set(field, (long)value); }
  void set(int field, const String &value);
  void set(int field, const char *value) { set(field, String(value)); }
  bool ready();                                 // مرّت فترة الخطة منذ آخر إرسال؟
  bool send();                                  // يرسل ما جُهّز (إن مرّت الفترة) — true عند الإرسال

  // أوامر التحكم من اللوحة (مفتاح، زر، منزلق)
  void onControl(int field, ITCControlHandler handler);
  void onAnyControl(ITCControlHandler handler);
  String lastControl(int field);

 private:
  void _ensureWifi();
  void _ensureMqtt();
  void _handle(char *topic, byte *payload, unsigned int length);
  static void _callback(char *topic, byte *payload, unsigned int length);
  static ITCenterIoT *_self;

  WiFiClient _plain;
  WiFiClientSecure _secure;
  PubSubClient _mqtt;
  String _host;
  uint16_t _port;
  bool _tls;
  const char *_wifiName;
  const char *_wifiPass;
  unsigned long _channel;
  String _key;
  String _base;          // channels/<id>/
  String _payload;
  unsigned long _interval;
  unsigned long _lastSend;
  bool _sentOnce;
  unsigned long _lastTry;
  unsigned long _lastWifiTry;
  int _ctlField[ITC_MAX_CONTROLS];
  ITCControlHandler _ctlHandler[ITC_MAX_CONTROLS];
  String _ctlValue[ITC_MAX_CONTROLS];
  int _ctlCount;
  ITCControlHandler _anyHandler;
};

#endif
