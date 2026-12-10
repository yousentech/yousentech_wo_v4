# -*- coding: utf-8 -*-
"""Where the film is taken from: operation type and stock location of the delivery.

The defaults come from the module «yousentech_inventory_default», first match wins:
1. the user's inventory defaults for the order's branch, operation «Sales»
   (user form, tab «Inventory Defaults»);
2. the branch defaults (company form, tab «Inventory Defaults»).
Each level gives the allowed warehouses (the choice domain), the default
warehouse and the sales operation type. Nothing configured at either level:
the order shows a warning and is not delivered until a place is chosen, so a
film is never taken from a wrong place. The order keeps both, so the
availability check, its message and the delivery use the same place.
"""

from odoo import api, fields, models, _
from odoo.exceptions import ValidationError


class WofOrderStockLocation(models.Model):
    _inherit = 'wof.installation.order'

    picking_type_id = fields.Many2one(
        'stock.picking.type', string='نوع الشحنة', check_company=True,
        domain="wof_picking_type_domain",
        compute='_compute_wof_stock_place', store=True, readonly=False, precompute=True)
    stock_location_id = fields.Many2one(
        'stock.location', string='موقع المخزن', check_company=True,
        domain="wof_location_domain",
        compute='_compute_wof_stock_place', store=True, readonly=False, precompute=True)
    wof_picking_type_domain = fields.Binary(compute='_compute_wof_stock_domains')
    wof_location_domain = fields.Binary(compute='_compute_wof_stock_domains')
    wof_stock_defaults_source = fields.Selection(
        [('user', 'افتراضيات المستخدم'), ('company', 'افتراضيات الفرع'), ('none', 'غير مهيأة')],
        string='مصدر افتراضيات المخزون', compute='_compute_wof_stock_domains')
    wof_stock_warning = fields.Char(compute='_compute_wof_stock_domains')

    wof_uses_stock = fields.Boolean(string='يصرف من المخزون', compute='_compute_wof_uses_stock')

    @api.depends('line_ids.film_uses_inventory')
    def _compute_wof_uses_stock(self):
        for order in self:
            order.wof_uses_stock = any(order.line_ids.mapped('film_uses_inventory'))

    # ------------------------------------------------------------ defaults
    @api.model
    def _wof_inventory_defaults(self, company):
        """{'source', 'warehouses' (allowed, empty = any of the branch), 'warehouse', 'picking_type'}."""
        Warehouse = self.env['stock.warehouse']
        PickingType = self.env['stock.picking.type']
        result = {'source': 'none', 'warehouses': Warehouse, 'warehouse': Warehouse, 'picking_type': PickingType}
        if not company:
            return result
        config = self.env['res.user.inventory.config'].search([
            ('user_id', '=', self.env.uid), ('company_id', '=', company.id), ('operation_type', '=', 'outgoing')],
            limit=1)
        if config and (config.allowed_warehouse_ids or config.default_warehouse_id or config.picking_type_id):
            result.update(source='user', warehouses=config.allowed_warehouse_ids,
                          warehouse=config.default_warehouse_id, picking_type=config.picking_type_id)
        elif company.allowed_warehouse_ids or company.default_warehouse_id or company.sale_picking_type_id:
            result.update(source='company', warehouses=company.allowed_warehouse_ids,
                          warehouse=company.default_warehouse_id, picking_type=company.sale_picking_type_id)
        warehouses = result['warehouses'].filtered(lambda rec: rec.company_id == company)
        result['warehouses'] = warehouses

        def allowed(warehouse):
            return warehouse and warehouse.company_id == company and (not warehouses or warehouse in warehouses)

        ptype = result['picking_type']
        if ptype and (ptype.code != 'outgoing' or ptype.company_id != company or not allowed(ptype.warehouse_id)):
            ptype = PickingType
        warehouse = result['warehouse'] if allowed(result['warehouse']) else Warehouse
        if not warehouse and ptype:
            warehouse = ptype.warehouse_id
        if not ptype and warehouse:
            ptype = warehouse.out_type_id if warehouse.out_type_id.company_id == company else PickingType
        if ptype and warehouse and ptype.warehouse_id != warehouse:
            ptype = warehouse.out_type_id  # the operation type follows the default warehouse
        result.update(warehouse=warehouse, picking_type=ptype)
        return result

    @api.model
    def _wof_place_location(self, ptype):
        """Stock location of an operation type: its source location, else its warehouse stock."""
        return ptype.default_location_src_id or ptype.warehouse_id.lot_stock_id if ptype \
            else self.env['stock.location']

    @api.depends('company_id')
    def _compute_wof_stock_place(self):
        for order in self:
            if order.sale_order_id:
                continue
            defaults = order._wof_inventory_defaults(order.company_id or self.env.company)
            order.picking_type_id = defaults['picking_type']
            order.stock_location_id = order._wof_place_location(defaults['picking_type'])

    @api.depends('company_id', 'picking_type_id', 'stock_location_id', 'line_ids.film_uses_inventory')
    def _compute_wof_stock_domains(self):
        for order in self:
            company = order.company_id or self.env.company
            defaults = order._wof_inventory_defaults(company)
            ptype_domain = [('code', '=', 'outgoing'), ('company_id', '=', company.id)]
            if defaults['warehouses']:
                ptype_domain.append(('warehouse_id', 'in', defaults['warehouses'].ids))
            order.wof_picking_type_domain = ptype_domain
            warehouse = order.picking_type_id.warehouse_id
            order.wof_location_domain = [('usage', '=', 'internal'), ('company_id', '=', company.id)] + (
                [('id', 'child_of', warehouse.view_location_id.id)] if warehouse else [('id', '=', 0)])
            order.wof_stock_defaults_source = defaults['source']
            order.wof_stock_warning = order._wof_stock_place_problem(defaults) if order.wof_uses_stock else False

    def _wof_stock_place_problem(self, defaults=None):
        """Why the film cannot be taken from the chosen place (False when it can)."""
        self.ensure_one()
        company = self.company_id or self.env.company
        defaults = defaults or self._wof_inventory_defaults(company)
        ptype, location = self.picking_type_id, self.stock_location_id
        if not ptype or not location:
            if defaults['source'] == 'none':
                return _('لا توجد افتراضيات مخزون للمبيعات لك ولا للفرع «%s». حدد نوع الشحنة وموقع المخزن، '
                         'أو هيّئها في المستخدم أو الشركة (تبويب «Inventory Defaults»).') % company.name
            return _('حدد نوع الشحنة وموقع المخزن الذي تُصرف منه الأفلام.')
        if ptype.code != 'outgoing' or ptype.company_id != company:
            return _('نوع الشحنة «%s» ليس تسليمًا لفرع «%s».') % (ptype.display_name, company.name)
        if defaults['warehouses'] and ptype.warehouse_id not in defaults['warehouses']:
            return _('المستودع «%s» غير مسموح لك في هذا الفرع. المسموح: %s.') % (
                ptype.warehouse_id.name, '، '.join(defaults['warehouses'].mapped('name')))
        warehouse = ptype.warehouse_id
        if location.usage != 'internal' or (warehouse and not location._child_of(warehouse.view_location_id)):
            return _('الموقع «%s» ليس من مستودع نوع الشحنة «%s».') % (
                location.complete_name, warehouse.name or ptype.display_name)
        return False

    def _wof_check_stock_place(self):
        """Never deliver a film from a wrong place."""
        for order in self.filtered('wof_uses_stock'):
            problem = order._wof_stock_place_problem()
            if problem:
                raise ValidationError(problem)

    @api.onchange('picking_type_id')
    def _onchange_wof_picking_type(self):
        if self.picking_type_id and self.stock_location_id != self._wof_place_location(self.picking_type_id):
            warehouse = self.picking_type_id.warehouse_id
            if not self.stock_location_id or not warehouse \
                    or not self.stock_location_id._child_of(warehouse.view_location_id):
                self.stock_location_id = self._wof_place_location(self.picking_type_id)

    @api.model
    def _wof_can_read_stock(self):
        return all(self.env[model].check_access_rights('read', raise_exception=False)
                   for model in ('stock.quant', 'stock.move'))

    def _wof_free_qty(self, product, location=None):
        """Free quantity of ``product`` where the order takes its stock, or None when
        the user cannot read stock (technicians) or the product is not stocked."""
        if not product or product.type != 'product' or not self._wof_can_read_stock():
            return None
        location = location if location is not None else (self._wof_stock_location() if self else False)
        return (product.with_context(location=location.id) if location else product).free_qty

    def _wof_product_choices(self, products):
        """Products for a picker with what is free in the order's location."""
        self.ensure_one()
        location = self._wof_stock_location()
        result = []
        for product in products:
            free = self._wof_free_qty(product, location)
            result.append({'id': product.id, 'name': product.display_name, 'stocked': free is not None,
                           'available': round(free or 0.0, 3), 'uom': product.uom_id.name or ''})
        return result

    def _wof_stock_location(self):
        self.ensure_one()
        return self.stock_location_id or self.picking_type_id.default_location_src_id \
            or self._wof_stock_warehouse().lot_stock_id

    def write(self, vals):
        if {'picking_type_id', 'stock_location_id'} & set(vals):
            for order in self:
                if order.sale_order_id and order.sale_order_id.picking_ids.filtered(lambda p: p.state == 'done'):
                    raise ValidationError(_('لا يمكن تغيير موقع المخزن بعد اعتماد الشحنة.'))
        return super().write(vals)

    def _wof_apply_stock_place(self, sale):
        """Send the delivery from the order's place."""
        location = self._wof_stock_location()
        ptype = self.picking_type_id
        for picking in sale.picking_ids.filtered(lambda p: p.state not in ('done', 'cancel')
                                                 and p.picking_type_code == 'outgoing'):
            vals = {}
            if ptype and picking.picking_type_id != ptype:
                vals['picking_type_id'] = ptype.id
            if location and picking.location_id != location:
                vals['location_id'] = location.id
            if not vals:
                continue
            moving = 'location_id' in vals
            if moving:
                # Reservations were made in the old place: release them first.
                picking.do_unreserve()
            picking.write(vals)
            if moving:
                picking.move_ids.filtered(lambda m: m.state not in ('done', 'cancel')).write(
                    {'location_id': location.id})
                picking.action_assign()

    def _wof_sale_warehouse(self):
        return self.picking_type_id.warehouse_id or self._wof_stock_location().warehouse_id

    def _wof_stock_diagnosis(self, sale=None):
        """Lines explaining the stock of the order's products where the check looks."""
        self.ensure_one()
        location = self._wof_stock_location()
        warehouse = (sale.warehouse_id if sale else False) or self._wof_sale_warehouse()
        products = self.env['product.product']
        for line in self.line_ids:
            for product, _qty in line._wof_stock_needs():
                products |= product
        products |= self.material_line_ids.product_id
        lines = []
        if not self._wof_can_read_stock():
            return [_('• لا تملك صلاحية الاطلاع على المخزون لعرض التفاصيل.')]
        for product in products.filtered(lambda rec: rec.type == 'product'):
            in_wh = product.with_context(warehouse=warehouse.id) if warehouse else product
            in_loc = product.with_context(location=location.id) if location else product
            moves = self.env['stock.move.line'].search([
                ('product_id', '=', product.id), ('state', 'not in', ('done', 'cancel')),
                ('location_id', 'child_of', (warehouse.view_location_id.id if warehouse else location.id)),
            ], limit=5)
            holders = ', '.join(sorted(set(moves.mapped(lambda rec: rec.picking_id.name or rec.reference or ''))))
            lines.append(_('• %(p)s: في المستودع «%(w)s» موجود %(on)s، محجوز %(res)s، الحر %(free)s؛ '
                           'في الموقع «%(l)s» الحر %(lfree)s%(by)s') % {
                'p': product.display_name, 'w': warehouse.name if warehouse else '-',
                'on': in_wh.qty_available, 'res': in_wh.qty_available - in_wh.free_qty, 'free': in_wh.free_qty,
                'l': location.complete_name if location else '-', 'lfree': in_loc.free_qty,
                'by': (_(' — محجوز في: %s') % holders) if holders else '',
            })
        return lines

    def _wof_ensure_sale_order(self):
        if not self.sale_order_id:
            self._wof_check_stock_place()
        warehouse = self._wof_sale_warehouse()
        try:
            with self.env.cr.savepoint():
                if not self.sale_order_id and warehouse:
                    sale = super(WofOrderStockLocation, self.with_context(
                        wof_sale_warehouse_id=warehouse.id,
                        wof_sale_picking_type_id=self.picking_type_id.id))._wof_ensure_sale_order()
                else:
                    sale = super()._wof_ensure_sale_order()
                self._wof_apply_stock_place(sale)
        except ValidationError as error:
            message = str(error.args[0] if error.args else error)
            if 'available quantity' not in message and 'الكمية المتاحة' not in message:
                raise
            details = self._wof_stock_diagnosis()
            raise ValidationError('%s\n\n%s\n%s\n\n%s' % (
                message, _('تفاصيل المخزون حيث يتم الفحص:'), '\n'.join(details),
                _('الفحص يطرح الكميات المحجوزة لشحنات أخرى لم تُسلَّم بعد. سلّم أو ألغِ تلك الشحنات، '
                  'أو غيّر موقع المخزن في كارد «الفرع والفريق».'))) from error
        return sale


class SaleOrderWofWarehouse(models.Model):
    _inherit = 'sale.order'

    @api.model_create_multi
    def create(self, vals_list):
        warehouse = self.env.context.get('wof_sale_warehouse_id')
        ptype = self.env.context.get('wof_sale_picking_type_id')
        if warehouse:
            for vals in vals_list:
                vals.setdefault('warehouse_id', warehouse)
                # Some installed modules add a delivery type on the sale order.
                if ptype and 'picking_type_id' in self._fields:
                    vals.setdefault('picking_type_id', ptype)
        return super().create(vals_list)


class WofOrderStockSummary(models.Model):
    _inherit = 'wof.installation.order'

    stock_summary_html = fields.Html(string='أصناف المخزون من الخدمات', compute='_compute_stock_summary_html',
                                     sanitize=False)

    @api.depends('line_ids.film_product_id', 'line_ids.film_product_qty', 'line_ids.part_line_ids.product_id',
                 'line_ids.part_line_ids.product_qty', 'stock_location_id', 'material_line_ids.quantity')
    def _compute_stock_summary_html(self):
        from markupsafe import Markup, escape
        for order in self:
            rows = []
            totals = {}
            for line in order.line_ids.filtered('film_uses_inventory'):
                for product, qty in line._wof_stock_needs():
                    totals[product] = totals.get(product, 0.0) + qty
            for material in order.material_line_ids.filtered('product_id'):
                totals[material.product_id] = totals.get(material.product_id, 0.0) + (material.quantity or 0.0)
            for line in order.line_ids.filtered('film_uses_inventory'):
                if line.part_line_ids:
                    items = [('%s / %s' % (line.car_part_id.name, part.part_id.name), part.product_id, part.product_qty)
                             for part in line.part_line_ids]
                else:
                    items = [(line.car_part_id.name, line.film_product_id, line.film_product_qty)]
                location = order._wof_stock_location()
                for label, product, qty in items:
                    free = order._wof_free_qty(product, location)
                    # Lines sharing a product draw on the same stock: compare the total.
                    short = free is not None and qty and totals.get(product, qty) > free
                    rows.append(Markup('<tr class="%s"><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>') % (
                        'is-short' if short else ('is-zero' if not qty else ''),
                        escape(label or ''),
                        escape(product.display_name) if product else Markup('<span class="wof_ex_warn">غير محدد</span>'),
                        Markup('<span class="wof_ex_warn">0 — حدّد الكمية</span>') if not qty else qty,
                        '—' if free is None else Markup('<span class="%s">%s</span>') % (
                            'wof_ex_bad' if short else 'wof_ex_ok', round(free, 3))))
            if not rows:
                order.stock_summary_html = Markup('<p class="text-muted">لا تصرف خدمات هذا الأمر من المخزون.</p>')
                continue
            location = order._wof_stock_location()
            order.stock_summary_html = Markup(
                '<table class="table table-sm wof_stock_sum"><thead><tr><th>الخدمة / الجزء</th><th>الصنف</th>'
                '<th>الكمية</th><th>المتاح في الموقع</th></tr></thead><tbody>%s</tbody></table>'
                '<small class="text-muted">تُصرف من «%s» عبر شحنة أمر البيع عند التسليم. عدّل الصنف والكمية من كارد الخدمة.</small>'
            ) % (Markup('').join(rows), escape(location.complete_name if location else 'المخزن'))
