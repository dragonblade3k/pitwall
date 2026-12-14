"""Publishes an approved race brief to Telegram. The only outward-facing action in the system.

Three checks in code, all before any network call:
  1. approval gate   the brief must carry an HMAC approval token minted when a human pressed Approve
  2. recipient       the chat id must be on TELEGRAM_CHAT_ALLOWLIST
  3. egress          only https://api.telegram.org is reachable from here
"""
from __future__ import annotations

import html
import re

import httpx

from ..common import config, guards

_CITE = re.compile(r"\[((?:KB:|NOTE:|RC-|WX-|TEL-)[^\]]{0,80})\]")
_JUNK = re.compile(r"\[(?:given data|source:[^\]]*|Final verified plan)\]", re.I)
_BOOK = {"tyre_rules": "Tyre rules", "strategy_principles": "Strategy guide", "circuits_2024": "Circuit notes"}
_CMP = {"SOFT": "Softs", "MEDIUM": "Mediums", "HARD": "Hards", "INTERMEDIATE": "Inters", "WET": "Wets"}


def _cite_name(c: str) -> str:
    if c.startswith("KB:"):
        f, _, sec = c[3:].partition("#")
        return _BOOK.get(f, f) + (f": {sec.replace('-', ' ')}" if sec else "")
    return {"RC": "Race control", "WX": "Weather", "TE": "Telemetry", "NO": "Team note"}.get(c[:2], c)


def _sections(brief: str) -> dict:
    out, parts = {}, re.split(r"\*\*([^*]+?)\*\*:?", brief)
    for i in range(1, len(parts) - 1, 2):
        k = parts[i].rstrip(":").strip().lower()
        k = "why" if "why" in k else "risk" if "risk" in k else "call" if "call" in k else k
        out[k] = (out.get(k, "") + " " + parts[i + 1].strip()).strip()
    return out or {"why": brief}


def _clean(t: str) -> str:
    t = _JUNK.sub("", _CITE.sub("", t))
    return html.escape(re.sub(r"\s+([.,;])", r"\1", re.sub(r"[ \t]+", " ", t)).strip())


def format_message(brief: str, meta: dict | None = None) -> str:
    """Telegram HTML message for the race engineer's screen. Presentation only: runs after the approval
    check on the exact brief. Urgent calls lead with the action in capitals."""
    meta = meta or {}
    sec = _sections(brief)
    stops = meta.get("stops")
    who = f"#{meta['number']} {meta.get('driver', '')}".strip() if meta.get("number") else meta.get("driver", "")
    if meta.get("car"):
        who = f"CAR {meta['car']} · {who}"
    now = meta.get("now_lap") or meta.get("lap")
    live = meta.get("live") or {}
    if stops is None:
        lines = [f"📟 <b>{html.escape(_clean(sec.get('call', 'Pit Wall call')))}</b>"]
    elif not stops:
        lines = [f"🟢 <b>STAY OUT: {html.escape(who.upper())}</b>", "No more stops. Run to the flag."]
    else:
        first, comp = int(stops[0]["pit_lap"]), _CMP.get(stops[0]["compound"], stops[0]["compound"]).upper()
        if now is not None and first <= int(now):
            head = f"🔴 <b>BOX THIS LAP: {html.escape(who.upper())}</b>"
        elif now is not None and first == int(now) + 1:
            head = f"🟠 <b>BOX NEXT LAP: {html.escape(who.upper())}</b>"
        else:
            head = f"🔵 <b>PLAN: {html.escape(who.upper())} BOXES ON LAP {first}</b>"
        lines = [head, f"<b>Tyres: {html.escape(comp)}</b>", f"Window: end of lap {first}"]
        if live.get("track_status") and live["track_status"] != "GREEN":
            lines[-1] += f" ({html.escape(live['track_status'])}: stop costs about {live.get('pit_loss_now')} s)"
        tr = live.get("traffic") or {}
        if tr.get("rejoin_position"):
            lines.append(f"Rejoin: about P{tr['rejoin_position']}" + (f", {tr.get('gap_to_car_ahead')} s behind the car ahead"
                                                                       if tr.get("gap_to_car_ahead") is not None else ""))
        if len(stops) > 1:
            lines.append("Then: " + ", ".join(f"lap {s['pit_lap']} for {_CMP.get(s['compound'], s['compound'])}" for s in stops[1:]))
    if meta.get("circuit"):
        lines.append(html.escape(f"{meta.get('circuit', '')} {meta.get('year', '')}, sent at lap {now} of {meta.get('total')}"))
    if sec.get("why"):
        lines += ["", "<b>Why</b>", _clean(sec["why"])]
    if sec.get("risk"):
        lines += ["", "<b>Watch out</b>", _clean(sec["risk"])]
    src = list(dict.fromkeys(_cite_name(m) for m in _CITE.findall(brief)))
    if src:
        lines += ["", "<i>Sources: " + html.escape(", ".join(src)) + "</i>"]
    if meta.get("approved_by"):
        lines.append(f"<i>Approved by the head of strategy ({html.escape(meta['approved_by'])})</i>")
    return "\n".join(lines)


async def publish(run_id: str, brief: str, approval: str, chat_id: str | None = None, meta: dict | None = None) -> dict:
    guards.verify_approval(run_id, brief, approval)
    chat = chat_id or (config.TELEGRAM_CHAT_ALLOWLIST[0] if config.TELEGRAM_CHAT_ALLOWLIST else "")
    if chat not in config.TELEGRAM_CHAT_ALLOWLIST:
        raise guards.GuardrailViolation("recipient_allowlist", f"chat {chat!r} is not allowed")
    text, _ = guards.scrub_secrets(format_message(brief, meta))
    if not config.TELEGRAM_BOT_TOKEN:
        return {"published": False, "reason": "TELEGRAM_BOT_TOKEN not configured (dry run)", "text": text}
    url = guards.check_url(f"https://api.telegram.org/bot{config.TELEGRAM_BOT_TOKEN}/sendMessage", "publisher")
    async with httpx.AsyncClient(timeout=20) as c:
        r = await c.post(url, json={"chat_id": chat, "text": text[:3900], "parse_mode": "HTML",
                                       "link_preview_options": {"is_disabled": True}})
    ok = r.status_code == 200 and r.json().get("ok")
    return {"published": bool(ok), "status": r.status_code,
            "message_id": (r.json().get("result") or {}).get("message_id") if ok else None}
