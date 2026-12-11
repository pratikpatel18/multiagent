"""The dashboard's only way to the backend: plain HTTP, no imports from the API's own code."""
import time
from collections.abc import Iterator
from typing import Any

import httpx

from dashboard.helpers import parse_sse

ACTIVE = ("queued", "running")


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.status, self.code, self.message = status, code, message


class ApiClient:
    def __init__(self, base_url: str, api_key: str, http: httpx.Client | None = None):
        self.http = http or httpx.Client(base_url=base_url, timeout=httpx.Timeout(30, read=60))
        self.headers = {"X-API-Key": api_key}

    def _req(self, method: str, path: str, **kw: Any) -> httpx.Response:
        try:
            r = self.http.request(method, path, headers=self.headers, **kw)
        except httpx.HTTPError as e:
            raise ApiError(0, "UNREACHABLE", f"Cannot reach the API ({e.__class__.__name__})") from None
        if r.status_code >= 400:
            try:
                err = r.json()["error"]
                raise ApiError(r.status_code, err["code"], err["message"])
            except (ValueError, KeyError, TypeError):
                raise ApiError(r.status_code, "HTTP_ERROR", r.text[:200]) from None
        return r

    def _json(self, method: str, path: str, **kw: Any) -> Any:
        return self._req(method, path, **kw).json()

    # runs
    def health(self) -> dict[str, Any]:
        return self.http.get("/health").json()

    def start_run(self, query: str, report_type: str, options: dict[str, Any]) -> dict[str, Any]:
        return self._json("POST", "/research", json={"query": query, "report_type": report_type, "options": options})

    def list_runs(self, **params: Any) -> dict[str, Any]:
        return self._json("GET", "/research", params={k: v for k, v in params.items() if v is not None})

    def get_run(self, run_id: str) -> dict[str, Any]:
        return self._json("GET", f"/research/{run_id}")

    def cancel(self, run_id: str) -> dict[str, Any]:
        return self._json("POST", f"/research/{run_id}/cancel")

    def delete_run(self, run_id: str) -> None:
        self._req("DELETE", f"/research/{run_id}")

    def trace(self, run_id: str) -> list[dict[str, Any]]:
        return self._json("GET", f"/research/{run_id}/trace")["steps"]

    def claims(self, run_id: str) -> list[dict[str, Any]]:
        return self._json("GET", f"/research/{run_id}/claims", params={"include_evidence": "true"})["claims"]

    def citations(self, run_id: str) -> list[dict[str, Any]]:
        return self._json("GET", f"/research/{run_id}/citations")["citations"]

    def revisions(self, run_id: str) -> tuple[int | None, list[dict[str, Any]]]:
        d = self._json("GET", f"/research/{run_id}/revisions")
        return d["selected_revision"], d["revisions"]

    def export(self, run_id: str, fmt: str) -> bytes:
        return self._req("GET", f"/research/{run_id}/report", params={"format": fmt}).content

    def label_claim(self, run_id: str, claim_ref: str, grounded: bool, error_type: str | None, notes: str | None) -> None:
        self._req("POST", f"/research/{run_id}/claims/{claim_ref}/label",
                  json={"grounded": grounded, "error_type": error_type, "notes": notes or None})

    # knowledge base and metrics
    def documents(self, **params: Any) -> dict[str, Any]:
        return self._json("GET", "/documents", params={k: v for k, v in params.items() if v})

    def upload(self, name: str, data: bytes, title: str, doc_type: str) -> dict[str, Any]:
        return self._json("POST", "/documents", files={"file": (name, data)}, data={"title": title, "doc_type": doc_type})

    def delete_document(self, doc_id: str) -> dict[str, Any]:
        return self._json("DELETE", f"/documents/{doc_id}")

    def reindex(self) -> dict[str, Any]:
        return self._json("POST", "/documents/reindex")

    def metrics(self) -> dict[str, Any]:
        return self._json("GET", "/metrics/summary")

    def events(self, run_id: str, poll_seconds: float = 2.0) -> Iterator[tuple[str, dict[str, Any]]]:
        """Live events via SSE. If the stream cannot be used or drops early, fall back to polling:
        a ("tick", {}) every `poll_seconds`, then a final ("run_finished", ...). Ends after run_finished."""
        try:
            with self.http.stream("GET", f"/research/{run_id}/stream", headers=self.headers) as r:
                if r.status_code == 200:
                    for ev, data in parse_sse(r.iter_lines()):
                        yield ev, data
                        if ev == "run_finished":
                            return
        except httpx.HTTPError:
            pass
        while True:
            run = self.get_run(run_id)
            if run["status"] not in ACTIVE:
                yield "run_finished", {"status": run["status"], "outcome": run.get("outcome")}
                return
            yield "tick", {}
            time.sleep(poll_seconds)
