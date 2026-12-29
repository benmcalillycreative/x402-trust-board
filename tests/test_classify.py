import json
import unittest

from x402trust.crawl_self import parse
from x402trust.probe import classify_status
from x402trust.score import outcome_of


class Classify(unittest.TestCase):
    def test_refusing_a_made_up_id_on_a_route_pattern_is_not_downtime(self):
        url = "https://mpp.api.agentmail.to/v0/inboxes/:inbox_id/messages/send"
        for code in (401, 403, 404, 410):
            self.assertEqual(classify_status(code, url), "inconclusive", code)

    def test_real_urls_still_count(self):
        url = "https://api.example.com/v1/send"
        self.assertEqual(classify_status(403, url), "http_error")
        self.assertEqual(classify_status(404, url), "not_found")
        self.assertEqual(classify_status(422, url), "needs_input")

    def test_a_route_that_takes_another_method_is_up(self):
        # AARN and AgentDrives, December 29, 2026: POST-only routes from their own manifests, asked with GET
        self.assertEqual(classify_status(405, "https://api.example.com/v1/web/search"), "needs_input")
        old = {"outcome": "http_error", "status_code": 405, "resource": "https://api.example.com/v1/web/search",
               "error": "HTTP 405"}
        self.assertEqual(outcome_of(old), "needs_input")  # checks already in the history are read the same way

    def test_a_manifest_url_that_needs_a_part_filled_in_is_skipped(self):
        found = parse(json.dumps({"resources": [
            {"url": "https://a.example/api/products", "route": "/api/products/…"},
            {"url": "https://a.example/api/id", "route": "/api/id/:id"},
            {"url": "https://a.example/api/list", "route": "/api/list"},
            {"url": "https://a.example/api/plain"}]}), "https://a.example")
        self.assertEqual(found, ["https://a.example/api/list", "https://a.example/api/plain"])


if __name__ == "__main__":
    unittest.main()
