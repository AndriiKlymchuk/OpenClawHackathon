from __future__ import annotations

import time
from typing import Any, Iterator

import requests


class GitHubClient:
    def __init__(
        self,
        *,
        owner: str,
        repo: str,
        token: str,
        user_agent: str,
        timeout_seconds: int = 45,
    ) -> None:
        self.owner = owner
        self.repo = repo
        self.timeout_seconds = timeout_seconds
        self.session = requests.Session()
        self.session.headers.update(
            {
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {token}",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": user_agent,
            }
        )

    def _request(self, path: str, *, params: dict[str, Any] | None = None) -> Any:
        url = f"https://api.github.com{path}"
        last_exc: Exception | None = None
        for attempt in range(5):
            response = self.session.get(url, params=params, timeout=self.timeout_seconds)
            if response.status_code in (429, 500, 502, 503, 504):
                wait_seconds = min(2 ** attempt, 30)
                retry_after = response.headers.get("Retry-After")
                if retry_after:
                    try:
                        wait_seconds = max(wait_seconds, int(retry_after))
                    except ValueError:
                        pass
                time.sleep(wait_seconds)
                continue
            if response.status_code >= 400:
                raise SystemExit(f"GitHub API error {response.status_code} for {url}: {response.text[:300]}")
            try:
                return response.json()
            except requests.JSONDecodeError as exc:  # pragma: no cover - defensive
                last_exc = exc
                time.sleep(min(2 ** attempt, 10))
        if last_exc:
            raise SystemExit(f"Failed to decode GitHub response for {url}: {last_exc}") from last_exc
        raise SystemExit(f"GitHub API request failed repeatedly for {url}")

    def _paginate(self, path: str, *, params: dict[str, Any] | None = None) -> Iterator[dict[str, Any]]:
        page = 1
        per_page = int((params or {}).get("per_page") or 100)
        while True:
            page_params = dict(params or {})
            page_params["page"] = page
            page_params["per_page"] = per_page
            payload = self._request(path, params=page_params)
            if not payload:
                return
            if not isinstance(payload, list):
                raise SystemExit(f"Expected list payload from GitHub for {path}, got {type(payload).__name__}")
            for item in payload:
                yield item
            if len(payload) < per_page:
                return
            page += 1

    def list_repo_items_updated_since(self, since_iso: str) -> Iterator[dict[str, Any]]:
        yield from self._paginate(
            f"/repos/{self.owner}/{self.repo}/issues",
            params={
                "state": "all",
                "sort": "updated",
                "direction": "asc",
                "since": since_iso,
                "per_page": 100,
            },
        )

    def get_issue(self, issue_number: int) -> dict[str, Any]:
        payload = self._request(f"/repos/{self.owner}/{self.repo}/issues/{issue_number}")
        if "pull_request" in payload and payload.get("state") not in {"open", "closed"}:
            raise SystemExit(f"Unexpected issue payload for #{issue_number}")
        return payload

    def list_issue_comments(self, issue_number: int) -> list[dict[str, Any]]:
        return list(
            self._paginate(
                f"/repos/{self.owner}/{self.repo}/issues/{issue_number}/comments",
                params={"sort": "created", "direction": "asc", "per_page": 100},
            )
        )

    def get_pull(self, pull_number: int) -> dict[str, Any]:
        payload = self._request(f"/repos/{self.owner}/{self.repo}/pulls/{pull_number}")
        if "number" not in payload:
            raise SystemExit(f"Unexpected PR payload for #{pull_number}")
        return payload

    def list_pull_reviews(self, pull_number: int) -> list[dict[str, Any]]:
        return list(
            self._paginate(
                f"/repos/{self.owner}/{self.repo}/pulls/{pull_number}/reviews",
                params={"per_page": 100},
            )
        )

