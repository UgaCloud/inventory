import sys

from .general import *
from decouple import config


DEBUG = True

SECRET_KEY = config('SECRET_KEY', default='django-insecure-dev-key-change-in-production-!@#$%^&*()')

INTERNAL_IPS = [
    "127.0.0.1",
]

RUNNING_TESTS = len(sys.argv) > 1 and sys.argv[1] == 'test'

def show_toolbar(request):
    # Never render the toolbar while the test suite is running
    return not RUNNING_TESTS

DEBUG_TOOLBAR_CONFIG = {
  "SHOW_TOOLBAR_CALLBACK" : show_toolbar,
  # Allow `manage.py test` to run; the toolbar is disabled above during tests
  "IS_RUNNING_TESTS": False,
}

# Database
# https://docs.djangoproject.com/en/4.2/ref/settings/#databases

DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.sqlite3',
        'NAME': BASE_DIR / 'db.sqlite3',
    }
}