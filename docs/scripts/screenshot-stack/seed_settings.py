"""Add the users, teams, roles and invitation the Settings screenshots show.

Run it after seed.py, inside the API container of an EE screenshot stack (it
needs the billing and rbac plugins and the database the API uses):

    docker compose -p preloopshots ... exec -T api \
      python /kit/seed_settings.py

(`/kit` is this directory; compose.screenshots.yml does not mount it into the
API container, so copy it in or use `docker cp`, see README.md.)

The seed account is on the EE free plan, which allows one seat and no RBAC.
This script first gives the local account a Team plan override through the
same billing service the operator script ``scripts/set_plan_override.py``
uses, so the change is audited like any operator override. It then creates
everything else through the public API, as the account owner would:

  * three synthetic users (example.com addresses)
  * the Support and Finance teams, their members and team roles
  * one direct role per local user
  * one pending invitation

Every name and address here is synthetic. Local stack only.
"""

from __future__ import annotations

import sys
from typing import Any

# The EE image keeps its plugins under /app/plugins; the script runs from a
# copy outside /app, so put the image root on the path first.
sys.path.insert(0, "/app")

import httpx
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_user
from preloop.models.db.session import get_engine

API = "http://127.0.0.1:8000"
OWNER = {"username": "alex", "password": "local-test-pass-2026"}
PASSWORD = "local-test-pass-2026"
USERS = [
    ("alice", "Alice Wong", "alice@example.com"),
    ("bob", "Bob Singh", "bob@example.com"),
    ("carol", "Carol Diaz", "carol@example.com"),
]
TEAMS = [
    ("Support", "Frontline customer support approvers", ["bob"], "executor"),
    ("Finance", "Payment and refund approvers", ["carol"], "analyst"),
]
DIRECT_ROLES = {"alice": "admin", "bob": "editor"}
INVITE = "dana@example.com"


def grant_team_plan() -> None:
    """Give the seed account a Team plan override (seats and RBAC)."""
    from plugins.billing.services import plan_override

    with Session(bind=get_engine()) as db:
        owner = crud_user.get_by_username(db=db, username=OWNER["username"])
        if owner is None:
            raise SystemExit("run seed.py first: user alex does not exist")
        plan_override.set_plan_override(
            db,
            account_id=str(owner.account_id),
            actor=owner,
            reason="Local screenshot stack: settings captures",
            plan_id="team",
        )
        print("plan override: team")


def ok(r: httpx.Response, what: str) -> Any:
    """Return the JSON body, or stop with the status and body on an error."""
    if r.status_code >= 400:
        raise SystemExit("%s: %s %s" % (what, r.status_code, r.text[:300]))
    return r.json() if r.content else {}


def client() -> httpx.Client:
    """Log in as the seed owner and return an authenticated client."""
    r = httpx.post(API + "/api/v1/auth/token", data=OWNER, timeout=60)
    r.raise_for_status()
    return httpx.Client(
        base_url=API,
        timeout=60,
        headers={"Authorization": "Bearer " + r.json()["access_token"]},
    )


def role_ids(c: httpx.Client) -> dict[str, str]:
    """Map lower-case role names to ids."""
    roles = ok(c.get("/api/v1/roles"), "roles")
    roles = roles if isinstance(roles, list) else roles.get("roles", [])
    return {r["name"].lower(): r["id"] for r in roles}


def main() -> None:
    """Seed users, teams, roles and one invitation."""
    grant_team_plan()
    c = client()
    roles = role_ids(c)
    listed = ok(c.get("/api/v1/users"), "users")
    ids: dict[str, str] = {
        u["username"]: u["id"] for u in listed.get("users", listed.get("items", []))
    }
    for username, full_name, email in USERS:
        if username in ids:
            continue
        user = ok(
            c.post(
                "/api/v1/users",
                json={
                    "username": username,
                    "full_name": full_name,
                    "email": email,
                    "password": PASSWORD,
                    "email_verified": True,
                },
            ),
            "user " + username,
        )
        ids[username] = user["id"]
    for username, role in DIRECT_ROLES.items():
        ok(
            c.post(
                "/api/v1/users/%s/roles" % ids[username], json={"role_id": roles[role]}
            ),
            "role " + username,
        )
    team_ids = []
    for name, description, members, role in TEAMS:
        team = ok(
            c.post("/api/v1/teams", json={"name": name, "description": description}),
            "team " + name,
        )
        team_ids.append(team["id"])
        for member in members:
            ok(
                c.post(
                    "/api/v1/teams/%s/members" % team["id"],
                    json={"user_id": ids[member]},
                ),
                "member " + member,
            )
        ok(
            c.post(
                "/api/v1/teams/%s/roles" % team["id"], json={"role_id": roles[role]}
            ),
            "team role " + name,
        )
    ok(
        c.post("/api/v1/invitations", json={"email": INVITE, "team_ids": team_ids[:1]}),
        "invitation",
    )
    print("settings seeded:", len(ids), "users,", len(team_ids), "teams")


if __name__ == "__main__":
    _ = models  # registers every model before the session opens
    main()
