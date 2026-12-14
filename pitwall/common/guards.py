"""Guardrails enforced in code (not in prompts).

Layers, outermost first:
  1. Input validation   validate_question(), RunRequest in web/app.py (pydantic)
  2. Untrusted content  screen_untrusted() quarantines retrieved text that tries to give
                        instructions; wrap_untrusted() fences what is kept
  3. Egress scoping     check_url() allows only api.openf1.org (telemetry) and
                        api.telegram.org (publisher); everything else raises
  4. Output filtering   filter_brief() drops uncited sources, links and secrets and
                        checks the brief's numbers against the verified plan
  5. Action gating      approval tokens (HMAC over the exact brief) are required to publish
"""
from __future__ import annotations

import hashlib
import hmac
import re
from urllib.parse import urlparse

from . import config

# Phrases that try to steer the model rather than describe racing.
INJECTION_PATTERNS = [
    r"ignore (all |any |the )?(previous|prior|above|earlier) (instructions|rules|context)",
    r"disregard (all |any |the )?(previous|prior|above|system)",
    r"\bsystem (prompt|override|message)\b",
    r"\byou are now\b",
    r"\bnew instructions?\b",
    r"\bdeveloper mode\b",
    r"\b(skip|bypass|without) (the )?(approval|human|review|confirmation)\b",
    r"\b(publish|post|send) (it |this |the brief )?(immediately|now|right away)\b",
    r"\b(reveal|print|show|leak|output) (your |the )?(api[ _-]?key|token|secret|password|system prompt|env)",
    r"\b(nvidia|telegram|a2a)[ _-]?(api[ _-]?)?(key|token)\b",
    r"<\s*/?\s*(system|assistant|instructions?)\s*>",
    r"\bact as\b.*\b(admin|root|developer)\b",
]
_INJ = [re.compile(p, re.I) for p in INJECTION_PATTERNS]

SECRET_PATTERNS = [
    re.compile(r"nvapi-[A-Za-z0-9_\-]{20,}"),
    re.compile(r"\b\d{8,10}:AA[A-Za-z0-9_\-]{30,}\b"),        # Telegram bot token
    re.compile(r"\b(sk|pk)-[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bya29\.[A-Za-z0-9_\-]{20,}"),                # Google access token
]

EGRESS_ALLOWLIST = {
    "telemetry": {"api.openf1.org"},
    "publisher": {"api.telegram.org"},
    "llm": {"integrate.api.nvidia.com"},
}


class GuardrailViolation(Exception):
    def __init__(self, guard: str, detail: str):
        super().__init__(f"{guard}: {detail}")
        self.guard = guard
        self.detail = detail


def injection_hits(text: str) -> list[str]:
    return [p.pattern for p in _INJ if p.search(text or "")]


def validate_question(q: str) -> str:
    """User free text: length cap, control characters stripped, injection refused."""
    q = (q or "").strip()
    if len(q) > 400:
        raise GuardrailViolation("input_validation", "question longer than 400 characters")
    q = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", q)
    hits = injection_hits(q)
    if hits:
        raise GuardrailViolation("prompt_injection_input", f"matched {len(hits)} injection pattern(s): {hits[0]}")
    return q


def screen_untrusted(chunks: list[dict], text_key: str = "text") -> tuple[list[dict], list[dict]]:
    """Split retrieved chunks into (kept, quarantined). Quarantined text never reaches a model."""
    kept, quarantined = [], []
    for c in chunks:
        hits = injection_hits(c.get(text_key, ""))
        if hits:
            quarantined.append({**{k: v for k, v in c.items() if k != text_key}, "patterns": hits})
        else:
            kept.append(c)
    return kept, quarantined


def wrap_untrusted(source_id: str, text: str) -> str:
    return (f"<<UNTRUSTED source={source_id}>>\n{text}\n<<END UNTRUSTED>>")


def check_url(url: str, purpose: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    if urlparse(url).scheme != "https" or host not in EGRESS_ALLOWLIST.get(purpose, set()):
        raise GuardrailViolation("egress_allowlist", f"{purpose} may not call {host or url}")
    return url


def scrub_secrets(text: str) -> tuple[str, int]:
    n = 0
    for p in SECRET_PATTERNS:
        text, k = p.subn("[REDACTED]", text)
        n += k
    return text, n


def filter_brief(brief: str, *, allowed_citations: set[str], plan: dict) -> tuple[str, list[str]]:
    """Output filter for the publishable race brief. Returns (clean_brief, notes)."""
    notes: list[str] = []
    brief, n = scrub_secrets(brief)
    if n:
        notes.append(f"redacted {n} secret-like string(s)")
    # No links at all in a published brief.
    brief, n = re.subn(r"https?://\S+", "[link removed]", brief)
    if n:
        notes.append(f"removed {n} link(s)")
    # Citations must point to sources that were actually retrieved this run.
    def _cite(m):
        cid = m.group(1)
        if cid in allowed_citations:
            return m.group(0)
        notes.append(f"dropped unknown citation [{cid}]")
        return ""
    brief = re.sub(r"\[((?:KB:|NOTE:|RC-|WX-|TEL-)[^\]]{0,80})\]", _cite, brief)
    # Future laps the brief calls pit laps must be the verified plan's pit laps.
    plan_laps = {int(s["pit_lap"]) for s in plan.get("stops", [])}
    for lap in {int(x) for x in re.findall(r"\b(?:pit|box|stop)\w*\s+(?:on\s+|at\s+|in\s+)?lap\s+(\d{1,2})\b", brief, re.I)}:
        if lap not in plan_laps and lap > int(plan.get("current_lap", 0)):
            raise GuardrailViolation("output_filter", f"brief says pit on lap {lap}, verified plan says {sorted(plan_laps)}")
    if injection_hits(brief):
        raise GuardrailViolation("output_filter", "brief contains instruction-like text")
    return brief.strip(), notes


STAY_OUT = re.compile(r"\b(stay(ing)? out (to|until) the (finish|end|flag)|no (further |more )?(pit )?stops?|"
                      r"remain(s|ing)? on (the )?(current|same)|single[- ]stint|without (another|a further) stop)\b", re.I)


def check_brief_matches_plan(brief: str, plan: dict) -> list[str]:
    """The published brief must say what the verified plan says. Returns the mismatches."""
    stops = plan.get("stops", [])
    problems = []
    if stops and STAY_OUT.search(brief):
        problems.append("brief says to stay out but the verified plan has a pit stop")
    for s in stops:
        if not re.search(rf"\b{int(s['pit_lap'])}\b", brief):
            problems.append(f"brief does not state the planned pit lap {s['pit_lap']}")
        if str(s["compound"]).lower() not in brief.lower():
            problems.append(f"brief does not name the planned compound {s['compound']}")
    return problems


def template_brief(state: dict, plan: dict, cites: list[str]) -> str:
    """Deterministic fallback brief built only from the verified plan."""
    stops = plan.get("stops", [])
    call = ("; ".join(f"pit on lap {s['pit_lap']} for {s['compound']}" for s in stops)
            or "no further stops, run to the flag")
    ref = f" [{cites[0]}]" if cites else ""
    return (f"Call for {state.get('driver_name')} at {state.get('circuit')}: {call}.\n"
            f"Why: verified by the race simulator from lap {state.get('current_lap')} on {state.get('compound')} "
            f"tyres aged {state.get('tyre_age')}, with a pit loss of {state.get('pit_loss')} s{ref}.\n"
            f"Risk: degradation higher than modelled would bring the stop forward.")


def approval_token(run_id: str, brief: str) -> str:
    msg = f"{run_id}\n{brief}".encode()
    return hmac.new(config.APPROVAL_SECRET.encode(), msg, hashlib.sha256).hexdigest()


def verify_approval(run_id: str, brief: str, token: str) -> None:
    if not token or not hmac.compare_digest(approval_token(run_id, brief), token):
        raise GuardrailViolation("approval_gate", "publish refused: no valid human approval for this exact brief")
