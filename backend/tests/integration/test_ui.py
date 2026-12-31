import os
import re
import time
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect

BASE_URL = os.environ.get("PRELOOP_TEST_URL")
USERNAME = os.environ.get("PRELOOP_TEST_USERNAME")
PASSWORD = os.environ.get("PRELOOP_TEST_PASSWORD")

# Directory for screenshots on failure
SCREENSHOTS_DIR = Path(__file__).parent / "screenshots"


def _artifact_safe_name(value: str) -> str:
    """Normalize test IDs so screenshot artifacts have portable filenames."""
    return re.sub(r"[^A-Za-z0-9._-]+", "_", value).strip("._") or "ui-test"


pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
def capture_screenshot_on_failure(request, page: Page):
    """Capture a screenshot if the test fails."""
    yield
    # After test execution, check if it failed
    if hasattr(request.node, "rep_call") and request.node.rep_call.failed:
        SCREENSHOTS_DIR.mkdir(exist_ok=True)
        screenshot_name = _artifact_safe_name(request.node.nodeid)
        screenshot_path = SCREENSHOTS_DIR / f"{screenshot_name}.png"
        page.screenshot(path=str(screenshot_path), full_page=True)
        print(f"Screenshot saved to: {screenshot_path}")


@pytest.mark.skipif(
    not all([BASE_URL, USERNAME, PASSWORD]), reason="Missing test credentials"
)
def test_lit_app_successful_login(page: Page) -> None:
    """Sign in and verify the authenticated console landing page."""
    # Dismiss Classic's welcome card and start without a saved login.
    page.add_init_script(
        "window.localStorage.setItem('dashboard_welcome_dismissed', 'true');"
        "window.localStorage.removeItem('accessToken');"
        "window.localStorage.removeItem('refreshToken');"
    )

    # 1. Navigate directly to the login page to avoid any landing page routing issues
    # The features response decides which first step the login view renders.
    with page.expect_response(
        lambda r: (
            r.request.method == "GET" and r.url.split("?", 1)[0].endswith("/features")
        ),
        timeout=15000,
    ) as features_response:
        page.goto(f"{BASE_URL}/login", wait_until="domcontentloaded")
    sso_enabled = (
        features_response.value.json().get("features", {}).get("sso_login") is True
    )

    # 2. Wait for the page to load and locate the main app shell
    lit_app_shell = page.locator("lit-app")
    expect(lit_app_shell).to_be_visible(timeout=10000)

    # 3. Wait for the routed login form to hydrate inside the Lit app.
    # Custom element hosts can report as hidden even when their shadow DOM
    # content is interactive, so assert against visible form content instead.
    login_view = lit_app_shell.locator("login-view")
    login_heading = login_view.get_by_role("heading", name=re.compile(r"Sign in to"))
    login_form = login_view.locator("form")
    expect(login_heading).to_be_visible(timeout=15000)
    expect(login_form).to_be_visible(timeout=15000)

    # Only when an SSO connection is configured does the view ask for an
    # email first; password sign-in then sits behind "Use another sign-in
    # method". Otherwise the password form is shown directly.
    if sso_enabled:
        other_methods = login_view.locator("#other-sign-in-methods")
        expect(other_methods).to_be_visible(timeout=15000)
        other_methods.click()

    # 4. Fill in the login credentials and submit the form.
    # We locate the Shoelace (sl-*) input components by their name attribute
    username_input = login_view.locator('sl-input[name="username"]').locator("input")
    password_input = login_view.locator('sl-input[name="password"]').locator("input")
    submit_button = login_view.locator('sl-button[type="submit"]')

    # Wait for inputs to be ready
    expect(username_input).to_be_visible(timeout=5000)
    expect(password_input).to_be_visible(timeout=5000)

    username_input.fill(USERNAME)
    password_input.fill(PASSWORD)
    submit_button.click()

    # Home paints before the outcomes read can redirect a new account to Start.
    # Wait for that decision, never accepting the embedded dashboard on Home
    # as Classic's routed Overview.
    expect(page).to_have_url(re.compile(r"/console(?:$|[/?#])"), timeout=15000)
    shell = lit_app_shell.locator("console-shell")
    # Some Playwright versions use eval inside wait_for_function on retries,
    # which the console CSP blocks. Poll the same predicate from Python.
    settled_view = """() => {
        if (!localStorage.getItem('accessToken')) return false;
        const shell = document.querySelector('lit-app')?.shadowRoot
            ?.querySelector('console-shell');
        if (shell?.querySelector('dashboard-view')) return 'classic';
        if (shell?.querySelector('start-view')) return 'start';
        const home = shell?.querySelector('briefing-view');
        return ['briefing', 'member'].includes(home?.outcomes?.landing)
            && 'home';
    }"""
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        landing = page.evaluate(settled_view)
        if landing:
            break
        time.sleep(0.1)
    else:
        raise AssertionError("Expected an access token and a settled console view")

    if landing == "start":
        expect(page).to_have_url(re.compile(r"/console/start/?(?:[?#].*)?$"))
        view = shell.locator("start-view")
        expect(view.get_by_role("group", name="Outcomes")).to_be_visible(timeout=15000)
        heading = view.locator("h1")
        title = "What should Preloop do first?"
    elif landing == "home":
        view = shell.locator("briefing-view")
        expect(view.get_by_role("combobox", name="Range")).to_be_visible(timeout=15000)
        heading = view.locator("h1")
        title = "Home"
    else:
        heading = shell.locator("dashboard-view h1")
        title = "Overview"

    expect(heading).to_be_visible(timeout=15000)
    expect(heading).to_have_text(title)
