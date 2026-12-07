"""Playwright-based UrFU SSO session refresher and httpx cookie loader.

Memory-safe for small VPS (2 GB RAM / 1 vCPU):
- Launches Chromium with low-memory flags (`--disable-dev-shm-usage`, `--no-gpu`,
  `--disable-extensions`, `--no-sandbox`).
- Always closes browser & context in `finally`.
- Serializes refreshes with an `asyncio.Lock`.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from pathlib import Path
from typing import Any

import httpx

logger = logging.getLogger(__name__)

CHROMIUM_LOW_MEMORY_ARGS = [
    "--disable-dev-shm-usage",
    "--no-gpu",
    "--disable-extensions",
    "--no-sandbox",
]

AUTH_REDIRECT_MARKERS = (
    "login/index.php",
    "sts.urfu.ru",
    "adfs/ls",
    "sso.openedu.ru",
    "/login?",
    "/signin",
)

MOODLE_LOGIN_URLS = (
    "https://elearn.urfu.ru/login/index.php",
    "https://exam1.urfu.ru/login/index.php",
    "https://exam2.urfu.ru/login/index.php",
)

OPENEDU_LOGIN_URL = "https://openedu.ru/accounts/login/"


class SSOManager:
    """Manages `urfu_auth.json` cookies for all UrFU portals and Open edX."""

    def __init__(
        self,
        login: str,
        password: str,
        state_path: Path | str = "urfu_auth.json",
    ) -> None:
        self._login = login
        self._password = password
        self.state_path = Path(state_path)
        self._refresh_lock = asyncio.Lock()

    @property
    def has_credentials(self) -> bool:
        return bool(self._login and self._password)

    def load_httpx_cookies(self) -> httpx.Cookies:
        """Load saved Playwright `storage_state` cookies into an `httpx.Cookies` jar."""
        jar = httpx.Cookies()
        if not self.state_path.exists():
            return jar
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
        except Exception:
            logger.exception("Failed to read %s", self.state_path)
            return jar

        for cookie in data.get("cookies", []):
            name = cookie.get("name")
            value = cookie.get("value")
            domain = cookie.get("domain")
            path = cookie.get("path", "/")
            if name and value is not None:
                jar.set(name, value, domain=domain, path=path)
        return jar

    def build_httpx_client(self, timeout: float = 30.0) -> httpx.AsyncClient:
        """Create an `httpx.AsyncClient` preloaded with UrFU SSO cookies."""
        return httpx.AsyncClient(
            cookies=self.load_httpx_cookies(),
            timeout=httpx.Timeout(timeout),
            follow_redirects=True,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
                ),
                "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
            },
        )

    @staticmethod
    def is_auth_expired(response: httpx.Response) -> bool:
        """Detect expired SSO/portal sessions from HTTP status or login redirect URL."""
        if response.status_code in (401, 403):
            return True
        final_url = str(response.url).lower()
        return any(marker in final_url for marker in AUTH_REDIRECT_MARKERS)

    async def ensure_session(self) -> bool:
        """Ensure `urfu_auth.json` exists; refresh if missing."""
        if self.state_path.exists():
            return True
        return await self.refresh_session()

    async def refresh_session(self) -> bool:
        """Refresh `urfu_auth.json` using headless Chromium via Playwright."""
        if not self.has_credentials:
            logger.warning("UrFU SSO credentials are not configured; skipping SSO refresh.")
            return False

        async with self._refresh_lock:
            logger.info("Refreshing UrFU SSO session via headless Playwright...")
            from playwright.async_api import async_playwright

            browser = None
            context = None
            try:
                async with async_playwright() as p:
                    browser = await p.chromium.launch(
                        headless=True,
                        args=CHROMIUM_LOW_MEMORY_ARGS,
                    )
                    context = await browser.new_context(locale="ru-RU")
                    page = await context.new_page()
                    page.set_default_timeout(30_000)

                    await page.route(
                        "**/*",
                        lambda route: (
                            route.abort()
                            if route.request.resource_type in ("image", "media", "font")
                            else route.continue_()
                        ),
                    )

                    await self._login_master_sso(page)
                    await self._warm_moodle_portals(page)
                    await self._warm_openedu(page)

                    if self.state_path.parent and str(self.state_path.parent) not in ("", "."):
                        self.state_path.parent.mkdir(parents=True, exist_ok=True)
                    await context.storage_state(path=str(self.state_path))
                    try:
                        os.chmod(self.state_path, 0o600)
                    except OSError:
                        pass

                    logger.info("Saved refreshed UrFU SSO cookies to %s", self.state_path)
                    return True
            except Exception:
                logger.exception("UrFU SSO session refresh failed")
                return False
            finally:
                if context is not None:
                    try:
                        await context.close()
                    except Exception:
                        pass
                if browser is not None:
                    try:
                        await browser.close()
                    except Exception:
                        pass

    async def _login_master_sso(self, page: Any) -> None:
        """Step 1: Open istudent.urfu.ru/s/schedule and submit UrFU SSO credentials."""
        await page.goto("https://istudent.urfu.ru/s/schedule", wait_until="domcontentloaded")
        await page.wait_for_timeout(1500)

        login_selectors = [
            "input#userNameInput",
            "input[name='UserName']",
            "input[name='username']",
            "input[type='email']",
        ]
        password_selectors = [
            "input#passwordInput",
            "input[name='Password']",
            "input[name='password']",
            "input[type='password']",
        ]
        submit_selectors = [
            "#submitButton",
            "button[type='submit']",
            "input[type='submit']",
        ]

        login_el = await self._first_visible(page, login_selectors)
        if login_el is not None:
            await login_el.fill(self._login)
            pwd_el = await self._first_visible(page, password_selectors)
            if pwd_el is not None:
                await pwd_el.fill(self._password)
            submit_el = await self._first_visible(page, submit_selectors)
            if submit_el is not None:
                await submit_el.click()
            else:
                await page.keyboard.press("Enter")
            await page.wait_for_load_state("networkidle")
            logger.info("Master UrFU SSO login completed; current URL: %s", page.url)

    async def _warm_moodle_portals(self, page: Any) -> None:
        """Step 2a: Acquire session cookies on elearn, exam1, exam2 via UrFU SSO button."""
        sso_button_selectors = [
            "a[href*='oauth2']",
            "a[href*='auth/oidc']",
            "a[href*='adfs']",
            "a:has-text('УрФУ')",
            "button:has-text('УрФУ')",
            "a.login-identityprovider-btn",
        ]
        for url in MOODLE_LOGIN_URLS:
            try:
                await page.goto(url, wait_until="domcontentloaded")
                await page.wait_for_timeout(1000)
                if "login/index.php" in page.url.lower():
                    btn = await self._first_visible(page, sso_button_selectors)
                    if btn is not None:
                        await btn.click()
                        await page.wait_for_load_state("networkidle")
                logger.info("Warmed Moodle portal %s -> %s", url, page.url)
            except Exception:
                logger.warning("Failed to warm Moodle portal %s", url, exc_info=True)

    async def _warm_openedu(self, page: Any) -> None:
        """Step 2b: Acquire Open edX session cookies via UrFU SSO login."""
        openedu_urfu_selectors = [
            "a[href*='urfu']",
            "a:has-text('УрФУ')",
            "button:has-text('УрФУ')",
            "a:has-text('ВУЗ')",
        ]
        try:
            await page.goto(OPENEDU_LOGIN_URL, wait_until="domcontentloaded")
            await page.wait_for_timeout(1000)
            btn = await self._first_visible(page, openedu_urfu_selectors)
            if btn is not None:
                await btn.click()
                await page.wait_for_load_state("networkidle")
            await page.goto("https://courses.openedu.ru/dashboard", wait_until="domcontentloaded")
            await page.wait_for_timeout(1000)
            logger.info("Warmed OpenEdu portal -> %s", page.url)
        except Exception:
            logger.warning("Failed to warm OpenEdu portal", exc_info=True)

    @staticmethod
    async def _first_visible(page: Any, selectors: list[str]) -> Any | None:
        for selector in selectors:
            locator = page.locator(selector).first
            try:
                if await locator.is_visible(timeout=1500):
                    return locator
            except Exception:
                continue
        return None
