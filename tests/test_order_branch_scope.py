# -*- coding: utf-8 -*-
"""Everything an installation order shows and uses belongs to the order's branch.

The user works in several branches; the company switcher shows the main one
while the order is for another branch.
"""

from odoo.tests import tagged

from . import test_order_billing as base


@tagged('post_install', '-at_install')
class TestOrderBranchScope(base.TestOrderBilling):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        root = cls.root
        cls.main = root.company
        cls.branch = root['res.company'].create({'name': 'فرع الدمام للاختبار', 'parent_id': cls.main.id})
        cls.other = root['res.company'].create({'name': 'شركة مستقلة للاختبار'})
        cls.user.write({'company_ids': [(4, cls.branch.id), (4, cls.other.id)]})
        cls.env = cls.env(context=dict(cls.env.context, allowed_company_ids=[cls.main.id, cls.branch.id, cls.other.id]))
        Employee = root['hr.employee']
        cls.me_main = Employee.create({'name': 'أنا في الرئيسي', 'company_id': cls.main.id, 'user_id': cls.user.id})
        cls.me_other = Employee.create({'name': 'أنا في المستقلة', 'company_id': cls.other.id})
        cls.me_other.user_id = cls.user  # an Odoo user has one employee per company
        Team = root['wof.team.member']
        cls.sup_main = Employee.create({'name': 'مشرف الرئيسي', 'company_id': cls.main.id})
        cls.sup_other = Employee.create({'name': 'مشرف المستقلة', 'company_id': cls.other.id})
        cls.tech_other = Employee.create({'name': 'فني المستقلة', 'company_id': cls.other.id})
        Team.create([
            {'employee_id': cls.sup_main.id, 'company_id': cls.main.id, 'is_supervisor': True, 'is_technician': False},
            {'employee_id': cls.sup_other.id, 'company_id': cls.other.id, 'is_supervisor': True, 'is_technician': False},
            {'employee_id': cls.tech_other.id, 'company_id': cls.other.id, 'is_technician': True},
        ])
        Salesman = root['salesman']
        cls.sales_main = Salesman.create({'name': 'مندوب الرئيسي', 'sale_user': cls.user.id, 'company_id': cls.main.id})
        cls.sales_other = Salesman.create({'name': 'مندوب المستقلة', 'sale_user': cls.user.id, 'company_id': cls.other.id})
        cls.branch_wh = root['stock.warehouse'].search([('company_id', '=', cls.branch.id)], limit=1)
        cls.branch.default_warehouse_id = cls.branch_wh
        cls.other_wh = root['stock.warehouse'].search([('company_id', '=', cls.other.id)], limit=1)
        cls.other.default_warehouse_id = cls.other_wh

    def order_for(self, company, **values):
        partner = self.root['res.partner'].create({'name': 'عميل %s' % company.name, 'mobile': '0500000777'})
        size = self.env['wof.car.size'].search([], limit=1)
        order = self.env['wof.installation.order'].create(dict({
            'partner_id': partner.id, 'vehicle_plate': 'BR 1', 'car_size_id': size.id,
            'appointment_at': '2026-12-01', 'company_id': company.id}, **values))
        return order

    def test_people_of_the_order_branch(self):
        self.assertEqual(self.env.company, self.main)
        order = self.order_for(self.other)
        self.assertEqual(order.advisor_id, self.me_other)
        self.assertEqual(order.salesperson_id, self.sales_other)
        self.assertEqual(order.available_supervisor_ids, self.sup_other)
        self.assertNotIn(self.sales_main, order.salesman_candidate_ids)

    def test_technicians_of_the_order_branch(self):
        order = self.order_for(self.other)
        line = self.env['wof.installation.order.line'].new({'order_id': order.id})
        self.assertEqual(line.available_technician_ids._origin, self.tech_other)

    def test_stock_of_the_order_branch(self):
        order = self.order_for(self.branch)
        self.assertEqual(order.picking_type_id.warehouse_id, self.branch_wh)
        self.assertEqual(order.stock_location_id, self.branch_wh.lot_stock_id)
        self.assertIn(('company_id', '=', self.branch.id), order.wof_picking_type_domain)

    def test_payment_journals_of_the_order_branch(self):
        order = self.order_for(self.other)
        journals = order._wof_allowed_payment_journals()
        self.assertTrue(all(journal.company_id == self.other for journal in journals))
        branch_order = self.order_for(self.branch)
        # A branch without journals of its own receives on its parent's (Odoo branches).
        parent = self.root['account.journal'].search([('company_id', '=', self.main.id), ('type', 'in', ('bank', 'cash'))])
        self.assertTrue(parent)
        self.assertEqual(branch_order._wof_allowed_payment_journals(), parent)

    def test_sale_order_and_invoice_in_the_order_branch(self):
        order = self.order_for(self.branch)
        self.env['wof.installation.order.line'].create({
            'order_id': order.id, 'service_type_id': self.activity.id,
            'film_category_id': self.film.id, 'car_part_id': self.part.id})
        order.action_confirm_arrival()
        order.action_create_sale_order()
        sale = order.sale_order_id
        self.assertEqual(sale.company_id, self.branch)
        self.assertEqual(sale.warehouse_id, self.branch_wh)
        self.assertEqual(sale.picking_ids.picking_type_id.warehouse_id, self.branch_wh)
        order.action_create_invoice()
        invoice = order.invoice_id
        self.assertEqual(invoice.company_id, self.branch)
        self.assertIn(invoice.journal_id.company_id, self.branch | self.main)

    def test_order_number_from_the_order_branch_sequence(self):
        self.root['ir.sequence'].create({'name': 'أوامر المستقلة', 'code': 'wof.installation.order',
                                         'prefix': 'OTH/', 'padding': 3, 'company_id': self.other.id})
        order = self.order_for(self.other)
        self.assertTrue(order.name.startswith('OTH/'), order.name)
        self.assertFalse(self.order_for(self.main).name.startswith('OTH/'))

    def test_product_pickers_limited_to_the_branch(self):
        order = self.order_for(self.other)
        line = self.env['wof.installation.order.line'].create({
            'order_id': order.id, 'service_type_id': self.activity.id,
            'film_category_id': self.film.id, 'car_part_id': self.part.id})
        for model, field in (('wof.installation.order.line', 'film_product_id'),
                             ('wof.installation.material.line', 'product_id'),
                             ('wof.installation.order.line.part', 'product_id')):
            domain = str(self.env[model]._fields[field].domain)
            self.assertIn('company_id', domain, '%s.%s' % (model, field))
        self.assertEqual(line.company_id, self.other)


for _name in dir(base.TestOrderBilling):
    if _name.startswith('test_') and _name not in TestOrderBranchScope.__dict__:
        setattr(TestOrderBranchScope, _name, None)
