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
        description="Automate creating expenses in Odoo portal."
    )
    default_expense_url = os.environ.get("EXPENSE_URL", "https://dsi-2021.odoo.com/portals/expense/create")
    default_list_url = os.environ.get("EXPENSE_LIST_URL", "https://dsi-2021.odoo.com/portals/expense")
    default_login_url = os.environ.get("ODOO_LOGIN_URL", "https://dsi-2021.odoo.com/id/web/login")
    default_storage_state = os.environ.get("PLAYWRIGHT_STORAGE_STATE", ".playwright/odoo_state.json")

    parser.add_argument(
        "--url",
        default=default_expense_url,
        help="Expense create page URL.",
    )
    parser.add_argument(
        "--list-url",
        default=default_list_url,
        help="Expense listing page URL used to verify creations.",
    )
    parser.add_argument(
        "--login-url",
        default=default_login_url,
        help="Odoo login URL to use when session expired.",
    )
    parser.add_argument(
        "--email",
        default=os.environ.get("ODOO_USERNAME"),
        help="Email/username for login (or ODOO_USERNAME).",
    )
    parser.add_argument(
        "--password",
        default=os.environ.get("ODOO_PASSWORD"),
        help="Password for login (or ODOO_PASSWORD).",
    )
    parser.add_argument(
        "--dates",
        default=os.environ.get("EXPENSE_DATES", "2025-10-26"),
        help="Comma-separated list of expense dates (YYYY-MM-DD).",
    )
    parser.add_argument(
        "--name",
        default=os.environ.get("EXPENSE_NAME", "Onsite CTBC"),
        help="Expense name.",
    )
    parser.add_argument(
        "--product",
        default=os.environ.get("EXPENSE_PRODUCT", "563"),  # Millage
        help="Product ID.",
    )
    parser.add_argument(
        "--price",
        default=os.environ.get("EXPENSE_PRICE", "100000"),
        help="Unit price.",
    )
    parser.add_argument(
        "--quantity",
        default=os.environ.get("EXPENSE_QUANTITY", "1"),
        help="Quantity.",
    )
    parser.add_argument(
        "--location",
        default=os.environ.get("EXPENSE_LOCATION", "3"),  # Surabaya
        help="Location ID.",
    )
    parser.add_argument(
        "--note",
        default=os.environ.get("EXPENSE_NOTE", "Onsite CTBC"),
        help="Note.",
    )
    parser.add_argument(
        "--file",
        default=os.environ.get("EXPENSE_FILE", "maps.png"),
        help="File to upload.",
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
        "--storage-state",
        type=lambda value: Path(value).expanduser(),
        default=Path(default_storage_state).expanduser() if default_storage_state else None,
        help="Path to the Playwright storage-state JSON.",
    )
    parser.add_argument(
        "--screenshot",
        type=Path,
        default=None,
        help="Optional path to store a screenshot after creation.",
    )
    args = parser.parse_args()

    if not args.storage_state or not args.storage_state.exists():
        parser.error("Storage state file not found. Run login script first.")

    return args


def create_context(browser, storage_state: Path):
    context_kwargs = {"storage_state": str(storage_state)}
    return browser.new_context(**context_kwargs)


def _debug_page_state(page):
    try:
        print(f"[DEBUG] URL: {page.url}")
        print(f"[DEBUG] Title: {page.title()}")
    except Exception:
        pass


def _fill_name_input(page, name: str, timeout: int):
    # Try several robust selectors for the Name field
    selectors = [
        'input[placeholder="e.g. Lunch With Customer"]',
        'input[x-model*="expense.name"]',
        '#expenseForm input[type="text"]',
    ]
    last_error = None
    for sel in selectors:
        try:
            page.fill(sel, name, timeout=timeout)
            return
        except Exception as e:
            last_error = e
            continue
    raise last_error if last_error else RuntimeError("Failed to locate name input")


def _perform_login(page, *, login_url: str, email: str | None, password: str | None, timeout: int):
    if not email or not password:
        raise RuntimeError("Missing credentials. Set ODOO_USERNAME and ODOO_PASSWORD or pass --email/--password.")
    print(f"[INFO] Session expired. Logging in via {login_url} ...")
    page.goto(login_url, wait_until="domcontentloaded", timeout=timeout)
    page.fill('input[name="login"]', email, timeout=timeout)
    page.fill('input[name="password"]', password, timeout=timeout)
    page.click('button[type="submit"]', timeout=timeout)
    # Give it a moment and proceed; we'll verify by attempting to access the target page
    page.wait_for_timeout(1500)


def _ensure_logged_in(page, *, target_url: str, login_url: str, email: str | None, password: str | None, timeout: int):
    _goto(page, target_url, timeout=timeout)
    if "/web/login" in page.url or "upgrade" in page.url:
        _perform_login(page, login_url=login_url, email=email, password=password, timeout=timeout)
        _goto(page, target_url, timeout=timeout)
    return page


def _goto(page, url: str, *, timeout: int, retries: int = 2):
    last_err = None
    for attempt in range(retries + 1):
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=timeout)
            return
        except Exception as e:
            last_err = e
            msg = str(e)
            if "ERR_ABORTED" in msg or "Target page" in msg:
                # Give the page a brief moment and retry
                page.wait_for_timeout(800)
                continue
            raise
    # If still failing after retries
    raise last_err if last_err else PlaywrightTimeoutError(f"Failed to goto {url}")


def _wait_for_alert(page, *, timeout: int) -> str | None:
    script = """
const row = document.querySelector('[x-show*="alert"]');
return row && row.style.display !== 'none';
"""
    try:
        page.wait_for_function(script, timeout=timeout)
        try:
            message = page.inner_text('[x-show*="alert"] .alert span', timeout=timeout)
            return message.strip()
        except Exception:
            return None
    except Exception:
        return None


def _verify_expense_list(page, *, list_url: str, date: str, timeout: int) -> None:
    _goto(page, list_url, timeout=timeout)
    try:
        body_text = page.inner_text("body", timeout=timeout)
    except Exception:
        body_text = ""
    if date in body_text:
        print(f"[OK] Verified {date} is visible on listing page.")
    else:
        print(f"[WARN] Could not find {date} on listing page. Adjust filters manually to confirm.")


def create_expenses(page, *, url: str, list_url: str, dates: list[str], name: str, product: str, price: str, quantity: str, location: str, note: str, file_path: str, timeout: int, login_url: str, email: str | None, password: str | None) -> None:
    for date in dates:
        # Ensure we are logged in and on the target page
        _ensure_logged_in(page, target_url=url, login_url=login_url, email=email, password=password, timeout=timeout)
        _debug_page_state(page)

        # If redirected to login, fail fast with message
        if "/web/login" in page.url:
            raise PlaywrightTimeoutError("Redirected to login. Session/storage-state likely expired.")

        # Wait for the expense form to be present
        page.wait_for_selector('#expenseForm', timeout=timeout)

        _fill_name_input(page, name, timeout)
        page.select_option('#product_id', product, timeout=timeout)
        page.fill('#date', date, timeout=timeout)
        page.fill('#price', price, timeout=timeout)
        page.fill('#quantity', quantity, timeout=timeout)
        page.select_option('#expense_location', location, timeout=timeout)
        page.fill('textarea[name="description"]', note, timeout=timeout)
        # Attach file if exists
        if file_path and Path(file_path).exists():
            page.set_input_files('#documents', file_path, timeout=timeout)
        else:
            print(f"[WARN] Attachment not found: {file_path} — skipping upload")

        page.click('button:has-text("Create")', timeout=timeout)
        # Wait for Alpine success alert to show up so the async request can finish
        message = _wait_for_alert(page, timeout=timeout)
        if message:
            print(f"[OK] Expense created for date: {date} | {message}")
        else:
            print(f"[WARN] No success alert detected for {date}. The portal might still be processing.")
            page.wait_for_timeout(1500)

        _verify_expense_list(page, list_url=list_url, date=date, timeout=timeout)


def main() -> int:
    args = parse_args()
    dates = [d.strip() for d in args.dates.split(',')]

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=args.headless, slow_mo=args.slowmo)
        context = create_context(browser, args.storage_state)
        page = context.new_page()

        try:
            create_expenses(
                page,
                url=args.url,
                list_url=args.list_url,
                dates=dates,
                name=args.name,
                product=args.product,
                price=args.price,
                quantity=args.quantity,
                location=args.location,
                note=args.note,
                file_path=args.file,
                timeout=args.timeout,
                login_url=args.login_url,
                email=args.email,
                password=args.password,
            )
            print("[OK] All expenses created successfully.")
        except PlaywrightTimeoutError as err:
            print(f"[ERROR] Expense creation failed or timed out: {err}", file=sys.stderr)
            return 1
        finally:
            # Persist refreshed cookies if any
            try:
                if args.storage_state:
                    args.storage_state.parent.mkdir(parents=True, exist_ok=True)
                    context.storage_state(path=str(args.storage_state))
            except Exception:
                pass
            if args.screenshot:
                args.screenshot.parent.mkdir(parents=True, exist_ok=True)
                page.screenshot(path=str(args.screenshot))
            context.close()
            browser.close()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())