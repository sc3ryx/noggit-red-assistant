import unittest
import urllib.error

import web_tools


class SsrfGuardTest(unittest.TestCase):
    def test_redirect_to_loopback_blocked(self):
        with self.assertRaises(urllib.error.HTTPError):
            web_tools._SafeRedirectHandler().redirect_request(
                None, None, 302, "Found", {}, "http://127.0.0.1:8000/api/health"
            )

    def test_redirect_to_link_local_blocked(self):
        with self.assertRaises(urllib.error.HTTPError):
            web_tools._SafeRedirectHandler().redirect_request(
                None, None, 302, "Found", {}, "http://169.254.169.254/latest/meta-data/"
            )

    def test_redirect_to_public_allowed(self):
        import urllib.request

        req = web_tools._SafeRedirectHandler().redirect_request(
            urllib.request.Request("http://8.8.8.8/start"), None, 302, "Found", {}, "http://8.8.8.8/page"
        )
        self.assertIsNotNone(req)

    def test_redirect_to_non_http_blocked(self):
        with self.assertRaises(urllib.error.HTTPError):
            web_tools._SafeRedirectHandler().redirect_request(
                None, None, 302, "Found", {}, "ftp://8.8.8.8/file"
            )

    def test_fetch_web_page_rejects_local_url(self):
        import asyncio

        result = asyncio.run(web_tools.fetch_web_page("http://127.0.0.1:8000/api/health"))
        self.assertIn("error", result)


if __name__ == "__main__":
    unittest.main()
