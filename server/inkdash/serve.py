"""Starts inkdash on two ports in one process.

  PORT (8080)         everything: the web UI and the API. Reach it through your reverse
                      proxy (SWAG + Authelia), without mapping it to the LAN.
  DEVICE_PORT (8081)  only what the X4 uses (/api/device/*, token protected) and
                      /healthz. Map this one to the LAN so the X4 can talk plain HTTP to
                      the server directly, skipping TLS and the proxy. Set it to 0 to
                      turn it off.

Both ports share one app, so settings, caches and the X4's state are the same.
"""
from __future__ import annotations

import asyncio
import os

import uvicorn


async def main() -> None:
    port = int(os.environ.get("PORT", "8080"))
    device_port = int(os.environ.get("DEVICE_PORT", "8081") or 0)
    os.environ["INKDASH_DEVICE_PORT"] = str(device_port)
    from .app import app

    servers = [uvicorn.Server(uvicorn.Config(app, host="0.0.0.0", port=port, proxy_headers=True,
                                             forwarded_allow_ips="*", log_level="info"))]
    if device_port and device_port != port:
        # lifespan once (the first server starts the background work); no proxy headers here
        servers.append(uvicorn.Server(uvicorn.Config(app, host="0.0.0.0", port=device_port, lifespan="off",
                                                     proxy_headers=False, log_level="warning")))
    await asyncio.gather(*(s.serve() for s in servers))


if __name__ == "__main__":
    asyncio.run(main())
