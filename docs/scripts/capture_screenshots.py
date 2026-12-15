"""Capture the documentation and landing screenshots from a local stack.

Each image keeps the theme it was published in (dark for the console pages and
quickstart dialogs, light for settings and the sensitive-data panel), with a
framing per image (WIDE, NARROW, SETTINGS, PANEL). PNG, no annotations.
Run it against the local screenshot stack described in README.md, never
against staging or production. File names are stable: every capture
overwrites the file the docs or the landing page already reference.

    python docs/scripts/capture_screenshots.py            # everything
    python docs/scripts/capture_screenshots.py --only dashboard,cost_page

The flow captures create a "Contract Payment Processor" flow through the
console form and start one run that stops at the Support approval rule, so run
them once per fresh stack.
"""

import argparse
import asyncio
import io
import time
from pathlib import Path

import httpx
from PIL import Image
from playwright.async_api import Page, async_playwright

REPO = Path(__file__).resolve().parents[2]
DOCS_SHOTS = REPO / "docs" / "assets" / "screenshots"
LANDING_DARK = (
    REPO / "frontend" / "public" / "assets" / "screenshots" / "quickstart" / "dark"
)
# Framing matches the images these files replaced, so the console content
# keeps the same size relative to the image (a wider viewport shrinks it):
#   console pages (docs */dark/, landing dark/): 1600x950 CSS pixels
#   quickstart dialogs and flow pages (docs quickstart/*.png): 1400x900
# Pages render at device scale factor 2. Landing files keep the 2x pixels
# (3200x1900, as before); docs files are downscaled to 1x (1600x950 and
# 1400x900, as before).
WIDE = {"width": 1600, "height": 950}
NARROW = {"width": 1400, "height": 900}
# Settings pages (docs settings/*.png) are light theme at 1600x1100; the
# sensitive-data panel (docs sensitive-data/*.png) is light theme, 1200 wide.
SETTINGS = {"width": 1600, "height": 1100}
# Tall enough that the whole panel renders before the element screenshot.
PANEL = {"width": 1440, "height": 3200}
PANEL_WIDTH = 1200
VIEWPORT = dict(WIDE)
SCALE = 2
# Stills the landing page serves with -800/-1600 webp derivatives.
# audit_page needs an EE backend (compose.ee.yml): the audit timeline reads
# /api/v1/audit-logs, which the open-source backend does not serve.
LANDING_WEBP = {
    "agent_bubble",
    "audit_page",
    "cost_page",
    "dashboard",
    "rules_configured",
}

FLOW_NAME = "Contract Payment Processor"
# Name, description and prompt match docs/guide/quickstart-flows.md, Step 2.
FLOW_DESCRIPTION = "Process contract payments with approval for large amounts"
FLOW_PROMPT = """You are a payment processor. Process the payment with these details:

Recipient: {{trigger_event.payload.recipient}}
Amount: ${{trigger_event.payload.amount}}
Contract ID: {{trigger_event.payload.contract_id}}

Use the pay tool to send the payment. The tool is configured with
an approval workflow - small amounts are auto-approved, larger amounts
require human approval.

After payment completes, report the status. Do not retry if declined."""
# Step 3 values: above the $100 auto-allow rule, so the Support workflow approves.
TEST_VALUES = {
    "trigger_event.payload.recipient": "contractor@example.com",
    "trigger_event.payload.amount": "150",
    "trigger_event.payload.contract_id": "CONTRACT-2026-001",
}

DEEP_QUERY = """
const deepQuery = (root, selector) => {
  const direct = root.querySelector?.(selector);
  if (direct) return direct;
  for (const el of root.querySelectorAll?.('*') || []) {
    if (el.shadowRoot) {
      const found = deepQuery(el.shadowRoot, selector);
      if (found) return found;
    }
  }
  return null;
};
"""


def parse_args():
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument(
        "--base-url",
        default="http://127.0.0.1:18373",
        help="console URL of the local stack",
    )
    p.add_argument("--api-url", default="http://127.0.0.1:18300")
    p.add_argument("--gateway-url", default="http://127.0.0.1:18301")
    p.add_argument("--username", default="alex")
    p.add_argument("--password", default="local-test-pass-2026")
    p.add_argument("--only", default="", help="comma separated capture names")
    p.add_argument("--headed", action="store_true")
    return p.parse_args()


def save_png(src: bytes, *targets: Path) -> None:
    for target in targets:
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.is_relative_to(DOCS_SHOTS):
            img = Image.open(io.BytesIO(src))
            size = (VIEWPORT["width"], VIEWPORT["height"])
            img.resize(size, Image.LANCZOS).save(target, "PNG", optimize=True)
        else:
            target.write_bytes(src)
        print("saved", target.relative_to(REPO))


def write_webp(png: Path) -> None:
    img = Image.open(png).convert("RGB")
    for width in (800, 1600):
        height = round(img.height * width / img.width)
        out = png.with_name("%s-%d.webp" % (png.stem, width))
        img.resize((width, height), Image.LANCZOS).save(
            out, "WEBP", quality=82, method=6
        )
        print("saved", out.relative_to(REPO))


async def shoot(page: Page, name: str, *targets: Path) -> None:
    await page.mouse.move(0, VIEWPORT["height"] - 1)
    await page.wait_for_timeout(600)
    data = await page.screenshot(type="png", full_page=False)
    save_png(data, *targets)
    for t in targets:
        if t.parent == LANDING_DARK and t.stem in LANDING_WEBP:
            write_webp(t)


async def blur_focus(page: Page) -> None:
    """Drop focus moved to the page heading on navigation (no focus ring)."""
    await page.evaluate(
        "() => { let a = document.activeElement;"
        " while (a && a.shadowRoot && a.shadowRoot.activeElement)"
        " a = a.shadowRoot.activeElement; if (a && a.blur) a.blur(); }"
    )
    await page.wait_for_timeout(300)


async def use_theme(page: Page, args, theme: str) -> None:
    """Switch the console theme the way the Appearance setting stores it."""
    await page.emulate_media(color_scheme=theme)
    await page.evaluate("(t) => localStorage.setItem('theme', t)", theme)
    await page.goto(args.base_url + "/console")
    await page.wait_for_load_state("networkidle")


async def wait_view(page: Page, tag: str, timeout: int = 30_000) -> None:
    await page.wait_for_function(
        "(sel) => {"
        + DEEP_QUERY
        + "const v = deepQuery(document, sel); return v && !v.loading; }",
        arg=tag,
        timeout=timeout,
    )
    await page.wait_for_load_state("networkidle")
    await page.wait_for_timeout(1500)


async def login(page: Page, args) -> None:
    await page.goto(args.base_url + "/login")
    await page.locator('sl-input[name="username"] input').fill(args.username)
    await page.locator('sl-input[name="password"] input').fill(args.password)
    await page.locator('sl-button[type="submit"]').click()
    await page.wait_for_url("**/console**", timeout=60_000)
    await page.wait_for_load_state("networkidle")


async def dismiss_plan_nudges(page: Page, args) -> None:
    """Close the EE plan banner ("3 of 3 agents, See plans") as a user would.

    On an EE stack the seed account is on the free plan, which caps agents at
    three and shows a usage nudge at the cap. The docs describe the console,
    not the plan, so the capture dismisses it with its own close button; the
    dismissal is remembered for the rest of the run.
    """
    await page.goto(args.base_url + "/console")
    await page.wait_for_load_state("networkidle")
    await page.wait_for_timeout(1500)
    for _ in range(3):
        clicked = await page.evaluate(
            "() => {"
            + DEEP_QUERY
            + "const b = deepQuery(document, 'usage-nudge-banner');"
            " const btn = b && b.shadowRoot && b.shadowRoot.querySelector("
            "'button.dismiss'); if (btn) { btn.click(); return true; }"
            " return false; }"
        )
        if not clicked:
            break
        await page.wait_for_timeout(500)


def api_client(args) -> httpx.Client:
    r = httpx.post(
        args.api_url + "/api/v1/auth/token",
        data={"username": args.username, "password": args.password},
        timeout=30,
    )
    r.raise_for_status()
    return httpx.Client(
        base_url=args.api_url,
        timeout=60,
        headers={"Authorization": "Bearer " + r.json()["access_token"]},
    )


# Captures ---------------------------------------------------------------


async def cap_dashboard(page, args, api):
    await page.goto(args.base_url + "/console")
    await wait_view(page, "dashboard-view")
    # The seed account has done every setup step but "Invite a teammate";
    # hide the card with its own control, as a set-up account would.
    hide = page.get_by_role("button", name="Hide Next steps")
    if await hide.count():
        await hide.first.click()
        await page.wait_for_timeout(800)
    await shoot(
        page,
        "dashboard",
        DOCS_SHOTS / "quickstart/dark/dashboard.png",
        LANDING_DARK / "dashboard.png",
    )


async def cap_cost_page(page, args, api):
    await page.goto(args.base_url + "/console/cost")
    await wait_view(page, "cost-view")
    await blur_focus(page)
    await shoot(
        page,
        "cost_page",
        DOCS_SHOTS / "quickstart/dark/cost_page.png",
        LANDING_DARK / "cost_page.png",
    )


async def cap_audit_page(page, args, api):
    # Needs an EE backend: the timeline reads /api/v1/audit-logs (audit plugin).
    # Governed activity only: the capture's own sign-ins would otherwise top
    # the timeline.
    await page.goto(
        args.base_url
        + "/console/audit?event_type=tool_call&event_type=model_gateway_request"
    )
    await wait_view(page, "audit-view")
    await blur_focus(page)
    await shoot(page, "audit_page", LANDING_DARK / "audit_page.png")


async def cap_rules_configured(page, args, api):
    await page.goto(args.base_url + "/console/tools")
    await wait_view(page, "tools-view")
    pay = page.locator('tool-list-item:has-text("pay")').first
    await pay.wait_for(state="visible", timeout=20_000)
    if not await pay.evaluate("(el) => Boolean(el.expanded)"):
        await pay.locator(".tool-header").click()
        await page.wait_for_timeout(800)
    await pay.evaluate("(el) => el.scrollIntoView({block: 'nearest'})")
    await page.wait_for_timeout(800)
    await shoot(page, "rules_configured", LANDING_DARK / "rules_configured.png")


async def cap_agent_bubble(page, args, api):
    """Agents canvas with a live bubble from one real gateway call."""
    await page.goto(args.base_url + "/console/agents")
    await wait_view(page, "agents-view")
    await page.get_by_role("button", name="Canvas").click()
    await page.wait_for_function(
        "() => {"
        + DEEP_QUERY
        + "const r = deepQuery(document, 'agents-view')?.shadowRoot;"
        " return r && r.querySelector('.gateway-node') && r.querySelectorAll('.agent-node').length > 0; }",
        timeout=30_000,
    )
    await page.wait_for_timeout(2000)
    agents = api.get("/api/v1/agents").json().get("items") or []
    agent = next(a for a in agents if a["display_name"].startswith("Claude Code"))
    cred = api.post(
        "/api/v1/agents/%s/credentials" % agent["id"],
        json={"name": "screenshot bubble %d" % int(time.time())},
    ).json()
    token = (
        cred.get("token")
        or cred.get("secret")
        or cred.get("key")
        or (cred.get("credential") or {}).get("token")
    )
    httpx.post(
        args.gateway_url + "/openai/v1/chat/completions",
        timeout=60,
        headers={"Authorization": "Bearer " + token},
        json={
            "model": "openai/gpt-5.4",
            "messages": [
                {
                    "role": "user",
                    "content": "Refactor the billing module and add tests.",
                }
            ],
        },
    ).raise_for_status()
    await page.wait_for_function(
        "() => {"
        + DEEP_QUERY
        + "const r = deepQuery(document, 'agents-view')?.shadowRoot;"
        " return r && r.querySelector('[class*=bubble]'); }",
        timeout=20_000,
    )
    await page.wait_for_timeout(700)
    await shoot(page, "agent_bubble", LANDING_DARK / "agent_bubble.png")


async def cap_optimize_tab(page, args, api):
    sessions = api.get("/api/v1/runtime-sessions", params={"limit": 50}).json()
    items = (
        sessions
        if isinstance(sessions, list)
        else (sessions.get("items") or sessions.get("sessions") or [])
    )
    best = max(items, key=lambda s: float(s.get("estimated_cost") or 0))
    await page.goto(
        args.base_url
        + "/console/runtime-sessions?sessionId=%s&replay=optimize" % best["id"]
    )
    await page.wait_for_load_state("networkidle")
    gen = page.get_by_role("button", name="Generate suggestions")
    await gen.wait_for(state="visible", timeout=30_000)
    await gen.click()
    await page.get_by_text("Potential savings").wait_for(timeout=90_000)
    await page.wait_for_timeout(1000)
    await page.get_by_text("Optimization Suggestions").evaluate(
        "(el) => el.scrollIntoView({block: 'start'})"
    )
    await page.wait_for_timeout(800)
    await shoot(page, "optimize-tab", DOCS_SHOTS / "sessions/dark/optimize-tab.png")


async def open_blank_flow(page, args):
    await page.goto(args.base_url + "/console/flows/new")
    await page.get_by_text("Blank flow", exact=True).click()
    await page.locator('sl-input[label="Flow name"]').wait_for(timeout=20_000)
    await page.wait_for_timeout(1000)


async def cap_add_ai_model_dialog(page, args, api):
    await open_blank_flow(page, args)
    await page.locator('sl-button:has-text("Add AI")').first.click()
    dialog = page.locator("add-ai-model-modal sl-dialog[open]")
    await dialog.wait_for(timeout=20_000)
    await dialog.locator('sl-input[label="Name"] input').fill("GPT-5.4")
    await dialog.locator('sl-select[label="Provider"]').click()
    await (
        dialog.locator('sl-select[label="Provider"] sl-option')
        .filter(has_text="OpenAI")
        .first.click()
    )
    await page.wait_for_timeout(1500)
    models = dialog.locator('sl-select[label="Model Name / ID"]')
    if await models.count():
        await models.click()
        await dialog.locator(
            'sl-select[label="Model Name / ID"] sl-option[value="gpt-5.4"]'
        ).click()
    key = dialog.locator('sl-input[label="API key"] input')
    if await key.count():
        await key.first.fill("sk-local-stub-not-a-real-key")
    await page.wait_for_timeout(800)
    await shoot(
        page, "add-ai-model-dialog", DOCS_SHOTS / "quickstart/add-ai-model-dialog.png"
    )
    await page.keyboard.press("Escape")


async def cap_flow_create_form(page, args, api):
    await open_blank_flow(page, args)
    await page.locator('sl-input[label="Flow name"] input').fill(FLOW_NAME)
    await page.locator('sl-textarea[label="Description"] textarea').fill(
        FLOW_DESCRIPTION
    )
    runtime = page.locator('sl-select[label="Agent runtime"]')
    await runtime.click()
    await page.locator('sl-option:has-text("OpenCode")').first.click()
    model = page.locator('sl-select[label="AI model"]')
    await model.click()
    await (
        page.locator('sl-select[label="AI model"] sl-option')
        .filter(has_text="GPT-5.4")
        .first.click()
    )
    await page.locator('sl-textarea[label="Prompt template"] textarea').fill(
        FLOW_PROMPT
    )
    # Tools sit in a collapsed "Allowed MCP tools" section, and the list is
    # paged: open it and search for the one tool the flow needs.
    tools = page.locator('sl-details[summary^="Allowed MCP tools"]').first
    await tools.evaluate("(el) => el.show()")
    await page.wait_for_timeout(500)
    await page.locator('sl-input[label="Search allowed tools"] input').fill("pay")
    await page.wait_for_timeout(500)
    pay = (
        page.locator('sl-checkbox:has-text("pay")')
        .filter(has_text="Example MCP Server")
        .first
    )
    if not await pay.evaluate("(el) => el.checked"):
        await pay.click()
    await pay.evaluate("(el) => el.scrollIntoView({block: 'center'})")
    await page.wait_for_timeout(800)
    await shoot(
        page, "flow-create-form", DOCS_SHOTS / "quickstart/flow-create-form.png"
    )
    await page.locator('sl-button:has-text("Create flow")').last.click()
    await page.wait_for_url("**/console/flows/*-*", timeout=30_000)
    await page.wait_for_load_state("networkidle")


async def scroll_past_records(page: Page) -> None:
    """Scroll the execution page so the run's status banner tops the frame.

    The "Waiting for Support" banner and the run stream below it are what the
    quickstart shows; the Records (evidence pack) card and the page header
    would otherwise fill the docs frame. Falls back to scrolling past the
    Records card when no waiting banner is rendered.
    """
    top = await page.evaluate(
        """() => {
        const all = [];
        const walk = (root) => {
          for (const el of root.querySelectorAll?.('*') || []) {
            all.push(el);
            if (el.shadowRoot) walk(el.shadowRoot);
          }
        };
        walk(document);
        const banner = all.find((el) => {
          const text = el.textContent.trim();
          return el.children.length <= 2 && text.startsWith('Waiting for ')
            && text.includes('expires') && el.getBoundingClientRect().height > 0;
        });
        if (banner) return banner.getBoundingClientRect().top - 90;
        const title = all.find(
          (el) => el.children.length === 0 && el.textContent.trim() === 'Records'
        );
        if (!title) return 0;
        let card = title;
        while (card && card.getBoundingClientRect().height < 250) {
          card = card.parentElement || card.getRootNode().host;
        }
        return card ? card.getBoundingClientRect().bottom - 70 : 0;
      }"""
    )
    if top > 50:
        await page.mouse.move(VIEWPORT["width"] // 2, VIEWPORT["height"] // 2)
        await page.mouse.wheel(0, top)
        await page.wait_for_timeout(800)


async def cap_flow_run(page, args, api):
    flows = api.get("/api/v1/flows").json()
    flows = flows if isinstance(flows, list) else flows.get("items", [])
    flow = next(f for f in flows if f["name"] == FLOW_NAME)
    await page.goto(args.base_url + "/console/flows/" + flow["id"])
    await wait_view(page, "flow-view")
    await page.locator('sl-button:has-text("Run now") >> visible=true').first.click()
    dialog = page.locator('sl-dialog[label="Values for the trigger event"]')
    await dialog.locator("sl-input").first.wait_for(timeout=20_000)
    for label, value in TEST_VALUES.items():
        await dialog.locator('sl-input[label="%s"] input' % label).fill(value)
    await page.wait_for_timeout(800)
    await shoot(
        page, "flow-test-run-dialog", DOCS_SHOTS / "quickstart/flow-test-run-dialog.png"
    )
    await dialog.locator('sl-button:has-text("Run now")').click()
    await page.wait_for_url("**/console/flows/executions/*", timeout=30_000)
    await wait_view(page, "flow-execution-view")
    execution_id = page.url.rstrip("/").rsplit("/", 1)[-1]
    # Started: wait until the agent's container is running.
    for _ in range(60):
        status = (
            api.get("/api/v1/flows/executions/" + execution_id).json().get("status")
        )
        if status and status.upper() == "RUNNING":
            break
        await page.wait_for_timeout(2000)
    await page.wait_for_timeout(4000)
    await shoot(
        page,
        "flow-execution-started",
        DOCS_SHOTS / "quickstart/flow-execution-started.png",
    )
    for _ in range(90):
        status = (
            api.get("/api/v1/flows/executions/" + execution_id).json().get("status")
        )
        if status and status.upper() == "WAITING_FOR_HUMAN":
            break
        if status and status.upper() in (
            "FAILED",
            "SUCCEEDED",
            "COMPLETED",
            "CANCELLED",
        ):
            raise SystemExit("execution ended as %s before the approval gate" % status)
        await page.wait_for_timeout(2000)
    else:
        raise SystemExit("execution never reached the approval gate")
    await page.reload()
    await wait_view(page, "flow-execution-view")
    await page.wait_for_timeout(3000)
    await scroll_past_records(page)
    await shoot(
        page,
        "flow-execution-waiting-approval",
        DOCS_SHOTS / "quickstart/flow-execution-waiting-approval.png",
    )


# Settings (light theme). Needs seed_settings.py: users, teams and an invite.


async def open_settings(page, args, path: str, tag: str) -> None:
    await page.goto(args.base_url + "/console/settings/" + path)
    await wait_view(page, tag)
    await blur_focus(page)


async def team_action(page, team: str, item: str) -> None:
    await page.get_by_role("button", name="Actions for " + team).click()
    await page.wait_for_timeout(500)
    await page.locator("sl-menu-item:visible").filter(has_text=item).first.click()
    await page.locator("sl-dialog[open]").first.wait_for(timeout=20_000)
    await page.wait_for_load_state("networkidle")
    await page.wait_for_timeout(1200)


async def cap_settings(page, args, api):
    shots = DOCS_SHOTS / "settings"
    await open_settings(page, args, "users", "user-management-view")
    await shoot(page, "users-overview", shots / "users-overview.png")
    await open_settings(page, args, "teams", "team-management-view")
    await shoot(page, "teams-overview", shots / "teams-overview.png")
    await team_action(page, "Support", "Members")
    await shoot(page, "teams-members-modal", shots / "teams-members-modal.png")
    await page.keyboard.press("Escape")
    await open_settings(page, args, "teams", "team-management-view")
    await team_action(page, "Support", "Manage roles")
    await shoot(page, "teams-roles-modal", shots / "teams-roles-modal.png")
    await page.keyboard.press("Escape")
    await page.goto(args.base_url + "/console/settings/invitations")
    await page.wait_for_load_state("networkidle")
    await page.wait_for_timeout(1500)
    await page.get_by_role("button", name="Invite people", exact=True).click()
    dialog = page.locator("preloop-invite-dialog sl-dialog[open]")
    await dialog.wait_for(timeout=20_000)
    await dialog.locator("textarea").first.fill("erin@example.com")
    await dialog.locator("sl-checkbox").filter(has_text="Member (Executor)").click()
    teams = dialog.locator('sl-select[placeholder^="Select teams"]').first
    await teams.click()
    await teams.get_by_role("option", name="Support", exact=True).click()
    await teams.locator("sl-tag").filter(has_text="Support").wait_for()
    # Close the open list without closing the dialog (Escape would close both).
    await dialog.get_by_text("Email addresses").first.click()
    await page.wait_for_timeout(600)
    await shoot(page, "invitations-send-modal", shots / "invitations-send-modal.png")


# Sensitive data (light theme). The panel on Policies > Sensitive data is
# loaded with the docs example policy and the example tool and server names,
# without saving; the image is the panel itself, 1200 pixels wide.
# The form only reflects rules it wrote itself, so the example's data types
# and actions are then set with the panel's own controls, as the guide's
# "Sensitive data" steps do. Action order in the panel: notify, redact, deny.
ACTIONS = {"notify": 0, "redact": 1, "deny": 2}
SENSITIVE = {
    "payments": (
        "submit_payment",
        "payments-example",
        [("credit_card", "deny"), ("iban", "redact")],
    ),
    "patient-records": (
        "read_patient_record",
        "records-example",
        [
            ("date_of_birth", "redact"),
            ("medical_record_number", "redact"),
            ("national_id", "deny"),
        ],
    ),
}


async def cap_sensitive_data(page, args, api):
    examples = REPO / "docs" / "guide" / "examples" / "sensitive-data"
    for name, (tool, server, types) in SENSITIVE.items():
        await page.goto(args.base_url + "/console/policies?tab=sensitive-data")
        await wait_view(page, "policies-view")
        await page.wait_for_function(
            "() => {" + DEEP_QUERY + "return deepQuery(document,"
            " 'sensitive-data-panel'); }",
            timeout=30_000,
        )
        await page.evaluate(
            "([yaml, tool, server]) => {"
            + DEEP_QUERY
            + "const p = deepQuery(document, 'sensitive-data-panel');"
            " p.tools = [...new Set([...(p.tools || []), tool])];"
            " p.servers = [...new Set([...(p.servers || []), server])];"
            " p.policyYaml = yaml; }",
            [(examples / (name + ".yaml")).read_text(), tool, server],
        )
        await page.wait_for_timeout(1500)
        panel = page.locator("sensitive-data-panel").first
        for type_id, action in types:
            row = panel.locator('.type-row[data-type="%s"]' % type_id)
            box = row.locator('input[type="checkbox"]')
            if not await box.is_checked():
                await box.check()
            await (
                row.locator('fieldset input[type="radio"]').nth(ACTIONS[action]).check()
            )
        await page.wait_for_timeout(800)
        await blur_focus(page)
        # Stop above "Generated YAML": the guide prints the example policy
        # right above the image, and the panel's own YAML repeats the
        # hand-written rules next to the console-* ones it adds.
        box = await panel.bounding_box()
        yaml = panel.locator("section:has(#sd-yaml)").first
        top = (await yaml.bounding_box())["y"] if await yaml.count() else None
        bottom = top - 8 if top else box["y"] + box["height"]
        data = await page.screenshot(
            type="png",
            full_page=True,
            clip={
                "x": box["x"],
                "y": box["y"],
                "width": box["width"],
                "height": bottom - box["y"],
            },
        )
        img = Image.open(io.BytesIO(data)).convert("RGB")
        height = round(img.height * PANEL_WIDTH / img.width)
        target = DOCS_SHOTS / "sensitive-data" / (name + ".png")
        # A 256-colour palette keeps the flat light UI sharp at a fraction
        # of the bytes of a truecolour PNG.
        img.resize((PANEL_WIDTH, height), Image.LANCZOS).quantize(
            256, method=Image.Quantize.MEDIANCUT
        ).save(target, "PNG", optimize=True)
        print("saved", target.relative_to(REPO))


FRAMINGS = {"settings": SETTINGS, "panel": PANEL, "narrow": NARROW}


# Order matters: the flow captures create state the earlier ones should not show.
CAPTURES = [
    ("dashboard", cap_dashboard),
    ("cost_page", cap_cost_page),
    ("rules_configured", cap_rules_configured),
    ("audit_page", cap_audit_page),
    ("agent_bubble", cap_agent_bubble),
    ("optimize-tab", cap_optimize_tab),
    ("light-settings", None),
    ("settings", cap_settings),
    ("light-panel", None),
    ("sensitive-data", cap_sensitive_data),
    ("dark-narrow", None),
    ("add-ai-model-dialog", cap_add_ai_model_dialog),
    ("flow-create-form", cap_flow_create_form),
    ("flow-run", cap_flow_run),
]


async def main():
    args = parse_args()
    only = {n.strip() for n in args.only.split(",") if n.strip()}
    api = api_client(args)
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=not args.headed)
        # UTC: the API returns naive UTC timestamps, which the console reads
        # as local time; in UTC the relative times ("2m ago") come out right.
        context = await browser.new_context(
            viewport=VIEWPORT,
            device_scale_factor=SCALE,
            color_scheme="dark",
            timezone_id="UTC",
        )
        await context.add_init_script(
            "try { if (!localStorage.getItem('theme')) localStorage.setItem('theme', 'dark');"
            " localStorage.setItem('dashboard_welcome_dismissed', 'true'); } catch (e) {}"
        )
        page = await context.new_page()
        await login(page, args)
        await dismiss_plan_nudges(page, args)
        for name, fn in CAPTURES:
            if fn is None:  # switch framing and theme for the captures below
                theme, framing = name.split("-", 1)
                VIEWPORT.clear()
                VIEWPORT.update(FRAMINGS[framing])
                await page.set_viewport_size(VIEWPORT)
                await use_theme(page, args, theme)
                continue
            if only and name not in only:
                continue
            print("capturing", name)
            await fn(page, args, api)
        await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
