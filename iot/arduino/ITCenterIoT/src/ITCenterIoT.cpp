#include "ITCenterIoT.h"

ITCenterIoT *ITCenterIoT::_self = nullptr;

ITCenterIoT::ITCenterIoT()
    : _host(ITC_DEFAULT_HOST), _port(1883), _tls(false), _wifiName(nullptr), _wifiPass(nullptr),
      _channel(0), _interval(10000), _lastSend(0), _sentOnce(false), _lastTry(0), _lastWifiTry(0),
      _ctlCount(0), _anyHandler(nullptr) {
  for (int i = 0; i < ITC_MAX_CONTROLS; i++) {
    _ctlField[i] = 0;
    _ctlHandler[i] = nullptr;
  }
}

void ITCenterIoT::setServer(const char *host, uint16_t port) {
  _host = host;
  _port = port;
}

void ITCenterIoT::useTLS(bool enable) {
  _tls = enable;
  if (enable && _port == 1883) _port = 8883;
  if (!enable && _port == 8883) _port = 1883;
}

void ITCenterIoT::setInterval(unsigned long ms) { _interval = ms; }

void ITCenterIoT::begin(const char *wifiName, const char *wifiPass, unsigned long channelId, const char *writeKey) {
  _self = this;
  _wifiName = wifiName;
  _wifiPass = wifiPass;
  _channel = channelId;
  _key = writeKey;
  _base = String("channels/") + String(channelId) + "/";
  _payload.reserve(256);
  if (_tls) {
    _secure.setInsecure();
    _mqtt.setClient(_secure);
  } else {
    _mqtt.setClient(_plain);
  }
  _mqtt.setServer(_host.c_str(), _port);
  _mqtt.setCallback(ITCenterIoT::_callback);
  _mqtt.setBufferSize(1024);
  _mqtt.setKeepAlive(30);
  WiFi.mode(WIFI_STA);
  WiFi.setAutoReconnect(true);
  WiFi.begin(_wifiName, _wifiPass);
  _lastWifiTry = millis();
  Serial.print(F("[ITCenterIoT] connecting to WiFi"));
  unsigned long start = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - start < 15000) {
    delay(300);
    Serial.print('.');
  }
  Serial.println(WiFi.status() == WL_CONNECTED ? F(" ok") : F(" (will keep trying)"));
  _ensureMqtt();
}

void ITCenterIoT::_ensureWifi() {
  if (WiFi.status() == WL_CONNECTED) return;
  if (millis() - _lastWifiTry > 20000) {      // retry without blocking the sketch
    _lastWifiTry = millis();
    WiFi.disconnect();
    WiFi.begin(_wifiName, _wifiPass);
  }
}

void ITCenterIoT::_ensureMqtt() {
  if (WiFi.status() != WL_CONNECTED || _mqtt.connected()) return;
  if (_lastTry && millis() - _lastTry < 5000) return;
  _lastTry = millis();
  String clientId = String("itc-") + String(_channel) + "-" + String((unsigned long)random(0xFFFFFF), HEX);
  String user = String(_channel);
  String willTopic = _base + "status";
  Serial.print(F("[ITCenterIoT] MQTT connecting... "));
  // Last will: if the device drops suddenly the broker publishes "offline", so the platform knows at once
  if (_mqtt.connect(clientId.c_str(), user.c_str(), _key.c_str(), willTopic.c_str(), 1, true, "offline")) {
    Serial.println(F("connected"));
    _mqtt.publish(willTopic.c_str(), "online", true);
    String controls = _base + "subscribe/fields/+";
    _mqtt.subscribe(controls.c_str(), 1);
  } else {
    // 4 / 5 = wrong device ID or key, or the device is outside your plan limit
    Serial.print(F("failed, state="));
    Serial.println(_mqtt.state());
  }
}

void ITCenterIoT::loop() {
  _ensureWifi();
  _ensureMqtt();
  _mqtt.loop();
}

bool ITCenterIoT::connected() { return _mqtt.connected(); }

void ITCenterIoT::set(int field, float value, int decimals) { set(field, String(value, (unsigned char)decimals)); }

void ITCenterIoT::set(int field, long value) { set(field, String(value)); }

void ITCenterIoT::set(int field, const String &value) {
  if (_payload.length()) _payload += '&';
  _payload += "field";
  _payload += String(field);
  _payload += '=';
  _payload += value;
}

bool ITCenterIoT::ready() { return !_sentOnce || millis() - _lastSend >= _interval; }

bool ITCenterIoT::send() {
  if (!_payload.length() || !ready()) return false;
  if (!_mqtt.connected()) {
    _payload = "";        // don't pile up stale values while offline
    return false;
  }
  String topic = _base + "publish";
  bool ok = _mqtt.publish(topic.c_str(), _payload.c_str(), false);
  _payload = "";
  _lastSend = millis();
  _sentOnce = true;
  return ok;
}

void ITCenterIoT::onControl(int field, ITCControlHandler handler) {
  for (int i = 0; i < _ctlCount; i++) {
    if (_ctlField[i] == field) {
      _ctlHandler[i] = handler;
      return;
    }
  }
  if (_ctlCount < ITC_MAX_CONTROLS) {
    _ctlField[_ctlCount] = field;
    _ctlHandler[_ctlCount] = handler;
    _ctlCount++;
  }
}

void ITCenterIoT::onAnyControl(ITCControlHandler handler) { _anyHandler = handler; }

String ITCenterIoT::lastControl(int field) {
  for (int i = 0; i < _ctlCount; i++) {
    if (_ctlField[i] == field) return _ctlValue[i];
  }
  return String();
}

void ITCenterIoT::_callback(char *topic, byte *payload, unsigned int length) {
  if (_self) _self->_handle(topic, payload, length);
}

void ITCenterIoT::_handle(char *topic, byte *payload, unsigned int length) {
  String t(topic);
  int at = t.lastIndexOf("/field");
  if (at < 0) return;
  int field = t.substring(at + 6).toInt();
  String value;
  value.reserve(length);
  for (unsigned int i = 0; i < length; i++) value += (char)payload[i];
  bool known = false;
  for (int i = 0; i < _ctlCount; i++) {
    if (_ctlField[i] == field) {
      known = true;
      _ctlValue[i] = value;
      if (_ctlHandler[i]) _ctlHandler[i](field, value);
    }
  }
  if (!known && _ctlCount < ITC_MAX_CONTROLS) {     // keep the value even for fields without a handler (lastControl)
    _ctlField[_ctlCount] = field;
    _ctlHandler[_ctlCount] = nullptr;
    _ctlValue[_ctlCount] = value;
    _ctlCount++;
  }
  if (_anyHandler) _anyHandler(field, value);
}
