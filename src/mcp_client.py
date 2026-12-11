"""A minimal, dependency-light MCP client (streamable HTTP transport).

Why this module exists
-----------------------
MCP tools are exposed to *the agent session*, not to arbitrary Python
processes: a tool that is available to Claude Code is not importable from a
plain ``python`` script.  To let the Python CLI talk to a remote MCP server
this module implements the wire protocol directly:

1. ``POST`` an ``initialize`` JSON-RPC request and read the server's
   capabilities (optionally remembering the ``Mcp-Session-Id`` header).
2. ``POST`` the ``notifications/initialized`` notification.
3. ``POST`` ``tools/list`` / ``tools/call`` requests.

Responses arrive either as ``application/json`` or as an
``text/event-stream`` of SSE frames (this is what the JobDataLake server
does); both shapes are handled.

Only ``httpx`` is required.  No credential is ever logged: the auth headers
live in a private attribute and :meth:`MCPClient.__repr__` redacts them.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any, Mapping

import httpx

__all__ = [
    "DEFAULT_USER_AGENT",
    "MCPClient",
    "MCPConnectionError",
    "MCPError",
    "MCPAuthenticationError",
    "MCPToolError",
    "PROTOCOL_VERSION",
    "ToolResult",
]

PROTOCOL_VERSION = "2025-06-18"

#: The JobDataLake endpoint sits behind Cloudflare, which rejects the default
#: ``python-httpx/...`` User-Agent with HTTP 403 / error 1010 ("browser
#: signature banned").  A neutral, honest client UA passes.
DEFAULT_USER_AGENT = "SponsoredJobEngine/1.0 (+https://example.invalid/job-search-mcp-client)"


class MCPError(Exception):
    """Base class for every MCP failure."""


class MCPConnectionError(MCPError):
    """The server could not be reached or answered with an unusable status."""


class MCPAuthenticationError(MCPError):
    """The server rejected the credentials (HTTP 401)."""


class MCPToolError(MCPError):
    """A tool call failed (``isError``) or the server returned a JSON-RPC error."""


@dataclass
class ToolResult:
    """The outcome of a ``tools/call`` request."""

    content: list[dict[str, Any]] = field(default_factory=list)
    structured_content: Any = None
    is_error: bool = False

    @property
    def text(self) -> str:
        """All textual content blocks joined with blank lines."""
        parts = [
            block.get("text", "")
            for block in self.content
            if block.get("type") == "text" and block.get("text")
        ]
        return "\n\n".join(parts)


class MCPClient:
    """A synchronous MCP client speaking the streamable HTTP transport."""

    def __init__(
        self,
        url: str,
        headers: Mapping[str, str] | None = None,
        *,
        timeout: float = 60.0,
        client_name: str = "sponsored-job-engine",
        client_version: str = "1.0.0",
        user_agent: str = DEFAULT_USER_AGENT,
        max_retries: int = 2,
    ) -> None:
        self._url = url
        self._headers: dict[str, str] = {
            "User-Agent": user_agent,
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": PROTOCOL_VERSION,
        }
        if headers:
            self._headers.update(headers)

        self._timeout = timeout
        self._client_name = client_name
        self._client_version = client_version
        self._max_retries = max(0, int(max_retries))
        self._request_id = 0
        self._session_id: str | None = None
        self._initialized = False
        self._http = httpx.Client(timeout=timeout, follow_redirects=True)

    # -- lifecycle --------------------------------------------------------- #

    def __enter__(self) -> "MCPClient":
        self.connect()
        return self

    def __exit__(self, *_exc_info: object) -> None:
        self.close()

    def __repr__(self) -> str:  # pragma: no cover - debugging helper
        redacted = {
            key: ("***" if key.lower() in {"authorization", "x-api-key"} else value)
            for key, value in self._headers.items()
        }
        return f"MCPClient(url={self._url!r}, headers={redacted!r})"

    def close(self) -> None:
        """Close the underlying HTTP connection pool."""
        self._http.close()

    def connect(self) -> None:
        """Perform the MCP handshake (initialize + initialized notification)."""
        if self._initialized:
            return

        self._rpc(
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": self._client_name, "version": self._client_version},
            },
        )
        # The notification is fire-and-forget: servers answer with HTTP 202.
        self._notify("notifications/initialized")
        self._initialized = True

    @property
    def session_id(self) -> str | None:
        """The ``Mcp-Session-Id`` assigned by the server, if any."""
        return self._session_id

    @property
    def initialized(self) -> bool:
        return self._initialized

    # -- tool access ------------------------------------------------------- #

    def list_tools(self) -> list[dict[str, Any]]:
        """Return the server's tool descriptors."""
        result = self._rpc("tools/list", {})
        tools = result.get("result", {}).get("tools", [])
        return list(tools)

    def call_tool(self, name: str, arguments: Mapping[str, Any] | None = None) -> ToolResult:
        """Call a tool and return its content.

        Raises :class:`MCPToolError` when the tool reports an error.
        """
        message = self._rpc(
            "tools/call", {"name": name, "arguments": dict(arguments or {})}
        )
        result = message.get("result", {}) or {}
        tool_result = ToolResult(
            content=list(result.get("content", []) or []),
            structured_content=result.get("structuredContent"),
            is_error=bool(result.get("isError")),
        )
        if tool_result.is_error:
            raise MCPToolError(
                f"Tool '{name}' failed: {tool_result.text or 'no error message returned'}"
            )
        return tool_result

    # -- transport --------------------------------------------------------- #

    def _next_id(self) -> int:
        self._request_id += 1
        return self._request_id

    def _request_headers(self) -> dict[str, str]:
        headers = dict(self._headers)
        headers["Content-Type"] = "application/json"
        if self._session_id:
            headers["Mcp-Session-Id"] = self._session_id
        return headers

    def _notify(self, method: str, params: Mapping[str, Any] | None = None) -> None:
        payload: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params:
            payload["params"] = dict(params)
        self._post(payload, expect_response=False)

    def _rpc(self, method: str, params: Mapping[str, Any]) -> dict[str, Any]:
        request_id = self._next_id()
        payload = {
            "jsonrpc": "2.0",
            "id": request_id,
            "method": method,
            "params": dict(params),
        }
        message = self._post(payload, expect_response=True, request_id=request_id)
        if "error" in message:
            error = message["error"] or {}
            raise MCPToolError(
                f"MCP call '{method}' failed: {error.get('message', error)}"
            )
        return message

    def _post(
        self,
        payload: dict[str, Any],
        *,
        expect_response: bool,
        request_id: int | None = None,
    ) -> dict[str, Any]:
        last_error: Exception | None = None
        for attempt in range(self._max_retries + 1):
            try:
                return self._post_once(payload, expect_response, request_id)
            except MCPConnectionError as exc:
                last_error = exc
                if attempt >= self._max_retries:
                    break
                time.sleep(0.5 * (attempt + 1))
        assert last_error is not None
        raise last_error

    def _post_once(
        self,
        payload: dict[str, Any],
        expect_response: bool,
        request_id: int | None,
    ) -> dict[str, Any]:
        try:
            with self._http.stream(
                "POST", self._url, headers=self._request_headers(), json=payload
            ) as response:
                self._capture_session_id(response)
                if response.status_code >= 400:
                    body = response.read().decode("utf-8", errors="replace")
                    self._raise_for_status(response.status_code, body)

                if not expect_response:
                    response.read()
                    return {}

                content_type = response.headers.get("content-type", "")
                if "text/event-stream" in content_type:
                    return self._read_sse_response(response, request_id)

                body = response.read().decode("utf-8", errors="replace")
                if not body.strip():
                    raise MCPConnectionError(
                        f"Empty response body from {self._url} (HTTP {response.status_code})."
                    )
                message = json.loads(body)
                if isinstance(message, list):
                    message = next(
                        (item for item in message if item.get("id") == request_id),
                        message[0] if message else {},
                    )
                return message
        except httpx.HTTPError as exc:
            raise MCPConnectionError(
                f"Could not reach the MCP server at {self._url}: {exc}"
            ) from exc
        except json.JSONDecodeError as exc:
            raise MCPConnectionError(
                f"The MCP server at {self._url} returned a malformed JSON response."
            ) from exc

    def _read_sse_response(self, response: httpx.Response, request_id: int | None) -> dict[str, Any]:
        """Read SSE frames until the JSON-RPC response for ``request_id`` arrives."""
        data_lines: list[str] = []
        for line in response.iter_lines():
            if line == "":
                frame = "\n".join(data_lines).strip()
                data_lines = []
                if not frame:
                    continue
                try:
                    message = json.loads(frame)
                except json.JSONDecodeError:
                    continue
                if not isinstance(message, dict):
                    continue
                if request_id is None or message.get("id") == request_id:
                    if "result" in message or "error" in message:
                        return message
                continue
            if line.startswith(":"):
                continue
            if line.startswith("data:"):
                data_lines.append(line[5:].lstrip())

        raise MCPConnectionError(
            f"The MCP server at {self._url} closed the stream without answering the request."
        )

    def _capture_session_id(self, response: httpx.Response) -> None:
        session_id = response.headers.get("mcp-session-id")
        if session_id:
            self._session_id = session_id

    def _raise_for_status(self, status: int, body: str) -> None:
        if status == 401:
            raise MCPAuthenticationError(
                "The MCP server rejected the API key (HTTP 401). "
                "Check the credential in .env - it is never printed by this tool."
            )
        if status == 403:
            raise MCPConnectionError(
                "The MCP server refused the request (HTTP 403). "
                "If the body mentions a Cloudflare error 1010, the client "
                "User-Agent was blocked - set a non-Python User-Agent."
            )
        raise MCPConnectionError(
            f"The MCP server returned HTTP {status} for a request to {self._url}. "
            f"Response: {body[:400]}"
        )
