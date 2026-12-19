"""Optional Sentry Agent Tracing.

Tracing turns on only when the SENTRY_DSN environment variable is set.
No DSN is ever hardcoded or committed. Without a DSN (or without the
sentry-sdk package installed) every span here is a harmless no-op, so the
agent runs fully offline by default.
"""

from __future__ import annotations

import os
from contextlib import contextmanager
from typing import Iterator, Optional


class Tracer:
    def __init__(self) -> None:
        self.enabled = False
        self._sdk = None
        dsn = os.environ.get("SENTRY_DSN", "").strip()
        if not dsn:
            return
        try:
            import sentry_sdk
        except ImportError:
            print(
                "SENTRY_DSN is set but sentry-sdk is not installed. "
                "Run: pip install -r requirements.txt"
            )
            return
        sentry_sdk.init(dsn=dsn, traces_sample_rate=1.0)
        self._sdk = sentry_sdk
        self.enabled = True

    @contextmanager
    def span(self, op: str, name: str, **attributes) -> Iterator[Optional[object]]:
        if not self.enabled:
            yield None
            return
        # sentry-sdk 3.x removed the `op` argument and set_data();
        # the operation name travels as a span attribute instead.
        attrs = {"gen_ai.operation.name": op, **attributes}
        try:
            span_cm = self._sdk.start_span(name=name, attributes=attrs)
        except TypeError:
            span_cm = self._sdk.start_span(op=op, name=name)
        with span_cm as span:
            for key, value in attrs.items():
                self.set_data(span, key, value)
            yield span

    @staticmethod
    def set_data(span, key: str, value) -> None:
        if span is None:
            return
        if hasattr(span, "set_attribute"):
            span.set_attribute(key, value)
        elif hasattr(span, "set_data"):
            span.set_data(key, value)

    def flush(self) -> None:
        if self.enabled:
            self._sdk.flush(timeout=5)
