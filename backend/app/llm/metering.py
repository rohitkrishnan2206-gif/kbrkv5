"""Records every model call (tokens, time, success) so the Usage page can show cost and the Health
page can show model failures. The wrapper is transparent: any attribute it does not define is read
from the real provider."""
from __future__ import annotations

import time
from typing import Any

from ..db import Database, now_iso
from .base import LLMError


class Metered:
    def __init__(self, inner: Any, db: Database, tag: str = "other", incident_id: int | None = None):
        self._inner, self._db, self._tag, self._incident_id = inner, db, tag, incident_id

    def __getattr__(self, name: str) -> Any:  # name, model, is_real, describe, list_deployments ...
        return getattr(self._inner, name)

    def tagged(self, tag: str, incident_id: int | None = None) -> "Metered":
        """Same provider, but calls are recorded against this feature (and incident)."""
        return Metered(self._inner, self._db, tag, incident_id)

    def _record(self, t0: float, usage: dict | None, error_kind: str | None) -> None:
        if not getattr(self._inner, "is_real", True):
            return  # the heuristic provider uses no tokens
        try:
            u = usage or {}
            self._db.execute(
                "INSERT INTO llm_usage(ts,provider,model,tag,incident_id,input_tokens,output_tokens,ms,ok,error_kind) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                (now_iso(), getattr(self._inner, "name", ""), getattr(self._inner, "model", ""), self._tag, self._incident_id,
                 int(u.get("input", 0) or 0), int(u.get("output", 0) or 0), int((time.monotonic() - t0) * 1000),
                 0 if error_kind else 1, error_kind))
        except Exception:  # noqa: BLE001  metering must never break a model call
            pass

    def _run(self, fn, *a, **kw):
        t0 = time.monotonic()
        try:
            resp = fn(*a, **kw)
        except LLMError as e:
            self._record(t0, None, e.kind)
            raise
        except Exception:
            self._record(t0, None, "unknown")
            raise
        self._record(t0, getattr(resp, "usage", None), None)
        return resp

    def complete(self, *a, **kw):
        return self._run(self._inner.complete, *a, **kw)

    def complete_stream(self, *a, **kw):
        return self._run(self._inner.complete_stream, *a, **kw)
