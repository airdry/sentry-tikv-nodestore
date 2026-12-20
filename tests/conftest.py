"""Test-suite-wide setup: install the real Sentry NodeStorage base.

The backend module subclasses ``sentry.services.nodestore.base`` (with a
fallback to ``sentry.nodestore.base``), which only exists inside the Sentry
host application. Installing the real pinned release snapshot here means
every test — offline and integration — exercises the genuine base class
rather than a hand-written imitation of it.
"""

from tests.real_sentry_base import install_default

install_default()
