# -*- coding: utf-8 -*-
"""Warranty change order: free re-installation on its own screen."""

from dateutil.relativedelta import relativedelta

from odoo import fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged

from . import test_commission_ledger as ledger_base
from . import test_warranty as base


@tagged('post_install', '-at_install')
class TestWarrantyClaim(base.TestWarranty):

    def new_claim(self, order, user=None, **line_vals):
        Claim = self.env['wof.warranty.claim'].with_user(user) if user else self.env['wof.warranty.claim']
        warranty_line = order.warranty_id.line_ids
        return Claim.create({
            'vehicle_id': order.vehicle_id.id, 'partner_id': order.partner_id.id,
            'line_ids': [(0, 0, dict({'warranty_line_id': warranty_line.id, 'issue': 'bubbles'}, **line_vals))],
        })

    def decide(self, claim, decision='covered', reason=False):
        claim.line_ids.write({'decision': decision, 'reason': reason})
        claim.action_approve()

    def execute(self, claim):
        claim.line_ids.filtered(lambda line: line.decision == 'covered').write(
            {'technician_ids': [(6, 0, self.techs[:1].ids)]})
        claim.action_done()

    # ------------------------------------------------------------ flow
    def test_covered_change_continues_the_warranty(self):
        order = self.deliver_order()
        old = order.warranty_id.line_ids
        claim = self.new_claim(order)
        self.assertTrue(claim.name.startswith('WCH/'))
        line = claim.line_ids
        self.assertEqual((line.new_film_id, claim.redo_policy, claim.commission_mode),
                         (self.film, 'continue', 'none'))
        self.decide(claim)
        self.assertEqual(claim.state, 'approved')
        self.execute(claim)
        self.assertEqual(claim.state, 'done')
        new = line.new_line_id
        self.assertEqual((old.state, old.replaced_by_id), ('replaced', new))
        self.assertEqual(new.warranty_id, order.warranty_id)  # same certificate
        self.assertEqual((new.state, new.date_end, new.claim_id), ('active', old.date_end, claim))
        self.assertEqual(new.date_start, fields.Date.context_today(claim))
        kinds = [entry['kind'] for entry in order.warranty_id._wof_timeline_entries()]
        self.assertEqual(kinds, ['issue', 'claim', 'change'])
        self.assertIn(claim.name, str(order.warranty_id.timeline_html))
        self.assertEqual(order.warranty_id.claim_count, 1)
        # Once done, nothing changes.
        with self.assertRaises(UserError):
            claim.write({'note': 'x'})
        with self.assertRaises(UserError):
            line.write({'product_qty': 3})
        with self.assertRaises(UserError):
            claim.action_cancel()
        with self.assertRaises(UserError):
            claim.unlink()

    def test_restart_policy_gives_a_full_period(self):
        self.profile.wof_flow_apply('set', {'warranty_redo_policy': 'restart'})
        self.addCleanup(self.profile.wof_flow_apply, 'set', {'warranty_redo_policy': 'continue'})
        order = self.deliver_order()
        claim = self.new_claim(order)
        self.assertEqual(claim.redo_policy, 'restart')
        # The policy is fixed at creation: changing the setting later does not touch it.
        self.profile.wof_flow_apply('set', {'warranty_redo_policy': 'continue'})
        self.decide(claim)
        self.execute(claim)
        today = fields.Date.context_today(claim)
        self.assertEqual(claim.line_ids.new_line_id.date_end, today + relativedelta(years=5))

    def test_not_covered_needs_a_reason_and_can_become_a_paid_order(self):
        order = self.deliver_order()
        claim = self.new_claim(order)
        claim.line_ids.write({'decision': 'not_covered'})
        with self.assertRaises(ValidationError):
            claim.action_approve()
        claim.line_ids.write({'reason': 'خدش من غسيل خارجي'})
        claim.action_approve()
        self.assertEqual(order.warranty_id.line_ids.state, 'active')
        # The customer agrees: technicians are chosen on the not-covered line.
        claim.line_ids.write({'technician_ids': [(6, 0, self.techs[:1].ids)]})
        action = claim.action_create_paid_order()
        paid = claim.paid_order_id
        self.assertEqual((action['res_id'], paid.state, paid.partner_id), (paid.id, 'draft', order.partner_id))
        self.assertEqual(paid.warranty_claim_id, claim)
        self.assertEqual(paid.action_open_warranty_claim()['res_id'], claim.id)
        self.assertEqual(claim.action_open_paid_order()['res_id'], paid.id)
        self.assertEqual((paid.vehicle_id, paid.car_size_id), (order.vehicle_id, order.car_size_id))
        line = paid.line_ids
        self.assertEqual((line.car_part_id, line.film_category_id, line.service_type_id),
                         (self.part, self.film, order.line_ids.service_type_id))
        self.assertEqual(line.technician_ids, self.techs[:1])
        self.assertGreater(line.unit_price, 0)
        self.assertIn(claim.name, paid.customer_notes)
        with self.assertRaises(UserError):
            claim.action_create_paid_order()
        self.assertEqual((claim.paid_order_state, claim.paid_order_amount), ('draft', paid.amount_total))
        self.assertIn('خدش من غسيل خارجي', paid.warranty_claim_note)
        # A draft paid order (customer not answered yet) blocks closing and cancelling.
        with self.assertRaises(ValidationError):
            claim.action_done()
        with self.assertRaises(UserError):
            claim.action_cancel()
        # Customer declined: the order is cancelled, a new one may be made later.
        paid.write({'cancellation_reason': 'العميل لم يوافق على السعر'})
        paid.action_cancel()
        self.assertEqual(claim.paid_order_state, 'cancelled')
        claim.action_create_paid_order()
        second = claim.paid_order_id
        self.assertNotEqual(second, paid)
        # Customer agreed: the order goes on with its usual flow.
        second.action_confirm_arrival()
        self.assertNotEqual(second.state, 'draft')
        self.assertIn(second.name, ' '.join(claim.message_ids.mapped('body')))
        # Nothing covered: the change order closes without re-installation.
        claim.action_done()
        with self.assertRaises(UserError):
            claim.action_create_paid_order()
        self.assertEqual(claim.state, 'done')
        self.assertEqual(order.warranty_id.line_ids.state, 'active')
        self.assertFalse(claim.picking_id)

    def test_paid_order_carries_grade_and_item(self):
        product = self.root['product.product'].create({'name': 'رول مدفوع', 'type': 'product'})
        self.film.write({'is_effected_in_inventory': True, 'default_product_id': product.id})
        self.addCleanup(self.film.write, {'is_effected_in_inventory': False})
        order = self.deliver_order()
        claim = self.new_claim(order, product_id=product.id, product_qty=1.5)
        claim.line_ids.write({'decision': 'not_covered', 'reason': 'سوء استخدام'})
        claim.action_approve()
        claim.action_create_paid_order()
        line = claim.paid_order_id.line_ids
        self.assertEqual((line.film_product_id, line.film_product_qty), (product, 1.5))
        self.assertEqual(line.film_category_line_id, order.line_ids.film_category_line_id)

    def test_decisions_need_a_pending_check(self):
        order = self.deliver_order()
        claim = self.new_claim(order)
        with self.assertRaises(ValidationError):
            claim.action_approve()  # still pending
        line = claim.line_ids
        with self.assertRaises(ValidationError):
            line.action_mark_not_covered()  # needs a reason first
        line.reason = 'خدش خارجي'
        line.action_mark_not_covered()
        self.assertEqual(line.decision, 'not_covered')
        line.action_mark_covered()
        self.assertEqual(line.decision, 'covered')
        claim.action_approve()
        with self.assertRaises(UserError):
            line.action_mark_not_covered()
        recorder = self.plain_user('yousentech_wo_v4.group_wo_warranty_claim')
        other = self.new_claim(self.deliver_order(plate='ABJ 99'), user=recorder)
        with self.assertRaises(AccessError):
            other.line_ids.action_mark_covered()

    # ------------------------------------------------------------ rights
    def test_rights(self):
        order = self.deliver_order()
        reception = self.plain_user()
        with self.assertRaises(AccessError):
            self.new_claim(order, user=reception)
        recorder = self.plain_user('yousentech_wo_v4.group_wo_warranty_claim')
        claim = self.new_claim(order, user=recorder)
        self.assertFalse(claim.can_decide)
        with self.assertRaises(AccessError):
            claim.line_ids.write({'decision': 'covered'})
        with self.assertRaises(AccessError):
            claim.action_approve()
        with self.assertRaises(AccessError):
            claim.action_cancel()
        with self.assertRaises(AccessError):
            self.env['wof.warranty.claim.line'].with_user(recorder).create({
                'claim_id': claim.id, 'warranty_line_id': order.warranty_id.line_ids.id, 'decision': 'covered'})
        supervisor = self.plain_user('yousentech_wo_v4.group_wo_warranty_supervisor')
        claim_sup = claim.with_user(supervisor)
        self.assertTrue(claim_sup.can_decide)
        claim_sup.line_ids.write({'decision': 'covered'})
        claim_sup.action_approve()
        self.assertEqual(claim.decided_by_id, supervisor)
        # After the decision, only execution details change; no new lines.
        with self.assertRaises(UserError):
            self.env['wof.warranty.claim.line'].create({
                'claim_id': claim.id, 'warranty_line_id': order.warranty_id.line_ids.id})
        with self.assertRaises(UserError):
            claim_sup.line_ids.write({'decision': 'not_covered', 'reason': 'x'})
        with self.assertRaises(UserError):
            claim_sup.line_ids.write({'issue': 'other'})
        claim.with_user(recorder).line_ids.write({'technician_ids': [(6, 0, self.techs[:1].ids)]})
        claim.with_user(recorder).action_done()
        self.assertEqual(claim.done_by_id, recorder)

    def test_cancel_before_execution(self):
        order = self.deliver_order()
        claim = self.new_claim(order)
        self.decide(claim)
        claim.action_cancel()
        self.assertEqual(claim.state, 'cancelled')
        self.assertEqual(order.warranty_id.line_ids.state, 'active')
        # The line is free again for a new change order.
        self.new_claim(order)

    # ------------------------------------------------------------ guards
    def test_line_guards(self):
        order = self.deliver_order()
        self.new_claim(order)
        with self.assertRaises(ValidationError):
            self.new_claim(order)  # an open change order already covers the line
        other = self.deliver_order(plate='ABJ 77')
        with self.assertRaises(ValidationError):
            self.env['wof.warranty.claim'].create({
                'vehicle_id': order.vehicle_id.id, 'partner_id': order.partner_id.id,
                'line_ids': [(0, 0, {'warranty_line_id': other.warranty_id.line_ids.id})]})
        expired = self.deliver_order(plate='ABJ 88')
        line = expired.warranty_id.line_ids
        line.with_context(wof_warranty_token=base.WARRANTY_TOKEN).write({'state': 'expired'})
        with self.assertRaises(ValidationError):
            self.new_claim(expired)

    def test_technician_required(self):
        order = self.deliver_order()
        claim = self.new_claim(order)
        self.decide(claim)
        with self.assertRaises(ValidationError):
            claim.action_done()

    # ------------------------------------------------------------ replacement film
    def test_other_film_needs_the_setting(self):
        other = self.film.copy({'name': 'فيلم بديل', 'code': 'WAR-ALT'})
        order = self.deliver_order()
        claim = self.new_claim(order)
        self.assertNotIn(other, claim.line_ids.allowed_film_ids)
        claim.line_ids.write({'new_film_id': other.id})
        self.decide(claim)
        claim.line_ids.write({'technician_ids': [(6, 0, self.techs[:1].ids)]})
        with self.assertRaises(ValidationError):
            claim.action_done()
        self.profile.wof_flow_apply('set', {'warranty_allow_other_film': True})
        self.addCleanup(self.profile.wof_flow_apply, 'set', {'warranty_allow_other_film': False})
        claim.line_ids.invalidate_recordset(['allowed_film_ids'])
        self.assertEqual((other.service_type_id, other.active), (self.film.service_type_id, True))
        self.assertIn(other, claim.line_ids.allowed_film_ids)
        claim.action_done()
        self.assertEqual(claim.line_ids.new_line_id.film_category_id, other)
        self.assertIn('بفيلم فيلم بديل', str(order.warranty_id.timeline_html))

    # ------------------------------------------------------------ commission
    def _original_total(self, order):
        return sum(order.line_ids._wof_entries(types=('normal',), states=('approved', 'paid', 'pending')).mapped('amount'))

    def test_commission_to_the_redo_technician(self):
        self.profile.wof_flow_apply('set', {'warranty_order_commission': 'redo_tech'})
        self.addCleanup(self.profile.wof_flow_apply, 'set', {'warranty_order_commission': 'none'})
        order = self.deliver_order()
        total = self._original_total(order)
        self.assertGreater(total, 0)
        claim = self.new_claim(order)
        self.decide(claim)
        self.execute(claim)
        Ledger = self.root['wof.technician.commission']
        adjustments = Ledger.search([('warranty_claim_id', '=', claim.id)])
        self.assertEqual(adjustments.mapped('entry_type'), ['adjustment'])
        self.assertEqual((adjustments.employee_id, adjustments.amount, adjustments.state),
                         (self.techs[:1], total, 'approved'))

    def test_commission_deducted_from_the_original_technicians(self):
        self.profile.wof_flow_apply('set', {'warranty_order_commission': 'deduct_original'})
        self.addCleanup(self.profile.wof_flow_apply, 'set', {'warranty_order_commission': 'none'})
        order = self.deliver_order()
        total = self._original_total(order)
        claim = self.new_claim(order)
        self.decide(claim)
        self.execute(claim)
        reversals = self.root['wof.technician.commission'].search([('warranty_claim_id', '=', claim.id)])
        self.assertTrue(reversals)
        self.assertEqual(set(reversals.mapped('entry_type')), {'reversal'})
        self.assertAlmostEqual(sum(reversals.mapped('amount')), -total, places=2)

    def test_no_commission_by_default(self):
        order = self.deliver_order()
        claim = self.new_claim(order)
        self.decide(claim)
        self.execute(claim)
        self.assertFalse(self.root['wof.technician.commission'].search([('warranty_claim_id', '=', claim.id)]))

    # ------------------------------------------------------------ stock
    def test_film_taken_from_the_branch_stock(self):
        warehouse = self.root['stock.warehouse'].search([('company_id', '=', self.env.company.id)], limit=1)
        self.root.company.default_warehouse_id = warehouse
        product = self.root['product.product'].create({'name': 'رول الضمان', 'type': 'product'})
        self.film.write({'is_effected_in_inventory': True, 'default_product_id': product.id})
        self.addCleanup(self.film.write, {'is_effected_in_inventory': False})
        order = self.deliver_order()
        claim = self.new_claim(order, product_id=product.id, product_qty=2.5)
        self.assertEqual((claim.picking_type_id, claim.stock_location_id),
                         (warehouse.out_type_id, warehouse.out_type_id.default_location_src_id or warehouse.lot_stock_id))
        self.assertFalse(claim.stock_warning)
        self.decide(claim)
        self.execute(claim)
        picking = claim.picking_id
        self.assertTrue(picking)
        self.assertEqual((picking.origin, picking.location_id, picking.move_ids.product_id, picking.move_ids.product_uom_qty),
                         (claim.name, claim.stock_location_id, product, 2.5))
        self.assertEqual(claim.action_open_picking()['res_id'], picking.id)

    def test_no_stock_place_blocks_execution(self):
        product = self.root['product.product'].create({'name': 'رول بلا مخزن', 'type': 'product'})
        self.film.write({'is_effected_in_inventory': True, 'default_product_id': product.id})
        self.addCleanup(self.film.write, {'is_effected_in_inventory': False})
        order = self.deliver_order()
        claim = self.new_claim(order, product_id=product.id, product_qty=1)
        claim.write({'picking_type_id': False, 'stock_location_id': False})
        self.assertTrue(claim.stock_warning)
        self.decide(claim)
        claim.line_ids.write({'technician_ids': [(6, 0, self.techs[:1].ids)]})
        with self.assertRaises(ValidationError):
            claim.action_done()
        self.assertEqual(order.warranty_id.line_ids.state, 'active')

    # ------------------------------------------------------------ print
    def test_inspection_report(self):
        order = self.deliver_order()
        claim = self.new_claim(order, issue_note='فقاعات في الكبوت')
        self.decide(claim)
        html = self.root['ir.actions.report']._render_qweb_html(
            'yousentech_wo_v4.report_wof_warranty_claim', claim.ids)[0].decode()
        self.assertIn('تقرير فحص', html)
        self.assertIn('فقاعات في الكبوت', html)
        self.assertEqual(claim.action_print_inspection()['report_name'], 'yousentech_wo_v4.report_wof_warranty_claim')


for _name in dir(base.TestWarranty):
    if _name.startswith('test_') and _name not in TestWarrantyClaim.__dict__:
        setattr(TestWarrantyClaim, _name, None)
for _name in dir(ledger_base.TestCommissionLedger):
    if _name.startswith('test_') and _name not in TestWarrantyClaim.__dict__:
        setattr(TestWarrantyClaim, _name, None)
