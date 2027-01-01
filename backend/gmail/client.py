"""The four Gmail calls that JobPilot makes. All of them only read."""

from __future__ import annotations

from typing import Any

import httpx

GMAIL_BASE = "https://gmail.googleapis.com/gmail/v1/users/me"


class GmailRestClient:
    """One signed-in HTTP client, for the time of one sync."""

    def __init__(self, access_token: str) -> None:
        self._client = httpx.AsyncClient(
            timeout=30.0, headers={"Authorization": f"Bearer {access_token}"}
        )

    async def __aenter__(self) -> GmailRestClient:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self._client.aclose()

    async def _get(self, path: str, **params: str | int | list[str] | None) -> dict[str, Any]:
        given = {name: value for name, value in params.items() if value}
        response = await self._client.get(f"{GMAIL_BASE}/{path}", params=given)
        response.raise_for_status()
        return response.json()

    async def get_profile(self) -> dict[str, Any]:
        return await self._get("profile")

    async def messages_list(self, q: str, page_token: str | None = None) -> dict[str, Any]:
        return await self._get("messages", maxResults=100, q=q, pageToken=page_token)

    async def history_list(self, start: str, page_token: str | None = None) -> dict[str, Any]:
        return await self._get(
            "history", startHistoryId=start, historyTypes=["messageAdded"], pageToken=page_token
        )

    async def messages_get(self, message_id: str) -> dict[str, Any]:
        return await self._get(
            f"messages/{message_id}",
            format="metadata",
            metadataHeaders=["From", "To", "Subject", "Date"],
        )
