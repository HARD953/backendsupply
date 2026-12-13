from django.urls import path

from . import views

urlpatterns = [
    path('me/', views.MeView.as_view(), name='user-profile'),
    path('me/avatar/', views.AvatarView.as_view(), name='me-avatar'),
    path('me/password/', views.PasswordView.as_view(), name='me-password'),
    path('me/preferences/', views.PreferencesView.as_view(), name='me-preferences'),
    path('configuration/', views.PlatformSettingsView.as_view(), name='platform-settings'),
    path('configuration/about/', views.AboutView.as_view(), name='platform-about'),
    path('configuration/export/<str:kind>/', views.ExportView.as_view(), name='platform-export'),
]
