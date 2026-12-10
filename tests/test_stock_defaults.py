# -*- coding: utf-8 -*-
"""Where the films are taken from: inventory defaults of the user, then of the branch."""

from odoo.exceptions import ValidationError
from odoo.tests import tagged

from . import test_order_billing as base


@tagged('post_install', '-at_install')
class TestStockDefaults(base.TestOrderBilling):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        root = cls.root
        cls.company = root.company
        cls.main_wh = root['stock.warehouse'].search([('company_id', '=', cls.company.id)], limit=1)
        cls.film_wh = root['stock.warehouse'].create({'name': 'مستودع الأفلام', 'code': 'WFLM',
                                                      'company_id': cls.company.id})
        cls.company.write({'default_warehouse_id': False, 'allowed_warehouse_ids': [(5, 0, 0)],
                           'sale_picking_type_id': False})

    def set_user(self, **values):
        Config = self.root['res.user.inventory.config']
        Config.search([('user_id', '=', self.user.id)]).unlink()
        return Config.create(dict({'user_id': self.user.id, 'company_id': self.company.id,
                                   'operation_type': 'outgoing'}, **values))

    def test_nothing_configured_warns_and_blocks(self):
        order = self.make_order()
        self.assertFalse(order.picking_type_id)
        self.assertEqual(order.wof_stock_defaults_source, 'none')
        self.assertIn('لا توجد افتراضيات مخزون', order.wof_stock_warning)
        with self.assertRaises(ValidationError):
            order.action_confirm_arrival()
        # Chosen by hand, in the branch: allowed.
        order.picking_type_id = self.film_wh.out_type_id
        order._onchange_wof_picking_type()
        self.assertEqual(order.stock_location_id, self.film_wh.lot_stock_id)
        self.assertFalse(order.wof_stock_warning)
        order.action_confirm_arrival()

    def test_company_defaults(self):
        self.company.default_warehouse_id = self.film_wh
        order = self.make_order()
        self.assertEqual(order.wof_stock_defaults_source, 'company')
        self.assertEqual(order.picking_type_id, self.film_wh.out_type_id)
        self.assertEqual(order.stock_location_id, self.film_wh.lot_stock_id)
        order.action_confirm_arrival()
        order.action_create_sale_order()
        self.assertEqual(order.sale_order_id.warehouse_id, self.film_wh)
        picking = order.sale_order_id.picking_ids
        self.assertEqual(picking.picking_type_id, self.film_wh.out_type_id)
        self.assertEqual(picking.location_id, self.film_wh.lot_stock_id)

    def test_company_sale_operation_type(self):
        self.company.sale_picking_type_id = self.film_wh.out_type_id
        order = self.make_order()
        self.assertEqual(order.picking_type_id, self.film_wh.out_type_id)
        self.assertEqual(order.stock_location_id, self.film_wh.lot_stock_id)

    def test_user_defaults_win_over_company(self):
        self.company.default_warehouse_id = self.main_wh
        self.set_user(allowed_warehouse_ids=[(6, 0, self.film_wh.ids)], default_warehouse_id=self.film_wh.id,
                      picking_type_id=self.film_wh.out_type_id.id)
        order = self.make_order()
        self.assertEqual(order.wof_stock_defaults_source, 'user')
        self.assertEqual(order.picking_type_id, self.film_wh.out_type_id)
        self.assertEqual(order.stock_location_id, self.film_wh.lot_stock_id)

    def test_user_config_of_another_operation_is_ignored(self):
        self.company.default_warehouse_id = self.main_wh
        self.set_user(operation_type='incoming', default_warehouse_id=self.film_wh.id)
        order = self.make_order()
        self.assertEqual(order.wof_stock_defaults_source, 'company')
        self.assertEqual(order.picking_type_id, self.main_wh.out_type_id)

    def test_allowed_warehouses_limit_the_choice(self):
        self.set_user(allowed_warehouse_ids=[(6, 0, self.film_wh.ids)], default_warehouse_id=self.film_wh.id)
        order = self.make_order()
        self.assertIn(('warehouse_id', 'in', self.film_wh.ids), order.wof_picking_type_domain)
        order.write({'picking_type_id': self.main_wh.out_type_id.id,
                     'stock_location_id': self.main_wh.lot_stock_id.id})
        self.assertIn('غير مسموح', order.wof_stock_warning)
        with self.assertRaises(ValidationError):
            order.action_confirm_arrival()

    def test_default_outside_allowed_is_dropped(self):
        """A default warehouse that is not among the allowed ones is never used."""
        self.set_user(allowed_warehouse_ids=[(6, 0, self.film_wh.ids)], default_warehouse_id=self.main_wh.id,
                      picking_type_id=self.main_wh.out_type_id.id)
        order = self.make_order()
        self.assertFalse(order.picking_type_id)
        with self.assertRaises(ValidationError):
            order.action_confirm_arrival()

    def test_location_must_belong_to_the_operation_warehouse(self):
        self.company.default_warehouse_id = self.film_wh
        order = self.make_order()
        order.stock_location_id = self.main_wh.lot_stock_id
        self.assertIn('ليس من مستودع', order.wof_stock_warning)
        with self.assertRaises(ValidationError):
            order.action_confirm_arrival()
        shelf = self.root['stock.location'].create({'name': 'رف الأفلام', 'usage': 'internal',
                                                    'location_id': self.film_wh.lot_stock_id.id})
        order.stock_location_id = shelf
        self.assertFalse(order.wof_stock_warning)
        order.action_confirm_arrival()

    def test_order_without_stock_films_is_not_blocked(self):
        self.film.wof_film_apply('basic', {'is_effected_in_inventory': False})
        self.addCleanup(self.film.wof_film_apply, 'basic', {'is_effected_in_inventory': True})
        order = self.make_order()
        self.assertFalse(order.wof_stock_warning)
        order.action_confirm_arrival()


# Reuse the billing fixtures without running the billing tests a second time.
for _name in dir(base.TestOrderBilling):
    if _name.startswith('test_') and _name not in TestStockDefaults.__dict__:
        setattr(TestStockDefaults, _name, None)
