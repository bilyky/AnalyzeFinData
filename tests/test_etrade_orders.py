"""Read-only order listing: normalize_orders, list_orders paging, the client method and the CLI report."""
import datetime
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts", "monitoring"))

import etrade_orders as cli  # noqa: E402
from aether import etrade as pkg  # noqa: E402
from aether.etrade.client import ETradeClient  # noqa: E402

# 2026-11-30 10:20 ET = 15:20 UTC
FILLED_MS = int(datetime.datetime(2026, 11, 30, 15, 20, tzinfo=datetime.timezone.utc).timestamp() * 1000)
PLACED_MS = FILLED_MS - 9 * 60 * 1000


def _order(oid, status, action, sym, qty, filled, avg, limit, executed=FILLED_MS):
    return {"orderId": oid, "OrderDetail": [{
        "placedTime": PLACED_MS, "executedTime": executed, "status": status, "priceType": "LIMIT",
        "limitPrice": limit, "orderTerm": "GOOD_FOR_DAY",
        "Instrument": [{"Product": {"symbol": sym, "securityType": "EQ"}, "orderAction": action,
                        "orderedQuantity": qty, "filledQuantity": filled, "averageExecutionPrice": avg}]}]}


RESP = {"OrdersResponse": {"Order": [
    _order(1, "EXECUTED", "BUY", "RSP", 10, 10, 200, 200),
    _order(2, "EXPIRED", "SELL", "ADBE", 5, 0.0, 999, 300, executed=1767990000000),
]}}


class TestNormalize(unittest.TestCase):
    def test_rows_and_new_york_times(self):
        rows = pkg.normalize_orders(RESP)
        self.assertEqual([r["symbol"] for r in rows], ["RSP", "ADBE"])
        self.assertEqual(rows[0]["executed"], "2026-11-30 10:20")
        self.assertEqual(rows[0]["placed"], "2026-11-30 10:11")
        self.assertEqual(rows[0]["avg_price"], 200.0)

    def test_unfilled_order_drops_the_brokers_junk_fill_fields(self):
        r = pkg.normalize_orders(RESP)[1]
        self.assertEqual(r["filled"], 0.0)
        self.assertIsNone(r["avg_price"])
        self.assertIsNone(r["executed"])
        self.assertEqual(r["limit"], 300.0)

    def test_single_order_dict_and_empty(self):
        one = {"OrdersResponse": {"Order": RESP["OrdersResponse"]["Order"][0]}}
        self.assertEqual(len(pkg.normalize_orders(one)), 1)
        self.assertEqual(pkg.normalize_orders({}), [])
        self.assertEqual(pkg.normalize_orders(None), [])


class TestListOrders(unittest.TestCase):
    def test_follows_the_marker_and_passes_dates(self):
        api = mock.Mock()
        page1 = {"OrdersResponse": {"marker": "m2", "Order": [RESP["OrdersResponse"]["Order"][0]]}}
        page2 = {"OrdersResponse": {"Order": [RESP["OrdersResponse"]["Order"][1]]}}
        api.list_orders.side_effect = [page1, page2]
        with mock.patch.object(pkg, "get_orders", return_value=api):
            rows = pkg.list_orders({}, "KEY", datetime.date(2026, 11, 20), datetime.date(2026, 11, 30), env="production")
        self.assertEqual(len(rows), 2)
        self.assertEqual(api.list_orders.call_count, 2)
        first, second = api.list_orders.call_args_list
        self.assertIsNone(first.kwargs["marker"])
        self.assertEqual(second.kwargs["marker"], "m2")
        self.assertEqual(first.kwargs["from_date"], datetime.datetime(2026, 11, 20))

    def test_one_date_only_is_refused(self):
        with self.assertRaises(ValueError):
            pkg.list_orders({}, "KEY", from_date=datetime.date(2026, 11, 20))


class TestClient(unittest.TestCase):
    def test_list_is_read_only_and_delegates(self):
        c = ETradeClient("production", role="data")
        with mock.patch.object(c, "_tokens", return_value={"t": 1}), \
                mock.patch.object(pkg, "list_orders", return_value=["row"]) as lo:
            self.assertEqual(c.orders.list("KEY", status="EXPIRED"), ["row"])
        lo.assert_called_once_with({"t": 1}, "KEY", None, None, "EXPIRED", "production")
        with self.assertRaises(NotImplementedError):
            c.orders.place("KEY", {}, "tok")
        with self.assertRaises(NotImplementedError):
            c.orders.cancel("KEY", "1")


class TestCli(unittest.TestCase):
    def test_fetch_all_window_and_report(self):
        client = mock.Mock()
        client.accounts.account_keys.return_value = {"1234": "K1"}
        client.orders.list.return_value = pkg.normalize_orders(RESP)
        data = cli.fetch_all(client, 10, today=datetime.date(2026, 11, 30))
        client.orders.list.assert_called_once_with("K1", from_date=datetime.date(2026, 11, 20),
                                                   to_date=datetime.date(2026, 11, 30), status=None)
        text = cli.format_report(data)
        self.assertIn("...1234: 2 orders", text)
        self.assertIn("filled 10 @ 200 at 2026-11-30 10:20", text)
        self.assertIn("expired unfilled (limit 300)", text)
        self.assertNotIn("K1", text)


if __name__ == "__main__":
    unittest.main()
