"""Thin helpers over the official A2A SDK (a2a-sdk 1.4, protocol 1.0, JSON-RPC binding).

Each specialist agent is its own service that publishes an Agent Card at
/.well-known/agent-card.json and accepts message/send on /a2a. Requests carry a
structured DataPart {"skill": ..., "args": {...}}; replies carry a DataPart result.
Every A2A call must present the shared bearer token; the card itself is public.
"""
from __future__ import annotations

import hmac
import time
from typing import Awaitable, Callable

import httpx
from starlette.applications import Starlette
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse
from starlette.routing import Route

from a2a.client.client import ClientConfig
from a2a.client.client_factory import create_client
from a2a.helpers.proto_helpers import get_data_parts, new_data_message, new_data_part, new_message
from a2a.server.agent_execution.agent_executor import AgentExecutor
from a2a.server.request_handlers.default_request_handler_v2 import DefaultRequestHandlerV2
from a2a.server.routes.agent_card_routes import create_agent_card_routes
from a2a.server.routes.jsonrpc_routes import create_jsonrpc_routes
from a2a.server.tasks.inmemory_task_store import InMemoryTaskStore
from a2a.types.a2a_pb2 import (AgentCapabilities, AgentCard, AgentInterface, AgentSkill,
                               Role, SendMessageRequest)
from google.protobuf.json_format import MessageToDict

from . import config

Handler = Callable[[str, dict], Awaitable[dict]]


def make_card(name: str, description: str, base_url: str, skills: list[tuple[str, str, str]]) -> AgentCard:
    return AgentCard(
        name=name, description=description, version="1.0.0",
        supported_interfaces=[AgentInterface(url=base_url.rstrip("/") + "/a2a",
                                             protocol_binding="JSONRPC", protocol_version="1.0")],
        capabilities=AgentCapabilities(streaming=False),
        default_input_modes=["application/json"], default_output_modes=["application/json"],
        skills=[AgentSkill(id=i, name=n, description=d, tags=["f1", "strategy"]) for i, n, d in skills],
    )


class _Executor(AgentExecutor):
    def __init__(self, handler: Handler, skill_ids: set[str]):
        self.handler = handler
        self.skill_ids = skill_ids

    async def execute(self, ctx, queue):
        parts = get_data_parts(ctx.message.parts)
        req = parts[0] if parts and isinstance(parts[0], dict) else {}
        skill, args = req.get("skill", ""), req.get("args", {}) or {}
        t0 = time.time()
        if skill not in self.skill_ids:
            result = {"ok": False, "error": f"unknown skill {skill!r}", "skills": sorted(self.skill_ids)}
        else:
            try:
                result = {"ok": True, **(await self.handler(skill, args))}
            except Exception as e:  # noqa: BLE001 - report errors to the caller as data
                result = {"ok": False, "error": f"{type(e).__name__}: {e}"}
        result["agent_ms"] = int((time.time() - t0) * 1000)
        await queue.enqueue_event(new_data_message(result))

    async def cancel(self, ctx, queue):
        return None


class _BearerAuth(BaseHTTPMiddleware):
    """Rejects A2A calls without the shared token. The agent card stays public."""

    async def dispatch(self, request, call_next):
        if request.url.path.startswith("/a2a"):
            got = request.headers.get("authorization", "")
            want = f"Bearer {config.A2A_TOKEN}"
            if not config.A2A_TOKEN or not hmac.compare_digest(got, want):
                return JSONResponse({"jsonrpc": "2.0", "id": None,
                                     "error": {"code": -32001, "message": "unauthorized A2A caller"}},
                                    status_code=401)
        return await call_next(request)


def build_agent_app(card: AgentCard, handler: Handler) -> Starlette:
    skill_ids = {s.id for s in card.skills}
    rh = DefaultRequestHandlerV2(agent_executor=_Executor(handler, skill_ids),
                                 task_store=InMemoryTaskStore(), agent_card=card)

    async def health(_):
        return JSONResponse({"ok": True, "agent": card.name})

    app = Starlette(routes=create_agent_card_routes(card) + create_jsonrpc_routes(rh, "/a2a")
                    + [Route("/healthz", health)])
    app.add_middleware(_BearerAuth)
    return app


def _ints(x):
    """A2A DataParts travel as protobuf Struct, where every number is a double. Restore whole numbers."""
    if isinstance(x, float) and x.is_integer():
        return int(x)
    if isinstance(x, dict):
        return {k: _ints(v) for k, v in x.items()}
    if isinstance(x, list):
        return [_ints(v) for v in x]
    return x


async def call_agent(base_url: str, skill: str, args: dict, timeout: float = 120.0) -> dict:
    """Send one A2A message/send to a peer agent and return its DataPart result."""
    headers = {"Authorization": f"Bearer {config.A2A_TOKEN}"} if config.A2A_TOKEN else {}
    async with httpx.AsyncClient(headers=headers, timeout=timeout) as hc:
        client = await create_client(base_url, client_config=ClientConfig(streaming=False, httpx_client=hc))
        msg = new_message(parts=[new_data_part({"skill": skill, "args": args})], role=Role.ROLE_USER)
        async for resp in client.send_message(SendMessageRequest(message=msg)):
            d = MessageToDict(resp, preserving_proto_field_name=True)
            parts = d.get("message", {}).get("parts", []) or d.get("task", {}).get("artifacts", [{}])[0].get("parts", [])
            for p in parts:
                if "data" in p:
                    return _ints(p["data"])
    raise RuntimeError(f"no data reply from {base_url} for {skill}")
