from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from dotenv import load_dotenv
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright


def str_to_bool(value: str | bool | None, *, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    normalized = value.strip().lower()
    if normalized in {"1", "true", "t", "y", "yes"}:
        return True
    if normalized in {"0", "false", "f", "n", "no"}:
        return False
    raise argparse.ArgumentTypeError(f"Cannot interpret '{value}' as boolean")


def positive_int(value: str) -> int:
    parsed = int(value)
    if parsed <= 0:
        raise argparse.ArgumentTypeError("Value must be > 0")
    return parsed


def parse_args() -> argparse.Namespace:
    load_dotenv()

    parser = argparse.ArgumentParser(
        description="Automate login to an Odoo instance using Playwright (Chromium)."
    )
    default_login_url = os.environ.get("ODOO_LOGIN_URL", "https://dsi-2021.odoo.com/id/web/login")
    default_home_url = os.environ.get("ODOO_HOME_URL", "https://dsi-2021.odoo.com/web")
    default_storage_state = os.environ.get("PLAYWRIGHT_STORAGE_STATE", ".playwright/odoo_state.json")

    parser.add_argument(
        "--url",
        default=default_login_url,
        help="Login page URL. Defaults to ODOO_LOGIN_URL or the PT DSI portal.",
    )
    parser.add_argument(
        "--email",
        default=os.environ.get("ODOO_USERNAME"),
        help="Email/username used in the login form (or ODOO_USERNAME env var).",
    )
    parser.add_argument(
        "--password",
        default=os.environ.get("ODOO_PASSWORD"),
        help="Password for the login form (or ODOO_PASSWORD env var).",
    )
    parser.add_argument(
        "--headless",
        type=lambda value: str_to_bool(value, default=True),
        default=str_to_bool(os.environ.get("PLAYWRIGHT_HEADLESS"), default=True),
        help="Run browser in headless mode (default true).",
    )
    parser.add_argument(
        "--slowmo",
        type=int,
        default=int(os.environ.get("PLAYWRIGHT_SLOWMO_MS") or 0),
        help="Delay in ms between Playwright actions (useful for debugging).",
    )
    parser.add_argument(
        "--timeout",
        type=positive_int,
        default=int(os.environ.get("PLAYWRIGHT_TIMEOUT_MS") or 15000),
        help="Max wait time in ms for each blocking operation (default 15000).",
    )
    parser.add_argument(
        "--post-login-url",
        default=default_home_url,
        help="URL opened after login to validate the session (ODOO_HOME_URL).",
    )
    parser.add_argument(
        "--verify-selector",
        default=os.environ.get("ODOO_VERIFY_SELECTOR", "nav.o_main_navbar"),
        help="CSS selector that must exist to treat the session as logged-in.",
    )
    parser.add_argument(
        "--storage-state",
        type=lambda value: Path(value).expanduser(),
        default=Path(default_storage_state).expanduser() if default_storage_state else None,
        help="Path to the Playwright storage-state JSON for persisting cookies.",
    )
    parser.add_argument(
        "--force-login",
        type=lambda value: str_to_bool(value, default=False),
        default=str_to_bool(os.environ.get("PLAYWRIGHT_FORCE_LOGIN"), default=False),
        help="Ignore existing storage-state and always submit the login form.",
    )
    parser.add_argument(
        "--screenshot",
        type=Path,
        default=None,
        help="Optional path to store a screenshot after login completes.",
    )
    args = parser.parse_args()

    if (
        (not args.email or not args.password)
        and (not args.storage_state or not args.storage_state.exists())
    ):
        parser.error(
            "Email/password are required unless you already have a storage-state file. "
            "Provide credentials for the first run so the script can save cookies."
        )
    return args


def create_context(browser, storage_state: Path | None = None):
    context_kwargs = {"locale": "id-ID"}
    if storage_state and storage_state.exists():
        context_kwargs["storage_state"] = str(storage_state)
    return browser.new_context(**context_kwargs)


def is_session_active(page, *, post_login_url: str, verify_selector: str, timeout: int) -> bool:
    try:
        page.goto(post_login_url, wait_until="domcontentloaded", timeout=timeout)
        page.wait_for_selector(verify_selector, timeout=timeout)
        return True
    except PlaywrightTimeoutError:
        return False


def submit_login_form(page, *, url: str, email: str, password: str, verify_selector: str, timeout: int) -> None:
    print(f"[DEBUG] Going to login URL: {url}")
    page.goto(url, wait_until="domcontentloaded", timeout=timeout)
    print("[DEBUG] Filling login form")
    page.fill('input[name="login"]', email, timeout=timeout)
    page.fill('input[name="password"]', password, timeout=timeout)
    print("[DEBUG] Clicking submit button")
    page.click('button[type="submit"]', timeout=timeout)
    print(f"[DEBUG] Current URL after submit: {page.url}")
    print(f"[DEBUG] Page title after submit: {page.title()}")
    print(f"[DEBUG] Waiting for selector: {verify_selector}")
    page.wait_for_selector(verify_selector, timeout=timeout)


def main() -> int:
    args = parse_args()

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=args.headless, slow_mo=args.slowmo)
        use_cached_state = bool(
            args.storage_state and args.storage_state.exists() and not args.force_login
        )
        context = create_context(browser, args.storage_state if use_cached_state else None)
        page = context.new_page()
        reused_session = False

        try:
            if use_cached_state and is_session_active(
                page,
                post_login_url=args.post_login_url,
                verify_selector=args.verify_selector,
                timeout=args.timeout,
            ):
                reused_session = True
            else:
                if use_cached_state:
                    context.close()
                    context = create_context(browser, None)
                    page = context.new_page()

                if not args.email or not args.password:
                    raise RuntimeError(
                        "Credentials missing and cached session invalid. "
                        "Provide --email/--password to refresh the session."
                    )

                submit_login_form(
                    page,
                    url=args.url,
                    email=args.email,
                    password=args.password,
                    verify_selector=args.verify_selector,
                    timeout=args.timeout,
                )

                if args.storage_state:
                    args.storage_state.parent.mkdir(parents=True, exist_ok=True)
                    context.storage_state(path=str(args.storage_state))

                reused_session = False
        except PlaywrightTimeoutError as err:
            print(f"[ERROR] Login failed or timed out: {err}", file=sys.stderr)
            return 1
        except RuntimeError as err:
            print(f"[ERROR] {err}", file=sys.stderr)
            return 1
        finally:
            if args.screenshot:
                args.screenshot.parent.mkdir(parents=True, exist_ok=True)
                page.screenshot(path=args.screenshot)
            context.close()
            browser.close()

    if reused_session:
        print("[OK] Session already active; reused cookies from storage.")
    else:
        target = args.storage_state if args.storage_state else "memory"
        print(f"[OK] Login succeeded. Session stored at {target}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
