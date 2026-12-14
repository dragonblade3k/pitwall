"""Service entrypoint. PITWALL_ROLE picks which agent this process serves.

  strategist  web UI + orchestrator (calls the other two over A2A)
  telemetry   A2A telemetry analyst
  rules       A2A rules and knowledge analyst
  cutoff      budget listener: takes the public site offline when the monthly budget is spent
  all         local development: all three in one process tree on ports 8100-8102
"""
import multiprocessing
import os

import uvicorn

from .common import config


def _app_for(role: str):
    if role == "telemetry":
        from .agents.telemetry import app
        return app()
    if role == "rules":
        from .agents.rules import app
        return app()
    if role == "cutoff":
        from .ops.cutoff import app
        return app
    from .web.app import app
    return app


def serve(role: str, port: int):
    os.environ["PITWALL_ROLE"] = role
    uvicorn.run(_app_for(role), host="0.0.0.0", port=port, log_level="info", proxy_headers=True,
                forwarded_allow_ips="*")


def main():
    role = config.ROLE
    if role == "all":
        procs = [multiprocessing.Process(target=serve, args=(r, p))
                 for r, p in (("telemetry", 8101), ("rules", 8102))]
        for p in procs:
            p.start()
        serve("strategist", int(os.environ.get("PORT", "8100")))
    else:
        serve(role, int(os.environ.get("PORT", "8080")))


if __name__ == "__main__":
    main()
