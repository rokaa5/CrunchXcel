"""Unit tests for Feature 3: Visits History and Daily Sessions.

Acceptance tests:
1. Active monthly customer visits: logged as covered, with no daily session sale and no revenue.
2. Expired monthly customer visits: free check-in rejected; asked to buy a daily session.
3. Walk-in customer with no plan: free check-in rejected; daily session required.
4. Cancelled plan: not treated as active; free check-in rejected.
5. Multiple visits per day: logged separately with timestamps.
6. Visit history shows date, customer, and how each visit was covered (monthly or daily session).
"""

import tempfile
import unittest
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException

import api
import database
from models import Customer, DailySessionCreate, ph_today


class VisitsAndDailySessionsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_override = patch.object(database, "DB_PATH", Path(self.tmp.name) / "gym.db")
        self.db_override.start()
        self.addCleanup(self.db_override.stop)
        database.initialize_database()

    def create_customer(self, first_name="Maria", last_name="Santos"):
        return api.create_customer(Customer(
            first_name=first_name,
            last_name=last_name,
            phone="09181234567",
        ))

    def insert_membership(self, customer_id, plan, start_date, end_date, cancelled_at=None):
        with database.connect() as db:
            cur = db.execute(
                """INSERT INTO memberships (customer_id, plan, start_date, end_date, cancelled_at, created_at)
                   VALUES (?, ?, ?, ?, ?, '2026-01-01 10:00:00')""",
                (customer_id, plan, start_date, end_date, cancelled_at),
            )
            return cur.lastrowid

    def test_active_monthly_check_in_creates_no_sale(self):
        """Active monthly customer visits: logged as covered, no sale created, no revenue entry."""
        cust = self.create_customer("Ana", "Reyes")
        today = ph_today()
        # Active monthly session
        self.insert_membership(cust["id"], "Monthly session", (today - timedelta(days=5)).isoformat(), (today + timedelta(days=25)).isoformat())

        sales_count_before = api.list_sales()
        res = api.check_in_customer(cust["id"])

        self.assertEqual(res["covered_by"], "monthly")
        self.assertEqual(res["covered_by_display"], "Monthly Session")
        self.assertIsNone(res["sale_id"])

        # Verify no sale was created in the database
        sales_count_after = api.list_sales()
        self.assertEqual(len(sales_count_before), len(sales_count_after))

        # Verify visit history shows the visit and how it was covered
        visits = api.get_customer_visits(cust["id"])
        self.assertEqual(len(visits), 1)
        self.assertEqual(visits[0]["covered_by"], "monthly")
        self.assertEqual(visits[0]["covered_by_display"], "Monthly Session")
        self.assertIsNone(visits[0]["sale_id"])

    def test_expired_monthly_requires_daily_session(self):
        """Expired monthly: free check-in rejected; customer must buy daily session."""
        cust = self.create_customer("Carlos", "Tan")
        today = ph_today()
        # Expired yesterday
        self.insert_membership(cust["id"], "Monthly session", (today - timedelta(days=35)).isoformat(), (today - timedelta(days=1)).isoformat())

        with self.assertRaises(HTTPException) as ctx:
            api.check_in_customer(cust["id"])
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIn("daily session purchase is required", ctx.exception.detail)

    def test_walk_in_with_no_plan_requires_daily_session(self):
        """Walk-in with no plan: free check-in rejected; daily session required."""
        cust = self.create_customer("Walkin", "User")

        with self.assertRaises(HTTPException) as ctx:
            api.check_in_customer(cust["id"])
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIn("daily session purchase is required", ctx.exception.detail)

    def test_cancelled_monthly_not_treated_as_active(self):
        """Cancelled monthly plan: not treated as active; free check-in rejected."""
        cust = self.create_customer("Danilo", "Cruz")
        today = ph_today()
        # Cancelled plan
        self.insert_membership(
            cust["id"],
            "Monthly session",
            (today - timedelta(days=2)).isoformat(),
            (today + timedelta(days=28)).isoformat(),
            cancelled_at="2026-11-10 12:00:00",
        )

        with self.assertRaises(HTTPException) as ctx:
            api.check_in_customer(cust["id"])
        self.assertEqual(ctx.exception.status_code, 400)

    def test_multiple_visits_per_day_logged_separately(self):
        """A customer can visit multiple times per day; each is logged with its own timestamp."""
        cust = self.create_customer("Elena", "Gomez")
        today = ph_today()
        self.insert_membership(cust["id"], "Monthly session", today.isoformat(), (today + timedelta(days=30)).isoformat())

        v1 = api.check_in_customer(cust["id"])
        v2 = api.check_in_customer(cust["id"])

        visits = api.get_customer_visits(cust["id"])
        self.assertEqual(len(visits), 2)
        self.assertNotEqual(v1["id"], v2["id"])

    def test_daily_session_sale_logs_visit_with_daily_session_coverage(self):
        """Purchasing a daily session logs visit covered by 'daily_session'."""
        cust = self.create_customer("Fernando", "Perez")

        sale = api.create_daily_session(DailySessionCreate(
            customer_id=cust["id"],
            payment_method="Cash",
            amount_tendered=Decimal("100.00"),
        ))

        visits = api.get_customer_visits(cust["id"])
        self.assertEqual(len(visits), 1)
        self.assertEqual(visits[0]["covered_by"], "daily_session")
        self.assertEqual(visits[0]["covered_by_display"], "Daily Session")
        self.assertEqual(visits[0]["sale_id"], sale["id"])
        self.assertEqual(visits[0]["receipt_no"], sale["receipt_no"])


if __name__ == "__main__":
    unittest.main()
