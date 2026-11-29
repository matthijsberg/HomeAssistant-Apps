"""Map Home Assistant users to their ingress role and Hermes profile.

Usage: ingress-users.py <profile-name>...

Prints one line per active, human Home Assistant user:

    <user_id>\t<admin 0|1>\t<profile name or ->

A user owns a profile when their person entity (``person.<name>`` with that
``user_id``) or their username sanitizes to the profile name, the same rule
HA user sync uses to create profiles. Exits non-zero (printing nothing) when
Home Assistant cannot be asked, so the caller keeps its previous mapping.

Runs on the Hermes venv interpreter (needs aiohttp) with SUPERVISOR_TOKEN.
"""

from __future__ import annotations

import asyncio
import os
import re
import sys

import aiohttp

_WS_URL = "http://supervisor/core/websocket"
_STATES_URL = "http://supervisor/core/api/states"


def sanitize(name: str) -> str:
    """Mirror profile-init.sh sanitize_profile_name."""
    base = name.rsplit("/", 1)[-1]
    if base.startswith("."):
        base = base[1:]
    return re.sub(r"[^0-9A-Za-z_]+", "_", base).rstrip("_")


async def _fetch(token: str) -> tuple[list[dict], list[dict]]:
    timeout = aiohttp.ClientTimeout(total=15)
    headers = {"Authorization": f"Bearer {token}"}
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.get(_STATES_URL, headers=headers) as response:
            response.raise_for_status()
            states = await response.json()
        async with session.ws_connect(_WS_URL) as ws:
            await ws.receive_json()
            await ws.send_json({"type": "auth", "access_token": token})
            if (await ws.receive_json()).get("type") != "auth_ok":
                raise RuntimeError("Home Assistant rejected the Supervisor token")
            await ws.send_json({"id": 1, "type": "config/auth/list"})
            reply = await ws.receive_json()
            if not reply.get("success"):
                raise RuntimeError(f"config/auth/list failed: {reply.get('error')}")
            users = reply["result"]
    return states, users


def build(states: list[dict], users: list[dict], profiles: list[str]) -> list[tuple[str, bool, str]]:
    person_of = {
        state["attributes"]["user_id"]: state["entity_id"].split(".", 1)[1]
        for state in states
        if state.get("entity_id", "").startswith("person.")
        and (state.get("attributes") or {}).get("user_id")
    }
    wanted = set(profiles)
    rows = []
    for user in users:
        if user.get("system_generated") or not user.get("is_active", True):
            continue
        admin = "system-admin" in (user.get("group_ids") or [])
        profile = "-"
        for candidate in (person_of.get(user["id"]), user.get("username")):
            if candidate and sanitize(candidate) in wanted:
                profile = sanitize(candidate)
                break
        rows.append((user["id"], admin, profile))
    return rows


def main() -> int:
    token = os.environ.get("SUPERVISOR_TOKEN", "")
    if not token:
        print("ingress-users: SUPERVISOR_TOKEN not set", file=sys.stderr)
        return 1
    try:
        states, users = asyncio.run(_fetch(token))
    except Exception as error:  # report and let run.sh keep its last mapping
        print(f"ingress-users: {error}", file=sys.stderr)
        return 1
    for user_id, admin, profile in build(states, users, sys.argv[1:]):
        if re.fullmatch(r"[0-9a-f]{32}", user_id):
            print(f"{user_id}\t{int(admin)}\t{profile}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
