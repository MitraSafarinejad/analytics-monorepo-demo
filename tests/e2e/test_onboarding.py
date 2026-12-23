"""Browser test using the actual AI service, gateway, and static frontend."""
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[2]


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def wait_for(url):
    for _ in range(100):
        try:
            if httpx.get(url, timeout=1).is_success:
                return
        except httpx.HTTPError:
            pass
        time.sleep(.2)
    raise RuntimeError(f"Test service failed to start: {url}")


@pytest.fixture
def server(tmp_path):
    ai_port, gateway_port = free_port(), free_port()
    env = {**os.environ, "DATABASE_PATH": str(tmp_path / "app.db"), "UPLOAD_DIR": str(tmp_path / "uploads"),
           "GEMINI_API_KEY": "", "AUTH_REQUIRED": "false", "WORKSPACE_API_KEYS": "{}", "GATEWAY_USERS": "{}",
           "DEMO_WORKSPACES": '["default","other"]', "DEFAULT_WORKSPACE": "default", "SHEETS_CREDENTIALS_FILES": "{}", "AI_SERVICE_URL": f"http://127.0.0.1:{ai_port}"}
    processes = []
    try:
        processes.append(subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(ai_port)], cwd=ROOT / "ai-service", env=env))
        wait_for(f"http://127.0.0.1:{ai_port}/health")
        code = "from app.main import app; from fastapi.staticfiles import StaticFiles; import uvicorn; " + f"app.mount('/', StaticFiles(directory={str(ROOT / 'frontend')!r}, html=True)); uvicorn.run(app, host='127.0.0.1', port={gateway_port})"
        processes.append(subprocess.Popen([sys.executable, "-c", code], cwd=ROOT / "backend", env=env))
        url = f"http://127.0.0.1:{gateway_port}"
        wait_for(url + "/api/session")
        yield url
    finally:
        for process in reversed(processes):
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


def test_wizard_import_and_update(server, tmp_path):
    first = tmp_path / "sales.csv"
    first.write_text("id,مبلغ,تاریخ,quantity\n001,۱۰۰,۱۴۰۳/۰۱/۰۱,1\n002,۲۰۰,۱۴۰۳/۰۱/۰۲,2\n", encoding="utf-8")
    second = tmp_path / "updated.csv"
    second.write_text("id,مبلغ,تاریخ,quantity\n001,۱۵۰,۱۴۰۳/۰۱/۰۱,1\n002,۲۰۰,۱۴۰۳/۰۱/۰۲,2\n003,۳۰۰,۱۴۰۳/۰۱/۰۳,3\n", encoding="utf-8")
    with sync_playwright() as playwright:
        executable = os.getenv("PLAYWRIGHT_BROWSER_EXECUTABLE")
        browser = playwright.chromium.launch(headless=True, executable_path=executable or None)
        page = browser.new_page(viewport={"width": 1280, "height": 800})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(server + "/#datasets")
        expect(page.locator("#add-source")).to_be_enabled()
        expect(page.locator("html")).to_have_attribute("dir", "rtl")
        page.locator("#add-source").click()
        page.locator("#wizard-file").set_input_files(first)
        page.get_by_role("button", name="ادامه", exact=True).click()
        expect(page.locator("#wizard-title")).to_be_visible()
        expect(page.get_by_text("۲ سطر و ۴ ستون پیدا شد", exact=False)).to_be_visible()
        page.get_by_role("button", name="ادامه", exact=True).click()
        page.locator('[data-key="0"]').check()
        page.locator('[data-map="3"]').select_option("")
        page.locator("#wizard-currency").select_option("toman")
        page.screenshot(path=tmp_path / "mapping-desktop.png", full_page=True)
        page.get_by_role("button", name="ادامه", exact=True).click()
        expect(page.get_by_text("بررسی داده‌ها انجام شد.")).to_be_visible()
        page.get_by_role("button", name="ادامه", exact=True).click()
        expect(page.locator("#wizard-strategy")).to_have_value("incremental")
        page.get_by_role("button", name="ادامه", exact=True).click()
        page.get_by_role("button", name="ثبت و ورود داده").click()
        expect(page.get_by_text("ورود داده انجام شد")).to_be_visible()
        page.get_by_role("button", name="بازگشت به منابع").click()
        expect(page.get_by_role("heading", name="sales", exact=True)).to_be_visible()
        page.goto(server + "/#overview")
        page.wait_for_function("dashReport?.metrics.find(item => item.id === 'total_sales')?.value === 3000")
        expect(page.locator('[data-kpi-value="total_sales"]')).to_contain_text("۳۰۰")
        page.goto(server + "/#datasets")
        page.get_by_role("button", name="بارگذاری نسخه جدید").click()
        page.locator("#wizard-file").set_input_files(second)
        page.get_by_role("button", name="ادامه", exact=True).click()
        expect(page.get_by_text("۳ سطر و ۴ ستون پیدا شد", exact=False)).to_be_visible()
        page.get_by_role("button", name="ادامه", exact=True).click()
        expect(page.locator('[data-key="0"]')).to_be_checked()
        expect(page.locator('[data-map="3"]')).to_have_value("")
        expect(page.locator("#wizard-currency")).to_have_value("toman")
        page.get_by_role("button", name="ادامه", exact=True).click()
        expect(page.get_by_text("بررسی داده‌ها انجام شد.")).to_be_visible()
        page.get_by_role("button", name="ادامه", exact=True).click()
        page.get_by_role("button", name="ادامه", exact=True).click()
        page.get_by_role("button", name="ثبت و ورود داده").click()
        expect(page.get_by_text("ورود داده انجام شد")).to_be_visible()
        page.get_by_role("button", name="بازگشت به منابع").click()
        page.goto(server + "/#overview")
        page.wait_for_function("dashReport?.metrics.find(item => item.id === 'total_sales')?.value === 6500")
        expect(page.locator('[data-kpi-value="total_sales"]')).to_contain_text("۶۵۰")
        page.goto(server + "/#settings")
        page.locator('[name="display_currency"]').select_option("rial")
        page.get_by_role("button", name="ذخیره تنظیمات داشبورد").click()
        expect(page.locator("#dash-config-message")).to_have_text("تنظیمات ذخیره شد.")
        page.goto(server + "/#overview")
        expect(page.locator('[data-kpi-value="total_sales"]')).to_contain_text("۶٬۵۰۰")
        page.goto(server + "/#datasets")
        page.get_by_role("button", name="تاریخچه و خطاها").click()
        expect(page.locator(".sync-history-run")).to_have_count(2)
        page.set_viewport_size({"width": 390, "height": 844})
        expect(page.locator(".source-entry")).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        page.screenshot(path=tmp_path / "sources-mobile.png", full_page=True)
        page.locator("#workspace-select").select_option("other")
        expect(page.get_by_text("هنوز منبع داده‌ای اضافه نشده")).to_be_visible()
        assert not errors
        browser.close()
    sources = httpx.get(server + "/api/sources?workspace_id=default").json()
    assert len(sources) == 1 and sources[0]["row_count"] == 3
    runs = httpx.get(server + f"/api/sources/{sources[0]['id']}/history?workspace_id=default").json()
    assert (runs[0]["inserted"], runs[0]["updated"], runs[0]["skipped"]) == (1, 1, 1)


def test_dashboard_business_monitoring(server, tmp_path):
    # Seed with the repository's existing deterministic demonstration fixtures.
    sample_data = ROOT / "sample-data"
    for name in ("orders.csv", "products.csv", "customers.csv"):
        response = httpx.post(server + "/api/datasets/upload", files={"file": (name, (sample_data / name).read_bytes())}, data={"workspace_id": "default"}, timeout=30)
        assert response.status_code == 200, response.text
    name = "business_kpi_rules.md"
    response = httpx.post(server + "/api/kb/upload", files={"file": (name, (sample_data / name).read_bytes())}, data={"workspace_id": "default"}, timeout=30)
    assert response.status_code == 200, response.text
    config = httpx.get(server + "/api/metrics/config?workspace_id=default").json()["config"]
    config["poll_seconds"] = 15
    httpx.post(server + "/api/metrics/config?workspace_id=default", json=config).raise_for_status()
    with sync_playwright() as playwright:
        executable = os.getenv("PLAYWRIGHT_BROWSER_EXECUTABLE")
        browser = playwright.chromium.launch(headless=True, executable_path=executable or None)
        page = browser.new_page(viewport={"width": 1440, "height": 960}, device_scale_factor=1)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(server + "/")
        expect(page.get_by_role("heading", name="نمای کلی", exact=True)).to_be_visible(timeout=20000)
        expect(page.locator('[data-kpi-value="total_sales"]')).to_be_visible()
        expect(page.locator("#performance-chart")).to_be_visible()
        expect(page.locator("html")).to_have_attribute("dir", "rtl")
        expect(page.locator('[data-page-link="finance"]')).to_have_attribute("aria-disabled", "false")
        page.locator("#dash-preset").select_option("90")
        expect(page.locator(".dash-filter-caption")).to_contain_text("دوره قبل")
        expect(page.locator("#performance-chart")).to_be_visible()
        # Wait for the accepted range, then select a different KPI and the bar chart.
        page.wait_for_function("dashReport?.series.grain === 'week'")
        page.locator('[data-dash-metric="net_revenue"]').click()
        expect(page.get_by_role("heading", name="درآمد خالص", exact=True)).to_be_visible()
        page.locator('[data-chart-type="bar"]').click()
        expect(page.locator('[data-chart-type="bar"]')).to_have_attribute("aria-pressed", "true")
        page.locator('[data-chart-type="line"]').click()
        page.locator('[data-calendar-for="dash-start"]').click()
        expect(page.locator("#dash-calendar")).to_be_visible()
        expect(page.locator("[data-calendar-day]").first).to_be_visible()
        page.locator("[data-calendar-close]").click()
        page.locator("#dash-search").fill("Cloud")
        expect(page.locator("#dash-rank-rows")).to_contain_text("Cloud")
        page.locator("#dash-search").fill("")
        page.locator("[data-rank-index]").first.click()
        expect(page.locator("[data-clear-filter]")).to_be_visible()
        page.locator("[data-clear-filter]").click()
        expect(page.locator("[data-clear-filter]")).to_have_count(0)
        page.locator('[data-page-link="finance"]').click()
        expect(page.locator("#finance-chart")).to_be_visible()
        page.locator('[data-page-link="customers"]').click()
        expect(page.locator('[data-kpi-value="unique_customers"]')).to_be_visible()
        page.locator('[data-page-link="overview"]').click()
        expect(page.locator("#performance-chart")).to_be_visible()
        page.locator("#dash-preset").select_option("30")
        page.wait_for_function("dashReport?.series.grain === 'day' && dashReport.period.comparison_available")
        expect(page.locator(".dash-filter-caption")).to_contain_text("دوره قبل")
        # A failed dashboard request must preserve the last valid visual state.
        last_value = page.locator('[data-kpi-value="total_sales"] bdi').inner_text()
        page.route("**/api/metrics/dashboard?**", lambda route: route.abort())
        page.locator("#dashboard-content [data-dash-retry]").first.click()
        expect(page.locator(".dash-banner")).to_be_visible()
        expect(page.locator('[data-kpi-value="total_sales"] bdi')).to_have_text(last_value)
        page.unroute("**/api/metrics/dashboard?**")
        page.locator("#dashboard-content [data-dash-retry]").first.click()
        expect(page.locator(".dash-banner")).to_have_count(0)
        page.evaluate("document.fonts.ready")
        screenshot_dir = Path(os.environ.get("DASHBOARD_SCREENSHOT_DIR", str(tmp_path)))
        screenshot_dir.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=screenshot_dir / "dashboard-desktop.png", full_page=False)
        page.locator(".breakdown-panel").scroll_into_view_if_needed()
        page.screenshot(path=screenshot_dir / "dashboard-desktop-breakdown.png", full_page=False)
        page.locator("#page-overview").evaluate("element => element.scrollTop = 0")
        # The polling status detects a source change and refreshes the report.
        initial = page.evaluate("dashReport.status.sources.length")
        response = httpx.post(server + "/api/datasets/upload", files={"file": ("new_data.csv", b"reference_id,value\n99,15\n")}, data={"workspace_id": "default"})
        assert response.status_code == 200
        page.wait_for_function(f"dashReport?.status.sources.length === {initial + 1}", timeout=25000)
        page.set_viewport_size({"width": 390, "height": 844})
        expect(page.locator("[data-kpi-value]").first).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        page.locator("[data-toggle-range]").click()
        page.locator('[data-calendar-for="dash-start"]').click()
        expect(page.locator("#dash-calendar")).to_be_visible()
        page.locator("[data-calendar-close]").click()
        page.locator("[data-toggle-range]").click()
        page.screenshot(path=screenshot_dir / "dashboard-mobile.png", full_page=False)
        page.locator(".performance-panel").scroll_into_view_if_needed()
        page.screenshot(path=screenshot_dir / "dashboard-mobile-chart.png", full_page=False)
        page.locator("#workspace-select").select_option("other")
        expect(page.get_by_text("داشبورد شما آماده دریافت داده است")).to_be_visible()
        assert not errors, errors
        browser.close()
