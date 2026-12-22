# -*- coding: utf-8 -*-
"""مزامنة كلمات سر وسيط MQTT فور إنشاء جهاز أو حذفه أو تغيير مفتاحه (والجسر يزامن كل 20 ثانية احتياطاً)."""

from django.db import transaction
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver

from .models import Channel


def _sync():
    from . import mqtt
    transaction.on_commit(mqtt.write_auth_files)


@receiver(post_save, sender=Channel)
def channel_saved(sender, instance, created, update_fields=None, **kwargs):
    if created or update_fields is None or 'write_key' in update_fields:
        _sync()


@receiver(post_delete, sender=Channel)
def channel_deleted(sender, instance, **kwargs):
    _sync()
