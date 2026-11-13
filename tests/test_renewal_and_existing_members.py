"""Unit tests for Membership and Monthly Renewal Rules and Existing Members List.

Covers all required acceptance tests:
- Membership expiring in 22 days: renewal blocked.
- Membership expiring in 21 days and in 1 day: renewal allowed.
- Monthly expiring in 8 days: renewal blocked.
- Monthly expiring in 7 days and in 1 day: renewal allowed.
- Direct API call outside the window: rejected by the server.
- Member with only an expired monthly: appears in the list.
- Member with an active monthly or active membership: does not appear.
- Member who never purchased anything: does not appear.
- Member with both active monthly and active membership: does not appear.
- Member whose plan just expired: treated as not active, appears in list.
- Already-expired members: blocked from renewal.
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
from models import Customer, Membership, is_valid_name, ph_today


class RenewalAndExistingMembersTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_override = patch.object(database, "DB_PATH", Path(self.tmp.name) / "gym.db")
        self.db_override.start()
        self.addCleanup(self.db_override.stop)
        database.initialize_database()

    def create_customer(self, first_name="John", last_name="Doe", phone="09171234567"):
        return api.create_customer(Customer(
            first_name=first_name,
            last_name=last_name,
            phone=phone,
        ))

    def insert_membership(self, customer_id, plan, start_date, end_date):
        with database.connect() as db:
            cur = db.execute(
                """INSERT INTO memberships (customer_id, plan, start_date, end_date, created_at)
                   VALUES (?, ?, ?, ?, datetime('now', 'localtime'))""",
                (customer_id, plan, start_date.isoformat(), end_date.isoformat())
            )
            return cur.lastrowid

    # ------------------ RULE 1: RENEWAL WINDOW ------------------

    def test_membership_expiring_in_22_days_renewal_blocked(self):
        """Membership expiring in 22 days: renewal blocked."""
        c = self.create_customer(first_name="Yearly", last_name="TwentyTwo", phone="09170000001")
        today = ph_today()
        # Active from 10 days ago, expires in 22 days
        self.insert_membership(c["id"], "Yearly membership", today - timedelta(days=10), today + timedelta(days=22))

        # Check eligibility in customers endpoint
        cust = api.get_customer(c["id"])
        self.assertFalse(cust["can_renew_yearly"])
        self.assertNotIn(c["id"], [r["id"] for r in api.list_customers(eligibility="renew_yearly")])

        # Check server rejection on direct renewal API call
        with self.assertRaises(HTTPException) as ctx:
            api.renew_membership_record(Membership(
                customer_id=c["id"],
                plan="Yearly membership",
                start_date=today + timedelta(days=22),
                end_date=today + timedelta(days=22 + 365),
                method="Cash",
                amount_tendered=Decimal("300.00"),
            ))
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIn("only allowed within 21 days", ctx.exception.detail)

    def test_membership_expiring_in_21_days_and_in_1_day_renewal_allowed(self):
        """Membership expiring in 21 days and in 1 day: renewal allowed."""
        today = ph_today()

        # Customer 1: expiring in exactly 21 days (boundary day)
        c21 = self.create_customer(first_name="Yearly", last_name="TwentyOne", phone="09170000002")
        self.insert_membership(c21["id"], "Yearly membership", today - timedelta(days=10), today + timedelta(days=21))

        cust21 = api.get_customer(c21["id"])
        self.assertTrue(cust21["can_renew_yearly"])
        self.assertIn(c21["id"], [r["id"] for r in api.list_customers(eligibility="renew_yearly")])

        res21 = api.renew_membership_record(Membership(
            customer_id=c21["id"],
            plan="Yearly membership",
            start_date=today + timedelta(days=21),
            end_date=today + timedelta(days=21 + 365),
            method="Cash",
            amount_tendered=Decimal("300.00"),
        ))
        self.assertIsNotNone(res21["id"])

        # Customer 2: expiring in 1 day
        c1 = self.create_customer(first_name="Yearly", last_name="OneDay", phone="09170000003")
        self.insert_membership(c1["id"], "Yearly membership", today - timedelta(days=364), today + timedelta(days=1))

        cust1 = api.get_customer(c1["id"])
        self.assertTrue(cust1["can_renew_yearly"])
        self.assertIn(c1["id"], [r["id"] for r in api.list_customers(eligibility="renew_yearly")])

        res1 = api.renew_membership_record(Membership(
            customer_id=c1["id"],
            plan="Yearly membership",
            start_date=today + timedelta(days=1),
            end_date=today + timedelta(days=1 + 365),
            method="Cash",
            amount_tendered=Decimal("300.00"),
        ))
        self.assertIsNotNone(res1["id"])

    def test_monthly_expiring_in_8_days_renewal_blocked(self):
        """Monthly expiring in 8 days: renewal blocked."""
        c = self.create_customer(first_name="Monthly", last_name="EightDays", phone="09170000004")
        today = ph_today()
        self.insert_membership(c["id"], "Monthly session", today - timedelta(days=22), today + timedelta(days=8))

        cust = api.get_customer(c["id"])
        self.assertFalse(cust["can_renew_monthly"])
        self.assertNotIn(c["id"], [r["id"] for r in api.list_customers(eligibility="renew_monthly")])

        with self.assertRaises(HTTPException) as ctx:
            api.renew_membership_record(Membership(
                customer_id=c["id"],
                plan="Monthly session",
                start_date=today + timedelta(days=8),
                end_date=today + timedelta(days=8 + 30),
                method="Cash",
                amount_tendered=Decimal("1200.00"),
            ))
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIn("only allowed within 7 days", ctx.exception.detail)

    def test_monthly_expiring_in_7_days_and_in_1_day_renewal_allowed(self):
        """Monthly expiring in 7 days and in 1 day: renewal allowed."""
        today = ph_today()

        # Customer 1: expiring in 7 days (boundary day)
        c7 = self.create_customer(first_name="Monthly", last_name="SevenDays", phone="09170000005")
        self.insert_membership(c7["id"], "Monthly session", today - timedelta(days=23), today + timedelta(days=7))

        cust7 = api.get_customer(c7["id"])
        self.assertTrue(cust7["can_renew_monthly"])
        self.assertIn(c7["id"], [r["id"] for r in api.list_customers(eligibility="renew_monthly")])

        res7 = api.renew_membership_record(Membership(
            customer_id=c7["id"],
            plan="Monthly session",
            start_date=today + timedelta(days=7),
            end_date=today + timedelta(days=7 + 30),
            method="Cash",
            amount_tendered=Decimal("1200.00"),
        ))
        self.assertIsNotNone(res7["id"])

        # Customer 2: expiring in 1 day
        c1 = self.create_customer(first_name="Monthly", last_name="OneDay", phone="09170000006")
        self.insert_membership(c1["id"], "Monthly session", today - timedelta(days=29), today + timedelta(days=1))

        cust1 = api.get_customer(c1["id"])
        self.assertTrue(cust1["can_renew_monthly"])
        self.assertIn(c1["id"], [r["id"] for r in api.list_customers(eligibility="renew_monthly")])

        res1 = api.renew_membership_record(Membership(
            customer_id=c1["id"],
            plan="Monthly session",
            start_date=today + timedelta(days=1),
            end_date=today + timedelta(days=1 + 30),
            method="Cash",
            amount_tendered=Decimal("1200.00"),
        ))
        self.assertIsNotNone(res1["id"])

    def test_direct_api_call_outside_window_rejected(self):
        """Direct API call outside the window: rejected by the server."""
        today = ph_today()
        c = self.create_customer(first_name="Direct", last_name="Caller", phone="09170000007")
        self.insert_membership(c["id"], "Yearly membership", today, today + timedelta(days=60))

        with self.assertRaises(HTTPException) as ctx:
            api.renew_membership_record(Membership(
                customer_id=c["id"],
                plan="Yearly membership",
                start_date=today + timedelta(days=60),
                end_date=today + timedelta(days=60 + 365),
                method="Cash",
                amount_tendered=Decimal("300.00"),
            ))
        self.assertEqual(ctx.exception.status_code, 400)

    def test_already_expired_member_renewal_blocked(self):
        """Already-expired members: blocked from renewal."""
        today = ph_today()
        c = self.create_customer(first_name="Expired", last_name="Member", phone="09170000008")
        self.insert_membership(c["id"], "Yearly membership", today - timedelta(days=400), today - timedelta(days=35))

        cust = api.get_customer(c["id"])
        self.assertFalse(cust["can_renew_yearly"])
        self.assertNotIn(c["id"], [r["id"] for r in api.list_customers(eligibility="renew_yearly")])

        with self.assertRaises(HTTPException) as ctx:
            api.renew_membership_record(Membership(
                customer_id=c["id"],
                plan="Yearly membership",
                start_date=today,
                end_date=today + timedelta(days=365),
                method="Cash",
                amount_tendered=Decimal("300.00"),
            ))
        self.assertEqual(ctx.exception.status_code, 400)

    def test_expiry_on_today_renewal_allowed(self):
        """Expiry on the expiry date (day 0): renewal allowed."""
        today = ph_today()
        c = self.create_customer(first_name="Today", last_name="Expiry", phone="09170000009")
        self.insert_membership(c["id"], "Monthly session", today - timedelta(days=30), today)

        cust = api.get_customer(c["id"])
        self.assertTrue(cust["can_renew_monthly"])
        self.assertIn(c["id"], [r["id"] for r in api.list_customers(eligibility="renew_monthly")])

    # ------------------ RULE 2: EXISTING MEMBERS LIST ------------------

    def test_member_with_only_expired_monthly_appears_in_list(self):
        """Member with only an expired monthly: appears in the list."""
        today = ph_today()
        c = self.create_customer(first_name="Expired", last_name="MonthlyOnly", phone="09170000010")
        self.insert_membership(c["id"], "Monthly session", today - timedelta(days=60), today - timedelta(days=30))

        existing = api.list_customers(eligibility="existing_members")
        self.assertIn(c["id"], [r["id"] for r in existing])

    def test_member_with_active_monthly_does_not_appear(self):
        """Member with an active monthly: does not appear in existing members list."""
        today = ph_today()
        c = self.create_customer(first_name="Active", last_name="MonthlyOnly", phone="09170000011")
        self.insert_membership(c["id"], "Monthly session", today - timedelta(days=5), today + timedelta(days=25))

        existing = api.list_customers(eligibility="existing_members")
        self.assertNotIn(c["id"], [r["id"] for r in existing])

    def test_member_with_active_membership_does_not_appear(self):
        """Member with an active membership: does not appear in existing members list."""
        today = ph_today()
        c = self.create_customer(first_name="Active", last_name="YearlyOnly", phone="09170000012")
        self.insert_membership(c["id"], "Yearly membership", today - timedelta(days=100), today + timedelta(days=265))

        existing = api.list_customers(eligibility="existing_members")
        self.assertNotIn(c["id"], [r["id"] for r in existing])

    def test_member_with_both_active_monthly_and_active_membership_hidden(self):
        """A member with both an active monthly and an active membership is hidden from the list."""
        today = ph_today()
        c = self.create_customer(first_name="Both", last_name="Active", phone="09170000013")
        self.insert_membership(c["id"], "Yearly membership", today - timedelta(days=50), today + timedelta(days=315))
        self.insert_membership(c["id"], "Monthly session", today - timedelta(days=5), today + timedelta(days=25))

        existing = api.list_customers(eligibility="existing_members")
        self.assertNotIn(c["id"], [r["id"] for r in existing])

    def test_member_who_never_purchased_anything_does_not_appear(self):
        """Member who never purchased anything: does not appear in existing members list."""
        c = self.create_customer(first_name="Fresh", last_name="NeverBought", phone="09170000014")

        existing = api.list_customers(eligibility="existing_members")
        self.assertNotIn(c["id"], [r["id"] for r in existing])

    def test_member_with_both_expired_plans_appears_in_list(self):
        """Member with both expired monthly and expired membership: appears in list."""
        today = ph_today()
        c = self.create_customer(first_name="Double", last_name="Expired", phone="09170000015")
        self.insert_membership(c["id"], "Yearly membership", today - timedelta(days=700), today - timedelta(days=335))
        self.insert_membership(c["id"], "Monthly session", today - timedelta(days=100), today - timedelta(days=70))

        existing = api.list_customers(eligibility="existing_members")
        self.assertIn(c["id"], [r["id"] for r in existing])

    def test_member_whose_plan_expired_yesterday_appears_in_list(self):
        """Member whose plan just expired is treated as not active, so they appear in the list."""
        today = ph_today()
        c = self.create_customer(first_name="Just", last_name="Expired", phone="09170000016")
        self.insert_membership(c["id"], "Monthly session", today - timedelta(days=31), today - timedelta(days=1))

        cust = api.get_customer(c["id"])
        self.assertEqual(cust["monthly_status"], "Expired")
        self.assertFalse(cust["can_renew_monthly"])

        existing = api.list_customers(eligibility="existing_members")
        self.assertIn(c["id"], [r["id"] for r in existing])

    def test_empty_state_when_active_memberships_outside_window(self):
        """When memberships exist but none are in renewal window, renewal list is empty and active list is non-empty."""
        today = ph_today()
        c = self.create_customer(first_name="Active", last_name="Future", phone="09170000017")
        self.insert_membership(c["id"], "Yearly membership", today - timedelta(days=10), today + timedelta(days=100))

        # Active memberships exist
        active_mems = api.list_memberships(status="active", plan="Yearly membership")
        self.assertEqual(len(active_mems), 1)

        # None in renewal window
        renewable = api.list_customers(eligibility="renew_yearly")
        self.assertEqual(len(renewable), 0)

    # ------------------ NAME LENGTH VALIDATION ------------------

    def test_single_character_name_rejected(self):
        """Customer with 1-character first or last name must be rejected."""
        from pydantic import ValidationError

        with self.assertRaises(ValidationError):
            Customer(first_name="a", last_name="Doe", phone="09170000018")

        with self.assertRaises(ValidationError):
            Customer(first_name="John", last_name="d", phone="09170000019")

        self.assertFalse(is_valid_name("a"))
        self.assertFalse(is_valid_name("d"))

    def test_two_character_name_accepted(self):
        """Customer with 2 or more characters for first and last name is accepted."""
        c = Customer(first_name="Ed", last_name="Li", phone="09170000020")
        self.assertEqual(c.first_name, "Ed")
        self.assertEqual(c.last_name, "Li")
        self.assertTrue(is_valid_name("Ed"))
        self.assertTrue(is_valid_name("Li"))

        created = api.create_customer(c)
        self.assertGreater(created["id"], 0)

    # ------------------ FEATURE 1: ONE RECORD PER MEMBERSHIP ------------------

    def test_feature1_cancel_active_shows_cancelled_one_row(self):
        """Cancel an Active membership: the record shows Cancelled, with one row in the list."""
        today = ph_today()
        c = self.create_customer(first_name="Cancel", last_name="Test", phone="09170000030")
        mem_id = self.insert_membership(c["id"], "Yearly membership", today, today + timedelta(days=365))

        # Cancel it
        api.cancel_membership_record(mem_id)

        all_mems = api.list_memberships(status="all", plan="Yearly membership")
        c_mems = [m for m in all_mems if m["customer_id"] == c["id"]]
        self.assertEqual(len(c_mems), 1)
        self.assertEqual(c_mems[0]["status"], "Cancelled")
        self.assertEqual(c_mems[0]["id"], mem_id)

        active_mems = api.list_memberships(status="active", plan="Yearly membership")
        self.assertNotIn(c["id"], [m["customer_id"] for m in active_mems])

        expired_mems = api.list_memberships(status="expired", plan="Yearly membership")
        self.assertNotIn(c["id"], [m["customer_id"] for m in expired_mems])

    def test_feature1_reactivate_shows_active_same_id_one_row(self):
        """Reactivate it: the same ID shows Active, with one row in the list."""
        from models import MembershipRegistration
        today = ph_today()
        c = self.create_customer(first_name="Reactivate", last_name="Test", phone="09170000031")
        mem_id = self.insert_membership(c["id"], "Yearly membership", today - timedelta(days=10), today + timedelta(days=355))

        # Cancel it
        api.cancel_membership_record(mem_id)

        # Reactivate it via registration
        res = api.create_membership(MembershipRegistration(
            customer_id=c["id"],
            plan="Yearly membership",
            start_date=today,
            end_date=today + timedelta(days=365),
            method="Cash",
            amount_tendered=Decimal("300.00"),
        ))

        # Must return the SAME membership ID
        self.assertEqual(res["id"], mem_id)

        # Only one row in list, and it shows Active
        all_mems = api.list_memberships(status="all", plan="Yearly membership")
        c_mems = [m for m in all_mems if m["customer_id"] == c["id"]]
        self.assertEqual(len(c_mems), 1)
        self.assertEqual(c_mems[0]["status"], "Active")
        self.assertEqual(c_mems[0]["id"], mem_id)

        with database.connect() as db:
            count = db.execute("SELECT COUNT(*) FROM memberships WHERE customer_id = ?", (c["id"],)).fetchone()[0]
            self.assertEqual(count, 1)

    def test_feature1_repeated_cancel_reactivate_record_count_never_increases(self):
        """Cancel and reactivate repeatedly: the record count never increases."""
        from models import MembershipRegistration
        today = ph_today()
        c = self.create_customer(first_name="Loop", last_name="Customer", phone="09170000032")
        mem_id = self.insert_membership(c["id"], "Yearly membership", today, today + timedelta(days=365))

        for i in range(5):
            api.cancel_membership_record(mem_id)
            res = api.create_membership(MembershipRegistration(
                customer_id=c["id"],
                plan="Yearly membership",
                start_date=today,
                end_date=today + timedelta(days=365),
                method="Cash",
                amount_tendered=Decimal("300.00"),
            ))
            self.assertEqual(res["id"], mem_id)

            with database.connect() as db:
                count = db.execute("SELECT COUNT(*) FROM memberships WHERE customer_id = ?", (c["id"],)).fetchone()[0]
                self.assertEqual(count, 1)

    def test_feature1_renew_updates_same_record_in_place(self):
        """Renewing an active membership updates the same record; record count stays 1."""
        today = ph_today()
        c = self.create_customer(first_name="RenewInPlace", last_name="Customer", phone="09170000033")
        mem_id = self.insert_membership(c["id"], "Yearly membership", today - timedelta(days=360), today + timedelta(days=5))

        res = api.renew_membership_record(Membership(
            customer_id=c["id"],
            plan="Yearly membership",
            start_date=today + timedelta(days=5),
            end_date=today + timedelta(days=5 + 365),
            method="Cash",
            amount_tendered=Decimal("300.00"),
        ))
        self.assertEqual(res["id"], mem_id)

        with database.connect() as db:
            count = db.execute("SELECT COUNT(*) FROM memberships WHERE customer_id = ?", (c["id"],)).fetchone()[0]
            self.assertEqual(count, 1)


if __name__ == "__main__":
    unittest.main()
