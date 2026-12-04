"""Resumable run state and the append-only event log."""
import datetime
import json
import os
import threading


def utcnow():
    return datetime.datetime.now(datetime.timezone.utc)


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


class State:
    """JSON state file: issues and tasks keyed by id. Writes are atomic."""

    def __init__(self, path):
        self.path = path
        self.lock = threading.RLock()
        self.data = {"issues": {}, "tasks": {}}
        if os.path.exists(path):
            with open(path) as fh:
                self.data = json.load(fh)
            self.data.setdefault("issues", {})
            self.data.setdefault("tasks", {})

    @property
    def issues(self):
        return self.data["issues"]

    @property
    def tasks(self):
        return self.data["tasks"]

    def save(self):
        with self.lock:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w") as fh:
                json.dump(self.data, fh, indent=2, sort_keys=True)
            os.replace(tmp, self.path)


class Events:
    """One JSON object per line: ts, task, step, ok, duration_s, tokens, detail."""

    def __init__(self, path, clock=utcnow):
        self.path = path
        self.clock = clock
        self.lock = threading.Lock()

    def record(self, task, step, ok, duration_s=0.0, tokens=0, tokens_estimated=False, detail=""):
        entry = {
            "ts": iso(self.clock()),
            "task": task,
            "step": step,
            "ok": ok,
            "duration_s": round(duration_s, 2),
            "tokens": int(tokens),
            "tokens_estimated": tokens_estimated,
            "detail": detail[:500],
        }
        with self.lock:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            with open(self.path, "a") as fh:
                fh.write(json.dumps(entry) + "\n")

    def read(self):
        if not os.path.exists(self.path):
            return []
        with open(self.path) as fh:
            return [json.loads(line) for line in fh if line.strip()]
