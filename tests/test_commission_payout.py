# -*- coding: utf-8 -*-
"""Payout of technician commissions: batch or one technician, journal entries, cancel, rights."""

from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged

from . import test_commission_ledger as base


@tagged('post_install', '-at_install')
class TestCommissionPayout(base.TestCommissionLedger):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        root = cls.root
        cls.user.groups_id = [(4, root.ref('yousentech_wo_v4.group_wo_commission_payout').id),
                              (4, root.ref('account.group_account_manager').id)]
        company = cls.env.company
        Account = root['account.account']
        cls.expense = Account.create({'name': 'مصروف عمولات الفنيين', 'code': 'WOF6101', 'account_type': 'expense',
                                      'company_id': company.id})
        cls.salary_accounts = Account.create([
            {'name': 'راتب أحمد', 'code': 'WOF2201', 'account_type': 'liability_current', 'company_id': company.id},
            {'name': 'راتب صالح', 'code': 'WOF2202', 'account_type': 'liability_current', 'company_id': company.id},
        ])
        cls.cash_journal = root['account.journal'].search(
            [('company_id', '=', company.id), ('type', '=', 'cash')], limit=1) or root['account.journal'].create(
            {'name': 'صندوق العمولات', 'code': 'WCSH', 'type': 'cash', 'company_id': company.id})
        cls.salary_journal = root['account.journal'].create(
            {'name': 'رواتب', 'code': 'WSAL', 'type': 'general', 'company_id': company.id})

    def payout(self, **values):
        return self.env['wof.commission.payout'].create(dict({'date_to': '2099-12-31'}, **values))

    def set_entry(self, mode='entry'):
        self.profile.wof_flow_apply('set', {
            'commission_payout_entry': mode, 'commission_expense_account_id': self.expense.id,
            'commission_cash_journal_id': self.cash_journal.id, 'commission_salary_journal_id': self.salary_journal.id})
        self.addCleanup(self.profile.wof_flow_apply, 'set', {'commission_payout_entry': 'none'})

    def delivered_order(self):
        order = self.make_order()
        self.deliver(order)
        return order

    # ------------------------------------------------------------ loading
    def test_batch_payout_without_entry(self):
        order = self.delivered_order()
        pending = self.make_order()
        self.to_ready(pending)  # pending commissions are not paid
        payout = self.payout(reference='سند 15')
        self.assertEqual({line.employee_id.name: line.amount for line in payout.line_ids},
                         {'فني أحمد': 50.0, 'فني صالح': 50.0})
        self.assertEqual(payout.amount_total, 100.0)
        payout.action_confirm()
        self.assertEqual(payout.state, 'confirmed')
        self.assertFalse(payout.move_id)
        paid = self.entries(order, ('paid',))
        self.assertEqual(len(paid), 2)
        self.assertEqual(paid.payout_id, payout)
        self.assertEqual(set(self.entries(pending).mapped('state')), {'pending'})
        # Nothing left: a new payout finds nothing.
        with self.assertRaises(ValidationError):
            self.payout().action_confirm()

    def test_one_technician_and_no_double_payout(self):
        self.delivered_order()
        mine = self.payout(employee_id=self.techs[0].id)
        self.assertEqual(mine.line_ids.employee_id, self.techs[0])
        # A second draft does not take what the first draft holds.
        other = self.payout()
        self.assertEqual(other.line_ids.employee_id, self.techs[1])
        mine.action_confirm()
        other.action_confirm()
        self.assertEqual(sum(self.ledger.search([('payout_id', 'in', (mine | other).ids)]).mapped('amount')), 100.0)

    def test_date_limit(self):
        self.delivered_order()
        early = self.payout(date_to='2000-01-01')
        self.assertFalse(early.line_ids)
        early.write({'date_to': '2099-12-31'})
        self.assertEqual(early.amount_total, 100.0)

    def test_refund_after_payout_is_deducted_next_time(self):
        order = self.delivered_order()
        invoice = self.invoice(order)
        first = self.payout()
        first.action_confirm()
        self.refund(invoice, quantity=0.5)  # -25 each, after payment
        second_order = self.delivered_order()
        second = self.payout()
        self.assertEqual({line.employee_id.name: line.amount for line in second.line_ids},
                         {'فني أحمد': 25.0, 'فني صالح': 25.0})
        self.assertEqual(second.line_ids[0].deduction_amount, -25.0)
        second.action_confirm()
        self.assertEqual(set(self.entries(second_order).mapped('state')), {'paid'})

    def test_negative_balance_carries_forward(self):
        order = self.delivered_order()
        invoice = self.invoice(order)
        self.payout().action_confirm()
        self.refund(invoice)  # -50 each, nothing new
        empty = self.payout()
        self.assertFalse(empty.line_ids)
        self.assertIn('فني أحمد: -50.00', empty.skipped_note)
        empty.unlink()
        self.delivered_order()
        self.delivered_order()  # +100 each
        payout = self.payout()
        self.assertEqual(payout.amount_total, 100.0)  # 2 x 50 new, less 50 returned, per technician

    def test_refund_undone_after_its_deduction_was_paid(self):
        order = self.delivered_order()
        invoice = self.invoice(order)
        self.payout().action_confirm()
        refund = self.refund(invoice, quantity=0.5)
        self.delivered_order()
        self.payout().action_confirm()  # 50 new less 25 returned, per technician
        refund.button_draft()  # the return is cancelled: the 25 come back
        back = self.payout()
        self.assertEqual({line.employee_id.name: line.amount for line in back.line_ids},
                         {'فني أحمد': 25.0, 'فني صالح': 25.0})
        refund.action_post()  # returned again: nets out with the give-back
        again = self.payout()
        self.assertFalse(again.line_ids)
        refund.button_draft()
        refund.action_post()
        self.assertEqual(round(sum(self.entries(order).mapped('amount')), 2), 50.0)

    # ------------------------------------------------------------ accounting
    def test_cash_entry_and_cancel(self):
        self.set_entry()
        order = self.delivered_order()
        payout = self.payout()
        self.assertEqual(payout.journal_id, self.cash_journal)
        payout.action_confirm()
        move = payout.move_id
        self.assertEqual(move.state, 'posted')
        self.assertEqual(move.journal_id, self.cash_journal)
        debit = move.line_ids.filtered(lambda aml: aml.debit)
        self.assertEqual((debit.account_id, debit.debit), (self.expense, 100.0))
        credit = move.line_ids.filtered(lambda aml: aml.credit)
        self.assertEqual((credit.account_id, credit.credit), (self.cash_journal.default_account_id, 100.0))
        with self.assertRaises(UserError):
            payout.write({'date_to': '2099-12-30'})
        with self.assertRaises(UserError):
            payout.unlink()
        wizard = self.env['wof.commission.payout.cancel.wizard'].create({'payout_id': payout.id, 'reason': 'خطأ'})
        wizard.action_confirm()
        self.assertEqual(payout.state, 'cancelled')
        self.assertEqual(payout.reverse_move_id.state, 'posted')
        self.assertEqual(set(self.entries(order).mapped('state')), {'approved'})
        self.assertFalse(self.entries(order).payout_id)
        again = self.payout()
        self.assertEqual(again.amount_total, 100.0)

    def test_salary_entry_per_technician(self):
        self.set_entry()
        self.delivered_order()
        payout = self.payout(method='salary')
        self.assertEqual(payout.journal_id, self.salary_journal)
        with self.assertRaises(ValidationError) as error:
            payout.action_confirm()
        self.assertIn('فني أحمد', str(error.exception))
        self.assertEqual(payout.state, 'draft')
        for tech, account in zip(self.techs, self.salary_accounts):
            tech.wof_salary_account_id = account
        payout.action_confirm()
        credits = payout.move_id.line_ids.filtered(lambda aml: aml.credit)
        self.assertEqual({aml.account_id: aml.credit for aml in credits},
                         {self.salary_accounts[0]: 50.0, self.salary_accounts[1]: 50.0})
        self.assertEqual(payout.move_id.journal_id, self.salary_journal)

    def test_entry_needs_expense_account(self):
        self.profile.wof_flow_apply('set', {'commission_payout_entry': 'entry'})
        self.addCleanup(self.profile.wof_flow_apply, 'set', {'commission_payout_entry': 'none'})
        self.delivered_order()
        payout = self.payout(journal_id=self.cash_journal.id)
        with self.assertRaises(ValidationError):
            payout.action_confirm()
        self.assertEqual(payout.state, 'draft')
        self.assertFalse(self.ledger.search([('state', '=', 'paid')]))

    def test_settings_validate_branch_accounts(self):
        with self.assertRaises(ValidationError):
            self.profile.wof_flow_apply('set', {'commission_salary_journal_id': self.cash_journal.id})
        snap = self.profile.wof_flow_apply('set', {'commission_cash_journal_id': self.cash_journal.id})
        self.assertEqual(snap['payout']['cash_journal_id'], self.cash_journal.id)

    # ------------------------------------------------------------ rights
    def test_confirm_needs_the_right(self):
        self.delivered_order()
        manager = self.root['res.users'].with_context(no_reset_password=True).create({
            'name': 'مدير بلا صلاحية صرف', 'login': 'wof_payout_manager', 'email': 'pm@example.com',
            'groups_id': [(6, 0, [self.root.ref('yousentech_wo_v4.group_wo_manager').id])]})
        payout = self.env['wof.commission.payout'].with_user(manager).create({'date_to': '2099-12-31'})
        self.assertEqual(payout.amount_total, 100.0)  # the manager prepares the draft
        with self.assertRaises(AccessError):
            payout.action_confirm()
        payout.with_user(self.user).action_confirm()
        with self.assertRaises(AccessError):
            payout._wof_cancel('بدون صلاحية')

    def test_branches_are_separate(self):
        self.delivered_order()
        branch = self.root['res.company'].create({'name': 'فرع العمولات ب', 'parent_id': self.env.company.id})
        self.user.company_ids = [(4, branch.id)]
        other = self.payout(company_id=branch.id)
        self.assertFalse(other.line_ids)


# Reuse the ledger fixtures without running the ledger tests a second time.
for _name in dir(base.TestCommissionLedger):
    if _name.startswith('test_') and _name not in TestCommissionPayout.__dict__:
        setattr(TestCommissionPayout, _name, None)
