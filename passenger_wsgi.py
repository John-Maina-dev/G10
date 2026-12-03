"""
cPanel Phusion Passenger WSGI entrypoint for G-10 Self Help Group Management System.

Point cPanel "Setup Python App" -> Application startup file to `passenger_wsgi.py`
and Application Entry point to `application`.
"""

import os
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "g10_system.settings_prod")

from django.core.wsgi import get_wsgi_application  # noqa: E402

application = get_wsgi_application()

