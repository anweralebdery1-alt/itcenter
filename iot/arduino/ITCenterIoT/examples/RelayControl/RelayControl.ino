// ITCenterIoT — تشغيل ريلاي/ضوء من مفتاح في لوحة المنصة (يصل فوراً)
// Switch a relay from a dashboard switch — delivered instantly over MQTT.
#include <ITCenterIoT.h>

const char *WIFI_NAME = "اسم_شبكة_الواي_فاي";
const char *WIFI_PASS = "كلمة_السر";
const unsigned long CHANNEL_ID = 0;
const char *WRITE_KEY = "مفتاح_الكتابة";
const int RELAY_PIN = 2;                   // المخرج المتصل بالريلاي
const int RELAY_FIELD = 2;                 // رقم حقل «التحكم» في المنصة

ITCenterIoT iot;

void onRelay(int field, const String &value) {
  bool on = value.toInt() == 1;
  digitalWrite(RELAY_PIN, on ? HIGH : LOW);
  Serial.printf("field%d = %s\n", field, value.c_str());
}

void setup() {
  Serial.begin(115200);
  pinMode(RELAY_PIN, OUTPUT);
  iot.onControl(RELAY_FIELD, onRelay);     // عند الاتصال تصل آخر قيمة محفوظة أيضاً
  iot.begin(WIFI_NAME, WIFI_PASS, CHANNEL_ID, WRITE_KEY);
}

void loop() {
  iot.loop();
}
