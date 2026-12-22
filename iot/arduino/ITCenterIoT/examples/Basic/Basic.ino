// ITCenterIoT — إرسال قراءة حساس كل فترة الخطة
// Send a sensor reading to the IT Center IoT platform.
#include <ITCenterIoT.h>

const char *WIFI_NAME = "اسم_شبكة_الواي_فاي";
const char *WIFI_PASS = "كلمة_السر";
const unsigned long CHANNEL_ID = 0;        // رقم الجهاز من صفحة الجهاز
const char *WRITE_KEY = "مفتاح_الكتابة";   // مفتاح الكتابة من صفحة الجهاز

ITCenterIoT iot;

void setup() {
  Serial.begin(115200);
  iot.setInterval(10000);                  // حد خطتك: المجانية 10000، المدفوعة 1000
  iot.begin(WIFI_NAME, WIFI_PASS, CHANNEL_ID, WRITE_KEY);
}

void loop() {
  iot.loop();                              // ضروري دائماً: يحافظ على الاتصال
  if (iot.ready()) {
    float reading = analogRead(34) * 0.1;  // ضع قراءة حساسك هنا (ESP8266: A0)
    iot.set(1, reading);                   // field1
    iot.send();
  }
}
