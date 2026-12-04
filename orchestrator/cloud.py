"""Client for the Cursor Cloud Agents API v1 (public beta). Stdlib only.

Endpoints used: POST /v1/agents, POST /v1/agents/{id}/runs (follow-up),
GET /v1/agents/{id}/runs/{runId}, GET /v1/agents/{id}/usage?runId=.
Auth is HTTP Basic with the API key as the username.
"""
import base64
import json
import time
import urllib.error
import urllib.request

ACTIVE = {"CREATING", "RUNNING", "WAITING_FOR_BACKGROUND_WORK"}
TERMINAL = {"FINISHED", "ERROR", "CANCELLED", "EXPIRED"}
RETRYABLE = {429, 500, 502, 503, 504}


class CloudError(RuntimeError):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


class CloudClient:
    def __init__(self, api_key, api_base="https://api.cursor.com", sleep=time.sleep, retries=3):
        if not api_key:
            raise CloudError("no API key: set the environment variable named by cloud.api_key_env")
        token = base64.b64encode(f"{api_key}:".encode()).decode()
        self.api_base = api_base.rstrip("/")
        self.headers = {"Authorization": f"Basic {token}", "Content-Type": "application/json"}
        self.sleep = sleep
        self.retries = retries

    def _request(self, method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        for attempt in range(self.retries + 1):
            req = urllib.request.Request(
                self.api_base + path, data=data, method=method, headers=self.headers
            )
            try:
                with urllib.request.urlopen(req, timeout=60) as resp:
                    raw = resp.read()
                    return json.loads(raw) if raw else {}
            except urllib.error.HTTPError as exc:
                if exc.code in RETRYABLE and attempt < self.retries:
                    self.sleep(2 ** attempt)
                    continue
                detail = exc.read().decode(errors="ignore")[:300]
                raise CloudError(f"{method} {path} -> {exc.code}: {detail}", exc.code) from exc
            except urllib.error.URLError as exc:
                if attempt < self.retries:
                    self.sleep(2 ** attempt)
                    continue
                raise CloudError(f"{method} {path} failed: {exc.reason}") from exc

    def create_agent(self, prompt, repo_url, ref, model=None, name=None, auto_pr=False):
        body = {
            "prompt": {"text": prompt},
            "repos": [{"url": repo_url, "startingRef": ref}],
            "autoCreatePR": auto_pr,
        }
        if model:
            body["model"] = {"id": model}
        if name:
            body["name"] = name[:100]
        resp = self._request("POST", "/v1/agents", body)
        return resp["agent"]["id"], resp["run"]["id"]

    def follow_up(self, agent_id, prompt):
        resp = self._request("POST", f"/v1/agents/{agent_id}/runs", {"prompt": {"text": prompt}})
        return resp["run"]["id"]

    def get_run(self, agent_id, run_id):
        return self._request("GET", f"/v1/agents/{agent_id}/runs/{run_id}")

    def usage_tokens(self, agent_id, run_id):
        resp = self._request("GET", f"/v1/agents/{agent_id}/usage?runId={run_id}")
        return int(resp.get("totalUsage", {}).get("totalTokens", 0))

    def wait(self, agent_id, run_id, poll_s=10, timeout_s=3600, clock=time.monotonic):
        deadline = clock() + timeout_s
        while True:
            run = self.get_run(agent_id, run_id)
            if run.get("status") in TERMINAL:
                return run
            if clock() > deadline:
                raise CloudError(f"run {run_id} still {run.get('status')} after {timeout_s}s")
            self.sleep(poll_s)
