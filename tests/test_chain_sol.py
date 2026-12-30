"""Solana payment counting, against a fake Solana RPC."""

import http.server
import json
import tempfile
import threading
import time
import unittest
from collections import Counter
from pathlib import Path

from x402trust import chain_sol, config, db, report

MINT = chain_sol.USDC_MINT
OWNER = "SeLLer1111111111111111111111111111111111aB"   # case matters in base58
ACCT = "SeLLerUsdcAcct11111111111111111111111111aB"
BUSY_OWNER = "BusyOwner111111111111111111111111111111aB"
BUSY_ACCT = "BusyAcct11111111111111111111111111111111aB"
NOW = int(time.time())
CALLS = Counter()
SIGS = {ACCT: [], BUSY_ACCT: []}
TXS = {}


def payment(sig, payer, amount, t):
    """A USDC transfer from payer's token account (index 1) to the seller's (index 2)."""
    SIGS[ACCT].insert(0, {"signature": sig, "blockTime": t, "err": None})  # newest first
    TXS[sig] = {"meta": {"err": None,
                         "preTokenBalances": [
                             {"accountIndex": 1, "mint": MINT, "owner": payer, "uiTokenAmount": {"amount": "5000000"}},
                             {"accountIndex": 2, "mint": MINT, "owner": OWNER, "uiTokenAmount": {"amount": "0"}}],
                         "postTokenBalances": [
                             {"accountIndex": 1, "mint": MINT, "owner": payer,
                              "uiTokenAmount": {"amount": str(5000000 - amount)}},
                             {"accountIndex": 2, "mint": MINT, "owner": OWNER, "uiTokenAmount": {"amount": str(amount)}}]},
                "transaction": {"message": {"accountKeys": [{"pubkey": "Fee"}, {"pubkey": payer + "Ata"},
                                                            {"pubkey": ACCT}]}}}


class RPC(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        m, p = req["method"], req["params"]
        CALLS[m] += 1
        if m == "getTokenAccountsByOwner":
            acct = {OWNER: ACCT, BUSY_OWNER: BUSY_ACCT}.get(p[0])
            result = {"value": [{"pubkey": acct}] if acct else []}
        elif m == "getSignaturesForAddress":
            sigs, opts = SIGS.get(p[0], []), p[1]
            if opts.get("before"):
                sigs = sigs[[s["signature"] for s in sigs].index(opts["before"]) + 1:]
            if opts.get("until"):
                names = [s["signature"] for s in sigs]
                sigs = sigs[:names.index(opts["until"])] if opts["until"] in names else sigs
            result = sigs[:opts.get("limit", 1000)]
        elif m == "getTransaction":
            result = TXS.get(p[0])
        else:
            result = None
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "result": result}).encode()
        self.send_response(200)
        self.end_headers()
        self.wfile.write(body)


SERVER = http.server.ThreadingHTTPServer(("127.0.0.1", 0), RPC)


class Solana(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.saved = (config.DATA_DIR, config.DB_PATH, config.SOL_RPC_URLS, config.SOL_MIN_INTERVAL,
                     config.SOL_MAX_TX, chain_sol.PAGE)
        config.DATA_DIR = Path(tempfile.mkdtemp())
        config.DB_PATH = config.DATA_DIR / "trust.db"
        config.SOL_RPC_URLS = [f"http://127.0.0.1:{SERVER.server_address[1]}"]
        config.SOL_MIN_INTERVAL = 0
        config.SOL_MAX_TX = 50
        chain_sol.PAGE = 10  # force paging
        threading.Thread(target=SERVER.serve_forever, daemon=True).start()
        # 25 payments from 25 buyers inside the window, one too old, one failed.
        for i in range(25):
            payment(f"sig{i:03d}", f"Buyer{i:02d}", 10000, NOW - 86400 * 20 + i * 3600)
        payment("old", "BuyerOld", 10000, NOW - 86400 * 40)
        SIGS[ACCT].sort(key=lambda s: -s["blockTime"])
        SIGS[ACCT].insert(0, {"signature": "failed", "blockTime": NOW - 100, "err": {"x": 1}})
        SIGS[BUSY_ACCT] = [{"signature": f"b{i}", "blockTime": NOW - i, "err": None} for i in range(80)]
        c = cls.conn = db.connect()
        for host, owner in (("sol.example", OWNER), ("busy.example", BUSY_OWNER)):
            c.execute("INSERT INTO endpoints (resource, host, first_seen, last_seen, method, catalog_json) "
                      "VALUES (?,?,?,?,?,?)", (f"https://{host}/x", host, db.now(), db.now(), "GET", "{}"))
            c.execute("INSERT INTO probes (resource, ts, outcome, status_code, quoted_network, quoted_asset, "
                      "quoted_pay_to) VALUES (?,?,?,?,?,?,?)",
                      (f"https://{host}/x", db.now(), "healthy", 402, chain_sol.CHAIN, MINT.lower(), owner))
        c.commit()

    @classmethod
    def tearDownClass(cls):
        SERVER.shutdown()
        (config.DATA_DIR, config.DB_PATH, config.SOL_RPC_URLS, config.SOL_MIN_INTERVAL,
         config.SOL_MAX_TX, chain_sol.PAGE) = cls.saved

    def test_counts_payments_incrementally_and_skips_busy_accounts(self):
        out = chain_sol.run(self.conn, log=lambda *_: None)
        self.assertTrue(out["finished"])
        self.assertEqual(out["fetched"], 25)          # the failed one isn't fetched, the old one isn't reached
        s = chain_sol.summaries(self.conn)
        self.assertEqual(s[OWNER]["payments"], 25)
        self.assertEqual(s[OWNER]["payers"], 25)
        self.assertEqual(s[OWNER]["usd"], 0.25)
        self.assertNotIn(BUSY_OWNER, s)                 # too many transactions to read: left out
        self.assertEqual(self.conn.execute("SELECT too_busy FROM sol_accounts WHERE owner=?",
                                           (BUSY_OWNER,)).fetchone()[0], 1)
        # Next run: only the new payment is fetched.
        payment("new1", "BuyerNew", 20000, NOW - 10)
        before = CALLS["getTransaction"]
        chain_sol.run(self.conn, log=lambda *_: None)
        self.assertEqual(CALLS["getTransaction"] - before, 1)
        self.assertEqual(chain_sol.summaries(self.conn)[OWNER]["payments"], 26)
        # The board shows it under its host, address case kept.
        hosts = {h["host"]: h for h in report.onchain_by_host(self.conn)}
        self.assertEqual(hosts["sol.example"]["payments"], 26)
        self.assertEqual(hosts["sol.example"]["addresses"], [OWNER])

    def test_read_payment_ignores_outgoing(self):
        tx = json.loads(json.dumps(TXS["sig000"]))
        self.assertEqual(chain_sol.read_payment(tx, ACCT), (10000, "Buyer00"))
        self.assertEqual(chain_sol.read_payment(tx, "Buyer00Ata")[0], 0)


if __name__ == "__main__":
    unittest.main()


class TransactionVersions(unittest.TestCase):
    def setUp(self):
        self.saved = (chain_sol.rpc, dict(chain_sol.TX_VERSION))

    def tearDown(self):
        chain_sol.rpc = self.saved[0]
        chain_sol.TX_VERSION.clear()
        chain_sol.TX_VERSION.update(self.saved[1])

    def test_retries_with_the_version_the_rpc_names_and_remembers_it(self):
        seen = []

        def fake(method, params):
            v = params[1]["maxSupportedTransactionVersion"]
            seen.append(v)
            if v < 1:
                raise RuntimeError({"code": -32015, "message": "Transaction version (1) is not supported by the "
                                    "requesting client. Please try the request again with the following "
                                    "configuration parameter: \"maxSupportedTransactionVersion\": 1"})
            return {"ok": True}

        chain_sol.rpc = fake
        self.assertEqual(chain_sol.get_transaction("s1"), {"ok": True})
        self.assertEqual(chain_sol.get_transaction("s2"), {"ok": True})
        self.assertEqual(seen, [0, 1, 1])

    def test_unreadable_transaction_is_skipped_other_errors_still_raise(self):
        def unsupported(method, params):
            raise RuntimeError({"message": "Transaction version not supported"})
        chain_sol.rpc = unsupported
        self.assertIsNone(chain_sol.get_transaction("s"))

        def other(method, params):
            raise RuntimeError({"message": "Invalid param"})
        chain_sol.rpc = other
        with self.assertRaises(RuntimeError):
            chain_sol.get_transaction("s")


class MissingTransactions(unittest.TestCase):
    """A node that answers -32020 "Transaction ... not found" must not stop the whole run."""

    def setUp(self):
        self.saved = (chain_sol.rpc, config.SOL_RPC_URLS)
        config.SOL_RPC_URLS = ["http://a", "http://b"]

    def tearDown(self):
        chain_sol.rpc, config.SOL_RPC_URLS = self.saved

    def test_asks_every_rpc_then_reports_not_found(self):
        calls = []

        def missing(method, params):
            calls.append(chain_sol._state["next"])
            raise RuntimeError({"code": -32020, "message": f"Transaction {params[0]} not found"})
        chain_sol.rpc = missing
        self.assertIs(chain_sol.get_transaction("gone"), chain_sol.NOT_FOUND)
        self.assertEqual(len(calls), 2)                    # one try per RPC
        self.assertNotEqual(calls[0], calls[1])            # moved to the other node

    def test_second_rpc_has_it(self):
        n = {"i": 0}

        def flaky(method, params):
            n["i"] += 1
            if n["i"] == 1:
                raise RuntimeError({"code": -32020, "message": "Transaction x not found"})
            return {"ok": True}
        chain_sol.rpc = flaky
        self.assertEqual(chain_sol.get_transaction("x"), {"ok": True})

    def test_method_not_found_still_raises(self):
        def broken(method, params):
            raise RuntimeError({"code": -32601, "message": "Method not found"})
        chain_sol.rpc = broken
        with self.assertRaises(RuntimeError):
            chain_sol.get_transaction("x")

    def test_run_skips_the_missing_one_and_keeps_going(self):
        tmp = Path(tempfile.mkdtemp())
        saved = (config.DATA_DIR, config.DB_PATH)
        config.DATA_DIR, config.DB_PATH = tmp, tmp / "trust.db"
        try:
            conn = db.connect()
            conn.executescript(chain_sol.SCHEMA)
            for owner, acct in (("OwnA", "AcctA"), ("OwnB", "AcctB")):
                conn.execute("INSERT INTO sol_owners VALUES (?, ?)", (owner, db.now()))
                conn.execute("INSERT INTO sol_accounts (owner, account) VALUES (?, ?)", (owner, acct))
            conn.commit()
            now = int(time.time())
            sigs = {"AcctA": [{"signature": "fresh-missing", "blockTime": now - 60, "err": None},
                              {"signature": "old-missing", "blockTime": now - 5 * 86400, "err": None}],
                    "AcctB": [{"signature": "ok", "blockTime": now - 60, "err": None}]}

            def fake(method, params):
                if method == "getSignaturesForAddress":
                    return sigs[params[0]]
                if method == "getTransaction":
                    if "missing" in params[0]:
                        raise RuntimeError({"code": -32020, "message": f"Transaction {params[0]} not found"})
                    return None
                return None
            chain_sol.rpc = fake
            orig = chain_sol.tracked_owners
            chain_sol.tracked_owners = lambda c: ["OwnA", "OwnB"]
            lines = []
            try:
                chain_sol.run(conn, log=lines.append)
            finally:
                chain_sol.tracked_owners = orig
            stored = {r[0] for r in conn.execute("SELECT sig FROM sol_txs")}
            self.assertEqual(stored, {"old-missing", "ok"})   # old one written off, fresh one left to retry
            synced = dict(conn.execute("SELECT account, synced_at FROM sol_accounts").fetchall())
            self.assertIsNone(synced["AcctA"])                # not caught up while one is pending
            self.assertIsNotNone(synced["AcctB"])             # the other seller still read
            self.assertIn("2 not served by any RPC", lines[-1])
        finally:
            config.DATA_DIR, config.DB_PATH = saved


class UnknownStoppingPoint(unittest.TestCase):
    """The stored newest signature came from another node; this node answers -32020 to `until`."""

    def test_lists_without_it_and_forgets_it(self):
        tmp = Path(tempfile.mkdtemp())
        saved = (config.DATA_DIR, config.DB_PATH, chain_sol.rpc, config.SOL_RPC_URLS, chain_sol.tracked_owners)
        config.DATA_DIR, config.DB_PATH = tmp, tmp / "trust.db"
        config.SOL_RPC_URLS = ["http://only"]
        try:
            conn = db.connect()
            conn.executescript(chain_sol.SCHEMA)
            conn.execute("INSERT INTO sol_owners VALUES (?, ?)", ("OwnA", db.now()))
            conn.execute("INSERT INTO sol_accounts (owner, account, newest_sig) VALUES (?, ?, ?)",
                         ("OwnA", "AcctA", "unknown-to-this-node"))
            conn.commit()
            now = int(time.time())
            seen = []

            def fake(method, params):
                if method == "getSignaturesForAddress":
                    seen.append(dict(params[1]))
                    if params[1].get("until") == "unknown-to-this-node":
                        raise RuntimeError({"code": -32020,
                                            "message": "Transaction unknown-to-this-node not found"})
                    return [{"signature": "new1", "blockTime": now - 60, "err": None}]
                return None
            chain_sol.rpc = fake
            chain_sol.tracked_owners = lambda c: ["OwnA"]
            lines = []
            out = chain_sol.run(conn, log=lines.append)
            self.assertTrue(out["finished"])
            self.assertEqual(seen[-1].get("until"), None)       # listed again without the unknown point
            row = conn.execute("SELECT newest_sig, synced_at FROM sol_accounts").fetchone()
            self.assertEqual(row[0], "new1")                    # a point this node knows
            self.assertIsNotNone(row[1])
            self.assertIn("1 not served by any RPC", lines[-1])
        finally:
            (config.DATA_DIR, config.DB_PATH, chain_sol.rpc, config.SOL_RPC_URLS,
             chain_sol.tracked_owners) = saved


class NodeFaults(unittest.TestCase):
    """-32019 "Failed to query long-term storage; please try again" stopped whole runs on December 29, 2026."""

    def setUp(self):
        self.saved = (chain_sol.urllib.request.urlopen, chain_sol.FAULT_WAIT, config.SOL_RPC_URLS, config.SOL_MIN_INTERVAL)
        chain_sol.FAULT_WAIT = config.SOL_MIN_INTERVAL = 0
        config.SOL_RPC_URLS = ["https://one.example", "https://two.example"]
        chain_sol._state.update(last=0.0, next=0, cooldown={})
        self.asked = []

    def tearDown(self):
        chain_sol.urllib.request.urlopen, chain_sol.FAULT_WAIT, config.SOL_RPC_URLS, config.SOL_MIN_INTERVAL = self.saved

    def answer(self, reply):
        import io

        class Resp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def urlopen(req, timeout=None):
            body = json.loads(req.data)
            self.asked.append(req.full_url)
            return Resp(json.dumps(reply(req.full_url, body["method"], body["params"])).encode())
        chain_sol.urllib.request.urlopen = urlopen

    FAULT = {"error": {"code": -32019, "message": "Failed to query long-term storage; please try again"}}

    def test_the_next_node_is_asked(self):
        self.answer(lambda url, m, p: self.FAULT if "one" in url else {"result": "ok"})
        self.assertEqual(chain_sol.rpc("getTransaction", ["x"]), "ok")
        self.assertEqual(self.asked, ["https://one.example", "https://two.example"])

    def test_gives_up_on_one_request_after_two_rounds(self):
        self.answer(lambda url, m, p: self.FAULT)
        with self.assertRaises(chain_sol.Unanswered):
            chain_sol.rpc("getTransaction", ["x"])
        self.assertEqual(len(self.asked), 4)

    def test_one_stuck_address_does_not_stop_the_others(self):
        good, stuck = "GoodOwner", "BadOwner"  # the stuck one sorts first

        def reply(url, method, params):
            if method == "getTokenAccountsByOwner":
                return {"result": {"value": [{"pubkey": params[0] + "Ata"}]}}
            if method == "getSignaturesForAddress":
                if params[0] == stuck + "Ata":
                    return self.FAULT
                return {"result": [{"signature": "s1", "blockTime": NOW - 60, "err": None}]}
            return {"result": {"meta": {"err": None,
                "preTokenBalances": [{"accountIndex": 0, "mint": MINT, "owner": "Payer", "uiTokenAmount": {"amount": "900"}}],
                "postTokenBalances": [{"accountIndex": 0, "mint": MINT, "owner": "Payer", "uiTokenAmount": {"amount": "400"}},
                                      {"accountIndex": 1, "mint": MINT, "owner": good, "uiTokenAmount": {"amount": "500"}}]},
                "transaction": {"message": {"accountKeys": [{"pubkey": "PayerAta"}, {"pubkey": good + "Ata"}]}}}}
        self.answer(reply)
        owners, chain_sol.tracked_owners = chain_sol.tracked_owners, lambda conn: [stuck, good]
        said = []
        try:
            with tempfile.TemporaryDirectory() as d:
                conn = db.connect(Path(d) / "t.db")
                got = chain_sol.run(conn, log=said.append)
                counted = chain_sol.summaries(conn)
                conn.close()
        finally:
            chain_sol.tracked_owners = owners
        self.assertFalse(got["finished"])
        self.assertEqual(list(counted), [good])  # the stuck address shows no number rather than a wrong one
        self.assertEqual(counted[good]["payments"], 1)
        self.assertIn("1 put off", said[0])


class NetworkErrors(unittest.TestCase):
    """A read timeout on one RPC must not end the Solana step. Before Python 3.10 a socket
    timeout ("The read operation timed out") is an OSError but not a TimeoutError."""

    def test_old_style_socket_timeout_is_retried(self):
        import http.client
        import unittest.mock as mock

        class OldTimeout(OSError):  # what socket.timeout is on Python 3.9
            pass

        for exc in (OldTimeout("The read operation timed out"), http.client.IncompleteRead(b"")):
            calls = {"n": 0}

            def fake(req, timeout=None):
                calls["n"] += 1
                if calls["n"] == 1:
                    raise exc
                import io

                class Resp(io.BytesIO):
                    def __enter__(self): return self
                    def __exit__(self, *a): return False
                return Resp(json.dumps({"jsonrpc": "2.0", "id": 1, "result": "ok"}).encode())

            chain_sol._state.update({"last": 0.0, "next": 0, "cooldown": {}})
            with mock.patch.object(config, "SOL_RPC_URLS", ["https://a.example", "https://b.example"]), \
                    mock.patch.object(chain_sol.urllib.request, "urlopen", fake):
                self.assertEqual(chain_sol.rpc("getHealth", []), "ok")
            self.assertEqual(calls["n"], 2)
