# ITCenterIoT

Connect ESP32 and ESP8266 boards to the ITCenter IoT platform: https://itcenterstore.com/iot/

## Install
1. In Arduino IDE: **Sketch → Include Library → Add .ZIP Library** and choose `ITCenterIoT.zip`.
2. Install **PubSubClient** (Nick O'Leary) from the Library Manager.

## Usage
```cpp
#include <ITCenterIoT.h>
ITCenterIoT iot;

void onFan(int field, const String &value) { digitalWrite(4, value.toInt()); }

void setup() {
  iot.setInterval(10000);                       // your plan limit
  iot.onControl(3, onFan);                      // a dashboard button arrives instantly
  iot.begin("your-wifi-name", "your-wifi-password", 123, "WRITE_KEY");
}

void loop() {
  iot.loop();
  if (iot.ready()) { iot.set(1, 24.5); iot.send(); }
}
```

| Function | What it does |
|---|---|
| `begin(wifi, pass, channelId, writeKey)` | Connects to WiFi and the platform |
| `loop()` | Always call it in `loop()`: keeps the connection and receives commands |
| `set(field, value)` then `send()` | Sends the values in one message |
| `ready()` | Has your plan interval passed since the last send? |
| `onControl(field, handler)` | Called when a switch/button/slider changes on a dashboard |
| `lastControl(field)` | Last value received for a control field |
| `useTLS()` | Encrypted connection on port 8883 |

Topics follow the ThingSpeak style:
`channels/<id>/publish`, `channels/<id>/subscribe/fields/field<N>`, `channels/<id>/status`.
