// ITCenterIoT — send a sensor reading every plan interval
// Send a sensor reading to the IT Center IoT platform.
#include <ITCenterIoT.h>

const char *WIFI_NAME = "your-wifi-name";
const char *WIFI_PASS = "your-wifi-password";
const unsigned long CHANNEL_ID = 0;        // device ID from the device page
const char *WRITE_KEY = "YOUR_WRITE_KEY";   // write key from the device page

ITCenterIoT iot;

void setup() {
  Serial.begin(115200);
  iot.setInterval(10000);                  // your plan limit: Free 10000, paid 1000
  iot.begin(WIFI_NAME, WIFI_PASS, CHANNEL_ID, WRITE_KEY);
}

void loop() {
  iot.loop();                              // always needed: keeps the connection alive
  if (iot.ready()) {
    float reading = analogRead(34) * 0.1;  // put your sensor reading here (ESP8266: A0)
    iot.set(1, reading);                   // field1
    iot.send();
  }
}
