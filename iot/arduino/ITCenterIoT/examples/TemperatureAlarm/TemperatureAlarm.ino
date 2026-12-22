// ITCenterIoT — حساس + تحكم معاً: إرسال الحرارة والرطوبة، ومروحة تُشغَّل من اللوحة
// (أضف في المنصة تنبيهاً «الحرارة أعلى من 35» ليصلك إشعار على هاتفك)
#include <ITCenterIoT.h>

const char *WIFI_NAME = "اسم_شبكة_الواي_فاي";
const char *WIFI_PASS = "كلمة_السر";
const unsigned long CHANNEL_ID = 0;
const char *WRITE_KEY = "مفتاح_الكتابة";
const int FAN_PIN = 4;

ITCenterIoT iot;

void onFan(int /*field*/, const String &value) { digitalWrite(FAN_PIN, value.toInt() ? HIGH : LOW); }

void setup() {
  Serial.begin(115200);
  pinMode(FAN_PIN, OUTPUT);
  iot.setInterval(10000);
  iot.onControl(3, onFan);                 // field3 = المروحة (حقل تحكم)
  iot.begin(WIFI_NAME, WIFI_PASS, CHANNEL_ID, WRITE_KEY);
}

void loop() {
  iot.loop();
  if (iot.ready()) {
    float temperature = 25.0 + random(-20, 20) / 10.0;   // استبدلها بقراءة DHT22 مثلاً
    float humidity = 55.0 + random(-50, 50) / 10.0;
    iot.set(1, temperature);               // field1 = الحرارة
    iot.set(2, humidity, 1);               // field2 = الرطوبة
    iot.send();
  }
}
