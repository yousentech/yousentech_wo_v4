# -*- coding: utf-8 -*-
"""Payments, sale order, delivery and invoice from an installation order."""

from unittest.mock import patch

from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestOrderBilling(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        root = cls.root = cls.env
        # Branch inventory defaults (yousentech_inventory_default): where the films are taken from.
        root.company.default_warehouse_id = root['stock.warehouse'].search([('company_id', '=', root.company.id)], limit=1)
        groups = ['base.group_user', 'yousentech_wo_v4.group_wo_settings', 'yousentech_wo_v4.group_wo_manager',
                  'account.group_account_invoice', 'sales_team.group_sale_salesman_all_leads',
                  'stock.group_stock_user']
        cls.user = root['res.users'].with_context(no_reset_password=True).create({
            'name': 'موظف فوترة التركيب', 'login': 'wof_billing_tester', 'email': 'billing@example.com',
            'groups_id': [(6, 0, [root.ref(g).id for g in groups])],
        })
        env = cls.env = root(user=cls.user)
        profile = env['wof.company.profile']._wof_get_profile() or env['wof.company.profile'].get_or_create_for_company()
        profile.wof_flow_load()
        if profile.state != 'ready':
            profile.wof_flow_apply('set', {'operation_tax_enabled': False})
            profile.wof_flow_apply('activate')
        cls.profile = profile

        cls.roll = root['product.product'].create({'name': 'رول فوترة', 'type': 'product'})
        service = root['product.product'].create({'name': 'خدمة زجاج فوترة', 'type': 'service', 'invoice_policy': 'order'})
        cls.part = root['wof.car.parts'].create({
            'code': 'BIL-FRONT', 'name': 'زجاج فوترة', 'part_type': 'car_part', 'product_id': service.id,
            'stock_qty': 1.0,
        })
        Film = env['wof.film.category']
        cls.activity = env['wof.service.type'].search([('service_options', '=', 'tint'), ('active', '=', True)], limit=1)
        cls.film = Film.browse(Film.wof_film_create(cls.activity.id, 'فيلم الفوترة', 'film'))
        cls.film.wof_film_apply('basic', {'is_effected_in_inventory': True})
        cls.film.wof_film_apply('stock_product', {'product_id': cls.roll.id})
        cls.film.wof_film_apply('comp_add', {'part_id': cls.part.id})
        kids = root['wof.car.parts']
        for code in ('BIL-HOOD', 'BIL-BUMP'):
            kids |= root['wof.car.parts'].create({
                'code': code, 'name': 'جزء %s' % code, 'part_type': 'car_part',
                'product_id': root['product.product'].create({'name': code, 'type': 'service'}).id,
            })
        cls.area = root['wof.car.parts'].create({
            'code': 'BIL-AREA', 'name': 'منطقة الفوترة', 'part_type': 'service_area',
            'product_id': root['product.product'].create({'name': 'خدمة منطقة', 'type': 'service', 'invoice_policy': 'order'}).id,
        })
        root['wof.service.area.template'].create({
            'name': 'نموذج المنطقة', 'service_area_id': cls.area.id,
            'component_ids': [(6, 0, kids.ids)], 'is_default': True,
        })
        cls.area_kids = kids
        cls.film.wof_film_apply('comp_add', {'part_id': cls.area.id})
        cls.film.wof_film_apply('policy', {'key': 'discount', 'custom': True, 'enabled': True, 'limit': 20})
        snap = cls.film.wof_matrix_load()
        for line in snap['lines']:
            line['price'] = {'mode': 'uniform', 'general': {'amount': 500, 'readonly': False}, 'sizes': {}}
        cls.film.wof_matrix_save({'lines': snap['lines']})
        cls.film.wof_film_apply('activate')

    def make_order(self):
        partner = self.root['res.partner'].create({'name': 'عميل الفوترة', 'mobile': '0500000003'})
        size = self.env['wof.car.size'].search([], limit=1)
        order = self.env['wof.installation.order'].create({
            'partner_id': partner.id, 'vehicle_plate': 'BIL 1', 'car_size_id': size.id,
            'appointment_at': '2026-12-01',
        })
        self.env['wof.installation.order.line'].create({
            'order_id': order.id, 'service_type_id': self.activity.id,
            'film_category_id': self.film.id, 'car_part_id': self.part.id,
        })
        return order

    def pay(self, order, amount):
        wizard = self.env['wof.order.payment.wizard'].with_context(default_order_id=order.id).create({'amount': amount})
        wizard.action_confirm()

    # ------------------------------------------------------------ payments
    def test_partial_then_full_payment(self):
        order = self.make_order()
        self.assertEqual(order.amount_total, 500)
        self.assertEqual(order.payment_status, 'not_paid')
        self.pay(order, 200)
        self.assertEqual(order.payment_status, 'partial')
        self.assertEqual(order.amount_residual, 300)
        self.assertEqual(order.payment_ids.wof_order_id, order)
        self.assertEqual(order.payment_ids.state, 'posted')
        self.pay(order, 300)
        self.assertEqual(order.payment_status, 'paid')
        self.assertTrue(order._wof_is_fully_paid())

    def test_payment_cannot_exceed_remaining(self):
        order = self.make_order()
        with self.assertRaises(ValidationError):
            self.pay(order, 600)

    def test_payment_needs_billing_right(self):
        order = self.make_order()
        clerk = self.root['res.users'].with_context(no_reset_password=True).create({
            'name': 'موظف بلا فوترة', 'login': 'wof_no_billing',
            'groups_id': [(6, 0, [self.root.ref('base.group_user').id, self.root.ref('yousentech_wo_v4.group_wo_user').id])],
        })
        with self.assertRaises(UserError):
            order.with_user(clerk).action_register_payment()

    # ------------------------------------------------- sale order + invoice
    def set_invoice_mode(self, mode):
        self.profile.wof_flow_apply('invoice', {'mode': mode})

    def test_manual_invoice_via_sale_order(self):
        self.set_invoice_mode('manual')
        order = self.make_order()
        order.action_confirm_arrival()
        self.assertFalse(order.invoice_id)
        order.action_create_invoice()
        sale = order.sale_order_id
        self.assertEqual(sale.state, 'sale')
        self.assertEqual(sale.wof_order_id, order)
        service = sale.order_line.filtered(lambda line: line.product_id == self.part.product_id)
        self.assertEqual(service.price_unit, 500)
        self.assertTrue(sale.order_line.filtered(lambda line: line.display_type == 'line_note' and 'فيلم الفوترة' in line.name))
        stock = sale.order_line.filtered('wof_stock_only')
        self.assertEqual(stock.product_id, self.roll)
        self.assertEqual(stock.price_unit, 0)
        self.assertIn(self.roll, sale.picking_ids.move_ids.product_id)
        invoice = order.invoice_id
        self.assertEqual(invoice.state, 'draft')
        self.assertEqual(invoice.wof_order_id, order)
        products = invoice.invoice_line_ids.filtered(lambda line: line.display_type == 'product').product_id
        self.assertEqual(products, self.part.product_id)
        self.assertEqual(invoice.amount_untaxed, 500)
        # Creating again gives the same invoice.
        self.assertEqual(order._wof_create_invoice(), invoice)

    def _discounted_invoice(self, mode):
        self.set_invoice_mode('manual')
        self.profile.wof_flow_apply('set', {
            'invoice_discount_mode': mode, 'discount_scope': 'order',
            'discount_enabled': True, 'discount_default_limit': 20,
        })
        order = self.make_order()
        order.order_discount_percent = 10
        self.assertEqual(order.amount_untaxed, 450)
        order.action_confirm_arrival()
        order.action_create_invoice()
        line = order.invoice_id.invoice_line_ids.filtered(lambda rec: rec.display_type == 'product')
        self.assertEqual(order.invoice_id.amount_untaxed, 450)
        return line

    def test_discount_visible(self):
        line = self._discounted_invoice('visible')
        self.assertEqual(line.price_unit, 500)
        self.assertAlmostEqual(line.discount, 10)

    def test_discount_net(self):
        line = self._discounted_invoice('net')
        self.assertEqual(line.price_unit, 450)
        self.assertEqual(line.discount, 0)

    def test_invoice_at_confirmation(self):
        self.set_invoice_mode('auto')
        order = self.make_order()
        order.action_confirm_arrival()
        self.assertTrue(order.invoice_id)

    def test_invoice_after_full_payment(self):
        self.set_invoice_mode('after')
        order = self.make_order()
        order.action_confirm_arrival()
        self.assertFalse(order.invoice_id)
        # Payment comes first: the invoice button opens the payment dialog.
        action = order.action_create_invoice()
        self.assertEqual(action['res_model'], 'wof.order.payment.wizard')
        self.pay(order, 200)
        self.assertFalse(order.invoice_id)
        self.pay(order, 300)
        self.assertTrue(order.invoice_id)

    def test_by_partner_without_pay_type_acts_as_cash(self):
        self.set_invoice_mode('by_partner')
        order = self.make_order()
        expected = 'confirm' if ('pay_type' in order.partner_id._fields and order.partner_id.pay_type == 'credit') else 'paid'
        self.assertEqual(order._wof_invoice_moment(), expected)

    def test_payments_matched_when_invoice_posted(self):
        self.set_invoice_mode('manual')
        order = self.make_order()
        order.action_confirm_arrival()
        self.pay(order, 500)
        order.action_create_invoice()
        order.invoice_id.action_post()
        self.assertIn(order.invoice_id.payment_state, ('paid', 'in_payment'))

    def test_services_locked_after_sale_order(self):
        self.set_invoice_mode('manual')
        order = self.make_order()
        order.action_confirm_arrival()
        order.action_create_sale_order()
        with self.assertRaises(ValidationError):
            order.line_ids.write({'quantity': 2})

    def test_commission_follows_invoice_posting(self):
        self.set_invoice_mode('manual')
        self.root['wof.film.category'].browse(self.film.id).write({'commission_event': 'invoice'})
        order = self.make_order()
        order.action_confirm_arrival()
        order.action_create_invoice()
        self.assertEqual(order.line_ids.commission_state, 'pending')
        order.invoice_id.action_post()
        self.assertEqual(order.line_ids.commission_state, 'approved')
        order.invoice_id.button_draft()
        self.assertEqual(order.line_ids.commission_state, 'pending')

    def test_accountant_can_post_the_invoice(self):
        self.set_invoice_mode('manual')
        order = self.make_order()
        order.action_confirm_arrival()
        order.action_create_invoice()
        accountant = self.root['res.users'].with_context(no_reset_password=True).create({
            'name': 'محاسب', 'login': 'wof_accountant', 'email': 'acc@example.com',
            'groups_id': [(6, 0, [self.root.ref('base.group_user').id, self.root.ref('account.group_account_invoice').id])],
        })
        order.invoice_id.with_user(accountant).action_post()
        self.assertEqual(order.invoice_id.state, 'posted')

    def test_cancel_blocked_with_posted_invoice(self):
        self.set_invoice_mode('manual')
        order = self.make_order()
        order.action_confirm_arrival()
        order.action_create_invoice()
        order.invoice_id.action_post()
        order.cancellation_reason = 'تجربة'
        with self.assertRaises(ValidationError):
            order.action_cancel()

    # ------------------------------------------------- add-service picker
    def test_catalog_and_add_services(self):
        partner = self.root['res.partner'].create({'name': 'عميل الكتالوج', 'mobile': '0500000009'})
        size = self.env['wof.car.size'].search([], limit=1)
        order = self.env['wof.installation.order'].create({
            'partner_id': partner.id, 'vehicle_plate': 'CAT 1', 'car_size_id': size.id,
        })
        catalog = order.wof_service_catalog()
        films = [film for act in catalog['activities'] for film in act['films']]
        film = next(film for film in films if film['id'] == self.film.id)
        comp = next(comp for comp in film['comps'] if comp['id'] == self.part.id)
        self.assertEqual(comp['price'], 500)
        self.assertFalse(comp['added'])
        order.wof_add_services([{'film_id': self.film.id, 'part_id': self.part.id}])
        self.assertEqual(len(order.line_ids), 1)
        self.assertEqual(order.line_ids.unit_price, 500)
        self.assertEqual(order.line_ids.film_product_id, self.roll)
        catalog = order.wof_service_catalog()
        film = next(film for act in catalog['activities'] for film in act['films'] if film['id'] == self.film.id)
        self.assertTrue(next(comp for comp in film['comps'] if comp['id'] == self.part.id)['added'])

    # ------------------------------------------------- finance and returns
    def _refund_flow_order(self):
        self.set_invoice_mode('manual')
        order = self.make_order()
        order.action_confirm_arrival()
        self.pay(order, 200)
        self.assertEqual(order.finance_state, 'due')
        self.assertEqual(order.finance_received, 200)
        self.assertEqual(order.finance_due, 300)
        self.assertEqual(order.finance_to_refund, 0)
        self.pay(order, 300)
        order.action_create_invoice()
        order.invoice_id.action_post()
        order.invalidate_recordset()
        self.assertEqual(order.finance_invoiced, 500)
        self.assertEqual(order.finance_state, 'settled')
        return order

    def credit_whole_invoice(self, order):
        action = order.action_wof_credit_note()
        wizard = self.env['account.move.reversal'].with_context(action['context']).create({
            'reason': 'مرتجع', 'journal_id': order.invoice_id.journal_id.id,
        })
        wizard.reverse_moves()
        refund = order._wof_finance_moves().filtered(lambda move: move.move_type == 'out_refund')
        self.assertEqual(refund.wof_order_id, order)
        if refund.state == 'draft':
            refund.action_post()
        order.invalidate_recordset()
        return refund

    def test_credit_note_then_refund_payment(self):
        order = self._refund_flow_order()
        self.credit_whole_invoice(order)
        self.assertEqual(order.finance_credited, 500)
        self.assertEqual(order.finance_state, 'refund')
        self.assertEqual(order.finance_to_refund, 500)
        with self.assertRaises(ValidationError):
            self.env['wof.order.payment.wizard'].with_context(
                default_order_id=order.id, default_payment_type='outbound').create({'amount': 600}).action_confirm()
        wizard = self.env['wof.order.payment.wizard'].with_context(
            default_order_id=order.id, default_payment_type='outbound').create({})
        self.assertEqual(wizard.amount, 500)
        wizard.action_confirm()
        order.invalidate_recordset()
        self.assertEqual(order.finance_refunded, 500)
        self.assertEqual(order.finance_state, 'returned')
        self.assertEqual(order.finance_to_refund, 0)
        # Fully returned: nothing to collect, no payment button, no new payment.
        self.assertEqual(order.payment_status, 'refunded')
        self.assertEqual(order.amount_residual, 0)
        self.assertFalse(order.can_register_payment)
        with self.assertRaises(ValidationError):
            order.action_register_payment()
        with self.assertRaises(ValidationError):
            self.pay(order, 100)

    def test_cancel_after_full_return(self):
        order = self._refund_flow_order()
        order.cancellation_reason = 'مرتجع كامل'
        with self.assertRaises(ValidationError):
            order.action_cancel()  # invoice not credited yet
        self.credit_whole_invoice(order)
        with self.assertRaises(ValidationError):
            order.action_cancel()  # money not paid back yet
        self.env['wof.order.payment.wizard'].with_context(
            default_order_id=order.id, default_payment_type='outbound').create({}).action_confirm()
        # Stock went out with the sale order: return it before cancelling.
        delivered = order.sale_order_id.picking_ids.filtered(lambda pick: pick.state == 'done')
        if delivered:
            with self.assertRaises(ValidationError):
                order.action_cancel()
            return
        order.action_cancel()
        self.assertEqual(order.state, 'cancelled')
        self.assertEqual(order.sale_order_id.state, 'cancel')

    # ------------------------------------------------- service-area parts
    def test_service_area_parts(self):
        self.set_invoice_mode('manual')
        partner = self.root['res.partner'].create({'name': 'عميل المنطقة', 'mobile': '0500000044'})
        size = self.env['wof.car.size'].search([], limit=1)
        order = self.env['wof.installation.order'].create({
            'partner_id': partner.id, 'vehicle_plate': 'BIL 9', 'car_size_id': size.id,
        })
        order.wof_add_services([{'film_id': self.film.id, 'part_id': self.area.id}])
        line = order.line_ids
        self.assertEqual(line.part_line_ids.part_id, self.area_kids)
        self.assertEqual(line.part_line_ids.product_id, self.roll)
        data = line.wof_area_load()
        self.assertEqual(len(data['parts']), 2)
        # Quantity per part; the stock line sums the parts.
        line.wof_area_update(line.part_line_ids.ids, {'product_qty': 1.5})
        self.assertEqual(line._wof_stock_needs(), [(self.roll, 1.5), (self.roll, 1.5)])
        # One part without product -> counted as missing.
        line.wof_area_update(line.part_line_ids[:1].ids, {'product_id': False})
        self.assertEqual(line.part_missing_product, 1)
        line.wof_area_update(line.part_line_ids[:1].ids, {'product_id': self.roll.id})
        order.action_confirm_arrival()
        order.action_create_sale_order()
        stock = order.sale_order_id.order_line.filtered('wof_stock_only')
        self.assertEqual(stock.product_uom_qty, 3.0)
        note = order.sale_order_id.order_line.filtered(lambda rec: rec.display_type == 'line_note')
        self.assertIn('جزء BIL-HOOD', note.name)

    def test_row_discount_can_be_cleared(self):
        self.profile.wof_flow_apply('set', {'discount_scope': 'service', 'discount_enabled': True,
                                            'discount_default_limit': 20})
        order = self.make_order()
        line = order.line_ids
        line.wof_line_update({'discount_type': 'percent', 'discount_value': 10})
        self.assertEqual(line.discount_amount, 50)
        data = line.wof_line_update({'discount_value': ''})
        self.assertEqual(line.discount_value, 0)
        self.assertEqual(line.discount_amount, 0)
        self.assertTrue(data['discount']['shown'])

    # ------------------------------------------- extra options + grade warnings
    def test_required_options_block_confirmation(self):
        option = self.root['wof.car.part.options'].create({'code': 'T-OPT', 'name': 'خيار اختبار'})
        self.part.write({'part_options_ids': [(6, 0, option.ids)], 'part_options_required': True})
        order = self.make_order()
        line = order.line_ids
        data = line.wof_line_load()
        self.assertEqual([o['id'] for o in data['options']['available']], option.ids)
        self.assertTrue(data['options']['required'])
        self.assertTrue(line.options_missing)
        with self.assertRaises(ValidationError):
            order.action_confirm_arrival()
        data = line.wof_line_update({'option_ids': option.ids})
        self.assertEqual(data['options']['selected'], option.ids)
        self.assertEqual(line.option_names, 'خيار اختبار')
        order.action_confirm_arrival()
        self.assertEqual(order.state, 'scheduled')

    def test_option_created_from_component_form(self):
        first = self.film.wof_part_option_create('خيار جديد من المحرر')
        again = self.film.wof_part_option_create('خيار جديد من المحرر')
        self.assertEqual(first['id'], again['id'])

    def test_grade_warning_on_component_and_area_parts(self):
        grades = self.film.film_category_line_ids.filtered('active')
        if len(grades) < 2:
            self.skipTest('film has fewer than two grades')
        allowed, other = grades[0], grades[1]
        line_rec = self.film.film_part_line_ids.filtered(lambda rec: rec.car_part_id == self.part)
        self.film.wof_film_apply('comp_tint', {
            'line_id': line_rec.id, 'default_grade_id': allowed.id, 'allowed_ids': allowed.ids,
            'warning_msg': 'إخلاء مسؤولية المركز',
        })
        self.assertEqual(self.part.warning_msg, 'إخلاء مسؤولية المركز')
        order = self.make_order()
        line = order.line_ids
        line.wof_line_update({'film_category_line_id': other.id})
        self.assertTrue(line.has_tint_warning)
        self.assertEqual(line.wof_line_load()['tint_warning'], 'إخلاء مسؤولية المركز')
        # A part inside a service area gets its own rule in the film.
        area_line = self.film.film_part_line_ids.filtered(lambda rec: rec.car_part_id == self.area)
        kid = self.area_kids[0]
        load = self.film.wof_film_load()
        comp = [c for c in load['components'] if c['line_id'] == area_line.id][0]
        self.assertIn(kid.id, [k['part_id'] for k in comp['kid_rules']])
        self.film.wof_film_apply('kid_tint', {
            'line_id': area_line.id, 'part_id': kid.id, 'default_grade_id': allowed.id,
            'allowed_ids': allowed.ids, 'warning_msg': 'غير مصرح مروريًا',
        })
        hidden = self.film.film_part_line_ids.filtered(lambda rec: rec.car_part_id == kid)
        self.assertFalse(hidden.part_selected)
        order.wof_add_services([{'film_id': self.film.id, 'part_id': self.area.id}])
        area = order.line_ids.filtered('part_line_ids')
        part = area.part_line_ids.filtered(lambda rec: rec.part_id == kid)
        area.wof_area_update(part.ids, {'grade_id': other.id})
        self.assertEqual(part.tint_warning, 'غير مصرح مروريًا')
        self.assertEqual(area.tint_warning_count, 1)
        warnings = order.wof_grade_warnings()
        self.assertEqual(len(warnings), 2)
        html = self.root['ir.actions.report']._render_qweb_html(
            'yousentech_wo_v4.report_installation_order', order.ids)[0].decode()
        self.assertIn('غير مصرح مروريًا', html)
        self.assertIn('توقيع العميل', html)

    def test_stock_choices_fall_back_to_storable_products(self):
        order = self.make_order()
        line = order.line_ids
        self.assertIn(self.roll.id, [p['id'] for p in line._wof_stock_choices()])
        self.film.wof_film_apply('stock_product', {'product_id': False})
        self.film.film_category_line_ids.write({'product_id': False})
        choices = [p['id'] for p in line._wof_stock_choices()]
        self.assertIn(self.roll.id, choices)

    def test_film_stock_products_list_and_grade_default(self):
        dark = self.root['product.product'].create({'name': 'رول داكن', 'type': 'product'})
        clear = self.root['product.product'].create({'name': 'رول شفاف', 'type': 'product'})
        snap = self.film.wof_film_apply('stock_product', {'product_id': dark.id})
        self.assertEqual({p['id'] for p in snap['film']['stock_products']}, {self.roll.id, dark.id})
        self.assertEqual(self.film.default_product_id, self.roll)
        self.film.wof_film_apply('stock_product', {'product_id': dark.id, 'action': 'default'})
        self.assertEqual(self.film.default_product_id, dark)
        grades = self.film.film_category_line_ids.filtered('active')
        if not grades:
            self.skipTest('film has no grades')
        # The grade's single default product joins the film list.
        self.film.wof_film_apply('stock_product', {'product_id': clear.id, 'grade_id': grades[0].id})
        self.assertIn(clear, self.film.stock_product_ids)
        with self.assertRaises(ValidationError):
            self.film.wof_film_apply('stock_product', {'product_id': clear.id, 'action': 'remove'})
        order = self.make_order()
        line = order.line_ids
        choices = {p['id'] for p in line._wof_stock_choices()}
        self.assertEqual(choices & {self.roll.id, dark.id, clear.id}, {self.roll.id, dark.id, clear.id})
        line.wof_line_update({'film_category_line_id': grades[0].id})
        self.assertEqual(line.film_product_id, clear)
        self.film.wof_film_apply('stock_product', {'product_id': dark.id, 'action': 'remove'})
        self.assertNotIn(dark, self.film.stock_product_ids)
        self.assertIn(self.film.default_product_id, self.film.stock_product_ids)


    # ------------------------------------------- quantity rule, commission, quality, payments
    def test_stock_qty_follows_component_rule_and_car_size(self):
        sizes = self.env['wof.car.size'].search([], limit=2)
        if len(sizes) < 2:
            self.skipTest('needs two car sizes')
        self.part.write({'stock_qty': 2.0, 'stock_qty_size_ids': [(0, 0, {'car_size_id': sizes[1].id, 'qty': 3.5})]})
        order = self.make_order()
        line = order.line_ids
        self.assertEqual(line.film_product_qty, 2.0 if order.car_size_id != sizes[1] else 3.5)
        order.car_size_id = sizes[1] if order.car_size_id != sizes[1] else sizes[0]
        self.assertEqual(line.film_product_qty, line.car_part_id._wof_stock_qty(order.car_size_id))
        # A film that does not use stock keeps 0.
        self.film.wof_film_apply('basic', {'is_effected_in_inventory': False})
        other = self.make_order()
        self.assertEqual(other.line_ids.film_product_qty, 0.0)
        self.film.wof_film_apply('basic', {'is_effected_in_inventory': True})

    def test_commission_split_shown_by_rule(self):
        order = self.make_order()
        line = order.line_ids
        techs = self.root['hr.employee'].create([{'name': 'فني أ'}, {'name': 'فني ب'}])
        line._write_line_internal({'configured_commission': 30.0})
        line.with_context(wof_skip_technician_check=True)._write_line_internal({'technician_ids': [(6, 0, techs.ids)]})
        line.invalidate_recordset(['commission_split', 'commission_distribution'])
        self.assertEqual(line.commission_distribution, 'equal')
        self.assertIn('فني أ 15.00', line.commission_split)

    def test_quality_send_opens_completion_dialog(self):
        self.profile.wof_flow_apply('set', {'ui_execution': True, 'ui_quality': True})
        self.addCleanup(self.profile.wof_flow_apply, 'set', {'ui_execution': False, 'ui_quality': False})
        order = self.make_order()
        tech = self.root['hr.employee'].create({'name': 'فني الجودة', 'user_id': self.user.id})
        order.line_ids.with_context(wof_skip_technician_check=True)._write_line_internal(
            {'technician_ids': [(6, 0, tech.ids)]})
        order._transition_write({'state': 'in_progress'})
        action = order.action_submit_quality()
        self.assertEqual(action['res_model'], 'wof.quality.send.wizard')
        wizard = self.env['wof.quality.send.wizard'].create({'order_id': order.id})
        self.assertIn(order.line_ids.car_part_id.name, wizard.summary)
        wizard.action_complete_and_send()
        self.assertEqual(order.line_ids.execution_progress, 100)
        self.assertEqual(order.state, 'quality')

    def test_split_payment_and_allowed_journals(self):
        order = self.make_order()
        journals = self.env['account.journal'].search([('type', 'in', ('bank', 'cash')),
                                                       ('company_id', '=', order.company_id.id)], limit=2)
        if len(journals) < 2:
            self.skipTest('needs two payment journals')
        wizard = self.env['wof.order.payment.wizard'].with_context(default_order_id=order.id).create({
            'split': True, 'line_ids': [(0, 0, {'journal_id': journals[0].id, 'amount': 100}),
                                        (0, 0, {'journal_id': journals[1].id, 'amount': 150})]})
        self.assertEqual(wizard.lines_total, 250)
        self.assertEqual(wizard.remaining_after, 250)
        # The tester is a manager, who has the split-payment right.
        self.assertTrue(self.user.has_group('yousentech_wo_v4.group_wo_split_payment'))
        wizard.action_confirm()
        self.assertEqual(len(order.payment_ids), 2)
        self.assertEqual(order.amount_paid, 250)

    def test_shortage_message_names_the_location(self):
        order = self.make_order()
        self.assertTrue(order.stock_location_id)
        Order = type(self.env['wof.installation.order'])
        from unittest.mock import patch
        with patch.object(Order, '_wof_negative_blocked', return_value=True):
            with self.assertRaises(ValidationError) as caught:
                order._wof_check_stock_products()
        self.assertIn(order.stock_location_id.complete_name, str(caught.exception))

    def test_stock_check_error_explains_where_it_looked(self):
        order = self.make_order()
        order.action_confirm_arrival()
        Sale = type(self.env['sale.order'])
        from unittest.mock import patch

        def refuse(records):
            raise ValidationError('لا يمكن إتمام العملية، الكمية المطلوبة (1.0) أكبر من الكمية المتاحة (0)')
        with patch.object(Sale, 'action_confirm', refuse):
            with self.assertRaises(ValidationError) as caught:
                order.action_create_sale_order()
        message = str(caught.exception)
        self.assertIn('تفاصيل المخزون', message)
        self.assertIn(self.roll.display_name, message)
        self.assertFalse(order.sale_order_id)

    def test_payment_kept_when_invoice_fails(self):
        self.set_invoice_mode('after')
        order = self.make_order()
        order.action_confirm_arrival()
        Order = type(self.env['wof.installation.order'])
        from unittest.mock import patch

        def fail(records):
            raise ValidationError('مخزون غير كافٍ')
        with patch.object(Order, '_wof_create_invoice', fail):
            wizard = self.env['wof.order.payment.wizard'].with_context(default_order_id=order.id).create({'amount': 500})
            result = wizard.action_confirm()
        self.assertEqual(result['tag'], 'display_notification')
        self.assertEqual(order.payment_status, 'paid')
        self.assertFalse(order.invoice_id)

    def test_sale_details_in_note_or_description(self):
        self.set_invoice_mode('manual')
        option = self.root['wof.car.part.options'].create({'code': 'T-DESC', 'name': 'تغطية الحواف'})
        self.part.write({'part_options_ids': [(6, 0, option.ids)]})
        order = self.make_order()
        order.line_ids.wof_line_update({'option_ids': option.ids})
        commands = order._wof_sale_order_lines()
        notes = [c[2]['name'] for c in commands if c[2].get('display_type') == 'line_note']
        self.assertTrue(notes)
        # Extra options are not written on the sale order / invoice.
        self.assertFalse(any('تغطية الحواف' in note for note in notes))
        self.profile.wof_flow_apply('set', {'sale_detail_mode': 'description'})
        commands = order._wof_sale_order_lines()
        self.assertFalse(any(c[2].get('display_type') == 'line_note' for c in commands))
        service = [c[2] for c in commands if c[2].get('wof_order_line_id') and not c[2].get('wof_stock_only')][0]
        self.assertIn(self.film.name, service['name'])
        self.assertNotIn('تغطية الحواف', service['name'])
        self.profile.wof_flow_apply('set', {'sale_detail_mode': 'note'})


    def test_money_position_through_the_whole_flow(self):
        self.set_invoice_mode('manual')
        order = self.make_order()
        order.action_confirm_arrival()
        # Advance before the invoice: owed is the order total.
        self.pay(order, 200)
        order.invalidate_recordset()
        self.assertEqual((order.payment_status, order.amount_paid, order.amount_residual), ('partial', 200, 300))
        self.assertTrue(order.can_register_payment)
        # Invoice posted: the advance is matched, still 300 to collect.
        order.action_create_invoice()
        invoice = order.invoice_id
        if invoice.state == 'draft':
            invoice.action_post()
        order.invalidate_recordset()
        self.assertEqual(order.finance_owed, invoice.amount_total)
        self.assertEqual(order.amount_residual, invoice.amount_total - 200)
        self.assertEqual(invoice.amount_residual, invoice.amount_total - 200)
        # A payment registered on the invoice in accounting counts too.
        self.env['account.payment.register'].with_context(
            active_model='account.move', active_ids=invoice.ids).create({}).action_create_payments()
        order.invalidate_recordset()
        self.assertEqual(order.payment_status, 'paid')
        self.assertFalse(order.can_register_payment)
        # Partial credit note: part of the money is to pay back.
        reversal = self.env['account.move.reversal'].with_context(
            active_model='account.move', active_ids=invoice.ids).create({'reason': 'جزئي', 'journal_id': invoice.journal_id.id})
        action = reversal.refund_moves()
        refund = self.env['account.move'].browse(action.get('res_id'))
        refund.invoice_line_ids[:1].quantity = 1
        for line in refund.invoice_line_ids[1:]:
            line.unlink()
        refund.invoice_line_ids[:1].price_unit = 100
        refund.action_post()
        order.invalidate_recordset()
        self.assertEqual(order.finance_state, 'refund')
        self.assertEqual(order.payment_status, 'paid')
        self.assertFalse(order.can_register_payment)
        self.assertEqual(order.finance_to_refund, refund.amount_total)

    def test_invoice_made_from_sale_order_is_reused(self):
        self.set_invoice_mode('manual')
        order = self.make_order()
        order.action_confirm_arrival()
        sale = order._wof_ensure_sale_order()
        direct = sale._create_invoices()
        order.action_create_invoice()
        self.assertEqual(order.invoice_id, direct)
        self.assertEqual(len(sale.invoice_ids), 1)

    def test_invoice_opens_and_smart_buttons_count(self):
        self.set_invoice_mode('manual')
        order = self.make_order()
        order.action_confirm_arrival()
        action = order.action_create_invoice()
        self.assertEqual(action['res_model'], 'account.move')
        self.assertEqual(action['res_id'], order.invoice_id.id)
        self.assertEqual(action['context']['default_move_type'], 'out_invoice')
        if order.invoice_id.state == 'draft':
            order.invoice_id.action_post()
        order.invalidate_recordset()
        self.assertEqual((order.invoice_count, order.refund_count), (1, 0))
        self.credit_whole_invoice(order)
        order.invalidate_recordset()
        self.assertEqual(order.refund_count, 1)
        refunds = order.action_wof_view_refunds()
        self.assertEqual(refunds['context']['default_move_type'], 'out_refund')
        self.assertTrue(refunds.get('res_id'))

    def test_payment_that_completes_opens_the_invoice(self):
        self.set_invoice_mode('after')
        order = self.make_order()
        order.action_confirm_arrival()
        wizard = self.env['wof.order.payment.wizard'].with_context(default_order_id=order.id).create({'amount': 500})
        action = wizard.action_confirm()
        self.assertTrue(order.invoice_id)
        self.assertEqual(action.get('res_id'), order.invoice_id.id)

    def test_cash_customer_payments_linked_to_the_invoice(self):
        if 'customer_cash_move_id' not in self.env['account.payment']._fields:
            self.skipTest('yousentech_invoicing cash posting is not installed')
        self.set_invoice_mode('after')
        order = self.make_order()
        order.partner_id.pay_type = 'cash'
        order.action_confirm_arrival()
        self.pay(order, 500)
        invoice = order.invoice_id
        self.assertTrue(invoice)
        self.assertEqual(order.payment_ids.customer_cash_move_id, invoice)
        self.assertEqual(invoice.pay_amount_total, 500)

    def test_execution_table_saves_progress_after_intake(self):
        order = self.make_order()
        tech = self.root['hr.employee'].create({'name': 'فني التقدم', 'user_id': self.user.id})
        line = order.line_ids
        line.with_context(wof_skip_technician_check=True)._write_line_internal({'technician_ids': [(6, 0, tech.ids)]})
        order._transition_write({'state': 'in_progress'})
        # What the form sends from the execution table.
        order.write({'line_ids': [(1, line.id, {'execution_progress': 60, 'execution_notes': 'نصف العمل'})]})
        self.assertEqual(line.execution_progress, 60)
        # Commercial changes stay locked.
        with self.assertRaises(ValidationError):
            order.write({'line_ids': [(1, line.id, {'quantity': 2})]})

    # ------------------------------------------------ accessories / extra sales
    def test_extras_priced_on_total_and_invoice(self):
        self.set_invoice_mode('manual')
        order = self.make_order()
        cover = self.root['product.product'].create({'name': 'غطاء مقاعد', 'type': 'product', 'list_price': 150, 'sale_ok': True})
        wash = self.root['product.product'].create({'name': 'غسيل', 'type': 'service', 'list_price': 50, 'sale_ok': True})
        Extra = self.env['wof.installation.extra.line']
        Extra.create([{'order_id': order.id, 'product_id': cover.id, 'quantity': 2, 'price_unit': 150},
                      {'order_id': order.id, 'product_id': wash.id, 'quantity': 1, 'price_unit': 50}])
        self.assertEqual(order.amount_extras, 350)
        self.assertEqual(order.amount_total, 500 + 350)
        self.assertEqual(order.amount_gross, 500)
        order.action_confirm_arrival()
        order.action_create_invoice()
        lines = order.invoice_id.invoice_line_ids.filtered(lambda line: line.display_type == 'product')
        self.assertEqual(lines.filtered(lambda line: line.product_id == cover).quantity, 2)
        self.assertEqual(lines.filtered(lambda line: line.product_id == cover).price_unit, 150)
        self.assertIn(wash, lines.product_id)
        self.assertEqual(order.invoice_id.amount_untaxed, 850)
        # Locked once the sale order is confirmed.
        with self.assertRaises(ValidationError):
            order.extra_line_ids[:1].quantity = 3
        with self.assertRaises(ValidationError):
            Extra.create({'order_id': order.id, 'product_id': wash.id, 'quantity': 1, 'price_unit': 50})

    def test_cancel_through_reason_dialog(self):
        order = self.make_order()
        action = order.action_open_cancel_wizard()
        self.assertEqual(action['res_model'], 'wof.order.cancel.wizard')
        wizard = self.env['wof.order.cancel.wizard'].with_context(action['context']).create({'reason': 'العميل ألغى الموعد'})
        wizard.action_confirm()
        self.assertEqual(order.state, 'cancelled')
        self.assertEqual(order.cancellation_reason, 'العميل ألغى الموعد')

    # ------------------------------------------------ history and screen sections
    def _notes(self, order):
        order.invalidate_recordset(['message_ids'])
        return ' | '.join(str(body) for body in order.message_ids.mapped('body'))

    def test_history_records_service_changes(self):
        order = self.make_order()
        notes = self._notes(order)
        self.assertIn('أُضيف خدمة', notes)
        # What the system fills itself is not history.
        self.assertNotIn('سعر الوحدة', notes)
        line = order.line_ids
        line.write({'film_product_qty': 7})
        notes = self._notes(order)
        self.assertIn('تعديل خدمة', notes)
        self.assertIn('7', notes)
        line.unlink()
        self.assertIn('حُذف خدمة', self._notes(order))

    def test_order_sections_follow_setup(self):
        order = self.make_order()
        self.assertEqual(order.wof_ui_sections, ',customer,services,billing,')
        self.profile.wof_flow_apply('set', {'ui_extras': True, 'ui_intake': True})
        order.invalidate_recordset(['wof_ui_sections'])
        self.assertIn(',extras,', order.wof_ui_sections)
        self.assertIn(',intake,', order.wof_ui_sections)
        self.profile.wof_flow_apply('set', {'ui_extras': False, 'ui_intake': False})

    def test_technician_tasks_drive_progress(self):
        order = self.make_order()
        line = order.line_ids
        techs = self.root['hr.employee'].create([{'name': 'فني ١', 'user_id': self.user.id}, {'name': 'فني ٢'}])
        line.with_context(wof_skip_technician_check=True)._write_line_internal({'technician_ids': [(6, 0, techs.ids)]})
        self.assertEqual(len(line.task_ids), 2)
        order._transition_write({'state': 'in_progress'})
        first = line.task_ids.filtered(lambda task: task.employee_id == techs[0])
        first.done = True
        self.assertEqual(line.execution_progress, 50)
        self.assertTrue(first.done_at)
        (line.task_ids - first).done = True
        self.assertEqual(line.execution_progress, 100)
        # Removing a technician removes his task.
        line.with_context(wof_skip_technician_check=True)._write_line_internal({'technician_ids': [(6, 0, techs[:1].ids)]})
        self.assertEqual(line.task_ids.employee_id, techs[0])


    def test_hidden_sections_keep_stages_moving(self):
        """Execution and quality screens hidden (the default): finishing the work
        completes the services, approves quality, and delivery needs no approval toggle."""
        order = self.make_order()
        tech = self.root['hr.employee'].create({'name': 'فني بسيط', 'user_id': self.user.id})
        order.line_ids.with_context(wof_skip_technician_check=True)._write_line_internal(
            {'technician_ids': [(6, 0, tech.ids)]})
        order._transition_write({'state': 'in_progress'})
        self.assertFalse(order.wof_quality_enabled)
        result = order.action_submit_quality()
        self.assertTrue(result is True or not isinstance(result, dict) or result.get('res_model') != 'wof.quality.send.wizard')
        self.assertEqual(order.line_ids.execution_progress, 100)
        self.assertTrue(order.line_ids.task_ids.done)
        self.assertEqual(order.state, 'ready')
        self.assertTrue(order.quality_passed)
        self.pay(order, order.amount_residual)
        order.action_deliver()
        self.assertEqual(order.state, 'delivered')
        self.assertTrue(order.customer_approved)

    def _ready_order(self):
        order = self.make_order()
        order._transition_write({'state': 'ready', 'quality_passed': True, 'customer_approved': True})
        return order

    def test_delivery_with_money_left(self):
        """Setup choice: block (default), warn with a confirmation, or allow."""
        Order = type(self.env['wof.installation.order'])
        self.assertEqual(self.profile.delivery_unpaid_policy, 'block')
        order = self._ready_order()
        with self.assertRaises(ValidationError):
            order.action_deliver()
        self.assertEqual(order.state, 'ready')
        self.pay(order, 200)  # partly paid is still owed
        with self.assertRaises(ValidationError):
            order.action_deliver()
        self.pay(order, order.amount_residual)
        order.action_deliver()
        self.assertEqual(order.state, 'delivered')

        # Credit customers are exempt.
        credit = self._ready_order()
        with patch.object(Order, '_wof_is_credit_customer', lambda self: True):
            credit.action_deliver()
        self.assertEqual(credit.state, 'delivered')

        self.addCleanup(self.profile.wof_flow_apply, 'set', {'delivery_unpaid_policy': 'block'})
        self.profile.wof_flow_apply('set', {'delivery_unpaid_policy': 'warn'})
        warned = self._ready_order()
        action = warned.action_deliver()
        self.assertEqual(action['res_model'], 'wof.order.deliver.wizard')
        self.assertEqual(warned.state, 'ready')
        wizard = self.env['wof.order.deliver.wizard'].with_context(action['context']).create({})
        self.assertEqual(wizard.amount_residual, warned.amount_residual)
        wizard.action_confirm()
        self.assertEqual(warned.state, 'delivered')

        self.profile.wof_flow_apply('set', {'delivery_unpaid_policy': 'allow'})
        free = self._ready_order()
        free.action_deliver()
        self.assertEqual(free.state, 'delivered')

    def test_quality_screen_on_requires_its_checks(self):
        self.profile.wof_flow_apply('set', {'ui_quality': True})
        self.addCleanup(self.profile.wof_flow_apply, 'set', {'ui_quality': False})
        order = self.make_order()
        tech = self.root['hr.employee'].create({'name': 'فني', 'user_id': self.user.id})
        order.line_ids.with_context(wof_skip_technician_check=True)._write_line_internal(
            {'technician_ids': [(6, 0, tech.ids)]})
        order._transition_write({'state': 'in_progress'})
        order.action_submit_quality()
        self.assertEqual(order.state, 'quality')
        with self.assertRaises(ValidationError):
            order.action_pass_quality()

    def test_technician_sees_execution_only(self):
        technician = self.root['res.users'].create({
            'name': 'فني فقط', 'login': 'tech_only_sections', 'company_id': self.env.company.id,
            'company_ids': [(6, 0, self.env.company.ids)],
            'groups_id': [(6, 0, [self.root.ref('base.group_user').id,
                                  self.root.ref('yousentech_wo_v4.group_wo_technician').id])]})
        order = self.make_order()
        self.assertEqual(order.with_user(technician).wof_ui_sections, ',execution,')
        # Opening the order needs no stock rights (availability is simply not shown).
        tech = self.root['hr.employee'].create({'name': 'فني فقط', 'user_id': technician.id})
        order.line_ids.with_context(wof_skip_technician_check=True)._write_line_internal(
            {'technician_ids': [(6, 0, tech.ids)]})
        order.with_user(technician).read(['stock_summary_html', 'amount_total', 'task_ids'])
        order.line_ids.with_user(technician).wof_line_load()
        # A technician finishes his own tasks only: ending the work, money and
        # documents belong to reception / the supervisor.
        order._transition_write({'state': 'in_progress'})
        as_tech = order.with_user(technician)
        for action in ('action_submit_quality', 'action_register_payment', 'action_create_invoice',
                       'action_create_sale_order'):
            with self.assertRaises(AccessError):
                getattr(as_tech, action)()
        self.assertEqual(order.state, 'in_progress')
        as_tech.my_task_ids.action_mark_done()
        self.assertEqual(order.line_ids.execution_progress, 100)
        self.assertEqual(order.state, 'in_progress')
        self.assertTrue(order.with_user(technician).wof_technician_view)
        self.assertIn(',services,', order.wof_ui_sections)

    def test_technicians_belong_to_the_branch_company(self):
        order = self.make_order()
        other = self.root['res.company'].create({'name': 'فرع آخر للاختبار'})
        foreign = self.root['hr.employee'].create({'name': 'فني فرع آخر', 'company_id': other.id})
        Team = self.root['wof.team.member']
        with self.assertRaises(ValidationError):
            Team.create({'employee_id': foreign.id, 'company_id': order.company_id.id, 'is_technician': True})
        # A member saved before the rule (cross-company) is not offered nor accepted.
        member = Team.create({'employee_id': foreign.id, 'company_id': other.id, 'is_technician': True})
        self.env.cr.execute('UPDATE wof_team_member SET company_id = %s WHERE id = %s', (order.company_id.id, member.id))
        Team.invalidate_model()
        line = order.line_ids
        self.assertNotIn(foreign, line.available_technician_ids)
        with self.assertRaises(ValidationError):
            line.write({'technician_ids': [(4, foreign.id)]})
        # Names on the service card are read without the employee records.
        data = line.wof_line_load()
        self.assertTrue(all(t['name'] for t in data['technicians']))

    # ------------------------------------------------ branch consistency
    def _other_branch(self):
        branch = self.root['res.company'].create({'name': 'فرع الاتساق', 'currency_id': self.env.company.currency_id.id})
        self.user.company_ids = [(4, branch.id)]
        return branch

    def test_foreign_tax_replaced_by_branch_twin(self):
        order = self.make_order()
        country = order.company_id.account_fiscal_country_id or self.root.ref('base.sa')
        other = self.root['res.company'].create({'name': 'شركة ضريبة أخرى', 'country_id': country.id})
        group = self.root['account.tax.group'].create({'name': 'ضريبة', 'company_id': other.id, 'country_id': country.id})
        foreign = self.root['account.tax'].create({'name': 'VAT خارجي', 'amount': 15, 'type_tax_use': 'sale',
                                                   'company_id': other.id, 'tax_group_id': group.id, 'country_id': country.id})
        twin = self.root['account.tax'].create({'name': 'VAT الفرع', 'amount': 15, 'type_tax_use': 'sale',
                                                'company_id': order.company_id.id, 'country_id': country.id})
        line = order.line_ids
        line._write_line_internal({'tax_id': foreign.id})
        self.assertTrue(twin)
        self.assertIn(line.tax_id.company_id, order.company_id | order.company_id.parent_ids)
        self.assertEqual(line.tax_id.amount, 15)
        odd = self.root['account.tax'].create({'name': 'نسبة غريبة', 'amount': 7.3, 'type_tax_use': 'sale',
                                               'company_id': other.id, 'tax_group_id': group.id, 'country_id': country.id})
        with self.assertRaises(ValidationError):
            line._write_line_internal({'tax_id': odd.id})

    def test_products_of_another_company_refused(self):
        order = self.make_order()
        other = self.root['res.company'].create({'name': 'شركة أصناف أخرى'})
        foreign = self.root['product.product'].create({'name': 'صنف شركة أخرى', 'type': 'product', 'company_id': other.id})
        with self.assertRaises(ValidationError):
            self.env['wof.branch.helpers']._wof_check_product_branch(foreign, order.company_id, 'ملحق')
        self.assertNotIn(foreign.id, [p['id'] for p in order.line_ids._wof_stock_choices()])

    def test_branch_change_checks_technicians_and_reprices(self):
        order = self.make_order()
        tech = self.root['hr.employee'].create({'name': 'فني الفرع الأول', 'company_id': order.company_id.id})
        self.root['wof.team.member'].create({'employee_id': tech.id, 'company_id': order.company_id.id})
        order.line_ids.write({'technician_ids': [(6, 0, tech.ids)]})
        branch = self._other_branch()
        with self.assertRaises(ValidationError):
            order.with_context(allowed_company_ids=[order.company_id.id, branch.id]).write({'company_id': branch.id})
        order.line_ids.write({'technician_ids': [(5, 0, 0)]})
        order.with_context(allowed_company_ids=[order.company_id.id, branch.id]).write({'company_id': branch.id})
        self.assertEqual(order.line_ids.company_id, branch)
        if order.line_ids.tax_id:
            self.assertIn(order.line_ids.tax_id.company_id, branch | branch.parent_ids)

    def test_my_tasks_and_supervisor_board(self):
        Users = self.root['res.users']
        base = [self.root.ref('base.group_user').id]
        tech_a = Users.create({'name': 'فني أ مهام', 'login': 'tasks_tech_a', 'company_id': self.env.company.id,
                               'company_ids': [(6, 0, self.env.company.ids)],
                               'groups_id': [(6, 0, base + [self.root.ref('yousentech_wo_v4.group_wo_technician').id])]})
        tech_b = Users.create({'name': 'فني ب مهام', 'login': 'tasks_tech_b', 'company_id': self.env.company.id,
                               'company_ids': [(6, 0, self.env.company.ids)],
                               'groups_id': [(6, 0, base + [self.root.ref('yousentech_wo_v4.group_wo_technician').id])]})
        emp_a = self.root['hr.employee'].create({'name': 'فني أ مهام', 'user_id': tech_a.id})
        emp_b = self.root['hr.employee'].create({'name': 'فني ب مهام', 'user_id': tech_b.id})
        order = self.make_order()
        order.line_ids.with_context(wof_skip_technician_check=True)._write_line_internal(
            {'technician_ids': [(6, 0, (emp_a | emp_b).ids)]})
        task_a = order.task_ids.filtered(lambda t: t.employee_id == emp_a)
        self.assertEqual(task_a.status, 'waiting')
        # Inside the order each technician sees his own task only.
        # (each user reads in his own request; clear this transaction's cache to mimic it)
        order.invalidate_recordset(['my_task_ids'])
        self.assertEqual(order.with_user(tech_a).read(['my_task_ids'])[0]['my_task_ids'], task_a.ids)
        # «مهامي»: own tasks; can't finish before execution, nor someone else's.
        mine = self.env['wof.technician.task'].with_user(tech_a).search([('employee_user_id', '=', tech_a.id)])
        self.assertEqual(mine, task_a.with_user(tech_a))
        with self.assertRaises(ValidationError):
            mine.action_mark_done()
        order._transition_write({'state': 'in_progress'})
        self.assertEqual(task_a.status, 'open')
        task_b = (order.task_ids - task_a).with_user(tech_a)
        with self.assertRaises(AccessError):
            task_b.action_mark_done()
        mine.action_mark_done()
        self.assertEqual(task_a.status, 'done')
        self.assertEqual(order.line_ids.execution_progress, 50)
        # Touch screen data: the car in «أنجزتها» once his tasks are done; one tap reopens.
        Screen = self.env['wof.technician.task'].with_user(tech_a)
        data = Screen.wof_my_tasks_load()
        self.assertEqual([o['id'] for o in data['groups']['done']], order.ids)
        self.assertEqual(len(data['groups']['done'][0]['tasks']), 1)
        data = task_a.with_user(tech_a).wof_my_task_set(False)
        self.assertEqual([o['id'] for o in data['groups']['now']], order.ids)
        self.assertEqual(data['groups']['now'][0]['done_count'], 0)
        task_a.with_user(tech_a).wof_my_task_set(True)
        self.assertEqual(self.env['wof.installation.order'].with_user(tech_a).open_main_menu()['tag'], 'wof_my_tasks')
        self.assertEqual((order.task_done_count, order.task_count), (1, 2))
        # The supervisor (tester is manager) finishes for anyone.
        (order.task_ids - task_a).action_mark_done()
        self.assertEqual(order.line_ids.execution_progress, 100)
        mine.action_mark_open()
        self.assertEqual(order.line_ids.execution_progress, 50)
        # A user linked to the employee later gets the tasks.
        tech_c = Users.create({'name': 'فني ج مهام', 'login': 'tasks_tech_c', 'company_id': self.env.company.id,
                               'company_ids': [(6, 0, self.env.company.ids)],
                               'groups_id': [(6, 0, base + [self.root.ref('yousentech_wo_v4.group_wo_technician').id])]})
        emp_b.user_id = tech_c
        self.assertEqual((order.task_ids - task_a).employee_user_id, tech_c)
