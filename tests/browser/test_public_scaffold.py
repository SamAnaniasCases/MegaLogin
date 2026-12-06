from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright


def test_public_scaffold_in_chromium(live_server):
    origin = live_server.url
    css_url = f"{origin}/static/vendor/bootstrap/bootstrap.min.css"
    blocked_requests = []

    def restrict_to_server(route):
        if urlsplit(route.request.url)[:2] == urlsplit(origin)[:2]:
            route.continue_()
        else:
            blocked_requests.append(route.request.resource_type)
            route.abort()

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        context = browser.new_context(service_workers="block")
        context.route("**/*", restrict_to_server)
        page = context.new_page()
        with page.expect_response(css_url, timeout=5000) as stylesheet:
            assert page.goto(origin).status == 200
        assert stylesheet.value.status == 200
        assert stylesheet.value.headers["content-type"].startswith("text/css")
        expect(page.get_by_role("heading", name="MegaLogin")).to_be_visible()
        expect(page.get_by_text("Signed out", exact=True)).to_be_visible()
        expect(
            page.get_by_text("Live automation is disabled", exact=False)
        ).to_be_visible()
        dashboard_response = page.goto(f"{origin}/dashboard/")
        assert dashboard_response is not None
        assert dashboard_response.status == 200
        assert page.url.endswith("/login/")
        expect(page.get_by_role("heading", name="Sign in to MegaLogin")).to_be_visible()
        expect(page.get_by_label("Username")).to_be_visible()
        expect(page.get_by_label("Password")).to_be_visible()
        expect(page.get_by_text("Signed in", exact=False)).to_have_count(0)
        assert page.goto(f"{origin}/signup/").status == 404
        assert not blocked_requests
        browser.close()
