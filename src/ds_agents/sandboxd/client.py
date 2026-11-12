"""``SandboxClient``: the one HTTP client of sandboxd that M4b's tools use (docs/contracts/M4a.md §7, client errors).

Contract:
- Every ``httpx.HTTPError`` becomes ``SandboxUnavailable`` (``sent`` False for ``ConnectError``, ``ConnectTimeout`` and
  ``PoolTimeout``, since nothing reached sandboxd; True for any other, after which the cell may have run); a non-2xx answer with
  a ``SandboxError`` body is ``SandboxRefused`` (body kept on the exception); any other bad answer, an unparseable body, a body
  that fails its model (``check_execute_response`` for an execute) or a non-2xx without a ``SandboxError``, is
  ``SandboxProtocolError`` (its ``status`` is the HTTP status of the answer, never None here).
  Nothing else escapes. Each error's ``str()`` is exactly ``sandbox_error <code>``.
- The bearer token is sent on every call and never put in an error or a log.
"""
from __future__ import annotations

from typing import Any

import httpx
from pydantic import ValidationError

from ds_agents.sandboxd.contract import (
    ExecuteRequest,
    ExecuteResponse,
    Health,
    KernelCreate,
    KernelState,
    SandboxError,
    SandboxProtocolError,
    SandboxRefused,
    SandboxUnavailable,
    check_execute_response,
)

__all__ = ["SandboxClient"]

_NOT_SENT = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)


class SandboxClient:
    def __init__(self, base_url: str, token: str, *, transport: httpx.AsyncBaseTransport | None = None,
                 timeout: float = 30.0) -> None:
        self._client = httpx.AsyncClient(base_url=base_url, transport=transport, headers={"Authorization": f"Bearer {token}"},
                                         timeout=httpx.Timeout(timeout, connect=10.0))

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _request(self, method: str, path: str, *, ok: tuple[int, ...] = (200,), read_timeout: float | None = None,
                       **kw: Any) -> httpx.Response:
        if read_timeout is not None:
            kw["timeout"] = httpx.Timeout(read_timeout, connect=10.0)
        try:
            r = await self._client.request(method, path, **kw)
        except httpx.HTTPError as error:
            raise SandboxUnavailable(sent=not isinstance(error, _NOT_SENT)) from None
        if r.status_code in ok:
            return r
        try:
            body = SandboxError.model_validate(r.json())
        except (ValueError, ValidationError):
            raise SandboxProtocolError(r.status_code) from None
        raise SandboxRefused(body)

    @staticmethod
    def _json(r: httpx.Response) -> Any:
        try:
            return r.json()
        except ValueError:
            raise SandboxProtocolError(r.status_code) from None

    @staticmethod
    def _model(model: Any, r: httpx.Response) -> Any:
        data = SandboxClient._json(r)
        try:
            return model.model_validate(data)
        except ValidationError:
            raise SandboxProtocolError(r.status_code) from None

    async def create_kernel(self, request: KernelCreate) -> KernelState:
        r = await self._request("POST", "/v1/kernels", ok=(200, 202), json=request.model_dump(mode="json"))
        return self._model(KernelState, r)

    async def get_kernel(self, kernel_id: str) -> KernelState:
        return self._model(KernelState, await self._request("GET", f"/v1/kernels/{kernel_id}"))

    async def delete_kernel(self, kernel_id: str) -> None:
        await self._request("DELETE", f"/v1/kernels/{kernel_id}", ok=(204,))

    async def execute(self, kernel_id: str, request: ExecuteRequest, *, read_timeout_s: float | None = None) -> ExecuteResponse:
        """``read_timeout_s`` None keeps ``timeout_s + 300``; M4b's sandbox.exec passes the step's remaining wall_s + 30."""
        r = await self._request("POST", f"/v1/kernels/{kernel_id}/execute", json=request.model_dump(mode="json"),
                                read_timeout=read_timeout_s if read_timeout_s is not None else request.timeout_s + 300.0)
        try:
            return check_execute_response(self._json(r))
        except SandboxProtocolError:
            raise SandboxProtocolError(r.status_code) from None

    async def interrupt(self, kernel_id: str, session: str) -> bool:
        r = await self._request("POST", f"/v1/kernels/{kernel_id}/interrupt", json={"session": session})
        data = self._json(r)
        if not isinstance(data, dict) or not isinstance(data.get("interrupted"), bool):
            raise SandboxProtocolError(r.status_code)
        return data["interrupted"]

    async def stage(self, project: str, inputs: list[str]) -> list[dict[str, Any]]:
        r = await self._request("POST", f"/v1/projects/{project}/stage", json={"inputs": inputs})
        data = self._json(r)
        if not isinstance(data, dict) or not isinstance(data.get("staged"), list):
            raise SandboxProtocolError(r.status_code)
        return data["staged"]

    async def health(self) -> Health:
        return self._model(Health, await self._request("GET", "/v1/health"))
