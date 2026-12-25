/*
  ITCenterIoT — connect ESP32 / ESP8266 to the ITCenter IoT platform (itcenterstore.com/iot) over MQTT.

  Usage:
    ITCenterIoT iot;
    iot.begin("wifi-name", "wifi-password", DEVICE_ID, "WRITE_KEY");
    iot.onControl(3, onFan);          // a dashboard button/slider arrives instantly
    void loop() { iot.loop(); if (iot.ready()) { iot.set(1, temp); iot.send(); } }

  Requires the PubSubClient library (Nick O'Leary) from the Library Manager.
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

  // Connect to WiFi and the platform. channelId = device ID, writeKey = write key (from the device page)
  void begin(const char *wifiName, const char *wifiPass, unsigned long channelId, const char *writeKey);
  void setServer(const char *host, uint16_t port = 1883);
  void useTLS(bool enable = true);              // encrypted port 8883 (no certificate check)
  void setInterval(unsigned long ms);           // minimum time between sends — per your plan (Free: 10000)

  void loop();                                  // call it in loop(): keeps the connection and receives commands
  bool connected();

  // set values, then send them in one message
  void set(int field, float value, int decimals = 2);
  void set(int field, double value, int decimals = 2) { set(field, (float)value, decimals); }
  void set(int field, long value);
  void set(int field, int value) { set(field, (long)value); }
  void set(int field, const String &value);
  void set(int field, const char *value) { set(field, String(value)); }
  bool ready();                                 // has the plan interval passed since the last send?
  bool send();                                  // sends the prepared values (if the interval passed) — true when sent

  // control commands from a dashboard (switch, button, slider)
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
