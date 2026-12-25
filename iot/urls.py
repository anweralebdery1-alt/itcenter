from django.urls import path

from . import api, views

app_name = 'iot'

urlpatterns = [
    path('', views.landing, name='landing'),
    path('terms/', views.terms, name='terms'),
    path('ai-guide.md', views.ai_guide, name='ai_guide'),
    path('llms.txt', views.ai_guide, name='llms'),
    path('app/help/', views.help_page, name='help'),
    path('app/', views.app_home, name='app'),
    path('app/channel/<int:pk>/', views.channel_detail, name='channel'),
    path('app/channel/<int:pk>/export.csv', views.export_csv, name='export'),
    path('app/channel/<int:pk>/history/', views.channel_history, name='history'),
    path('app/channel/<int:pk>/history/data/', views.channel_history_data, name='history_data'),
    path('app/d/<int:pk>/', views.dashboard_view, name='dashboard'),
    path('app/d/<int:pk>/data/', views.dashboard_data, name='dashboard_data'),
    path('app/field/<int:pk>/set/', views.control_set, name='control_set'),
    path('app/plans/', views.plans, name='plans'),
    path('app/pay/', views.pay, name='pay'),
    path('app/push/subscribe/', views.push_subscribe, name='push_subscribe'),
    path('app/push/test/', views.push_test, name='push_test'),
    path('sw.js', views.push_sw, name='push_sw'),
    path('library/ITCenterIoT.zip', views.library_zip, name='library'),

    # واجهة الأجهزة — بصيغة ThingSpeak
    path('api/update', api.update, name='api_update'),
    path('api/update/', api.update),
    path('api/update.json', api.update),
    path('api/control', api.control, name='api_control'),
    path('api/control/', api.control),
    path('api/channels/<int:pk>/feeds.json', api.feeds, name='api_feeds'),
    path('api/channels/<int:pk>/feeds/last.json', api.feeds_last),
    path('api/channels/<int:pk>/history.json', api.history, name='api_history'),
    path('api/channels/<int:pk>/fields/<int:number>.json', api.field_feed),
    path('api/channels/<int:pk>/fields/<int:number>/last.txt', api.field_last, {'fmt': 'txt'}),
    path('api/channels/<int:pk>/fields/<int:number>/last.json', api.field_last, {'fmt': 'json'}),
    path('api/channels/<int:pk>/fields/<int:number>/last', api.field_last, {'fmt': 'txt'}),
]
