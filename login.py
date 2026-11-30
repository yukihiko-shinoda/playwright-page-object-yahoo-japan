# SPDX-FileCopyrightText: Copyright (c) 2026 Yukihiko Shinoda
# SPDX-License-Identifier: MIT
"""The module for Yahoo Japan login and balance retrieval."""

from __future__ import annotations

import asyncio
import contextlib
from pathlib import Path
from typing import TYPE_CHECKING

from playwright.async_api import TimeoutError as PlaywrightTimeoutError
from playwright.async_api import expect

if TYPE_CHECKING:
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

    def __init__(self, browser: ScrapingBrowser, *, output_dir: str = ".") -> None:
        self._browser = browser
        self._output_dir = Path(output_dir)

    async def login_by_sms(self, state: State) -> None:
        """Perform Yahoo login via SMS one-time code and save the resulting session state."""
        page = self._browser.page
        try:
            await self._run_login_by_sms_steps(state)
        except PlaywrightTimeoutError:
            # The login form's exact structure (e.g. the alternate-login dialog's
            # markup) is only known from screenshots so far; capture the real DOM
            # on failure instead of guessing further from another screenshot.
            (self._output_dir / "failed-login-state.html").write_text(await page.content(), encoding="utf-8")
            raise

    async def _run_login_by_sms_steps(self, state: State) -> None:
        page = self._browser.page
        await page.goto(self.URL)
        await self._solve_captcha_if_present()
        loop = asyncio.get_running_loop()
        user_name = await loop.run_in_executor(None, input, "Enter your Yahoo username: ")
        await page.get_by_placeholder("携帯電話番号/メールアドレス/ID").fill(user_name)
        await page.get_by_role("button", name="次へ").click()
        send_button = page.get_by_role("button", name="確認コードを送信")
        # "他の方法でログイン" already lands directly on the SMS-send screen for some
        # accounts; only detour through it when the send button isn't already there.
        # Its dialog only offers "パスキー" / "ログイン方法を再設定" here, not SMS — an
        # older UI variant apparently offered a "確認コード（SMS）" option in it, but
        # clicking through when unneeded just leaves that dialog open, blocking the
        # send button underneath.
        with contextlib.suppress(PlaywrightTimeoutError):
            await send_button.wait_for(state="visible", timeout=3000)
        if not await send_button.is_visible():
            with contextlib.suppress(PlaywrightTimeoutError):
                other_methods = page.get_by_role("button", name="他の方法でログイン")
                await other_methods.wait_for(state="visible", timeout=10000)
                await other_methods.click()
                # Reason: Requirement.
                one_time_code_sms = page.get_by_role("button", name="確認コード（SMS）")  # noqa: RUF001
                await one_time_code_sms.wait_for(state="visible", timeout=10000)
                await one_time_code_sms.click()
        with contextlib.suppress(PlaywrightTimeoutError):
            await send_button.wait_for(state="visible", timeout=10000)
            await send_button.click()
        await page.wait_for_selector("//input[@placeholder='確認コード']", timeout=10000)
        loop = asyncio.get_running_loop()
        one_time_code = await loop.run_in_executor(None, input, "Enter the one-time code sent to your phone: ")
        await page.get_by_placeholder("確認コード").fill(one_time_code)
        await self._dismiss_alternate_login_dialog_if_present()
        await page.get_by_role("button", name="ログイン", exact=True).click()
        await self._solve_additional_question_if_present()
        await page.wait_for_url(lambda url: "login.yahoo.co.jp" not in url, timeout=30000)
        # Leaving login.yahoo.co.jp doesn't guarantee success — a wrong CAPTCHA answer
        # or OTP can still land on a non-login-domain error/landing page. Capture the
        # result so a silently-failed login is visible instead of only surfacing later
        # as an unexplained "not logged in" failure on a completely different page.
        await page.screenshot(path=self._output_dir / "post-login.png")
        await state.save(self._browser)

    async def _solve_captcha_if_present(self) -> None:
        """Solve Yahoo's image CAPTCHA if it appears, by asking a human to read it.

        Headless Chromium is a bot signal Yahoo sometimes challenges before showing the login form. Automatically
        solving the CAPTCHA (e.g. via OCR) would defeat its purpose; instead a screenshot is saved for a human to read
        and type back.
        """
        page = self._browser.page
        captcha_input = page.get_by_placeholder("表示されている文字を入力してください。")
        with contextlib.suppress(PlaywrightTimeoutError):
            await captcha_input.wait_for(state="visible", timeout=5000)
            # The input becomes visible before the challenge image itself finishes
            # loading; without this, the screenshot below can capture a blank image.
            with contextlib.suppress(PlaywrightTimeoutError):
                await page.wait_for_load_state("networkidle", timeout=10000)
            captcha_screenshot_path = self._output_dir / "yahoo-captcha.png"
            await page.screenshot(path=captcha_screenshot_path)
            loop = asyncio.get_running_loop()
            answer = await loop.run_in_executor(
                None,
                input,
                f"Yahoo showed a CAPTCHA. Check {captcha_screenshot_path} and type the characters shown: ",
            )
            await captcha_input.fill(answer)
            await page.get_by_role("button", name="続ける").click()
            await captcha_input.wait_for(state="hidden", timeout=10000)

    async def _solve_additional_question_if_present(self) -> None:
        """Handle Yahoo's post-login email verification step if it appears.

        Yahoo can require a second one-time code — sent by email this time — as an extra device/IP risk check even
        after the SMS OTP already succeeded.
        """
        page = self._browser.page
        with contextlib.suppress(PlaywrightTimeoutError):
            await page.wait_for_url("**/additional-question**", timeout=10000)
            code_input = page.get_by_placeholder("例：123456")
            await code_input.wait_for(state="visible", timeout=10000)
            loop = asyncio.get_running_loop()
            code = await loop.run_in_executor(
                None,
                input,
                "Yahoo sent an additional verification code to your email. Enter it: ",
            )
            await code_input.fill(code)
            await page.get_by_role("button", name="認証する").click()

    async def _dismiss_alternate_login_dialog_if_present(self) -> None:
        """Dismiss Yahoo's "他の方法でログイン" (try another way) dialog if it appears.

        Observed appearing spontaneously while idling on the OTP-entry screen (e.g. while waiting on human input),
        covering the login button underneath. Clicks the dialog's own "閉じる" (close) button rather than pressing Escape,
        which didn't reliably close this Radix-based dialog.
        """
        page = self._browser.page
        dialog_heading = page.get_by_role("heading", name="他の方法でログイン")
        with contextlib.suppress(PlaywrightTimeoutError):
            await dialog_heading.wait_for(state="visible", timeout=3000)
            await page.get_by_role("button", name="閉じる").click()
            await dialog_heading.wait_for(state="hidden", timeout=5000)


class YahooPasskeyPage:
    """Page object for Yahoo passkey registration."""

    URL = "https://account.edit.yahoo.co.jp/authdevice"

    def __init__(self, browser: ScrapingBrowser, *, output_dir: str = ".") -> None:
        self._browser = browser
        self._output_dir = Path(output_dir)

    async def add_passkey(self) -> None:
        page = self._browser.page
        await page.goto(self.URL)
        await page.get_by_role("button", name="パスキーを追加").click()
        await page.wait_for_timeout(10000)
        await page.screenshot(path=self._output_dir / "logged_in.png")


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

    def __init__(self, browser: ScrapingBrowser, *, output_dir: str = ".") -> None:
        self._browser = browser
        self._output_dir = Path(output_dir)

    async def _navigate_to_month(self, year: str, month: str) -> None:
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

    async def get_payment_amount(self, year: str, month: str) -> tuple[str, int]:
        """Return the status chip text and confirmed payment amount for the given year and month."""
        await self._navigate_to_month(year, month)
        page = self._browser.page
        statement_summary_price = page.locator("//div[contains(@class, '_StatementSummary__price')]")
        status_chip_locator = statement_summary_price.locator("//span[contains(@class, '_StatusChip__chip')]")
        price_locator = statement_summary_price.locator("//p[contains(@class, '_StatementSummary__price--text')]")
        status_chip = (await status_chip_locator.inner_text()).strip()
        statement_summary_price_text = (await price_locator.inner_text()).strip()
        return status_chip, int(statement_summary_price_text.replace(",", "").replace("円", "").strip())

    async def download_csv_file(self, year: str, month: str) -> Path:
        """Download the usage detail CSV for the given year and month and return its saved path.

        The "CSVをダウンロードする" link's href points straight at a signed, one-time
        download URL (`/redirector/usage/download/{year}{month}?credential=...`) and
        opens in a new tab (`target="_blank"`). Rather than clicking it and juggling
        that new tab/download event, fetch the href directly through the page's
        already-authenticated request context.
        """
        await self._navigate_to_month(year, month)
        page = self._browser.page
        # The CSV link only exists in the DOM once this menu is opened.
        await page.get_by_role("button", name="明細出力").click()
        href = await page.get_by_role("link", name="CSVをダウンロードする").get_attribute("href")
        if href is None:
            msg = "CSVをダウンロードする link has no href."
            raise RuntimeError(msg)
        response = await page.request.get(href)
        file_path = self._output_dir / f"paypay-card-{year}{month}.csv"
        file_path.write_bytes(await response.body())
        return file_path
