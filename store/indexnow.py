# -*- coding: utf-8 -*-
"""IndexNow: نُعلم Bing (ومنه بحث ChatGPT وCopilot) وYandex وغيرهما فوراً بالصفحات الجديدة أو المعدّلة
بدل انتظار زيارة الزاحف. نرسل روابط صفحاتنا العامة فقط. يعمل فقط إن وُجد INDEXNOW_KEY."""

import logging

from django.conf import settings

logger = logging.getLogger(__name__)
ENDPOINT = 'https://api.indexnow.org/indexnow'
HOST = 'itcenterstore.com'
BATCH = 10000


def enabled():
    return bool(getattr(settings, 'INDEXNOW_KEY', ''))


def submit(paths):
    """paths: مسارات مثل /product/44/ . يرجع عدد الروابط المقبولة (0 إن تعطّل أو فشل)."""
    if not enabled():
        return 0
    import requests
    key = settings.INDEXNOW_KEY
    urls = sorted({f'https://{HOST}{p}' for p in paths if p and p.startswith('/')})
    sent = 0
    for i in range(0, len(urls), BATCH):
        chunk = urls[i:i + BATCH]
        try:
            r = requests.post(ENDPOINT, json={'host': HOST, 'key': key, 'keyLocation': f'https://{HOST}/{key}.txt',
                                              'urlList': chunk}, timeout=20)
            if r.status_code in (200, 202):
                sent += len(chunk)
            else:
                logger.warning('indexnow %s: %s', r.status_code, r.text[:200])
        except Exception as error:
            logger.warning('indexnow error: %s', error)
    return sent
