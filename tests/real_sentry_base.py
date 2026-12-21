# tests/real_sentry_base.py
"""Load the real Sentry ``NodeStorage`` base class from pinned release snapshots.

The snapshots under ``tests/fixtures/sentry/<release>/`` are verbatim copies of
``src/sentry/nodestore/base.py`` (and, for 25.x/26.x where it became a shim,
``src/sentry/services/nodestore/base.py``) from tagged releases of
getsentry/sentry. Sentry itself is not pip-installable, so the loader stands
in fakes for the dependencies the base class imports (sentry_sdk spans —
recorded per call, Django caches, a recording ``sentry.utils.metrics``)
and executes the real class source. Where the release ships it, the real
``sentry.objectstore.metrics`` is loaded the same way, so the backend's
storage-metric tags and values are asserted against Sentry's own emitter.
"""

import functools
import importlib
import importlib.util
import json
import sys
import types
from pathlib import Path
from typing import Any

FIXTURES = Path(__file__).parent / "fixtures" / "sentry"

# One pinned release per supported Sentry line (24.x / 25.x / 26.x).
SUPPORTED_SENTRY_LINES = ("24.12.2", "25.12.1", "26.11.0")

# The release every test imports the backend against by default.
DEFAULT_SENTRY_LINE = "26.11.0"


class _FakeSpan:
    """Context-manager stand-in for a `sentry_sdk` span; created spans are recorded."""

    def __init__(self, events: list, name: str | None, attributes: dict | None) -> None:
        self.events = events
        self.name = name
        self.attributes = attributes

    def set_tag(self, *args, **kwargs):
        pass

    set_attribute = set_tag

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False


def _make_sentry_sdk_stub():
    """sentry_sdk stand-in: spans and tracing decorators are recorded per call."""
    events: list[dict[str, Any]] = []

    sentry_sdk = types.ModuleType("sentry_sdk")

    def start_span(name=None, attributes=None, **kwargs):
        events.append({"method": "start_span", "name": name, "attributes": dict(attributes or {})})
        return _FakeSpan(events, name, attributes)

    def trace(func=None, **kwargs):
        """Recording stand-in for both bare (`@trace`) and parameterised usage."""
        if func is None:
            return lambda f: trace(f, **kwargs)

        @functools.wraps(func)
        def wrapper(*args, **kw):
            events.append({"method": "trace", "name": func.__qualname__})
            return func(*args, **kw)

        return wrapper

    tracing = types.ModuleType("sentry_sdk.tracing")
    tracing.trace = trace
    traces = types.ModuleType("sentry_sdk.traces")
    traces.start_span = start_span
    traces.trace = trace
    traces.events = events

    sentry_sdk.start_span = start_span
    sentry_sdk.trace = trace
    sentry_sdk.tracing = tracing
    sentry_sdk.traces = traces
    return {"sentry_sdk": sentry_sdk, "sentry_sdk.tracing": tracing, "sentry_sdk.traces": traces}


def _make_django_stub():
    """Django cache stand-ins: the nodestore cache stays disabled."""

    core_cache = types.ModuleType("django.core.cache")
    core_cache.BaseCache = type("BaseCache", (), {})
    core_cache.InvalidCacheBackendError = type("InvalidCacheBackendError", (Exception,), {})

    def _raise_invalid(self, key):
        raise core_cache.InvalidCacheBackendError("no cache in the contract test")

    core_cache.caches = type("Caches", (), {"__getitem__": _raise_invalid})()

    utils_functional = types.ModuleType("django.utils.functional")
    utils_functional.cached_property = functools.cached_property

    django_core = types.ModuleType("django.core")
    django_core.cache = core_cache
    django_utils = types.ModuleType("django.utils")
    django_utils.functional = utils_functional
    django = types.ModuleType("django")
    django.__path__ = []  # mark as package so submodule imports resolve
    django.core = django_core
    django.utils = django_utils

    modules = {
        "django": django,
        "django.core": django_core,
        "django.core.cache": core_cache,
        "django.utils": django_utils,
        "django.utils.functional": utils_functional,
    }
    return modules


def _make_sentry_package_stub():
    """sentry package stand-ins: options, utils.json, recording utils.metrics, Service."""
    options = types.ModuleType("sentry.options")
    options.get = lambda *a, **kw: None

    utils_json = types.ModuleType("sentry.utils.json")

    class JSONEncoder(json.JSONEncoder):
        # Sentry's encoder accepts a legacy `encoding` kwarg (Python 2 compat).
        def __init__(self, *args, encoding=None, **kwargs):
            super().__init__(*args, **kwargs)

    utils_json.JSONEncoder = JSONEncoder
    utils_json.loads = json.loads

    utils_metrics = types.ModuleType("sentry.utils.metrics")
    events: list[dict[str, Any]] = []

    def _record(method: str, name: str, value=None, tags=None, unit=None):
        events.append(
            {
                "method": method,
                "name": name,
                "value": value,
                "tags": dict(tags or {}),
                "unit": unit,
            }
        )

    utils_metrics.events = events
    utils_metrics.incr = lambda name, value=1, tags=None, **kw: _record("incr", name, value, tags)
    utils_metrics.timing = lambda name, value=None, tags=None, **kw: _record(
        "timing", name, value, tags
    )
    utils_metrics.distribution = lambda name, value=None, tags=None, unit=None, **kw: _record(
        "distribution", name, value, tags, unit=unit
    )
    utils_metrics.wraps = lambda name, *a, **kw: lambda f: f

    utils_services = types.ModuleType("sentry.utils.services")
    utils_services.Service = type("Service", (), {})

    utils = types.ModuleType("sentry.utils")
    utils.json = utils_json
    utils.metrics = utils_metrics
    utils.services = utils_services

    sentry_pkg = types.ModuleType("sentry")
    sentry_pkg.options = options
    sentry_pkg.utils = utils

    modules = {
        "sentry": sentry_pkg,
        "sentry.options": options,
        "sentry.utils": utils,
        "sentry.utils.json": utils_json,
        "sentry.utils.metrics": utils_metrics,
        "sentry.utils.services": utils_services,
    }
    return modules


# Everything install_sentry_fixtures may replace or create.
_MANAGED_MODULES = [
    "sentry_sdk",
    "sentry_sdk.tracing",
    "sentry_sdk.traces",
    "django",
    "sentry",
    "sentry.options",
    "sentry.utils",
    "sentry.utils.json",
    "sentry.utils.metrics",
    "sentry.utils.services",
    "sentry.objectstore",
    "sentry.objectstore.metrics",
    "sentry.services",
    "sentry.services.nodestore",
    "sentry.services.nodestore.base",
    "sentry.nodestore",
    "sentry.nodestore.base",
]


def _load_module_from_source(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _install_objectstore_metrics(root: Path) -> None:
    """Install the real ``sentry.objectstore.metrics`` from the release snapshot.

    Only 25.x/26.x ship the module; 24.x hosts must fall back to the package's
    own emitter over ``sentry.utils.metrics``.
    """
    objectstore_pkg = types.ModuleType("sentry.objectstore")
    metrics = _load_module_from_source(
        "sentry.objectstore.metrics",
        root / "sentry/objectstore/metrics.py",
    )
    objectstore_pkg.metrics = metrics
    sys.modules["sentry.objectstore"] = objectstore_pkg
    sys.modules["sentry.objectstore.metrics"] = metrics
    sys.modules["sentry"].objectstore = objectstore_pkg


def load_real_node_storage(version: str) -> type:
    """Register the real ``sentry.nodestore.base`` for a pinned release.

    Callers should go through :func:`install_sentry_fixtures`, which restores
    the modules this replaces.
    """
    root = FIXTURES / version
    stubs = {
        **_make_sentry_sdk_stub(),
        **_make_django_stub(),
        **_make_sentry_package_stub(),
    }
    for name, module in stubs.items():
        sys.modules[name] = module

    # A previous release may have installed the services location (or the
    # backend would keep resolving it instead of falling back).
    for name in (
        "sentry.services.nodestore.base",
        "sentry.services.nodestore",
        "sentry.services",
        "sentry.objectstore.metrics",
        "sentry.objectstore",
    ):
        sys.modules.pop(name, None)
    sys.modules["sentry"].__dict__.pop("objectstore", None)

    if version.startswith(("25.", "26.")):
        # The base module is a shim re-exporting sentry.services.nodestore.base.
        services_pkg = types.ModuleType("sentry.services")
        services_nodestore = types.ModuleType("sentry.services.nodestore")
        sys.modules["sentry.services"] = services_pkg
        sys.modules["sentry.services.nodestore"] = services_nodestore
        services_pkg.nodestore = services_nodestore
        _load_module_from_source(
            "sentry.services.nodestore.base",
            root / "sentry/services/nodestore/base.py",
        )
        _install_objectstore_metrics(root)
    nodestore_pkg = types.ModuleType("sentry.nodestore")
    sys.modules["sentry.nodestore"] = nodestore_pkg
    base = _load_module_from_source(
        "sentry.nodestore.base",
        root / "sentry/nodestore/base.py",
    )
    return base.NodeStorage


def install_default() -> None:
    """Install the real default-release base before the backend is first imported.

    Runs from ``tests/conftest.py`` at collection time, so importing
    ``sentry_tikv_nodestore.backend`` anywhere in the test suite subclasses
    the real Sentry base class instead of a hand-written stub.
    """
    load_real_node_storage(DEFAULT_SENTRY_LINE)


def span_events() -> list[dict[str, Any]]:
    """Spans recorded by the currently installed `sentry_sdk` stand-in."""
    return sys.modules["sentry_sdk.traces"].events


def metric_events() -> list[dict[str, Any]]:
    """Metrics recorded by the currently installed `sentry.utils.metrics` stand-in."""
    return sys.modules["sentry.utils.metrics"].events


def install_sentry_fixtures(version: str):
    """Replace the default base with the real one for one release.

    Returns ``(install, uninstall)``; ``install()`` reloads the backend module
    against the real base and returns ``(RealNodeStorage, BackendClass)``,
    ``uninstall()`` restores the previous module state.
    """
    snapshot = {name: sys.modules.get(name) for name in _MANAGED_MODULES}

    def install():
        real = load_real_node_storage(version)
        backend = importlib.import_module("sentry_tikv_nodestore.backend")
        importlib.reload(backend)
        return real, backend.TiKVNodeStorage

    def uninstall():
        for name, module in snapshot.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module
        importlib.reload(importlib.import_module("sentry_tikv_nodestore.backend"))

    return install, uninstall
