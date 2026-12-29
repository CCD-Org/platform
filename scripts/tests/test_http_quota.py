import io
import os
import sys
import unittest
import urllib.error

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "cicd"))
import common  # noqa: E402
import deps_table  # noqa: E402


class Resp(io.BytesIO):
    def __init__(self, body, headers, status=200):
        super().__init__(body)
        self.headers, self.status = headers, status

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def err(code, headers, body=b""):
    return urllib.error.HTTPError("u", code, "x", headers, io.BytesIO(body))


class HttpQuotaTest(unittest.TestCase):
    def setUp(self):
        self.orig = (common.urllib.request.urlopen, common.time.sleep)
        self.slept = []
        common.time.sleep = self.slept.append
        common.ETAGS.clear()
        common.RATE.clear()

    def tearDown(self):
        common.urllib.request.urlopen, common.time.sleep = self.orig
        common.ETAGS.clear()
        common.RATE.clear()

    def serve(self, *responses):
        seen, it = [], iter(responses)

        def fake(req, timeout=60):
            seen.append(dict(req.header_items()))
            r = next(it)
            if isinstance(r, Exception):
                raise r
            return r
        common.urllib.request.urlopen = fake
        return seen

    def test_rate_wait(self):
        self.assertIsNone(common.rate_wait(404, {}))
        self.assertIsNone(common.rate_wait(403, {"x-ratelimit-remaining": "12"}, "Resource not accessible"))
        self.assertEqual(common.rate_wait(403, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "1100"}, now=1000), 105)
        self.assertEqual(common.rate_wait(429, {"Retry-After": "30"}), 30.0)
        self.assertEqual(common.rate_wait(403, {}, "You have exceeded a secondary rate limit"), 60.0)

    def test_etag_304_reuses_body_and_tracks_quota(self):
        url = common.GH_API + "/repos/o/r/contents/x"
        seen = self.serve(Resp(b'{"a": 1}', {"ETag": '"e1"', "X-RateLimit-Remaining": "4000", "X-RateLimit-Limit": "5000",
                                             "X-RateLimit-Reset": "0"}),
                          err(304, {"X-RateLimit-Remaining": "4000", "X-RateLimit-Limit": "5000", "X-RateLimit-Reset": "0"}))
        self.assertEqual(common.http("GET", url)[1], {"a": 1})
        self.assertEqual(common.http("GET", url)[1], {"a": 1})
        self.assertNotIn("If-none-match", seen[0])
        self.assertEqual(seen[1].get("If-none-match"), '"e1"')
        self.assertEqual(common.rate_summary(), "limit API GitHub: zostalo 4000/5000, odnowienie 00:00 UTC")

    def test_waits_for_reset_then_succeeds(self):
        reset = str(int(common.time.time()) + 20)
        self.serve(err(403, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": reset}, b"API rate limit exceeded"),
                   Resp(b"[]", {"X-RateLimit-Remaining": "4999", "X-RateLimit-Limit": "5000", "X-RateLimit-Reset": reset}))
        self.assertEqual(common.http("GET", common.GH_API + "/x")[1], [])
        self.assertEqual(len(self.slept), 1)
        self.assertTrue(20 <= self.slept[0] <= 26)

    def test_long_reset_fails_with_clear_message(self):
        reset = str(int(common.time.time()) + 3600)
        self.serve(err(403, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": reset}, b"API rate limit exceeded"))
        with self.assertRaises(common.HttpError) as c:
            common.http("POST", common.GH_API + "/x", body={})
        self.assertIn("limit API GitHub wyczerpany - odnowi sie o", c.exception.body)
        self.assertEqual(self.slept, [])

    def test_low_quota_warns(self):
        common.RATE.update(remaining=100, limit=5000, reset=0)
        self.assertTrue(common.rate_summary().startswith("::warning::"))

    def test_non_github_urls_not_cached(self):
        self.serve(Resp(b"{}", {"ETag": '"x"'}))
        common.http("GET", "https://example.atlassian.net/rest/api/3/myself")
        self.assertEqual(common.ETAGS, {})


class DispatchTest(unittest.TestCase):
    def test_dispatch_deps_workflow(self):
        calls = []
        gh = type("G", (), {"dispatch": lambda s, *a: calls.append(a)})()
        deps_table.dispatch(gh, {"github": {"platform_repo": "platform"}}, "FRG-7")
        deps_table.dispatch(gh, {"github": {"platform_repo": "platform"}})
        self.assertEqual(calls, [("platform", "deps.yml", "main", {"release_key": "FRG-7"}),
                                 ("platform", "deps.yml", "main", {"release_key": ""})])


if __name__ == "__main__":
    unittest.main()
