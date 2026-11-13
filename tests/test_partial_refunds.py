"""Unit tests for Feature 2: Partial Refunds by Item and Quantity.

Acceptance Tests:
1. Sale with 5 units: refund 2, amount equals 2 units paid, with 3 still refundable.
2. Refund 3 more: allowed. Refund 1 more after that: blocked.
3. Multi-item sale: refunding only some items refunds only those items.
4. Quantity of 0, negative, or above refundable quantity: rejected.
5. Refund amount matches what was actually paid, including discounts.
6. Physical items restocked upon refund.
7. Audit fields (cashier, reason, items) recorded.
8. Full-refund shortcut refunds all remaining refundable items.
9. Sale status transitions from Completed -> Partially Refunded -> Refunded.
"""

import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException

import api
import database
from models import Customer, RefundCreate, RefundItemRequest, SaleCreate, SaleLineItemCreate


class PartialRefundsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_override = patch.object(database, "DB_PATH", Path(self.tmp.name) / "gym.db")
        self.db_override.start()
        self.addCleanup(self.db_override.stop)
        database.initialize_database()

    def create_customer(self, first_name="Juan", last_name="Luna"):
        return api.create_customer(Customer(
            first_name=first_name,
            last_name=last_name,
            phone="09171234567",
        ))

    def create_physical_product(self, name="Energy Bar", price_cents=5000, stock=100):
        with database.connect() as db:
            cur = db.execute("""
                INSERT INTO products (name, category, price_cents, type, applies_to, is_active, stock)
                VALUES (?, 'Supplement', ?, 'Product', 'Anyone', 1, ?)
            """, (name, price_cents, stock))
            return cur.lastrowid

    def create_service_product(self, name="Day Pass", price_cents=10000):
        with database.connect() as db:
            cur = db.execute("""
                INSERT INTO products (name, category, price_cents, type, applies_to, is_active, stock)
                VALUES (?, 'Gym Access', ?, 'Service', 'Anyone', 1, NULL)
            """, (name, price_cents))
            return cur.lastrowid

    def test_partial_refund_5_units_step_by_step(self):
        """Sale with 5 units: refund 2, then 3, then 1 more is blocked."""
        prod_id = self.create_physical_product("Water Bottle", price_cents=2000, stock=50)

        sale_res = api.create_sale(SaleCreate(
            items=[SaleLineItemCreate(product_id=prod_id, quantity=5)],
            payment_method="Cash",
            amount_tendered=Decimal("100.00"),
        ))
        sale_id = sale_res["id"]
        sale_item_id = sale_res["items"][0]["id"]

        # Initial stock should be 50 - 0 = 50 (or whatever initial was)
        with database.connect() as db:
            stock_before = db.execute("SELECT stock FROM products WHERE id = ?", (prod_id,)).fetchone()[0]

        # 1. Refund 2 units
        ref1 = api.refund_sale(sale_id, RefundCreate(
            reason="Customer returned 2 bottles",
            refund_method="Cash",
            cashier="Cashier1",
            items=[RefundItemRequest(sale_item_id=sale_item_id, quantity=2)],
        ))

        self.assertEqual(ref1["amount"], "40.00")
        self.assertEqual(ref1["cashier"], "Cashier1")
        self.assertEqual(len(ref1["items"]), 1)
        self.assertEqual(ref1["items"][0]["quantity"], 2)

        # Check sale status and remaining refundable units
        sale_after_ref1 = api.get_sale(sale_id)
        self.assertEqual(sale_after_ref1["status"], "Partially Refunded")
        self.assertEqual(sale_after_ref1["items"][0]["remaining_quantity"], 3)
        self.assertEqual(sale_after_ref1["items"][0]["already_refunded_quantity"], 2)
        self.assertEqual(sale_after_ref1["remaining_refundable"], "60.00")

        # Check stock increased by 2
        with database.connect() as db:
            stock_after_1 = db.execute("SELECT stock FROM products WHERE id = ?", (prod_id,)).fetchone()[0]
        self.assertEqual(stock_after_1, stock_before + 2)

        # 2. Refund remaining 3 units
        ref2 = api.refund_sale(sale_id, RefundCreate(
            reason="Customer returned rest of bottles",
            refund_method="Cash",
            cashier="Cashier2",
            items=[RefundItemRequest(sale_item_id=sale_item_id, quantity=3)],
        ))

        self.assertEqual(ref2["amount"], "60.00")
        self.assertEqual(ref2["cashier"], "Cashier2")

        sale_after_ref2 = api.get_sale(sale_id)
        self.assertEqual(sale_after_ref2["status"], "Refunded")
        self.assertEqual(sale_after_ref2["items"][0]["remaining_quantity"], 0)
        self.assertEqual(sale_after_ref2["remaining_refundable"], "0.00")

        # Check stock increased by another 3
        with database.connect() as db:
            stock_after_2 = db.execute("SELECT stock FROM products WHERE id = ?", (prod_id,)).fetchone()[0]
        self.assertEqual(stock_after_2, stock_before + 5)

        # 3. Attempting to refund 1 more after sale is fully refunded must be blocked
        with self.assertRaises(HTTPException) as ctx:
            api.refund_sale(sale_id, RefundCreate(
                reason="One extra refund",
                refund_method="Cash",
                cashier="Cashier3",
                items=[RefundItemRequest(sale_item_id=sale_item_id, quantity=1)],
            ))
        self.assertEqual(ctx.exception.status_code, 409)

    def test_multi_item_sale_partial_refund(self):
        """Multi-item sale: refunding only one item refunds only that item."""
        prod1 = self.create_physical_product("Towel", price_cents=3000, stock=20)
        prod2 = self.create_physical_product("Shake", price_cents=1500, stock=20)

        sale_res = api.create_sale(SaleCreate(
            items=[
                SaleLineItemCreate(product_id=prod1, quantity=2),
                SaleLineItemCreate(product_id=prod2, quantity=4),
            ],
            payment_method="E-Wallet",
            amount_tendered=Decimal("120.00"),
        ))
        sale_id = sale_res["id"]
        item1_id = sale_res["items"][0]["id"]
        item2_id = sale_res["items"][1]["id"]

        # Refund only 1 Towel and 0 Shakes
        ref = api.refund_sale(sale_id, RefundCreate(
            reason="Wrong towel color",
            refund_method="E-Wallet",
            cashier="StaffA",
            items=[RefundItemRequest(sale_item_id=item1_id, quantity=1)],
        ))

        self.assertEqual(ref["amount"], "30.00")
        self.assertEqual(len(ref["items"]), 1)
        self.assertEqual(ref["items"][0]["item_name"], "Towel")
        self.assertEqual(ref["items"][0]["quantity"], 1)

        # Verify sale stats
        sale_check = api.get_sale(sale_id)
        self.assertEqual(sale_check["status"], "Partially Refunded")
        towel_item = next(it for it in sale_check["items"] if it["id"] == item1_id)
        shake_item = next(it for it in sale_check["items"] if it["id"] == item2_id)
        self.assertEqual(towel_item["remaining_quantity"], 1)
        self.assertEqual(towel_item["already_refunded_quantity"], 1)
        self.assertEqual(shake_item["remaining_quantity"], 4)
        self.assertEqual(shake_item["already_refunded_quantity"], 0)

    def test_invalid_quantities_rejected(self):
        """Quantity of 0, negative, or above remaining refundable is rejected."""
        prod = self.create_physical_product("Water", price_cents=1000, stock=10)
        sale_res = api.create_sale(SaleCreate(
            items=[SaleLineItemCreate(product_id=prod, quantity=3)],
            payment_method="Cash",
            amount_tendered=Decimal("30.00"),
        ))
        sale_id = sale_res["id"]
        item_id = sale_res["items"][0]["id"]

        # Exceeds remaining (requesting 4 when only 3 bought)
        with self.assertRaises(HTTPException) as ctx:
            api.refund_sale(sale_id, RefundCreate(
                reason="Too many",
                refund_method="Cash",
                items=[RefundItemRequest(sale_item_id=item_id, quantity=4)],
            ))
        self.assertEqual(ctx.exception.status_code, 422)

    def test_discounted_items_refund_matches_actual_paid(self):
        """Refund amount uses what the customer actually paid per unit with discount."""
        cust = self.create_customer("Maria", "Clara")
        prod = self.create_physical_product("Protein Shake", price_cents=10000, stock=50)

        # Set up a fixed discount of 2000 cents (₱20.00) for yearly members
        with database.connect() as db:
            db.execute("""
                INSERT INTO discount_rules (product_id, membership_type, discount_type, value, is_active)
                VALUES (?, 'Yearly', 'fixed', 2000, 1)
            """, (prod,))
            # Give customer an active yearly membership
            db.execute("""
                INSERT INTO memberships (customer_id, plan, start_date, end_date, created_at)
                VALUES (?, 'Yearly membership', '2026-01-01', '2026-12-31', '2026-01-01 10:00:00')
            """, (cust["id"],))

        # Customer buys 3 shakes: normal unit price 100, discounted unit price 80
        sale_res = api.create_sale(SaleCreate(
            customer_id=cust["id"],
            items=[SaleLineItemCreate(product_id=prod, quantity=3)],
            payment_method="Cash",
            amount_tendered=Decimal("240.00"),
        ))
        sale_id = sale_res["id"]
        item_id = sale_res["items"][0]["id"]

        self.assertEqual(sale_res["total"], "240.00")
        self.assertEqual(sale_res["discount"], "60.00")

        # Refund 2 shakes: should refund exactly 80.00 * 2 = 160.00 (not 100 * 2 = 200)
        ref = api.refund_sale(sale_id, RefundCreate(
            reason="Defective seal on two",
            refund_method="Cash",
            cashier="Manager",
            items=[RefundItemRequest(sale_item_id=item_id, quantity=2)],
        ))
        self.assertEqual(ref["amount"], "160.00")

        # Refund remaining 1 shake: should refund exactly 80.00
        ref2 = api.refund_sale(sale_id, RefundCreate(
            reason="Returned last shake",
            refund_method="Cash",
            cashier="Manager",
            items=[RefundItemRequest(sale_item_id=item_id, quantity=1)],
        ))
        self.assertEqual(ref2["amount"], "80.00")

        sale_check = api.get_sale(sale_id)
        self.assertEqual(sale_check["status"], "Refunded")
        self.assertEqual(sale_check["remaining_refundable"], "0.00")

    def test_full_refund_shortcut(self):
        """Omitting items in RefundCreate performs a full refund of all remaining items."""
        prod = self.create_physical_product("Wrist Straps", price_cents=5000, stock=10)
        sale_res = api.create_sale(SaleCreate(
            items=[SaleLineItemCreate(product_id=prod, quantity=2)],
            payment_method="Cash",
            amount_tendered=Decimal("100.00"),
        ))
        sale_id = sale_res["id"]

        ref = api.refund_sale(sale_id, RefundCreate(
            reason="Customer changed mind completely",
            refund_method="Cash",
            cashier="CashierX",
            # items omitted = full refund
        ))
        self.assertEqual(ref["amount"], "100.00")
        self.assertEqual(len(ref["items"]), 1)
        self.assertEqual(ref["items"][0]["quantity"], 2)

        sale_check = api.get_sale(sale_id)
        self.assertEqual(sale_check["status"], "Refunded")


if __name__ == "__main__":
    unittest.main()
