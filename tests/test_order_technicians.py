# -*- coding: utf-8 -*-
"""Technicians per service (HR employees), people of the order, branch rules and transfers."""

from odoo.exceptions import AccessError, ValidationError
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestOrderTechnicians(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        root = cls.root = cls.env
        cls.company_a = root.company
        cls.company_b = root['res.company'].create({'name': 'فرع التركيب ب'})
        Users = root['res.users'].with_context(no_reset_password=True)
        both = [(6, 0, [cls.company_a.id, cls.company_b.id])]
        cls.manager = Users.create({
            'name': 'مدير الفرع أ', 'login': 'wof_tech_manager', 'email': 'tm@example.com',
            'company_id': cls.company_a.id, 'company_ids': [(6, 0, [cls.company_a.id])],
            'groups_id': [(6, 0, [root.ref('base.group_user').id, root.ref('yousentech_wo_v4.group_wo_settings').id])],
        })
        cls.tech_user = Users.create({
            'name': 'فني متنقل', 'login': 'wof_moving_tech', 'email': 'mt@example.com',
            'company_id': cls.company_a.id, 'company_ids': both,
            'groups_id': [(6, 0, [root.ref('base.group_user').id, root.ref('yousentech_wo_v4.group_wo_technician').id])],
        })
        Employee = root['hr.employee']
        cls.manager_employee = Employee.create({'name': 'مدير الفرع أ', 'company_id': cls.company_a.id, 'user_id': cls.manager.id})
        cls.tech = Employee.create({
            'name': 'فني متنقل', 'company_id': cls.company_a.id, 'user_id': cls.tech_user.id,
        })
        cls.tech_2 = Employee.create({'name': 'فني ثانٍ', 'company_id': cls.company_a.id})
        cls.other_branch_tech = Employee.create({
            'name': 'فني الفرع ب', 'company_id': cls.company_b.id,
        })
        cls.not_tech = Employee.create({'name': 'محاسب', 'company_id': cls.company_a.id})
        Team = root['wof.team.member']
        for employee, company in ((cls.tech, cls.company_a), (cls.tech_2, cls.company_a),
                                  (cls.other_branch_tech, cls.company_b)):
            Team.create({'employee_id': employee.id, 'company_id': company.id, 'is_technician': True})

        env = cls.env = root(user=cls.manager, context={'allowed_company_ids': [cls.company_a.id]})
        profile = env['wof.company.profile']._wof_get_profile() or env['wof.company.profile'].get_or_create_for_company()
        profile.wof_flow_load()
        if profile.state != 'ready':
            profile.wof_flow_apply('set', {'operation_tax_enabled': False})
            profile.wof_flow_apply('activate')
        profile.operation_allow_multiple_technicians = True
        cls.profile = profile

        service = root['product.product'].create({'name': 'خدمة فنيين', 'type': 'service'})
        cls.part = root['wof.car.parts'].create({
            'code': 'TEC-PART', 'name': 'جزء الفنيين', 'part_type': 'car_part', 'product_id': service.id,
        })
        Film = env['wof.film.category']
        cls.activity = env['wof.service.type'].search([('service_options', '=', 'tint'), ('active', '=', True)], limit=1)
        cls.film = Film.browse(Film.wof_film_create(cls.activity.id, 'فيلم الفنيين', 'film'))
        cls.film.wof_film_apply('comp_add', {'part_id': cls.part.id})
        snap = cls.film.wof_matrix_load()
        for line in snap['lines']:
            line['price'] = {'mode': 'uniform', 'general': {'amount': 100, 'readonly': False}, 'sizes': {}}
        cls.film.wof_matrix_save({'lines': snap['lines']})
        cls.film.wof_film_apply('activate')

    def make_order(self):
        partner = self.root['res.partner'].create({'name': 'عميل الفنيين', 'mobile': '0500000011'})
        size = self.env['wof.car.size'].search([], limit=1)
        order = self.env['wof.installation.order'].create({
            'partner_id': partner.id, 'vehicle_plate': 'TED 1', 'car_size_id': size.id,
        })
        self.env['wof.installation.order.line'].create({
            'order_id': order.id, 'service_type_id': self.activity.id,
            'film_category_id': self.film.id, 'car_part_id': self.part.id,
        })
        return order

    def test_people_defaults(self):
        order = self.make_order()
        self.assertEqual(order.created_by_id, self.manager)
        self.assertEqual(order.advisor_id, self.manager_employee)

    def test_technicians_per_service(self):
        order = self.make_order()
        line = order.line_ids
        line.write({'technician_ids': [(4, self.tech.id), (4, self.tech_2.id)]})
        self.assertEqual(line.technician_ids, self.tech | self.tech_2)
        self.assertEqual(line.technician_names, 'فني متنقل، فني ثانٍ')
        self.assertEqual(order.technician_names, 'فني متنقل، فني ثانٍ')
        self.assertTrue(order._wof_is_assigned_technician(self.tech_user))
        with self.assertRaises(ValidationError):
            line.write({'technician_ids': [(4, self.not_tech.id)]})
        with self.assertRaises(ValidationError):
            line.write({'technician_ids': [(4, self.other_branch_tech.id)]})

    def test_single_technician_setting(self):
        self.profile.operation_allow_multiple_technicians = False
        order = self.make_order()
        order.line_ids.write({'technician_ids': [(4, self.tech.id)]})
        with self.assertRaises(ValidationError):
            order.line_ids.write({'technician_ids': [(4, self.tech_2.id)]})

    def test_transfer_keeps_old_orders_working(self):
        order = self.make_order()
        line = order.line_ids
        line.write({'technician_ids': [(4, self.tech.id)]})
        # The technician moves to branch B.
        self.root['hr.employee'].browse(self.tech.id).company_id = self.company_b
        self.root['wof.team.member'].search([('employee_id', '=', self.tech.id)]).company_id = self.company_b
        self.env.invalidate_all()
        self.assertFalse(self.env['hr.employee'].search([('id', '=', self.tech.id)]))
        # Stored names still show him; adding another technician keeps him.
        self.assertEqual(line.technician_names, 'فني متنقل')
        line.write({'technician_ids': [(4, self.tech_2.id)]})
        self.assertEqual(line.technician_names, 'فني متنقل، فني ثانٍ')
        self.env.flush_all()
        self.env.cr.execute('SELECT employee_id FROM wof_order_line_technician_rel WHERE line_id = %s', (line.id,))
        self.assertIn(self.tech.id, [row[0] for row in self.env.cr.fetchall()])
        order.write({'customer_notes': 'بعد النقل'})
        self.assertEqual(order.technician_names, 'فني متنقل، فني ثانٍ')

    def test_technician_adds_only_himself(self):
        order = self.make_order()
        line = order.line_ids
        line.write({'technician_ids': [(4, self.tech.id)]})
        tech_line = line.with_user(self.tech_user).with_context(allowed_company_ids=[self.company_a.id])
        with self.assertRaises(AccessError):
            tech_line.write({'technician_ids': [(4, self.tech_2.id)]})

    def test_technician_sees_assigned_orders_only(self):
        order = self.make_order()
        other = self.make_order()
        order.line_ids.write({'technician_ids': [(4, self.tech.id)]})
        Orders = self.root['wof.installation.order'].with_user(self.tech_user).with_context(
            allowed_company_ids=[self.company_a.id])
        self.assertEqual(Orders.search([('id', 'in', (order | other).ids)]), order)

    def test_orders_follow_user_companies(self):
        order = self.make_order()
        outsider = self.root['res.users'].with_context(no_reset_password=True).create({
            'name': 'مدير الفرع ب', 'login': 'wof_branch_b', 'email': 'bb@example.com',
            'company_id': self.company_b.id, 'company_ids': [(6, 0, [self.company_b.id])],
            'groups_id': [(6, 0, [self.root.ref('base.group_user').id, self.root.ref('yousentech_wo_v4.group_wo_manager').id])],
        })
        Orders = self.root['wof.installation.order'].with_user(outsider).with_context(allowed_company_ids=[self.company_b.id])
        self.assertFalse(Orders.search([('id', '=', order.id)]))
        with self.assertRaises(AccessError):
            Orders.browse(order.id).read(['name'])

    def test_change_branch_needs_the_right(self):
        order = self.make_order()
        with self.assertRaises(ValidationError):
            order.write({'company_id': self.company_b.id})

    def test_change_branch_on_draft_order(self):
        self.manager.company_ids = [(4, self.company_b.id)]
        self.manager.groups_id = [(4, self.root.ref('yousentech_wo_v4.group_wo_change_branch').id)]
        env = self.env(context={'allowed_company_ids': [self.company_a.id, self.company_b.id]})
        order = self.make_order().with_env(env)
        order.line_ids.write({'technician_ids': [(4, self.tech_2.id)]})
        with self.assertRaises(ValidationError):
            order.write({'company_id': self.company_b.id})  # a service still has a branch A technician
        order.line_ids.write({'technician_ids': [(3, self.tech_2.id)]})
        order.write({'company_id': self.company_b.id})
        self.assertEqual(order.company_id, self.company_b)
        order.line_ids.write({'technician_ids': [(4, self.other_branch_tech.id)]})
        self.assertEqual(order.technician_names, 'فني الفرع ب')
        with self.assertRaises(ValidationError):
            order.advisor_id = self.manager_employee  # branch A employee on a branch B order

    def test_salesman_of_the_branch(self):
        Salesman = self.root['salesman']
        here = Salesman.create({'name': 'مندوب أ', 'sale_user': self.manager.id})
        moved = Salesman.create({'name': 'مندوب منقول'})
        self.root['salesman.assignments'].create({'salesman_id': moved.id, 'company_id': self.company_b.id})
        order = self.make_order()
        self.assertIn(here, order.salesman_candidate_ids)
        self.assertNotIn(moved, order.salesman_candidate_ids)
        self.assertEqual(order.salesperson_id, here)  # default: the user's own salesman
        with self.assertRaises(ValidationError):
            order.salesperson_id = moved

    def test_salesman_of_another_company(self):
        """A salesman assigned to the branch but owned by a company the user
        cannot see never blocks the order (the salesmen rule hides him)."""
        Salesman = self.root['salesman']
        hidden = Salesman.create({'name': 'مندوب شركة أخرى', 'sale_user': self.manager.id,
                                  'company_id': self.company_b.id})
        hidden_2 = Salesman.create({'name': 'مندوب مخفي ثانٍ', 'company_id': self.company_b.id})
        for salesman in (hidden, hidden_2):
            self.root['salesman.assignments'].create({'salesman_id': salesman.id, 'company_id': self.company_a.id})
        self.env.invalidate_all()
        with self.assertRaises(AccessError):
            self.env['salesman'].browse(hidden.id).sale_user  # the rule of the salesmen module
        self.env.invalidate_all()
        order = self.make_order()
        self.assertEqual(order.salesperson_id.id, hidden.id)
        self.assertIn(hidden.id, order.salesman_candidate_ids.ids)
        self.assertEqual(order._wof_salesman_user(), self.manager)
        # Changing him is logged in the history without an access error.
        self.manager.groups_id = [(4, self.root.ref('yousentech_invoicing_saleman.allow_modify_salesman').id)]
        order.salesperson_id = hidden_2.id
        self.env.flush_all()
        self.env.cr.precommit.run()
        self.assertEqual(order.salesperson_id.id, hidden_2.id)

    def test_supervisor_must_be_flagged(self):
        order = self.make_order()
        with self.assertRaises(ValidationError):
            order.supervisor_id = self.manager_employee
        self.root['wof.team.member'].create({'employee_id': self.manager_employee.id, 'company_id': self.company_a.id,
                                             'is_technician': False, 'is_supervisor': True})
        order.supervisor_id = self.manager_employee
        self.assertEqual(order.supervisor_id, self.manager_employee)

    @property
    def white(self):
        return self.root['wof.car.color'].search([('code', '=', 'WHITE')], limit=1)

    def test_vehicle_record_and_owner_history(self):
        size = self.env['wof.car.size'].search([], limit=1)
        first = self.root['res.partner'].create({'name': 'المالك الأول'})
        second = self.root['res.partner'].create({'name': 'المالك الثاني'})
        Order = self.env['wof.installation.order']
        order1 = Order.create({'partner_id': first.id, 'vehicle_plate': 'abj  1234', 'car_size_id': size.id,
                               'vehicle_color_id': self.white.id})
        self.assertEqual(order1.vehicle_plate, 'ABJ 1234')
        vehicle = order1.vehicle_id
        self.assertTrue(vehicle)
        self.assertEqual(vehicle.partner_id, first)
        self.assertEqual(vehicle.color_id, self.white)
        self.assertEqual(len(vehicle.owner_ids), 1)
        # Sold: the same plate on an order of another customer moves ownership.
        order2 = Order.create({'partner_id': second.id, 'vehicle_plate': 'ABJ 1234', 'car_size_id': size.id})
        self.assertEqual(order2.vehicle_id, vehicle)
        self.assertEqual(vehicle.partner_id, second)
        self.assertEqual(len(vehicle.owner_ids), 2)
        self.assertTrue(vehicle.owner_ids.filtered(lambda line: line.partner_id == first).date_end)
        self.assertEqual(vehicle.order_ids, order1 | order2)
        # The first order keeps its own snapshot.
        self.assertEqual(order1.partner_id, first)
        self.assertEqual(order1.vehicle_color_id, self.white)

    def test_plate_moved_to_another_car(self):
        size = self.env['wof.car.size'].search([], limit=1)
        partner = self.root['res.partner'].create({'name': 'عميل اللوحة'})
        Order = self.env['wof.installation.order']
        old = Order.create({'partner_id': partner.id, 'vehicle_plate': 'BDR 55', 'vehicle_vin': 'JTMHV05J604123451',
                            'car_size_id': size.id}).vehicle_id
        new_order = Order.create({'partner_id': partner.id, 'vehicle_plate': 'BDR 55', 'vehicle_vin': 'JTMHV05J604123452',
                                  'car_size_id': size.id})
        self.assertNotEqual(new_order.vehicle_id, old)
        self.assertFalse(old.plate)
        self.assertEqual(new_order.vehicle_id.vin, 'JTMHV05J604123452')

    def test_second_car_for_the_customer(self):
        """«Create» in the order's car field adds a new car to the customer; the first stays as it was."""
        sizes = self.env['wof.car.size'].search([], limit=2)
        partner = self.root['res.partner'].create({'name': 'عميل بسيارتين'})
        Order = self.env['wof.installation.order']
        first_order = Order.create({'partner_id': partner.id, 'vehicle_plate': 'ASD 123', 'car_size_id': sizes[0].id,
                                    'vehicle_color_id': self.white.id})
        first = first_order.vehicle_id
        Vehicle = self.env['wof.vehicle'].with_context(wof_vehicle_partner_id=partner.id, default_partner_id=partner.id)
        new_id, _label = Vehicle.name_create('ksa  777')
        second = self.env['wof.vehicle'].browse(new_id)
        self.assertNotEqual(second, first)
        self.assertEqual((second.plate, second.partner_id), ('KSA 777', partner))
        self.assertEqual(second.display_name, 'KSA 777')
        self.assertEqual(_label, 'KSA 777')
        self.assertEqual(partner.wof_vehicle_ids, first | second)
        # The order takes the new car: nothing of the first car is kept.
        order = Order.new({'partner_id': partner.id, 'vehicle_id': first.id})
        order._onchange_wof_vehicle()
        self.assertEqual(order.vehicle_color_id, self.white)
        order.vehicle_id = second
        order._onchange_wof_vehicle()
        self.assertEqual(order.vehicle_plate, 'KSA 777')
        self.assertFalse(order.vehicle_color_id)
        self.assertFalse(order.car_size_id)
        saved = Order.create({'partner_id': partner.id, 'vehicle_id': second.id, 'vehicle_plate': 'KSA 777',
                              'car_size_id': sizes[-1].id})
        self.assertEqual(saved.vehicle_id, second)
        self.assertEqual(second.car_size_id, sizes[-1])
        self.assertEqual((first.plate, first.color_id, first.car_size_id), ('ASD 123', self.white, sizes[0]))
        # Typing a plate that is already registered takes that car (no duplicate).
        self.assertEqual(Vehicle.name_create('ASD 123')[0], first.id)
        with self.assertRaises(ValidationError):
            Vehicle.name_create('   ')

    def test_new_plate_on_a_chosen_car_is_another_car(self):
        """Typing another plate while the customer's car is chosen never renames that car."""
        size = self.env['wof.car.size'].search([], limit=1)
        partner = self.root['res.partner'].create({'name': 'عميل اللوحة الجديدة'})
        Order = self.env['wof.installation.order']
        first = Order.create({'partner_id': partner.id, 'vehicle_plate': 'ASD 123', 'car_size_id': size.id,
                              'vehicle_color_id': self.white.id}).vehicle_id
        other_owner = self.root['res.partner'].create({'name': 'مالك آخر'})
        known = Order.create({'partner_id': other_owner.id, 'vehicle_plate': 'KLD 9', 'car_size_id': size.id}).vehicle_id
        form = Order.new({'partner_id': partner.id, 'vehicle_id': first.id})
        form._onchange_wof_vehicle()
        form.vehicle_plate = 'kl 55'
        form._onchange_wof_plate_other_car()
        self.assertFalse(form.vehicle_id)
        self.assertFalse(form.vehicle_color_id)
        self.assertFalse(form.car_size_id)
        # A registered plate takes that car.
        form.vehicle_id = first
        form._onchange_wof_vehicle()
        form.vehicle_plate = 'KLD 9'
        form._onchange_wof_plate_other_car()
        self.assertEqual(form.vehicle_id, known)
        # Saved with the new plate: a new car for the customer, the first one untouched.
        order = Order.create({'partner_id': partner.id, 'vehicle_plate': 'KL 55', 'car_size_id': size.id})
        self.assertNotEqual(order.vehicle_id, first)
        self.assertEqual(order.vehicle_id.partner_id, partner)
        self.assertEqual((first.plate, first.color_id), ('ASD 123', self.white))
        self.assertEqual(partner.wof_vehicle_ids, first | order.vehicle_id)
        # «Create and edit»: the typed text is the plate of the new car.
        defaults = self.env['wof.vehicle'].with_context(default_name='ksa 777', default_partner_id=partner.id) \
            .default_get(['plate', 'partner_id'])
        self.assertEqual((defaults['plate'], defaults['partner_id']), ('KSA 777', partner.id))

    def test_saudi_plate_must_be_a_real_plate(self):
        size = self.env['wof.car.size'].search([], limit=1)
        partner = self.root['res.partner'].create({'name': 'عميل اللوحات'})
        Order = self.env['wof.installation.order']
        Vehicle = self.env['wof.vehicle']
        for wrong in ('QWE', 'ABCD 12', 'AB 12345', 'QWE 123'):
            with self.assertRaises(ValidationError, msg=wrong):
                Order.create({'partner_id': partner.id, 'vehicle_plate': wrong, 'car_size_id': size.id})
            with self.assertRaises(ValidationError, msg=wrong):
                Vehicle.create({'plate': wrong, 'partner_id': partner.id})
        # Typed without the space, digits first, or with the Arabic letters of the plate: stored the same way.
        self.assertEqual(Order.create({'partner_id': partner.id, 'vehicle_plate': 'abj1234',
                                       'car_size_id': size.id}).vehicle_plate, 'ABJ 1234')
        self.assertEqual(Vehicle.create({'plate': 'ا س د ١٢٣'}).plate, 'ASD 123')
        self.assertEqual(Vehicle.create({'plate': '55 kl'}).plate, 'KL 55')
        order = Order.create({'partner_id': partner.id, 'vehicle_plate': 'KZN 7', 'car_size_id': size.id})
        with self.assertRaises(ValidationError):
            order.write({'vehicle_plate': 'QWE'})
        # A car saved before plates were normalized is still the same car when chosen.
        legacy = Vehicle.create({'plate': 'ABJ 4321', 'partner_id': partner.id})
        self.env.cr.execute("UPDATE wof_vehicle SET plate = 'abj4321' WHERE id = %s", (legacy.id,))
        legacy.invalidate_recordset()
        form = Order.new({'partner_id': partner.id, 'vehicle_id': legacy.id})
        form._onchange_wof_vehicle()
        form._onchange_wof_plate_other_car()
        self.assertEqual(form.vehicle_id, legacy)
        # Other countries keep their own plates.
        uae = Order.create({'partner_id': partner.id, 'vehicle_plate': 'qwe 99', 'vehicle_plate_country': 'AE',
                            'car_size_id': size.id})
        self.assertEqual(uae.vehicle_plate, 'QWE 99')
        # «Create and edit» does not propose a text that is not a Saudi plate; «Create» refuses it.
        self.assertFalse(Vehicle.with_context(default_name='QWE').default_get(['plate']).get('plate'))
        self.assertEqual(Vehicle.with_context(default_name='ksa777').default_get(['plate'])['plate'], 'KSA 777')
        with self.assertRaises(ValidationError):
            Vehicle.with_context(default_partner_id=partner.id).name_create('QWE')

    def test_team_member_needs_a_role(self):
        with self.assertRaises(ValidationError):
            self.root['wof.team.member'].create({'employee_id': self.not_tech.id, 'company_id': self.company_a.id,
                                                 'is_technician': False, 'is_supervisor': False})

    def test_salesman_default_in_new_form(self):
        Salesman = self.root['salesman']
        mine = Salesman.create({'name': 'مندوب المدير', 'sale_user': self.manager.id})
        defaults = self.env['wof.installation.order'].default_get(['salesperson_id'])
        self.assertEqual(defaults.get('salesperson_id'), mine.id)

    def test_foreign_plate_is_its_own_vehicle(self):
        size = self.env['wof.car.size'].search([], limit=1)
        partner = self.root['res.partner'].create({'name': 'عميل خليجي'})
        Order = self.env['wof.installation.order']
        saudi = Order.create({'partner_id': partner.id, 'vehicle_plate': 'ABJ 12', 'car_size_id': size.id})
        uae = Order.create({'partner_id': partner.id, 'vehicle_plate': 'abj 12', 'vehicle_plate_country': 'AE',
                            'car_size_id': size.id})
        self.assertNotEqual(saudi.vehicle_id, uae.vehicle_id)
        self.assertEqual(uae.vehicle_id.plate_country, 'AE')

    def test_catalog_loaded_and_rerunnable(self):
        Make = self.root['wof.car.manufactory']
        toyota = Make.search([('code', '=', 'TOYOTA')])
        self.assertTrue(toyota)
        self.assertTrue(self.root['wof.car.type'].search([('code', '=', 'CAMRY'), ('manufactory_id', '=', toyota.id)]))
        self.assertTrue(self.white)
        count = Make.search_count([])
        Make._wof_load_catalog()
        self.assertEqual(Make.search_count([]), count)

    def test_quick_created_make_gets_a_code(self):
        make = self.root['wof.car.manufactory'].create({'name': 'Test Motors'})
        self.assertEqual(make.code, 'TESTMOTORS')

    def test_vin_rule(self):
        size = self.env['wof.car.size'].search([], limit=1)
        partner = self.root['res.partner'].create({'name': 'عميل الشاصي'})
        Order = self.env['wof.installation.order']
        with self.assertRaises(ValidationError):
            Order.create({'partner_id': partner.id, 'vehicle_plate': 'ABJ 9', 'vehicle_vin': 'SHORT1',
                          'car_size_id': size.id})
        self.profile.vin_validation = False
        order = Order.create({'partner_id': partner.id, 'vehicle_plate': 'ABJ 9', 'vehicle_vin': 'SHORT1',
                              'car_size_id': size.id})
        self.assertEqual(order.vehicle_vin, 'SHORT1')

    def test_mobile_updates_customer(self):
        order = self.make_order()
        order.partner_mobile = '0555000111'
        self.assertEqual(order.partner_id.mobile, '0555000111')

    def test_area_part_technicians_and_progress(self):
        kids = self.root['wof.car.parts']
        for code in ('TA-1', 'TA-2'):
            kids |= self.root['wof.car.parts'].create({
                'code': code, 'name': code, 'part_type': 'car_part',
                'product_id': self.root['product.product'].create({'name': code, 'type': 'service'}).id})
        area = self.root['wof.car.parts'].create({
            'code': 'TA-AREA', 'name': 'منطقة الفنيين', 'part_type': 'service_area',
            'product_id': self.root['product.product'].create({'name': 'TA-AREA', 'type': 'service'}).id})
        self.root['wof.service.area.template'].create({'name': 'كامل', 'service_area_id': area.id,
                                                       'component_ids': [(6, 0, kids.ids)], 'is_default': True})
        film = self.film
        film.wof_film_apply('comp_add', {'part_id': area.id})
        snap = film.wof_matrix_load()
        for line in snap['lines']:
            line['price'] = {'mode': 'uniform', 'general': {'amount': 300, 'readonly': False}, 'sizes': {}}
        film.wof_matrix_save({'lines': snap['lines']})
        order = self.make_order()
        order.wof_add_services([{'film_id': self.film.id, 'part_id': area.id}])
        line = order.line_ids.filtered(lambda rec: rec.car_part_id == area)
        first, second = line.part_line_ids
        line.wof_area_update(first.ids, {'technician_ids': [self.tech.id]})
        line.wof_area_update(second.ids, {'technician_ids': [self.tech_2.id]})
        self.assertEqual(line.technician_ids, self.tech | self.tech_2)
        self.assertIn('فني متنقل', line.technician_names)
        with self.assertRaises(ValidationError):
            line.wof_area_update(first.ids, {'technician_ids': [self.other_branch_tech.id]})
        with self.assertRaises(ValidationError):
            line.write({'execution_progress': 50})

    def test_supervisor_who_is_also_technician_sees_all(self):
        order = self.make_order()
        self.tech_user.groups_id = [(4, self.root.ref('yousentech_wo_v4.group_wo_supervisor').id)]
        Orders = self.root['wof.installation.order'].with_user(self.tech_user).with_context(
            allowed_company_ids=[self.company_a.id])
        self.assertTrue(Orders.search([('id', '=', order.id)]))

    def test_line_row_update_and_clear_discount(self):
        order = self.make_order()
        line = order.line_ids
        data = line.wof_line_update({'technician_ids': [self.tech.id, self.tech_2.id]})
        self.assertEqual(set(data['technician_ids']), {self.tech.id, self.tech_2.id})
        data = line.wof_line_update({'technician_ids': [self.tech.id]})
        self.assertEqual(data['technician_ids'], [self.tech.id])
        self.assertFalse(data['area'])
