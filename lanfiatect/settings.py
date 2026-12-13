"""
Réglages Django de LanfiaLink.
Toute la configuration qui change entre local et production se lit dans .env (voir .env.example).
"""
import sys
from datetime import timedelta
from pathlib import Path

import dj_database_url
from decouple import Csv, config
from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent

DEBUG = config('DEBUG', default=False, cast=bool)

SECRET_KEY = config('SECRET_KEY', default='')
if not SECRET_KEY:
    if not DEBUG:
        raise ImproperlyConfigured("SECRET_KEY doit être défini dans .env en production.")
    SECRET_KEY = 'cle-de-developpement-local-uniquement'
elif not DEBUG and (len(SECRET_KEY) < 50 or SECRET_KEY in ('change-moi', 'cle-de-developpement-local-uniquement')):
    raise ImproperlyConfigured("SECRET_KEY trop courte pour la production (50 caractères aléatoires au moins).")

ALLOWED_HOSTS = config('ALLOWED_HOSTS', default='localhost,127.0.0.1', cast=Csv())

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'rest_framework',
    'rest_framework_simplejwt',
    'django_filters',
    'corsheaders',
    'api',
    'lanfia',
    'idempotency',
    'configuration',
]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'whitenoise.middleware.WhiteNoiseMiddleware',
    'corsheaders.middleware.CorsMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'lanfia.middleware.CurrentRequestMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
    # Envois hors ligne rejoués sans doublon (en-tête Idempotency-Key).
    'idempotency.middleware.IdempotencyMiddleware',
]

ROOT_URLCONF = 'lanfiatect.urls'
WSGI_APPLICATION = 'lanfiatect.wsgi.application'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
            ],
        },
    },
]

# ── Base de données ──────────────────────────────────────────────────────────
# DATABASE_URL dans .env :
#   local    : sqlite:///db_local.sqlite3
#   Postgres : postgresql://utilisateur:motdepasse@hote:5432/nom_base
DATABASES = {
    'default': dj_database_url.parse(
        config('DATABASE_URL', default=f"sqlite:///{BASE_DIR / 'db_local.sqlite3'}"),
        conn_max_age=config('DB_CONN_MAX_AGE', default=60, cast=int),  # connexions réutilisées (PostgreSQL)
    )
}
DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator'},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]

# ── Langue et fuseau ─────────────────────────────────────────────────────────
LANGUAGE_CODE = 'fr'
TIME_ZONE = 'UTC'
USE_I18N = True
USE_TZ = True

# ── Fichiers statiques et médias ─────────────────────────────────────────────
STATIC_URL = 'static/'
STATIC_ROOT = BASE_DIR / 'staticfiles'
MEDIA_URL = '/media/'
MEDIA_ROOT = BASE_DIR / 'media'
STORAGES = {
    'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
    'staticfiles': {'BACKEND': 'whitenoise.storage.CompressedManifestStaticFilesStorage'},
}

# ── API ──────────────────────────────────────────────────────────────────────
REST_FRAMEWORK = {
    'DEFAULT_AUTHENTICATION_CLASSES': [
        'rest_framework_simplejwt.authentication.JWTAuthentication',
    ],
    'DEFAULT_PERMISSION_CLASSES': [
        'rest_framework.permissions.IsAuthenticated',
    ],
    'DEFAULT_FILTER_BACKENDS': ['django_filters.rest_framework.DjangoFilterBackend'],
}

SIMPLE_JWT = {
    'ACCESS_TOKEN_LIFETIME': timedelta(hours=3),
    'REFRESH_TOKEN_LIFETIME': timedelta(days=1),
    'ROTATE_REFRESH_TOKENS': False,
    'BLACKLIST_AFTER_ROTATION': False,
    'UPDATE_LAST_LOGIN': True,
    'TOKEN_REFRESH_SERIALIZER': 'api.auth_views.SafeTokenRefreshSerializer',
}

# Origines autorisées à appeler l'API (dashboard), séparées par des virgules dans .env
CORS_ALLOWED_ORIGINS = config('CORS_ALLOWED_ORIGINS', default='http://localhost:3000', cast=Csv())
# X-Client-App : application appelante (dashboard / terrain / commerce), voir api/auth_views.py
from corsheaders.defaults import default_headers  # noqa: E402
CORS_ALLOW_HEADERS = (*default_headers, 'x-client-app', 'idempotency-key')

# SMS / WhatsApp (lanfia/services/messaging.py) : « console » en local, fournisseur réel à brancher plus tard
MESSAGING_PROVIDER = config('MESSAGING_PROVIDER', default='console')
MESSAGING_WEBHOOK_SECRET = config('MESSAGING_WEBHOOK_SECRET', default='')

# Notifications sur téléphone (service Expo) : désactivées pendant les tests
PUSH_NOTIFICATIONS = config('PUSH_NOTIFICATIONS', default=True, cast=bool) and 'test' not in sys.argv[1:2]

# E-mails (rapport commercial du lundi) : affichés dans la console tant qu'aucun serveur SMTP n'est renseigné
EMAIL_HOST = config('EMAIL_HOST', default='')
EMAIL_BACKEND = config('EMAIL_BACKEND', default='django.core.mail.backends.smtp.EmailBackend' if EMAIL_HOST
                       else 'django.core.mail.backends.console.EmailBackend')
EMAIL_PORT = config('EMAIL_PORT', default=587, cast=int)
EMAIL_HOST_USER = config('EMAIL_HOST_USER', default='')
EMAIL_HOST_PASSWORD = config('EMAIL_HOST_PASSWORD', default='')
EMAIL_USE_TLS = config('EMAIL_USE_TLS', default=True, cast=bool)
DEFAULT_FROM_EMAIL = config('DEFAULT_FROM_EMAIL', default='LanfiaLink <no-reply@lanfialink.com>')

# Paiements (lanfia/services/payments.py) : partenaire par défaut (surchargé dans Configuration › Plateforme)
# et secret HMAC des retours du simulateur. Chaque opérateur réel vérifie ses notifications à sa façon.
PAYMENT_PROVIDER = config('PAYMENT_PROVIDER', default='sandbox')
PAYMENT_WEBHOOK_SECRET = config('PAYMENT_WEBHOOK_SECRET', default='')
PAYMENT_ALLOW_SANDBOX = config('PAYMENT_ALLOW_SANDBOX', default=False, cast=bool)  # simulateur hors DEBUG (recette)
# Adresses publiques : notifications des partenaires et retour du client après paiement.
PUBLIC_API_URL = config('PUBLIC_API_URL', default='')            # ex. https://api.lanfialink.com
PUBLIC_DASHBOARD_URL = config('PUBLIC_DASHBOARD_URL', default='')
PAYMENT_RETURN_URL = config('PAYMENT_RETURN_URL', default='')
# Partenaires (lanfia/services/payment_providers.py) : actifs dès que leurs clés sont renseignées.
WAVE_API_KEY = config('WAVE_API_KEY', default='')
WAVE_WEBHOOK_SECRET = config('WAVE_WEBHOOK_SECRET', default='')
ORANGE_MONEY_CLIENT_ID = config('ORANGE_MONEY_CLIENT_ID', default='')
ORANGE_MONEY_CLIENT_SECRET = config('ORANGE_MONEY_CLIENT_SECRET', default='')
ORANGE_MONEY_MERCHANT_KEY = config('ORANGE_MONEY_MERCHANT_KEY', default='')
ORANGE_MONEY_ENV = config('ORANGE_MONEY_ENV', default='dev')          # dev (bac à sable Orange) | prod
ORANGE_MONEY_COUNTRY = config('ORANGE_MONEY_COUNTRY', default='ci')
MTN_MOMO_SUBSCRIPTION_KEY = config('MTN_MOMO_SUBSCRIPTION_KEY', default='')
MTN_MOMO_API_USER = config('MTN_MOMO_API_USER', default='')
MTN_MOMO_API_KEY = config('MTN_MOMO_API_KEY', default='')
MTN_MOMO_BASE_URL = config('MTN_MOMO_BASE_URL', default='https://sandbox.momodeveloper.mtn.com')
MTN_MOMO_TARGET_ENV = config('MTN_MOMO_TARGET_ENV', default='sandbox')  # production CI : mtnivorycoast

# Taille maximale des envois (photos des applis terrain)
DATA_UPLOAD_MAX_MEMORY_SIZE = 15 * 1024 * 1024
FILE_UPLOAD_MAX_MEMORY_SIZE = 5 * 1024 * 1024

# Journaux : console (récupérée par l'hébergeur), niveau réglable par LOG_LEVEL
LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'formatters': {'simple': {'format': '%(asctime)s %(levelname)s %(name)s : %(message)s'}},
    'handlers': {'console': {'class': 'logging.StreamHandler', 'formatter': 'simple'}},
    'root': {'handlers': ['console'], 'level': config('LOG_LEVEL', default='INFO')},
    'loggers': {'django.request': {'handlers': ['console'], 'level': 'ERROR', 'propagate': False}},
}

# ── Sécurité en production ───────────────────────────────────────────────────
if not DEBUG:
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
    SECURE_SSL_REDIRECT = config('SECURE_SSL_REDIRECT', default=True, cast=bool)
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_CONTENT_TYPE_NOSNIFF = True
    SECURE_REFERRER_POLICY = 'same-origin'
    X_FRAME_OPTIONS = 'DENY'
    # HSTS : à activer une fois le HTTPS en place sur le domaine (valeur en secondes, ex. 31536000 = 1 an).
    SECURE_HSTS_SECONDS = config('SECURE_HSTS_SECONDS', default=3600, cast=int)
    SECURE_HSTS_INCLUDE_SUBDOMAINS = config('SECURE_HSTS_INCLUDE_SUBDOMAINS', default=False, cast=bool)
    CSRF_TRUSTED_ORIGINS = config('CSRF_TRUSTED_ORIGINS', default='', cast=Csv())


# Commandes restées « en attente » (jamais confirmées) annulées après ce délai : leur stock réservé redevient disponible.
# 0 = jamais. Appliqué par `python manage.py commandes_du_jour` (cron) et à l'ouverture des commandes du dashboard.
ORDER_PENDING_TTL_HOURS = config('ORDER_PENDING_TTL_HOURS', default=72, cast=int)

# Recommandations IA (analyste Claude au-dessus des agents à règles). Sans clé, l'analyse est simplement désactivée.
# La clé se crée dans la console Anthropic et se met UNIQUEMENT dans le .env du serveur.
ANTHROPIC_API_KEY = config('ANTHROPIC_API_KEY', default='')
AI_MODEL = config('AI_MODEL', default='claude-opus-5-5')
AI_EFFORT = config('AI_EFFORT', default='high')                        # low | medium | high | xhigh | max
AI_MONTHLY_BUDGET_USD = config('AI_MONTHLY_BUDGET_USD', default=10, cast=float)  # plafond par périmètre et par mois
AI_MANUAL_RUNS_PER_DAY = config('AI_MANUAL_RUNS_PER_DAY', default=3, cast=int)   # analyses « à la demande » par périmètre
