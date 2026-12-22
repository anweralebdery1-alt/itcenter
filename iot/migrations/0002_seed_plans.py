from django.db import migrations

PLANS = [
    # code, name, price, fields, channels, interval, dashboards, raw_days, keep_days, export, realtime, sort
    ('free', 'المجانية', 0, 3, 1, 10, 1, 7, 30, False, False, 1),
    ('basic', 'الأساسية', 5000, 15, 3, 1, 5, 7, 30, True, False, 2),
    ('pro', 'الاحترافية', 15000, 50, 10, 1, 50, 7, 90, True, True, 3),
]


def seed(apps, schema_editor):
    IotPlan = apps.get_model('iot', 'IotPlan')
    for code, name, price, fields, channels, interval, dashboards, raw, keep, export, realtime, sort in PLANS:
        IotPlan.objects.update_or_create(code=code, defaults=dict(
            name=name, price_iqd=price, max_fields=fields, max_channels=channels, min_interval=interval,
            max_dashboards=dashboards, raw_days=raw, keep_days=keep, export=export, realtime=realtime, sort=sort))
    IotSettings = apps.get_model('iot', 'IotSettings')
    IotSettings.objects.get_or_create(pk=1)


class Migration(migrations.Migration):
    dependencies = [('iot', '0001_initial')]
    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]
