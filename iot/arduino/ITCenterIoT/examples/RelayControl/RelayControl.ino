// ITCenterIoT — switch a relay/light from a dashboard switch (arrives instantly)
// Switch a relay from a dashboard switch — delivered instantly over MQTT.
#include <ITCenterIoT.h>

const char *WIFI_NAME = "your-wifi-name";
const char *WIFI_PASS = "your-wifi-password";
const unsigned long CHANNEL_ID = 0;
const char *WRITE_KEY = "YOUR_WRITE_KEY";
const int RELAY_PIN = 2;                   // output wired to the relay
const int RELAY_FIELD = 2;                 // number of the Control field on the platform

ITCenterIoT iot;

void onRelay(int field, const String &value) {
  bool on = value.toInt() == 1;
  digitalWrite(RELAY_PIN, on ? HIGH : LOW);
  Serial.printf("field%d = %s\n", field, value.c_str());
}

void setup() {
  Serial.begin(115200);
  pinMode(RELAY_PIN, OUTPUT);
  iot.onControl(RELAY_FIELD, onRelay);     // on connect, the last retained value arrives too
  iot.begin(WIFI_NAME, WIFI_PASS, CHANNEL_ID, WRITE_KEY);
}

void loop() {
  iot.loop();
}
