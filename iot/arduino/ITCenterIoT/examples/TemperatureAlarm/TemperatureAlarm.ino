// ITCenterIoT — sensor + control together: send temperature and humidity, switch a fan from a dashboard
// (add an alert "Temperature above 35" on the platform to get a phone notification)
#include <ITCenterIoT.h>

const char *WIFI_NAME = "your-wifi-name";
const char *WIFI_PASS = "your-wifi-password";
const unsigned long CHANNEL_ID = 0;
const char *WRITE_KEY = "YOUR_WRITE_KEY";
const int FAN_PIN = 4;

ITCenterIoT iot;

void onFan(int /*field*/, const String &value) { digitalWrite(FAN_PIN, value.toInt() ? HIGH : LOW); }

void setup() {
  Serial.begin(115200);
  pinMode(FAN_PIN, OUTPUT);
  iot.setInterval(10000);
  iot.onControl(3, onFan);                 // field3 = fan (control field)
  iot.begin(WIFI_NAME, WIFI_PASS, CHANNEL_ID, WRITE_KEY);
}

void loop() {
  iot.loop();
  if (iot.ready()) {
    float temperature = 25.0 + random(-20, 20) / 10.0;   // replace with a DHT22 reading, for example
    float humidity = 55.0 + random(-50, 50) / 10.0;
    iot.set(1, temperature);               // field1 = temperature
    iot.set(2, humidity, 1);               // field2 = humidity
    iot.send();
  }
}
