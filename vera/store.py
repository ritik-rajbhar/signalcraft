"""Thread-safe in-memory state: versioned contexts, conversations, suppression, event log.

Optional crash-safety: set VERA_STATE_FILE=/path/state.json to snapshot state to disk
(free hosts restart idle processes — losing 255 warm-up contexts mid-test is fatal).
/v1/teardown wipes memory and the snapshot.
"""
from __future__ import annotations

import json
import os
import threading
import time
import uuid
from collections import deque
from typing import Any, Dict, Optional, Tuple

from .util import iso_now

SCOPES = ("category", "merchant", "customer", "trigger")


class Store:
    def __init__(self, name: str = "judge", snapshot_path: Optional[str] = None):
        self.name = name
        self.lock = threading.RLock()
        self.started = time.time()
        self.snapshot_path = snapshot_path
        self._dirty = False
        self.reset()
        if snapshot_path:
            self._load_snapshot()
            threading.Thread(target=self._flusher, daemon=True).start()

    def reset(self):
        with self.lock:
            self.contexts: Dict[str, Dict[str, dict]] = {s: {} for s in SCOPES}
            self.conversations: Dict[str, dict] = {}
            self.merchant_state: Dict[str, dict] = {}
            self.suppressed: Dict[str, str] = {}
            self.trigger_sent: Dict[str, str] = {}
            self.events: deque = deque(maxlen=400)
            self.stats = {"context_pushes": 0, "ticks": 0, "actions_sent": 0, "replies": 0, "errors": 0}
            self._dirty = True

    # ----------------------------------------------------------------- contexts
    def put_context(self, scope: str, cid: str, version: int, payload: dict) -> Tuple[int, dict]:
        with self.lock:
            self.stats["context_pushes"] += 1
            cur = self.contexts[scope].get(cid)
            if cur and cur["version"] > version:
                return 409, {"accepted": False, "reason": "stale_version", "current_version": cur["version"]}
            if cur and cur["version"] == version:
                # Idempotent re-post: no-op, same ack.
                return 200, {"accepted": True, "ack_id": cur["ack_id"], "stored_at": cur["stored_at"], "noop": True}
            ack = f"ack_{uuid.uuid4().hex[:10]}"
            rec = {"version": version, "payload": payload, "ack_id": ack, "stored_at": iso_now()}
            self.contexts[scope][cid] = rec
            self._dirty = True
            self.log("context", f"{scope}/{cid} v{version}" + (" (replaced)" if cur else ""))
            return 200, {"accepted": True, "ack_id": ack, "stored_at": rec["stored_at"]}

    def get(self, scope: str, cid: Optional[str]) -> Optional[dict]:
        if not cid:
            return None
        rec = self.contexts.get(scope, {}).get(cid)
        return rec["payload"] if rec else None

    def counts(self) -> Dict[str, int]:
        return {s: len(self.contexts[s]) for s in SCOPES}

    def load_bulk(self, data: Dict[str, Dict[str, dict]]):
        with self.lock:
            for scope in SCOPES:
                for cid, payload in data.get(scope, {}).items():
                    self.contexts[scope][cid] = {"version": 1, "payload": payload, "ack_id": "preload", "stored_at": iso_now()}

    # --------------------------------------------------------------- suppression
    def suppress(self, key: str, reason: str = "sent"):
        with self.lock:
            self.suppressed[key] = reason
            self._dirty = True

    def is_suppressed(self, key: Optional[str]) -> bool:
        return bool(key) and key in self.suppressed

    def mstate(self, merchant_id: str) -> dict:
        with self.lock:
            return self.merchant_state.setdefault(merchant_id or "_unknown", {
                "auto_texts": {}, "auto_count": 0, "opted_out": False, "wait_until": None, "last_lang": None,
            })

    # -------------------------------------------------------------------- events
    def log(self, kind: str, msg: str, data: Any = None):
        self.events.appendleft({"ts": iso_now(), "kind": kind, "msg": msg, "data": data})

    # ---------------------------------------------------------------- snapshots
    def _snapshot(self) -> dict:
        return {
            "contexts": self.contexts, "conversations": self.conversations, "merchant_state": self.merchant_state,
            "suppressed": self.suppressed, "trigger_sent": self.trigger_sent, "stats": self.stats,
        }

    def _load_snapshot(self):
        try:
            with open(self.snapshot_path, "r", encoding="utf-8") as f:
                d = json.load(f)
            with self.lock:
                for k in ("contexts", "conversations", "merchant_state", "suppressed", "trigger_sent", "stats"):
                    if k in d:
                        setattr(self, k, d[k])
                for s in SCOPES:
                    self.contexts.setdefault(s, {})
            self.log("system", f"restored snapshot ({sum(self.counts().values())} contexts)")
        except FileNotFoundError:
            pass
        except Exception as e:  # corrupt snapshot must not block startup
            self.log("error", f"snapshot load failed: {e}")

    def _flusher(self):
        while True:
            time.sleep(2)
            if not self._dirty or not self.snapshot_path:
                continue
            try:
                with self.lock:
                    blob = json.dumps(self._snapshot(), ensure_ascii=False, default=str)
                    self._dirty = False
                tmp = self.snapshot_path + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    f.write(blob)
                os.replace(tmp, self.snapshot_path)
            except Exception as e:
                self.log("error", f"snapshot write failed: {e}")

    def teardown(self):
        self.reset()
        if self.snapshot_path:
            for p in (self.snapshot_path, self.snapshot_path + ".tmp"):
                try:
                    os.remove(p)
                except FileNotFoundError:
                    pass
        self.log("system", "teardown: all state wiped")

    def mark_dirty(self):
        self._dirty = True
