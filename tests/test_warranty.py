# -*- coding: utf-8 -*-
"""Warranty phase 1: issue at delivery, periods (film / component / order),
logs, auto-replacement, return, expiry, print rule, settings and rights."""

from datetime import date, timedelta
from unittest.mock import patch

from dateutil.relativedelta import relativedelta

from odoo import fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged

from odoo.addons.yousentech_wo_v4.models.warranty_common import WARRANTY_TOKEN, warranty_end, warranty_label

from . import test_commission_ledger as base


@tagged('post_install', '-at_install')
class TestWarranty(base.TestCommissionLedger):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.film.wof_film_apply('basic', {'warranty_period': 5, 'warranty_unit': 'year'})
        cls.Line = cls.root['wof.warranty.line']

    def make_order(self, plate='KZN 1'):
        if plate == 'KZN 1':
            return super().make_order()
        partner = self.root['res.partner'].create({'name': 'عميل آخر', 'mobile': '0500000098'})
        order = self.env['wof.installation.order'].create({
            'partner_id': partner.id, 'vehicle_plate': plate, 'car_size_id': self.env['wof.car.size'].search([], limit=1).id,
            'appointment_at': '2026-12-01',
        })
        self.env['wof.installation.order.line'].create({
            'order_id': order.id, 'service_type_id': self.activity.id,
            'film_category_id': self.film.id, 'car_part_id': self.part.id,
        })
        order.line_ids.with_context(wof_skip_technician_check=True)._write_line_internal(
            {'technician_ids': [(6, 0, self.techs.ids)]})
        return order

    def deliver_order(self, plate='KZN 1'):
        order = self.make_order(plate)
        self.deliver(order)
        self.assertEqual(order.state, 'delivered')
        return order

    def plain_user(self, *groups):
        names = ['base.group_user', 'yousentech_wo_v4.group_wo_user', 'account.group_account_invoice',
                 'sales_team.group_sale_salesman_all_leads', 'stock.group_stock_user', *groups]
        return self.root['res.users'].with_context(no_reset_password=True).create({
            'name': 'موظف استقبال', 'login': 'wof_warranty_%s' % len(self.root['res.users'].search([])),
            'groups_id': [(6, 0, [self.root.ref(g).id for g in names])],
        })

    # ------------------------------------------------------------ helpers
    def test_labels_and_end_dates(self):
        self.assertEqual(warranty_label(0, 'year'), 'بدون ضمان')
        self.assertEqual(warranty_label(1, 'year'), 'سنة')
        self.assertEqual(warranty_label(2, 'month'), 'شهران')
        self.assertEqual(warranty_label(5, 'year'), '5 سنوات')
        self.assertEqual(warranty_label(18, 'month'), '18 شهر')
        self.assertEqual(warranty_end(date(2024, 2, 29), 1, 'year'), date(2025, 2, 28))
        self.assertEqual(warranty_end(date(2026, 1, 31), 1, 'month'), date(2026, 2, 28))
        self.assertEqual(warranty_end(date(2026, 1, 1), 10, 'day'), date(2026, 1, 11))

    # ------------------------------------------------------------ issue
    def test_issue_at_delivery(self):
        order = self.make_order()
        self.assertEqual(order.line_ids.warranty_label, '5 سنوات')
        self.assertEqual(order.line_ids.warranty_source, 'film')
        self.to_ready(order)
        self.assertFalse(order.warranty_id)  # not before delivery
        self.deliver_ready(order)
        warranty = order.warranty_id
        self.assertTrue(warranty.name.startswith('WAR/'))
        self.assertEqual((order.warranty_status, order.warranty_reference), ('issued', warranty.name))
        self.assertEqual(warranty.vehicle_id, order.vehicle_id)
        line = warranty.line_ids
        self.assertEqual(len(line), 1)
        today = fields.Date.context_today(warranty)
        self.assertEqual((line.date_start, line.date_end), (today, today + relativedelta(years=5)))
        self.assertEqual((line.state, line.car_part_id, line.period_label), ('active', self.part, '5 سنوات'))
        self.assertEqual(warranty.event_ids.mapped('event_type'), ['issue'])
        self.assertEqual(order.vehicle_id.warranty_active_count, 1)
        # Delivering twice is impossible; the certificate stays one.
        with self.assertRaises(ValidationError):
            order.action_deliver()
        self.assertEqual(self.root['wof.warranty'].search_count([('order_id', '=', order.id)]), 1)

    def test_timeline_tells_the_story(self):
        order = self.make_order()
        order.line_ids.write({'warranty_custom': True, 'warranty_custom_period': 18, 'warranty_custom_unit': 'month'})
        self.deliver(order)
        first = order.warranty_id
        second = self.deliver_order()
        entries = first._wof_timeline_entries()
        self.assertEqual([entry['kind'] for entry in entries], ['duration', 'issue', 'replace'])
        self.assertIn('من 5 سنوات إلى 18 شهر', entries[0]['note'])
        html = str(first.timeline_html)
        self.assertIn('wof_tl_item is-violet', html)
        self.assertIn('استبدال تلقائي', html)
        self.assertIn(second.warranty_id.name, html)
        # Text is escaped.
        self.assertNotIn('<script', str(second.warranty_id.timeline_html))
        action = self.film.action_wof_warranty_duration_log()
        self.assertEqual(action['domain'], [('film_id', '=', self.film.id)])
        self.assertEqual(action['res_model'], 'wof.warranty.duration.log')

    def test_no_warranty_period_no_certificate(self):
        self.film.wof_film_apply('basic', {'warranty_period': 0})
        self.addCleanup(self.film.wof_film_apply, 'basic', {'warranty_period': 5})
        order = self.deliver_order()
        self.assertFalse(order.warranty_id)
        self.assertEqual(order.warranty_status, 'not_applicable')
        self.assertEqual(order.line_ids.warranty_label, 'بدون ضمان')

    def test_service_area_gives_a_line_per_part(self):
        kids = self.root['wof.car.parts']
        for code in ('WA-1', 'WA-2'):
            kids |= self.root['wof.car.parts'].create({
                'code': code, 'name': 'جزء %s' % code, 'part_type': 'car_part',
                'product_id': self.root['product.product'].create({'name': code, 'type': 'service'}).id})
        area = self.root['wof.car.parts'].create({
            'code': 'WA-AREA', 'name': 'منطقة الضمان', 'part_type': 'service_area',
            'product_id': self.root['product.product'].create({'name': 'WA-AREA', 'type': 'service'}).id})
        self.root['wof.service.area.template'].create({'name': 'كامل', 'service_area_id': area.id,
                                                       'component_ids': [(6, 0, kids.ids)], 'is_default': True})
        self.film.wof_film_apply('comp_add', {'part_id': area.id})
        self.set_matrix(100, 'equal')
        order = self.make_order()
        order.wof_add_services([{'film_id': self.film.id, 'part_id': area.id}])
        area_line = order.line_ids.filtered(lambda rec: rec.car_part_id == area)
        area_line.with_context(wof_skip_technician_check=True)._write_line_internal(
            {'technician_ids': [(6, 0, self.techs.ids)]})
        for part in area_line.part_line_ids:
            area_line.wof_area_update(part.ids, {'technician_ids': self.techs.ids})
        self.deliver(order)
        lines = order.warranty_id.line_ids
        self.assertEqual(set(lines.car_part_id.ids), set((kids | self.part).ids))
        area_lines = lines.filtered(lambda line: line.area_id == area)
        self.assertEqual(len(area_lines), 2)
        self.assertIn('منطقة الضمان', area_lines[0].service_label)

    # ------------------------------------------------------------ periods
    def test_component_period_and_logs(self):
        part_line = self.film.film_part_line_ids.filtered(lambda rec: rec.car_part_id == self.part)
        self.addCleanup(self.film.wof_film_apply, 'comp_warranty', {'line_id': part_line.id, 'custom': False})
        snap = self.film.wof_film_apply('comp_warranty', {'line_id': part_line.id, 'custom': True,
                                                          'period': 3, 'unit': 'year'})
        component = next(c for c in snap['components'] if c['line_id'] == part_line.id)
        self.assertEqual(component['warranty'], {'custom': True, 'period': 3, 'unit': 'year', 'label': '3 سنوات'})
        order = self.make_order()
        self.assertEqual((order.line_ids.warranty_label, order.line_ids.warranty_source), ('3 سنوات', 'part'))
        # A film change does not touch a component with its own period.
        self.film.wof_film_apply('basic', {'warranty_period': 7})
        self.addCleanup(self.film.wof_film_apply, 'basic', {'warranty_period': 5})
        self.assertEqual(order.line_ids.warranty_label, '3 سنوات')
        logs = self.root['wof.warranty.duration.log'].search([('film_id', '=', self.film.id)], order='id')
        self.assertEqual([(log.scope, log.old_value, log.new_value) for log in logs[-2:]],
                         [('film_part', '5 سنوات', '3 سنوات'), ('film', '5 سنوات', '7 سنوات')])
        self.assertEqual(logs[-1].user_id, self.user)
        with self.assertRaises(ValidationError):
            self.film.wof_film_apply('comp_warranty', {'line_id': part_line.id, 'custom': True,
                                                       'period': -1, 'unit': 'year'})
        with self.assertRaises(ValidationError):
            self.film.wof_film_apply('comp_warranty', {'line_id': part_line.id, 'custom': True,
                                                       'period': 1, 'unit': 'week'})

    def test_order_period_override_by_supervisor_only(self):
        order = self.make_order()
        line = order.line_ids
        self.assertTrue(line.warranty_can_edit)  # center manager = warranty manager
        # Through the order form (line commands from the warranty tab).
        order.write({'line_ids': [(1, line.id, {'warranty_custom': True, 'warranty_custom_period': 18,
                                                'warranty_custom_unit': 'month'})]})
        self.assertEqual((line.warranty_label, line.warranty_source), ('18 شهر', 'order'))
        log = order.warranty_duration_log_ids
        self.assertEqual((log.scope, log.old_value, log.new_value, log.user_id),
                         ('order_line', '5 سنوات', '18 شهر', self.user))
        reception = self.plain_user()
        line_as_reception = line.with_user(reception)
        self.assertFalse(line_as_reception.warranty_can_edit)
        with self.assertRaises(AccessError):
            line_as_reception.write({'warranty_custom_period': 2})
        with self.assertRaises(ValidationError):
            line.write({'warranty_custom_period': -2})
        self.deliver(order)
        self.assertEqual(order.warranty_id.line_ids.period_label, '18 شهر')
        self.assertEqual(order.warranty_id.line_ids.date_end,
                         fields.Date.context_today(order) + relativedelta(months=18))
        with self.assertRaises(ValidationError):
            line.write({'warranty_custom': False})

    def test_order_override_back_to_default(self):
        order = self.make_order()
        line = order.line_ids
        line.write({'warranty_custom': True, 'warranty_custom_period': 2, 'warranty_custom_unit': 'year'})
        line.write({'warranty_custom': False})
        self.assertEqual((line.warranty_label, line.warranty_custom_period), ('5 سنوات', 0))
        self.assertEqual(order.warranty_duration_log_ids.sorted('id').mapped('new_value'),
                         ['سنتان', '5 سنوات (الافتراضية)'])

    # ------------------------------------------------------------ replacement & return
    def test_auto_replacement_and_restore_on_return(self):
        first = self.deliver_order()
        old = first.warranty_id.line_ids
        second = self.deliver_order()
        self.assertEqual(second.vehicle_id, first.vehicle_id)
        new = second.warranty_id.line_ids
        self.assertEqual((old.state, old.replaced_by_id), ('replaced', new))
        self.assertEqual(first.warranty_id.status, 'expired')
        self.assertIn('replace', first.warranty_id.event_ids.mapped('event_type'))
        self.assertEqual(first.vehicle_id.warranty_active_count, 1)
        # Another car keeps its own warranty.
        other = self.deliver_order(plate='ABJ 77')
        self.assertEqual(other.warranty_id.line_ids.state, 'active')
        self.assertEqual(new.state, 'active')
        # Return of the second order: its certificate is cancelled, the old line comes back.
        second.write({'cancellation_reason': 'مرتجع'})
        second.action_cancel()
        self.assertEqual(second.state, 'cancelled')
        self.assertEqual((second.warranty_id.state, new.state), ('cancelled', 'cancelled'))
        self.assertIn('مرتجع', second.warranty_id.cancel_reason)
        self.assertEqual((old.state, old.replaced_by_id.id), ('active', False))
        self.assertIn('restore', first.warranty_id.event_ids.mapped('event_type'))

    def test_restored_line_past_its_end_is_expired(self):
        first = self.deliver_order()
        old = first.warranty_id.line_ids
        second = self.deliver_order()
        old.with_context(wof_warranty_token=WARRANTY_TOKEN).write({'date_end': date.today() - timedelta(days=1)})
        second.warranty_id._wof_cancel('اختبار')
        self.assertEqual(old.state, 'expired')

    def test_different_activity_is_not_replaced(self):
        first = self.deliver_order()
        old = first.warranty_id.line_ids
        other_activity = self.root['wof.service.type'].with_context(active_test=False).search([('id', '!=', self.activity.id)], limit=1)
        self.assertTrue(other_activity)
        # Same car and part, another activity: both stay active.
        line = old.with_context(wof_warranty_token=WARRANTY_TOKEN)
        line.write({'service_type_id': other_activity.id})
        self.deliver_order()
        self.assertEqual(old.state, 'active')

    # ------------------------------------------------------------ expiry
    def test_expiry_job(self):
        order = self.deliver_order()
        line = order.warranty_id.line_ids
        self.assertEqual(self.Line._wof_cron_expire(), 0)
        line.with_context(wof_warranty_token=WARRANTY_TOKEN).write({'date_end': date.today() - timedelta(days=1)})
        self.assertEqual(self.Line._wof_cron_expire(), 1)
        self.assertEqual((line.state, order.warranty_id.status), ('expired', 'expired'))
        self.assertEqual(order.warranty_id.event_ids.sorted('id')[-1].event_type, 'expire')
        self.assertEqual(self.Line._wof_cron_expire(), 0)  # once only

    # ------------------------------------------------------------ printing
    def test_print_blocked_while_unpaid(self):
        order = self.deliver_order()
        warranty = order.warranty_id
        self.assertGreater(order.amount_residual, 0)
        self.assertIn('مبلغ متبقٍ', warranty._wof_print_block_reason())
        self.assertTrue(order.warranty_print_block)
        with self.assertRaises(ValidationError):
            warranty.action_print_certificate()
        with self.assertRaises(ValidationError):
            self.root['ir.actions.report']._render_qweb_html('yousentech_wo_v4.report_wof_warranty', warranty.ids)
        # Setting off: prints.
        self.profile.wof_flow_apply('set', {'warranty_print_block_unpaid': False})
        self.addCleanup(self.profile.wof_flow_apply, 'set', {'warranty_print_block_unpaid': True})
        self.assertEqual(warranty._wof_print_block_reason(), '')
        html = self.root['ir.actions.report']._render_qweb_html('yousentech_wo_v4.report_wof_warranty', warranty.ids)[0]
        self.assertIn(warranty.name, html.decode())
        self.assertEqual(warranty.action_print_certificate()['report_name'], 'yousentech_wo_v4.report_wof_warranty')

    def test_credit_customer_prints(self):
        order = self.deliver_order()
        self.assertTrue(order.warranty_id._wof_print_block_reason())
        Order = type(self.root['wof.installation.order'])
        with patch.object(Order, '_wof_is_credit_customer', lambda rec: True):
            self.assertEqual(order.warranty_id._wof_print_block_reason(), '')

    def test_print_shows_terms_and_header(self):
        self.profile.wof_flow_apply('set', {'warranty_print_block_unpaid': False})
        self.addCleanup(self.profile.wof_flow_apply, 'set', {'warranty_print_block_unpaid': True})
        self.profile.write({'warranty_terms_mode': 'html', 'warranty_terms_html': '<p>لا يشمل <b>الخدوش</b></p>'})
        order = self.deliver_order()
        html = self.root['ir.actions.report']._render_qweb_html(
            'yousentech_wo_v4.report_wof_warranty', order.warranty_id.ids)[0].decode()
        self.assertIn('<b>الخدوش</b>', html)
        self.assertIn('شهادة ضمان', html)

    # ------------------------------------------------------------ safety
    def test_records_cannot_be_forged_or_edited(self):
        order = self.deliver_order()
        warranty = order.warranty_id
        with self.assertRaises(AccessError):
            self.env['wof.warranty'].create({'name': 'X', 'company_id': self.env.company.id, 'order_id': order.id,
                                             'partner_id': order.partner_id.id, 'issue_date': '2026-01-01'})
        with self.assertRaises(UserError):
            warranty.write({'issue_date': '2020-01-01'})
        with self.assertRaises(UserError):
            warranty.line_ids.write({'date_end': '2099-01-01'})
        with self.assertRaises(UserError):
            warranty.unlink()
        with self.assertRaises(UserError):
            warranty.event_ids.write({'note': 'x'})
        with self.assertRaises(UserError):
            warranty.event_ids.unlink()
        with self.assertRaises(AccessError):
            self.env['wof.warranty.event'].create({'warranty_id': warranty.id, 'event_type': 'cancel',
                                                   'user_id': self.user.id})
        with self.assertRaises(ValidationError):
            order.write({'warranty_id': False})
        with self.assertRaises(UserError):
            self.root['wof.warranty.duration.log'].search([], limit=1).unlink()

    def test_reception_sees_and_delivers(self):
        """A reception user (no warranty level) delivers and gets the certificate."""
        reception = self.plain_user()
        order = self.make_order()
        self.to_ready(order)
        self.profile.wof_flow_apply('set', {'delivery_unpaid_policy': 'allow'})
        self.addCleanup(self.profile.wof_flow_apply, 'set', {'delivery_unpaid_policy': 'block'})
        order.write({'customer_approved': True}) if not order.customer_approved else None
        order.with_user(reception).action_deliver()
        warranty = order.warranty_id.with_user(reception)
        self.assertEqual(warranty.line_ids.state, 'active')
        self.assertEqual(warranty.event_ids.user_id, reception)

    # ------------------------------------------------------------ settings & rights
    def test_settings_and_log(self):
        Log = self.root['wof.warranty.setting.log']
        before = Log.search_count([])
        snap = self.profile.wof_flow_apply('set', {'warranty_redo_policy': 'restart'})
        self.addCleanup(self.profile.wof_flow_apply, 'set', {'warranty_redo_policy': 'continue'})
        self.assertEqual(snap['warranty']['redo'], 'restart')
        log = Log.search([], limit=1)
        self.assertEqual((log.setting, log.old_value, log.new_value, log.user_id),
                         ('مدة الضمان بعد إعادة التركيب', 'يكمل الباقي', 'يبدأ من جديد', self.user))
        self.profile.wof_flow_apply('set', {'warranty_order_commission': 'redo_tech'})
        self.addCleanup(self.profile.wof_flow_apply, 'set', {'warranty_order_commission': 'none'})
        self.profile.wof_flow_apply('set', {'warranty_redo_policy': 'restart'})  # same value: no log
        self.assertEqual(Log.search_count([]), before + 2)
        with self.assertRaises(ValidationError):
            self.profile.wof_flow_apply('set', {'warranty_order_commission': 'all'})
        self.profile.write({'warranty_terms_html': '<p>شروط</p>'})
        self.assertEqual(Log.search([], limit=1).new_value, 'عُدِّل النص')
        self.assertTrue(snap['warranty']['print_block'])
        with self.assertRaises(AccessError):
            self.profile.with_user(self.plain_user()).write({'warranty_redo_policy': 'restart'})
        action = self.profile.action_wof_warranty_terms()
        self.assertEqual((action['res_model'], action['target']), ('wof.company.profile', 'new'))

    def test_permission_levels_chain(self):
        ref = self.root.ref
        manager = ref('yousentech_wo_v4.group_wo_warranty_manager')
        supervisor = ref('yousentech_wo_v4.group_wo_warranty_supervisor')
        claim = ref('yousentech_wo_v4.group_wo_warranty_claim')
        self.assertIn(supervisor, manager.implied_ids)
        self.assertIn(claim, supervisor.implied_ids)
        self.assertIn(manager, ref('yousentech_wo_v4.group_wo_manager').implied_ids)
        self.assertTrue(self.user.has_group('yousentech_wo_v4.group_wo_warranty_manager'))
        supervisor_user = self.plain_user('yousentech_wo_v4.group_wo_warranty_supervisor')
        order = self.make_order()
        line = order.line_ids.with_user(supervisor_user)
        self.assertTrue(line.warranty_can_edit)
        line.write({'warranty_custom': True, 'warranty_custom_period': 2, 'warranty_custom_unit': 'year'})
        self.assertEqual(order.warranty_duration_log_ids.user_id, supervisor_user)


# Only the warranty tests run here: the commission tests already run in their own class.
for _name in dir(base.TestCommissionLedger):
    if _name.startswith('test_') and _name not in TestWarranty.__dict__:
        setattr(TestWarranty, _name, None)
