"""Minimal async Google Sheets API v4 client (official REST API, free quota).

Authentication uses a Google Cloud *service account* JSON key kept on the server
(GOOGLE_SERVICE_ACCOUNT_FILE). Nothing is ever sent to the browser.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
from typing import Protocol
from urllib.parse import quote

import httpx
from tenacity import AsyncRetrying, retry_if_exception, stop_after_attempt, stop_after_delay

from app.core.config import get_settings

log = logging.getLogger("app.sheets")
SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]
BASE = "https://sheets.googleapis.com/v4/spreadsheets"


class SheetsError(Exception):
    def __init__(self, message: str, *, retryable: bool = True, status: int | None = None,
                 retry_after: float | None = None):
        super().__init__(message)
        self.retryable = retryable
        self.status = status
        self.retry_after = retry_after


# ------------------------------------------------------------------ quota protection
# Google allows 60 write (and 60 read) requests per minute per user. Every request waits for its turn
# so the app stays under that (default: one request every 1.2 s, i.e. at most 50 a minute), and
# rate-limit or temporary errors are retried with exponential backoff and jitter (tenacity),
# honouring Google's Retry-After when it is sent.
class _Pacer:
    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._next = 0.0

    async def wait(self) -> None:
        gap = get_settings().sheets_min_request_interval_seconds
        if gap <= 0:
            return
        async with self._lock:
            now = time.monotonic()
            if self._next > now:
                await asyncio.sleep(self._next - now)
            self._next = max(now, self._next) + gap


_pacer = _Pacer()
_jitter = secrets.SystemRandom()


def _should_retry(exc: BaseException) -> bool:
    return isinstance(exc, SheetsError) and exc.retryable


def _backoff(state) -> float:
    """Exponential backoff with jitter (2, 4, 8 ... up to 60 s), at least Google's Retry-After."""
    exc = state.outcome.exception() if state.outcome else None
    base = min(60.0, 2.0 * 2 ** (state.attempt_number - 1)) + _jitter.uniform(0, 1)
    hint = getattr(exc, "retry_after", None) or 0.0
    return max(base, hint)


class SheetsClient(Protocol):
    async def values_batch_update(self, data: list[tuple[str, list[list]]]) -> None: ...
    async def values_batch_clear(self, ranges: list[str]) -> None: ...
    async def add_sheets(self, titles: list[str]) -> None: ...
    async def sheet_ids(self) -> dict[str, int]: ...
    async def add_sheet(self, title: str) -> int: ...
    async def get_values(self, range_: str) -> list[list[str]]: ...
    async def update_values(self, range_: str, rows: list[list]) -> None: ...
    async def append_values(self, range_: str, rows: list[list]) -> None: ...
    async def clear(self, range_: str) -> None: ...
    async def batch_update(self, requests: list[dict]) -> None: ...
    async def title(self) -> str: ...


def a1(sheet: str, cells: str = "") -> str:
    name = "'" + sheet.replace("'", "''") + "'"
    return f"{name}!{cells}" if cells else name


class GoogleSheetsClient:
    def __init__(self, spreadsheet_id: str, credentials=None):
        self.spreadsheet_id = spreadsheet_id
        self._creds = credentials
        self._lock = asyncio.Lock()

    async def _token(self) -> str:
        from google.auth.transport.requests import Request
        from google.oauth2 import service_account

        async with self._lock:
            if self._creds is None:
                path = get_settings().google_service_account_file
                if not path or not path.exists():
                    raise SheetsError("Google service account key file is not configured or missing.", retryable=False)
                self._creds = await asyncio.to_thread(
                    service_account.Credentials.from_service_account_file, str(path), scopes=SCOPES)
            if not self._creds.valid:
                await asyncio.to_thread(self._creds.refresh, Request())
            return self._creds.token

    async def _request(self, method: str, url: str, **kwargs) -> dict:
        s = get_settings()
        async for attempt in AsyncRetrying(retry=retry_if_exception(_should_retry), wait=_backoff, reraise=True,
                                           stop=stop_after_attempt(s.sheets_retry_attempts) | stop_after_delay(150),
                                           before_sleep=lambda st: log.warning(
                                               "Google Sheets busy (%s); retry %s", st.outcome.exception(),
                                               st.attempt_number)):
            with attempt:
                await _pacer.wait()
                return await self._send(method, url, **kwargs)
        return {}  # pragma: no cover - AsyncRetrying always returns or raises

    async def _send(self, method: str, url: str, **kwargs) -> dict:
        headers = {"Authorization": f"Bearer {await self._token()}"}
        try:
            async with httpx.AsyncClient(timeout=30) as client:
                resp = await client.request(method, url, headers=headers, **kwargs)
        except httpx.HTTPError as exc:
            raise SheetsError(f"Network error talking to Google Sheets: {exc}") from exc
        if resp.status_code >= 400:
            try:
                msg = resp.json().get("error", {}).get("message", resp.text)
            except ValueError:
                msg = resp.text
            retryable = resp.status_code in (408, 429) or resp.status_code >= 500
            if resp.status_code in (403, 404):
                msg += " (check the spreadsheet ID and that it is shared with the service account email as Editor)"
            try:
                retry_after = float(resp.headers.get("Retry-After", "")) if resp.headers.get("Retry-After") else None
            except ValueError:
                retry_after = None
            raise SheetsError(f"Google Sheets API error {resp.status_code}: {msg[:300]}", retryable=retryable,
                              status=resp.status_code, retry_after=retry_after)
        return resp.json() if resp.content else {}

    def _url(self, suffix: str = "") -> str:
        return f"{BASE}/{self.spreadsheet_id}{suffix}"

    async def title(self) -> str:
        data = await self._request("GET", self._url(), params={"fields": "properties.title"})
        return data.get("properties", {}).get("title", "")

    async def sheet_ids(self) -> dict[str, int]:
        data = await self._request("GET", self._url(), params={"fields": "sheets.properties(sheetId,title)"})
        return {s["properties"]["title"]: s["properties"]["sheetId"] for s in data.get("sheets", [])}

    async def add_sheet(self, title: str) -> int:
        data = await self._request("POST", self._url(":batchUpdate"),
                                   json={"requests": [{"addSheet": {"properties": {"title": title}}}]})
        return data["replies"][0]["addSheet"]["properties"]["sheetId"]

    async def get_values(self, range_: str) -> list[list[str]]:
        data = await self._request("GET", self._url(f"/values/{quote(range_, safe='')}"),
                                   params={"valueRenderOption": "FORMATTED_VALUE"})
        return data.get("values", [])

    async def update_values(self, range_: str, rows: list[list]) -> None:
        await self._request("PUT", self._url(f"/values/{quote(range_, safe='')}"),
                            params={"valueInputOption": "USER_ENTERED"}, json={"values": rows})

    async def append_values(self, range_: str, rows: list[list]) -> None:
        await self._request("POST", self._url(f"/values/{quote(range_, safe='')}:append"),
                            params={"valueInputOption": "USER_ENTERED", "insertDataOption": "INSERT_ROWS"},
                            json={"values": rows})

    async def clear(self, range_: str) -> None:
        await self._request("POST", self._url(f"/values/{quote(range_, safe='')}:clear"), json={})

    async def batch_update(self, requests: list[dict]) -> None:
        if requests:
            await self._request("POST", self._url(":batchUpdate"), json={"requests": requests})

    # Batched calls: one request each, however many sheets or rows they cover.
    async def add_sheets(self, titles: list[str]) -> None:
        await self.batch_update([{"addSheet": {"properties": {"title": t}}} for t in titles])

    async def values_batch_clear(self, ranges: list[str]) -> None:
        if ranges:
            await self._request("POST", self._url("/values:batchClear"), json={"ranges": ranges})

    async def values_batch_update(self, data: list[tuple[str, list[list]]]) -> None:
        if data:
            await self._request("POST", self._url("/values:batchUpdate"), json={
                "valueInputOption": "USER_ENTERED", "data": [{"range": r, "values": v} for r, v in data]})


class FakeSheetsClient:
    """In-memory implementation used by tests and for offline development."""

    def __init__(self):
        self.sheets: dict[str, list[list]] = {}
        self.ids: dict[str, int] = {}
        self.calls: list[str] = []

    async def title(self) -> str:
        return "Fake Household Spreadsheet"

    async def sheet_ids(self) -> dict[str, int]:
        return dict(self.ids)

    async def add_sheet(self, title: str) -> int:
        self.ids[title] = len(self.ids) + 1
        self.sheets[title] = []
        return self.ids[title]

    @staticmethod
    def _parse(range_: str) -> tuple[str, int]:
        sheet, _, cells = range_.partition("!")
        sheet = sheet.strip("'").replace("''", "'")
        digits = "".join(c for c in cells.split(":")[0] if c.isdigit())
        return sheet, int(digits) if digits else 1

    async def get_values(self, range_: str) -> list[list[str]]:
        sheet, start = self._parse(range_)
        return [[str(c) for c in row] for row in self.sheets.get(sheet, [])[start - 1:]]

    @staticmethod
    def _col(range_: str) -> int:
        letters = "".join(c for c in range_.partition("!")[2].split(":")[0] if c.isalpha()).upper()
        n = 0
        for c in letters:
            n = n * 26 + ord(c) - 64
        return max(n - 1, 0)

    async def update_values(self, range_: str, rows: list[list]) -> None:
        sheet, start = self._parse(range_)
        col = self._col(range_)
        data = self.sheets.setdefault(sheet, [])
        while len(data) < start - 1 + len(rows):
            data.append([])
        for i, row in enumerate(rows):
            cur = data[start - 1 + i]
            if col == 0 and len(cur) <= len(row):
                data[start - 1 + i] = list(row)
            else:
                cur.extend([""] * max(0, col + len(row) - len(cur)))
                cur[col:col + len(row)] = list(row)
        self.calls.append(f"update {range_}")

    async def append_values(self, range_: str, rows: list[list]) -> None:
        sheet, _ = self._parse(range_)
        data = self.sheets.setdefault(sheet, [])
        while data and not data[-1]:
            data.pop()
        data.extend(list(r) for r in rows)
        self.calls.append(f"append {range_}")

    async def clear(self, range_: str) -> None:
        sheet, start = self._parse(range_)
        cells = range_.partition("!")[2]
        if not any(c.isdigit() for c in cells):
            self.sheets[sheet] = []
            return
        end_part = cells.split(":")[-1]
        end = int("".join(c for c in end_part if c.isdigit()) or start)
        data = self.sheets.setdefault(sheet, [])
        for i in range(start - 1, min(end, len(data))):
            data[i] = []
        while data and not data[-1]:
            data.pop()
        self.calls.append(f"clear {range_}")

    async def batch_update(self, requests: list[dict]) -> None:
        for req in requests:
            if "deleteDimension" in req:
                rng = req["deleteDimension"]["range"]
                title = next(t for t, i in self.ids.items() if i == rng["sheetId"])
                del self.sheets[title][rng["startIndex"]:rng["endIndex"]]
            elif "sortRange" in req:
                rng = req["sortRange"]["range"]
                title = next(t for t, i in self.ids.items() if i == rng["sheetId"])
                data = self.sheets[title]
                body = [r for r in data[1:] if r]
                body.sort(key=lambda r: (str(r[1]), str(r[0])))
                self.sheets[title] = data[:1] + body
        self.calls.append("batch_update")


    async def add_sheets(self, titles: list[str]) -> None:
        for t in titles:
            await self.add_sheet(t)
        self.calls.append("add_sheets")

    async def values_batch_clear(self, ranges: list[str]) -> None:
        for r in ranges:
            await self.clear(r)
        self.calls.append("values_batch_clear")

    async def values_batch_update(self, data: list[tuple[str, list[list]]]) -> None:
        for r, rows in data:
            await self.update_values(r, rows)
        self.calls.append("values_batch_update")


_factory_override = None


def set_client_factory(factory) -> None:
    """Tests can inject a fake client factory."""
    global _factory_override
    _factory_override = factory


def make_client(spreadsheet_id: str) -> SheetsClient:
    if _factory_override is not None:
        return _factory_override(spreadsheet_id)
    return GoogleSheetsClient(spreadsheet_id)


def service_account_email() -> str | None:
    import json

    path = get_settings().google_service_account_file
    if not path or not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8")).get("client_email")
    except (OSError, ValueError):
        log.warning("Could not read service account file %s", path)
        return None
