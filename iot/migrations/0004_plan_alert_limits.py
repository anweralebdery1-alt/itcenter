from django.db import migrations

LIMITS = {'free': (1, 0), 'basic': (10, 0), 'pro': (100, 30)}


def seed(apps, schema_editor):
    IotPlan = apps.get_model('iot', 'IotPlan')
    for code, (alerts, schedules) in LIMITS.items():
        IotPlan.objects.filter(code=code).update(max_alerts=alerts, max_schedules=schedules)
    IotPlan.objects.filter(code='pro').update(realtime=True)


class Migration(migrations.Migration):
    dependencies = [('iot', '0003_channel_mqtt_status_channel_mqtt_status_at_and_more')]
    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]
