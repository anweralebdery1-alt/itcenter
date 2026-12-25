# -*- coding: utf-8 -*-
from django.utils import translation


class IotEnglishMiddleware:
    """منصة إنترنت الأشياء بالإنجليزية: لغة Django (الأرقام والتواريخ ورسائل النماذج) إنجليزية تحت /iot/
    فقط، وبقية المتجر عربي كما هو."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if not request.path.startswith('/iot/'):
            return self.get_response(request)
        with translation.override('en'):
            response = self.get_response(request)
        response.headers.setdefault('Content-Language', 'en')
        return response
