"""Optional browser smoke test. Requires playwright and Microsoft Edge."""

import socket
import threading
import time
from pathlib import Path

import uvicorn
from playwright.sync_api import expect, sync_playwright

from miniagent.main import create_app

with socket.socket() as sock:
    sock.bind(("127.0.0.1", 0))
    server = uvicorn.Server(
        uvicorn.Config(create_app(path=":memory:"), log_level="warning")
    )
    thread = threading.Thread(
        target=server.run, kwargs={"sockets": [sock]}, daemon=True
    )
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.02)
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="msedge", headless=True)
            page = browser.new_context().new_page()
            errors = []
            requests = []
            page.on("request", lambda r: requests.append(r.url))
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(
                (
                    Path(__file__).resolve().parents[1]
                    / "src/miniagent/static/index.html"
                ).as_uri()
            )
            expect(page.locator("#feed a")).to_have_attribute(
                "href", "http://127.0.0.1:8000/"
            )
            expect(page.locator("#new")).to_be_disabled()
            expect(page.locator("#notice")).to_be_empty()
            page.goto(f"http://127.0.0.1:{sock.getsockname()[1]}")
            page.locator("textarea").fill("添加待办，带伞")
            page.locator("#send").click()
            expect(page.locator(".assistant")).to_contain_text("已记待办")
            expect(page.locator("#todos")).to_contain_text("带伞")
            expect(page.locator("#calls")).to_have_text("1")
            expect(page.locator("#status")).to_have_text("已完成")
            expect(page.locator("#events")).to_contain_text("已保存")
            first = page.locator("#events details").first
            first.locator("summary").click()
            expect(first.locator("div")).to_be_visible()
            expect(first.locator("div")).to_contain_text("按调用推断：添加待办")
            page.locator("textarea").fill("查看待办")
            page.locator("#send").click()
            expect(page.locator(".assistant")).to_have_count(2)
            assert any(
                "/messages?after=" in u and not u.endswith("=0") for u in requests
            )
            other = page.context.new_page()
            other.goto(page.url)
            expect(other.locator("#todos")).to_contain_text("暂无待办")
            expect(other.locator("#sessions button")).to_have_count(2)
            expect(page.locator("#todos")).to_contain_text("带伞")
            with page.expect_popup() as popup:
                page.evaluate("window.open(location.href)")
            expect(popup.value.locator("#todos")).to_contain_text("暂无待办")
            popup.value.close()
            other.close()
            page.locator("#new").click()
            expect(page.locator("#todos")).to_contain_text("暂无待办")
            page.locator("#feed button").nth(2).click()
            expect(page.locator(".assistant")).to_contain_text("126")
            page.reload()
            expect(page.locator(".assistant")).to_contain_text("126")
            page.locator("#sessions button").last.click()
            expect(page.locator("#todos")).to_contain_text("带伞")
            page.set_viewport_size({"width": 390, "height": 844})
            assert page.evaluate("document.body.scrollWidth<=innerWidth")
            assert not errors, errors
            browser.close()
            print("Edge UI smoke passed")
    finally:
        server.should_exit = True
        thread.join(3)
