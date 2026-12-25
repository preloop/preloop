"""Local Vite + authenticated FastAPI + PostgreSQL subscription journey."""

import os
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient
from playwright.sync_api import Route, expect, sync_playwright

from preloop.models import models

PORT = os.environ.get("PRELOOP_TEST_VITE_PORT")


@pytest.mark.integration
@pytest.mark.skipif(
    not PORT, reason="Requires a local Vite server on PRELOOP_TEST_VITE_PORT"
)
def test_subscription_cards(client: TestClient, test_user: models.User) -> None:
    """protects=stored edits / fails_when=reload loses assignment / no_claim=SSO."""
    assert PORT
    base = f"http://127.0.0.1:{int(PORT)}"
    name = test_user.full_name or test_user.username

    def serve(route: Route) -> None:
        """Route only the local test view and same-account HTTP calls."""
        request = route.request
        url = urlsplit(request.url)
        if not request.url.startswith(base + "/"):
            route.abort()
        elif request.is_navigation_request():
            route.fulfill(
                content_type="text/html",
                body="""<!doctype html>
                <link rel="stylesheet" href="/node_modules/@shoelace-style/shoelace/dist/themes/light.css">
                <script type="module">
                import { setNewConsoleForTest } from '/src/utils/console-preferences.ts';
                import { setConsoleSession } from '/src/console-session.ts';
                import { ConsoleReadCache } from '/src/console-read-cache.ts';
                import '/src/views/authed/settings/subscriptions-view.ts';
                localStorage.setItem('accessToken','synthetic');
                setNewConsoleForTest(true);
                setConsoleSession({enabled:true, permissions:['view_cost','manage_budgets'],
                 cache:new ConsoleReadCache({person:'reader',effectivePerson:'reader',
                 account:'local',scope:'own',accessRevision:'one'})});
                document.body.append(document.createElement('subscriptions-view'));
                </script><body></body>""",
            )
        elif url.path.endswith("/auth/users/me"):
            route.fulfill(json={"permissions": ["manage_budgets", "view_cost"]})
        elif url.path.startswith("/api/v1/account/subscriptions"):
            result = client.request(
                request.method,
                request.url.removeprefix(base),
                content=request.post_data_buffer,
                headers={"content-type": "application/json"},
            )
            route.fulfill(
                status=result.status_code,
                body=result.content,
                content_type="application/json",
            )
        else:
            route.continue_()

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        page.route("**/*", serve)
        page.goto(base + "/console/settings/account/subscriptions")
        editor = page.locator("subscription-edit-dialog")
        page.locator("[data-add]").click()
        editor.locator("[name=provider]").select_option("cursor")
        editor.locator("[name=plan]").select_option("custom")
        editor.locator("input[name=label]").fill("Example plan")
        editor.locator("[data-save]").click()
        card = page.locator("subscription-card")
        card.get_by_text("Set price", exact=True).click()
        editor.locator("[name=price]").fill("32.50")
        editor.locator("[data-save]").click()
        expect(card.locator(".price")).to_contain_text("$32.50")
        card.get_by_text("Assign person", exact=True).click()
        editor.locator("[name=member]").select_option(label=name)
        editor.locator("[data-save]").click()
        expect(card.locator("[data-seat]")).to_contain_text(name)
        page.reload()
        expect(card.locator("h2")).to_have_text("Example plan")
        expect(card.locator(".price")).to_contain_text("$32.50")
        expect(card.locator("[data-seat]")).to_contain_text(name)
        expect(card.locator("[data-seat]")).to_contain_text("Not available from Cursor")
        browser.close()
