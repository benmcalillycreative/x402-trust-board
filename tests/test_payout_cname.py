"""A CNAME at _x402-payto (spec 3.1, for sellers whose zone someone else runs) is followed: the TXT
records at the end of the chain count as the domain's proofs."""

import io
import json
import unittest
from unittest import mock

from x402trust import payout


class Cname(unittest.TestCase):
    def test_txt_at_the_end_of_a_cname_chain_counts(self):
        answer = {"Status": 0, "Answer": [
            {"name": "_x402-payto.seller.example.", "type": 5, "TTL": 120, "data": "proofs.ops-team.example."},
            {"name": "proofs.ops-team.example.", "type": 16, "TTL": 600, "data": '"v=x402payto1; a=0xabc"'}]}

        class Resp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        with mock.patch("urllib.request.urlopen", return_value=Resp(json.dumps(answer).encode())):
            self.assertEqual(payout.fetch_txt("_x402-payto.seller.example"), ["v=x402payto1; a=0xabc"])

    def _answer(self, data):
        class Resp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False
        return mock.patch("urllib.request.urlopen", return_value=Resp(json.dumps(data).encode()))

    def test_dangling_cname_is_a_failed_lookup_not_absent(self):
        dangling = {"Status": 3, "Answer": [
            {"name": "_x402-payto.seller.example.", "type": 5, "TTL": 120, "data": "proofs.typo-zone.example."}]}
        with self._answer(dangling), self.assertRaises(RuntimeError):
            payout.fetch_txt("_x402-payto.seller.example")
        with self._answer({"Status": 3}):  # no record and no CNAME: plain absent
            self.assertEqual(payout.fetch_txt("_x402-payto.seller.example"), [])
        with self._answer({"Status": 2}), self.assertRaises(RuntimeError):  # SERVFAIL
            payout.fetch_txt("_x402-payto.seller.example")


if __name__ == "__main__":
    unittest.main()
