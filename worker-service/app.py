"""PRIME ZENITH Worker v2.4.0 (FastAPI).

Environment variables (set on the WORKER service in Render):
  WORKER_KEY        shared secret; must equal WORKER_KEY on the panel
  PTERO_URL         e.g. https://panel.yourdomain.com  (no trailing slash)
  PTERO_CLIENT_KEY  Pterodactyl CLIENT API key (starts with ptlc_)
"""
from typing import Optional

from fastapi import FastAPI, Header
from fastapi.responses import JSONResponse
from pydantic import BaseModel

import core

app = FastAPI(title="PRIME ZENITH Worker", version=core.VERSION)


def _reply(result):
    code, body = result
    return JSONResponse(body, status_code=code)


def _guarded(key, func, *args):
    denied = core.check_key(key)
    if denied:
        return _reply(denied)
    return _reply(func(*args))


class PowerBody(BaseModel):
    signal: str


class CommandBody(BaseModel):
    command: str


@app.get("/health")
def health():
    return {"service": "PRIME ZENITH Worker", "health": "ok",
            "version": core.VERSION, "time": core.now_iso()}


@app.get("/worker/status")
@app.get("/api/worker/status")  # old path kept for compatibility
def worker_status(x_worker_key: Optional[str] = Header(default=None),
                  x_worker_secret: Optional[str] = Header(default=None)):
    return _guarded(x_worker_key or x_worker_secret, core.status)


@app.get("/worker/servers")
def worker_servers(x_worker_key: Optional[str] = Header(default=None)):
    return _guarded(x_worker_key, core.servers)


@app.get("/worker/servers/{identifier}/status")
def worker_server_status(identifier: str,
                         x_worker_key: Optional[str] = Header(default=None)):
    return _guarded(x_worker_key, core.server_status, identifier)


@app.post("/worker/servers/{identifier}/power")
def worker_server_power(identifier: str, body: PowerBody,
                        x_worker_key: Optional[str] = Header(default=None)):
    return _guarded(x_worker_key, core.server_power, identifier, body.signal)


@app.post("/worker/servers/{identifier}/command")
def worker_server_command(identifier: str, body: CommandBody,
                          x_worker_key: Optional[str] = Header(default=None)):
    return _guarded(x_worker_key, core.server_command, identifier, body.command)
