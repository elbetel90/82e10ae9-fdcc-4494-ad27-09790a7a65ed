"""Runtime configuration for the counter harness.

The Factory gives every app two things it must never mix up: the app token used
to talk to this service, and the factory/registration secrets that belong to the
harness itself.  A process that can see a factory secret must stop before it
listens for anything.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Mapping, Optional

FACTORY_SECRETS = ("FACTORY_TOKEN", "REGISTRATION_SECRET")
LOOPBACKS = {"127.0.0.1", "localhost", "::1"}


class ConfigError(RuntimeError):
    """The environment cannot safely start this app."""


def factory_secret(environ: Optional[Mapping[str, str]] = None) -> Optional[str]:
    env = os.environ if environ is None else environ
    for name in FACTORY_SECRETS:
        if env.get(name):
            return name
    return None


def refuse_factory_secrets(environ: Optional[Mapping[str, str]] = None) -> None:
    """Raise ConfigError when a factory-only secret is visible to the app."""
    name = factory_secret(environ)
    if name:
        raise ConfigError(
            "%s must not be visible to the app; refusing to start" % name
        )


def _float(env: Mapping[str, str], name: str, default: float) -> float:
    value = env.get(name)
    if value is None or value == "":
        return default
    try:
        return float(value)
    except ValueError:
        raise ConfigError("%s must be a number" % name)


@dataclass(frozen=True)
class Config:
    app_token: str
    world_url: str
    bind: str = "127.0.0.1"
    port: int = 8080
    state_path: Optional[str] = None
    deadline_seconds: float = 60.0
    log_level: str = "INFO"


def load(environ: Optional[Mapping[str, str]] = None) -> Config:
    env = os.environ if environ is None else environ
    refuse_factory_secrets(env)

    bind = (env.get("BIND") or "127.0.0.1").strip()
    if bind not in LOOPBACKS:
        raise ConfigError("BIND must be loopback, not %r" % bind)
    if bind == "localhost":
        bind = "127.0.0.1"

    try:
        port = int(env.get("PORT") or 8080)
    except ValueError:
        raise ConfigError("PORT must be an integer")

    token = env.get("APP_TOKEN") or ""
    if not token:
        raise ConfigError("APP_TOKEN is required")

    deadline = 60.0
    for name in ("DELIVERY_DEADLINE_SECONDS", "DELIVERY_DEADLINE",
                 "DEADLINE_SECONDS"):
        if env.get(name) not in (None, ""):
            deadline = _float(env, name, deadline)
            break

    return Config(
        app_token=token,
        world_url=(env.get("WORLD_MCP_URL") or "").strip(),
        bind=bind,
        port=port,
        state_path=env.get("STATE_PATH") or None,
        deadline_seconds=deadline,
        log_level=(env.get("LOG_LEVEL") or "INFO").upper(),
    )


# Conventional aliases for callers that name these operations differently.
load_config = load
check_factory_secrets = refuse_factory_secrets
