# -*- coding: utf-8 -*-
"""Payment journals of the order follow yousentech_invoicing_payment_journal:
the user's «Customer Payments» settings for the branch, else the branch's."""

from odoo.tests import tagged

from . import test_order_billing as base


@tagged('post_install', '-at_install')
class TestPaymentJournalDefaults(base.TestOrderBilling):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        root = cls.root
        cls.company = root.company
        Journal = root['account.journal']
        cls.cash_a = Journal.create({'name': 'صندوق أ', 'code': 'WPA', 'type': 'cash', 'company_id': cls.company.id})
        cls.cash_b = Journal.create({'name': 'صندوق ب', 'code': 'WPB', 'type': 'cash', 'company_id': cls.company.id})
        cls.bank_c = Journal.create({'name': 'بنك ج', 'code': 'WPC', 'type': 'bank', 'company_id': cls.company.id})
        cls.company.write({'allowed_payment_sale_journals': [(5, 0, 0)], 'payment_sale_journal_id': False})

    def user_settings(self, allowed, default=None):
        self.root['user.journal'].search([('user_id', '=', self.user.id)]).unlink()
        return self.root['user.journal'].create({
            'user_id': self.user.id, 'company_id': self.company.id, 'journal_type': 'payment_customer',
            'allowed_journals': [(6, 0, allowed.ids)], 'default_journal_id': default.id if default else False})

    def test_no_settings_all_branch_journals(self):
        order = self.make_order()
        journals = order._wof_allowed_payment_journals()
        self.assertTrue(self.cash_a | self.cash_b | self.bank_c <= journals)

    def test_company_allowed_and_default(self):
        self.company.write({'allowed_payment_sale_journals': [(6, 0, (self.cash_b | self.bank_c).ids)],
                            'payment_sale_journal_id': self.bank_c.id})
        order = self.make_order()
        self.assertEqual(order._wof_allowed_payment_journals(), self.cash_b | self.bank_c)
        self.assertEqual(order._wof_default_payment_journal(), self.bank_c)

    def test_user_settings_win_over_company(self):
        self.company.write({'allowed_payment_sale_journals': [(6, 0, self.bank_c.ids)],
                            'payment_sale_journal_id': self.bank_c.id})
        self.user_settings(self.cash_a | self.cash_b, default=self.cash_b)
        order = self.make_order()
        self.assertEqual(order._wof_allowed_payment_journals(), self.cash_a | self.cash_b)
        self.assertEqual(order._wof_default_payment_journal(), self.cash_b)
        wizard = self.env['wof.order.payment.wizard'].with_context(default_order_id=order.id).create({'amount': 10})
        self.assertEqual(wizard.journal_id, self.cash_b)
        self.assertEqual(wizard.allowed_journal_ids, self.cash_a | self.cash_b)

    def test_user_default_only(self):
        """Only a default for the user: the branch's allowed journals plus that default."""
        self.company.write({'allowed_payment_sale_journals': [(6, 0, self.bank_c.ids)]})
        self.user_settings(self.env['account.journal'], default=self.cash_a)
        order = self.make_order()
        self.assertEqual(order._wof_allowed_payment_journals(), self.bank_c | self.cash_a)
        self.assertEqual(order._wof_default_payment_journal(), self.cash_a)

    def test_settings_of_another_branch_are_ignored(self):
        other = self.root['res.company'].create({'name': 'فرع دفاتر آخر'})
        self.root['user.journal'].create({
            'user_id': self.user.id, 'company_id': other.id, 'journal_type': 'payment_customer',
            'allowed_journals': [(6, 0, [])]})
        order = self.make_order()
        self.assertTrue(self.cash_a | self.cash_b | self.bank_c <= order._wof_allowed_payment_journals())


for _name in dir(base.TestOrderBilling):
    if _name.startswith('test_') and _name not in TestPaymentJournalDefaults.__dict__:
        setattr(TestPaymentJournalDefaults, _name, None)
