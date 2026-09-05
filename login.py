"""The module for Yahoo Japan login and balance retrieval."""

from __future__ import annotations

import asyncio
import contextlib
from typing import TYPE_CHECKING

from playwright.async_api import TimeoutError as PlaywrightTimeoutError
from playwright.async_api import expect

if TYPE_CHECKING:
    from pathlib import Path

    from playwrightscraping.async_api import ScrapingBrowser


class State:
    """Manages Playwright browser storage state persistence for Yahoo login sessions."""

    def __init__(self, path: Path) -> None:
        self.file = path
        self.file.parent.mkdir(parents=True, exist_ok=True)

    async def save(self, browser: ScrapingBrowser) -> None:
        await browser.storage_state(path=self.file)


class YahooLoginPage:
    """Page object for Yahoo login via SMS OTP."""

    URL = "https://login.yahoo.co.jp/config/login"

    def __init__(self, browser: ScrapingBrowser) -> None:
        self._browser = browser

    async def login_by_sms(self, state: State) -> None:
        """Perform Yahoo login via SMS one-time code and save the resulting session state."""
        page = self._browser.page
        await page.goto(self.URL)
        await self._solve_captcha_if_present()
        loop = asyncio.get_running_loop()
        user_name = await loop.run_in_executor(None, input, "Enter your Yahoo username: ")
        await page.get_by_placeholder("携帯電話番号/メールアドレス/ID").fill(user_name)
        await page.get_by_role("button", name="次へ").click()
        with contextlib.suppress(PlaywrightTimeoutError):
            other_methods = page.get_by_role("button", name="他の方法でログイン")
            await other_methods.wait_for(state="visible", timeout=10000)
            await other_methods.click()
            # Reason: Requirement.
            one_time_code_sms = page.get_by_role("button", name="確認コード（SMS）")  # noqa: RUF001
            await one_time_code_sms.wait_for(state="visible", timeout=10000)
            await one_time_code_sms.click()
        send_button = page.get_by_role("button", name="確認コードを送信")
        with contextlib.suppress(PlaywrightTimeoutError):
            await send_button.wait_for(state="visible", timeout=10000)
            await send_button.click()
        await page.wait_for_selector("//input[@placeholder='確認コード']", timeout=10000)
        loop = asyncio.get_running_loop()
        one_time_code = await loop.run_in_executor(None, input, "Enter the one-time code sent to your phone: ")
        await page.get_by_placeholder("確認コード").fill(one_time_code)
        await page.get_by_role("button", name="ログイン", exact=True).click()
        await page.wait_for_url(lambda url: "login.yahoo.co.jp" not in url, timeout=30000)
        await state.save(self._browser)

    async def _solve_captcha_if_present(self) -> None:
        """Solve Yahoo's image CAPTCHA if it appears, by asking a human to read it.

        Headless Chromium is a bot signal Yahoo sometimes challenges before showing
        the login form. Automatically solving the CAPTCHA (e.g. via OCR) would defeat
        its purpose; instead a screenshot is saved for a human to read and type back.
        """
        page = self._browser.page
        captcha_input = page.get_by_placeholder("表示されている文字を入力してください。")
        with contextlib.suppress(PlaywrightTimeoutError):
            await captcha_input.wait_for(state="visible", timeout=5000)
            # The input becomes visible before the challenge image itself finishes
            # loading; without this, the screenshot below can capture a blank image.
            with contextlib.suppress(PlaywrightTimeoutError):
                await page.wait_for_load_state("networkidle", timeout=10000)
            await page.screenshot(path="yahoo-captcha.png")
            loop = asyncio.get_running_loop()
            answer = await loop.run_in_executor(
                None,
                input,
                "Yahoo showed a CAPTCHA. Check yahoo-captcha.png and type the characters shown: ",
            )
            await captcha_input.fill(answer)
            await page.get_by_role("button", name="続ける").click()
            await captcha_input.wait_for(state="hidden", timeout=10000)


class YahooPasskeyPage:
    """Page object for Yahoo passkey registration."""

    URL = "https://account.edit.yahoo.co.jp/authdevice"

    def __init__(self, browser: ScrapingBrowser) -> None:
        self._browser = browser

    async def add_passkey(self) -> None:
        page = self._browser.page
        await page.goto(self.URL)
        await page.get_by_role("button", name="パスキーを追加").click()
        await page.wait_for_timeout(10000)
        await page.screenshot(path="logged_in.png")


class YahooPayPayBalancePage:
    """Page object for Yahoo balance page."""

    URL = "https://paypay.yahoo.co.jp/balance"

    def __init__(self, browser: ScrapingBrowser) -> None:
        self._browser = browser

    async def get_balance(self) -> int:
        page = self._browser.page
        await page.goto(self.URL)
        balance_text = await page.locator(
            "//div[@class='balance__total']//div[@class='balance__money']//p[@class='balance__amount']",
        ).inner_text()
        return int(balance_text.replace(",", "").replace("円", "").strip())


class PayPayCardMemberStatementMonthlyPage:
    """Page object for PayPay Card member statement monthly page."""

    URL = "https://www.paypay-card.co.jp/member/statement/monthly"
    URL_API = "https://ext-api.paypay-card.co.jp/external/v2/settlement/summary"

    def __init__(self, browser: ScrapingBrowser) -> None:
        self._browser = browser

    async def get_payment_amount(self, year: str, month: str) -> tuple[str, int]:
        """Return the status chip text and confirmed payment amount for the given year and month."""
        page = self._browser.page
        await page.goto(f"{self.URL}?targetYm={year}{month}")
        # goto() may return mid-auth-redirect (Yahoo OAuth); wait until the browser is back on the statement page
        await page.wait_for_url(f"{self.URL}**")
        overlay_loading = page.locator("//div[contains(@class, '_OverlayLoading')]").first
        # To wait for set balance and status chip, because they are "0 円" and "未確定" at first, and then updated to the actual balance and status after loading.
        await expect(overlay_loading).to_be_visible()
        await expect(overlay_loading).to_be_hidden()
        using_card = page.locator("//*[@id='usingCard']//dd[contains(@class, '_StatementSummary__method')]")
        await expect(using_card).to_be_visible(timeout=10000)  # 5000 wasn't enough in Lambda function
        await expect(using_card).to_have_text("PayPayカード")

        statement_summary_price = page.locator("//div[contains(@class, '_StatementSummary__price')]")
        status_chip_locator = statement_summary_price.locator("//span[contains(@class, '_StatusChip__chip')]")
        price_locator = statement_summary_price.locator("//p[contains(@class, '_StatementSummary__price--text')]")
        status_chip = (await status_chip_locator.inner_text()).strip()
        statement_summary_price_text = (await price_locator.inner_text()).strip()
        return status_chip, int(statement_summary_price_text.replace(",", "").replace("円", "").strip())
