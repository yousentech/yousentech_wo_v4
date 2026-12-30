# -*- coding: utf-8 -*-
"""Warranty change order («أمر تغيير على الضمان»): a film under warranty has a
problem, it is replaced for free, on its own screen, outside the order flow.

Flow: مسودة (lines and problem, photos) → معتمد (the warranty supervisor
decides each line: covered / not covered with a reason) → منفّذ (covered lines
are redone: the film is taken from the branch stock with the order's place
rules, the old warranty line becomes «مستبدل» and a new line takes its place
in the same certificate, its end by the re-installation policy, the
technicians' commission by the warranty-order commission setting). Lines not
covered stay recorded, and can be moved to a paid installation order.
The policy and the commission rule are fixed on the change order when it is
created; every step is written in the certificate's timeline.
"""

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

from .warranty_common import (
    CLAIM_ISSUES, GROUP_SUPERVISOR, WARRANTY_TOKEN, warranty_end, warranty_label,
)

CLAIM_STATES = [('draft', 'مسودة'), ('approved', 'معتمد'), ('done', 'منفّذ'), ('cancelled', 'ملغى')]
DECISIONS = [('pending', 'بانتظار القرار'), ('covered', 'مشمول'), ('not_covered', 'غير مشمول')]
DECISION_KEYS = {'decision', 'reason'}
EXECUTION_KEYS = {'new_film_id', 'product_id', 'product_qty', 'technician_ids'}


class WofWarrantyClaim(models.Model):
    _name = 'wof.warranty.claim'
    _description = 'أمر تغيير على الضمان'
    _inherit = ['mail.thread']
    _order = 'id desc'
    _check_company_auto = True

    name = fields.Char(string='الرقم', required=True, readonly=True, copy=False, default='/', index=True)
    company_id = fields.Many2one('res.company', string='الفرع', required=True, readonly=True,
                                 default=lambda self: self.env.company, index=True)
    vehicle_id = fields.Many2one('wof.vehicle', string='السيارة', required=True, index=True, tracking=True)
    vehicle_plate = fields.Char(related='vehicle_id.plate', string='اللوحة')
    partner_id = fields.Many2one('res.partner', string='العميل', required=True, tracking=True)
    partner_mobile = fields.Char(related='partner_id.mobile', string='الجوال')
    opened_at = fields.Datetime(string='تاريخ الفتح', required=True, readonly=True, default=fields.Datetime.now,
                                copy=False)
    state = fields.Selection(CLAIM_STATES, string='الحالة', required=True, readonly=True, default='draft',
                             tracking=True, index=True)
    line_ids = fields.One2many('wof.warranty.claim.line', 'claim_id', string='السطور', copy=False)
    note = fields.Text(string='ملاحظات الاستقبال')
    image_ids = fields.Many2many('ir.attachment', 'wof_warranty_claim_image_rel', 'claim_id', 'attachment_id',
                                 string='صور الفحص', copy=False)
    redo_policy = fields.Selection([('continue', 'يكمل الباقي'), ('restart', 'يبدأ من جديد')],
                                   string='مدة الضمان بعد التغيير', required=True, readonly=True,
                                   default=lambda self: self._wof_profile_value('warranty_redo_policy', 'continue'))
    commission_mode = fields.Selection(
        [('none', 'بدون عمولة'), ('redo_tech', 'للفني المعيد'), ('deduct_original', 'خصم من الفني الأصلي')],
        string='العمولة', required=True, readonly=True,
        default=lambda self: self._wof_profile_value('warranty_order_commission', 'none'))
    picking_type_id = fields.Many2one('stock.picking.type', string='نوع الشحنة', check_company=True,
                                      domain="[('code', '=', 'outgoing'), ('company_id', '=', company_id)]")
    stock_location_id = fields.Many2one('stock.location', string='موقع المخزن', check_company=True,
                                        domain="[('usage', '=', 'internal'), ('company_id', '=', company_id)]")
    picking_id = fields.Many2one('stock.picking', string='شحنة الصرف', readonly=True, copy=False)
    paid_order_id = fields.Many2one('wof.installation.order', string='أمر التركيب المدفوع', readonly=True,
                                    copy=False)
    paid_order_state = fields.Selection(related='paid_order_id.state', string='حالة الأمر المدفوع')
    paid_order_amount = fields.Monetary(related='paid_order_id.amount_total', string='مبلغ الأمر المدفوع',
                                        currency_field='paid_order_currency_id')
    paid_order_currency_id = fields.Many2one(related='paid_order_id.currency_id')
    paid_order_draft = fields.Boolean(compute='_compute_paid_order_draft')
    decided_by_id = fields.Many2one('res.users', string='اعتمد القرار', readonly=True, copy=False)
    decided_at = fields.Datetime(string='وقت القرار', readonly=True, copy=False)
    done_by_id = fields.Many2one('res.users', string='نفّذه', readonly=True, copy=False)
    done_at = fields.Datetime(string='وقت التنفيذ', readonly=True, copy=False)
    cancel_reason = fields.Char(string='سبب الإلغاء', readonly=True, copy=False)
    covered_count = fields.Integer(string='مشمول', compute='_compute_counts')
    not_covered_count = fields.Integer(string='غير مشمول', compute='_compute_counts')
    line_count = fields.Integer(string='السطور', compute='_compute_counts')
    stock_warning = fields.Char(compute='_compute_stock_warning')
    can_decide = fields.Boolean(compute='_compute_can_decide')

    # ------------------------------------------------------------ defaults
    def _wof_profile_value(self, field, default):
        profile = self.env['wof.company.profile']._wof_get_profile()
        return (profile[field] if profile else False) or default

    @api.model
    def default_get(self, fields_list):
        values = super().default_get(fields_list)
        Order = self.env['wof.installation.order']
        company = self.env['res.company'].browse(values.get('company_id')) or self.env.company
        defaults = Order._wof_inventory_defaults(company)
        if 'picking_type_id' in fields_list and not values.get('picking_type_id') and defaults['picking_type']:
            values['picking_type_id'] = defaults['picking_type'].id
            values['stock_location_id'] = Order._wof_place_location(defaults['picking_type']).id
        return values

    @api.onchange('vehicle_id')
    def _onchange_vehicle_id(self):
        if self.vehicle_id and self.vehicle_id.partner_id:
            self.partner_id = self.vehicle_id.partner_id

    @api.onchange('picking_type_id')
    def _onchange_picking_type_id(self):
        if self.picking_type_id:
            self.stock_location_id = self.env['wof.installation.order']._wof_place_location(self.picking_type_id)

    # ------------------------------------------------------------ computes
    @api.depends('paid_order_id.state')
    def _compute_paid_order_draft(self):
        for claim in self:
            claim.paid_order_draft = claim.paid_order_id.state == 'draft'

    @api.depends('line_ids.decision')
    def _compute_counts(self):
        for claim in self:
            claim.line_count = len(claim.line_ids)
            claim.covered_count = len(claim.line_ids.filtered(lambda line: line.decision == 'covered'))
            claim.not_covered_count = len(claim.line_ids.filtered(lambda line: line.decision == 'not_covered'))

    @api.depends('state')
    @api.depends_context('uid')
    def _compute_can_decide(self):
        supervisor = self.env.user.has_group(GROUP_SUPERVISOR)
        for claim in self:
            claim.can_decide = supervisor and (claim.state or 'draft') == 'draft'

    @api.depends('company_id', 'picking_type_id', 'stock_location_id', 'line_ids.product_id',
                 'line_ids.decision', 'state')
    def _compute_stock_warning(self):
        for claim in self:
            claim.stock_warning = claim._wof_stock_problem() if claim.state in ('draft', 'approved') else False

    def _wof_stock_lines(self):
        return self.line_ids.filtered(lambda line: line.decision != 'not_covered' and line.product_id
                                      and line.product_qty > 0 and line.new_film_id.is_effected_in_inventory)

    def _wof_stock_problem(self):
        """Why the film cannot be taken from the chosen place (False when it can)."""
        self.ensure_one()
        if not self._wof_stock_lines():
            return False
        Order = self.env['wof.installation.order']
        defaults = Order._wof_inventory_defaults(self.company_id)
        ptype, location = self.picking_type_id, self.stock_location_id
        if not ptype or not location:
            if defaults['source'] == 'none':
                return _('لا توجد افتراضيات مخزون للمبيعات لك ولا للفرع «%s». حدد نوع الشحنة وموقع المخزن.') % (
                    self.company_id.name)
            return _('حدد نوع الشحنة وموقع المخزن الذي يُصرف منه الفيلم.')
        if ptype.code != 'outgoing' or ptype.company_id != self.company_id:
            return _('نوع الشحنة «%s» ليس تسليمًا لفرع «%s».') % (ptype.display_name, self.company_id.name)
        if defaults['warehouses'] and ptype.warehouse_id not in defaults['warehouses']:
            return _('المستودع «%s» غير مسموح لك في هذا الفرع.') % ptype.warehouse_id.name
        warehouse = ptype.warehouse_id
        if location.usage != 'internal' or (warehouse and not location._child_of(warehouse.view_location_id)):
            return _('الموقع «%s» ليس من مستودع نوع الشحنة «%s».') % (location.complete_name, warehouse.name)
        return False

    # ------------------------------------------------------------ guards
    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.user.has_group('yousentech_wo_v4.group_wo_warranty_claim'):
            raise AccessError(_('فتح أمر تغيير على الضمان متاح لمسجّل المطالبات فما فوق.'))
        for vals in vals_list:
            if vals.get('name', '/') == '/':
                company = self.env['res.company'].browse(vals.get('company_id')) or self.env.company
                vals['name'] = self.env['ir.sequence'].with_company(company).next_by_code('wof.warranty.claim') or '/'
        claims = super().create(vals_list)
        claims._wof_check_lines()
        return claims

    def write(self, vals):
        locked = set(vals) - {'message_main_attachment_id'}
        if locked and self.env.context.get('wof_warranty_token') is not WARRANTY_TOKEN:
            for claim in self:
                if claim.state in ('done', 'cancelled'):
                    raise UserError(_('أمر التغيير %s %s ولا يُعدَّل.') % (claim.name, dict(CLAIM_STATES)[claim.state]))
                if claim.state == 'approved' and locked - {'line_ids', 'picking_type_id', 'stock_location_id',
                                                           'image_ids', 'note'}:
                    raise UserError(_('بعد اعتماد القرار يتغير فقط ما يلزم للتنفيذ (الفيلم والصنف والفنيون والمخزن).'))
        result = super().write(vals)
        if {'vehicle_id', 'line_ids'} & set(vals):
            self._wof_check_lines()
        return result

    def unlink(self):
        if any(claim.state != 'draft' for claim in self):
            raise UserError(_('يُحذف أمر التغيير وهو مسودة فقط؛ بعدها يُلغى ويبقى سجله.'))
        return super().unlink()

    def _wof_check_lines(self):
        for claim in self:
            seen = set()
            for line in claim.line_ids:
                warranty_line = line.warranty_line_id
                if warranty_line.vehicle_id != claim.vehicle_id:
                    raise ValidationError(_('السطر «%s» ليس من ضمانات السيارة %s.') % (
                        warranty_line.display_name, claim.vehicle_id.display_name))
                if warranty_line.id in seen:
                    raise ValidationError(_('السطر «%s» مكرر في أمر التغيير.') % warranty_line.display_name)
                seen.add(warranty_line.id)
                if claim.state in ('draft', 'approved') and warranty_line.state != 'active':
                    raise ValidationError(_('ضمان «%s» ليس ساريًا (%s).') % (
                        warranty_line.display_name, dict(warranty_line._fields['state'].selection)[warranty_line.state]))
                other = self.env['wof.warranty.claim.line'].search([
                    ('warranty_line_id', '=', warranty_line.id), ('claim_id', '!=', claim.id),
                    ('claim_id.state', 'in', ('draft', 'approved')), ('decision', '!=', 'not_covered')], limit=1)
                if other and claim.state in ('draft', 'approved'):
                    raise ValidationError(_('ضمان «%s» عليه أمر تغيير مفتوح: %s.') % (
                        warranty_line.display_name, other.claim_id.name))

    def _wof_internal(self):
        return self.with_context(wof_warranty_token=WARRANTY_TOKEN)

    def _wof_log_lines(self, event_type, lines, note_fn):
        for warranty, group in lines.grouped(lambda line: line.warranty_line_id.warranty_id).items():
            for line in group:
                warranty._wof_log(event_type, lines=[line.warranty_line_id], note=note_fn(line))

    # ------------------------------------------------------------ actions
    def action_approve(self):
        """The warranty supervisor's decision on every line."""
        if not self.env.user.has_group(GROUP_SUPERVISOR):
            raise AccessError(_('قرار الضمان (مشمول / غير مشمول) لمشرف الضمان فقط.'))
        for claim in self:
            if claim.state != 'draft':
                raise UserError(_('أمر التغيير %s ليس مسودة.') % claim.name)
            if not claim.line_ids:
                raise ValidationError(_('أضف سطور الضمان التي فيها المشكلة.'))
            pending = claim.line_ids.filtered(lambda line: line.decision == 'pending')
            if pending:
                raise ValidationError(_('حدد القرار لكل سطر («مشمول» أو «غير مشمول» في عمود القرار)، ثم اعتمد. '
                                        'بانتظار القرار: %s.') % '، '.join(pending.mapped('warranty_line_id.service_label')))
            missing = claim.line_ids.filtered(lambda line: line.decision == 'not_covered' and not line.reason)
            if missing:
                raise ValidationError(_('اكتب سبب عدم الشمول: %s.') % '، '.join(
                    missing.mapped('warranty_line_id.service_label')))
            claim._wof_check_lines()
            claim._wof_internal().write({'state': 'approved', 'decided_by_id': self.env.uid,
                                         'decided_at': fields.Datetime.now()})
            issues = dict(CLAIM_ISSUES)
            claim._wof_log_lines('claim', claim.line_ids, lambda line: _('%s · %s: %s%s') % (
                claim.name, issues.get(line.issue, ''), dict(DECISIONS)[line.decision],
                (' — %s' % line.reason) if line.reason else ''))
            claim._message_log(body=_('اعتُمد القرار: %s مشمول، %s غير مشمول.') % (
                claim.covered_count, claim.not_covered_count))
        return True

    def action_done(self):
        """Redo the covered lines: stock, new warranty lines, commission."""
        for claim in self:
            if claim.state != 'approved':
                raise UserError(_('ينفَّذ أمر التغيير بعد اعتماد القرار.'))
            if claim.paid_order_id.state == 'draft':
                raise ValidationError(_(
                    'أمر التركيب المدفوع %s ما زال مسودة. بلّغ العميل بالسعر: إن وافق أكمل الأمر '
                    '(تأكيد الموعد / الوصول)، وإن رفض ألغِ الأمر، ثم أغلق أمر التغيير.') % claim.paid_order_id.name)
            covered = claim.line_ids.filtered(lambda line: line.decision == 'covered')
            if not covered:
                # Nothing to redo: the change order is closed with its decisions.
                claim._wof_internal().write({'state': 'done', 'done_by_id': self.env.uid,
                                             'done_at': fields.Datetime.now()})
                claim._message_log(body=_('أُغلق أمر التغيير دون إعادة تركيب: لا سطور مشمولة.'))
                continue
            for line in covered:
                if not line.technician_ids:
                    raise ValidationError(_('حدد الفني الذي أعاد تركيب «%s».') % line.warranty_line_id.service_label)
                if not line.new_film_id:
                    raise ValidationError(_('حدد الفيلم البديل لـ «%s».') % line.warranty_line_id.service_label)
                if line.warranty_line_id.state != 'active':
                    raise ValidationError(_('ضمان «%s» لم يعد ساريًا.') % line.warranty_line_id.service_label)
                line._wof_check_new_film()
            problem = claim._wof_stock_problem()
            if problem:
                raise ValidationError(problem)
            claim._wof_create_picking()
            today = fields.Date.context_today(claim)
            for line in covered:
                line._wof_replace_warranty(today)
            claim._wof_commission()
            claim._wof_internal().write({'state': 'done', 'done_by_id': self.env.uid,
                                         'done_at': fields.Datetime.now()})
            claim._message_log(body=_('نُفّذ التغيير على الضمان لـ %s سطر.') % len(covered))
        return True

    def action_cancel(self):
        if not self.env.user.has_group(GROUP_SUPERVISOR):
            raise AccessError(_('إلغاء أمر التغيير لمشرف الضمان فقط.'))
        for claim in self:
            if claim.state not in ('draft', 'approved'):
                raise UserError(_('أمر التغيير %s %s.') % (claim.name, dict(CLAIM_STATES)[claim.state]))
            if claim.paid_order_id and claim.paid_order_id.state != 'cancelled':
                raise UserError(_('لأمر التغيير أمر تركيب مدفوع %s غير ملغى. ألغِه أولًا ثم ألغِ أمر التغيير.')
                                % claim.paid_order_id.name)
            claim._wof_internal().write({'state': 'cancelled', 'cancel_reason': self.env.context.get(
                'wof_cancel_reason') or _('أُلغي قبل التنفيذ')})
            claim._message_log(body=_('أُلغي أمر التغيير.'))
        return True

    def action_create_paid_order(self):
        """Lines not covered → a new paid installation order, if the customer agrees.

        Copied from the change order: customer, car and its details, and for
        each line the service, the film (the chosen replacement, else the
        original), the part, the original grade, the item and quantity, and
        the technicians chosen on the line. Prices come from the matrix.
        """
        self.ensure_one()
        if self.state != 'approved':
            raise UserError(_('يُنشأ أمر التركيب المدفوع بعد اعتماد القرار وقبل إغلاق أمر التغيير.'))
        if self.paid_order_id and self.paid_order_id.state != 'cancelled':
            raise UserError(_('أُنشئ لهذا الأمر أمر تركيب مدفوع: %s.') % self.paid_order_id.name)
        lines = self.line_ids.filtered(lambda line: line.decision == 'not_covered')
        if not lines:
            raise ValidationError(_('لا توجد سطور غير مشمولة.'))
        source = lines[:1].warranty_line_id.order_id
        vals = {
            'partner_id': self.partner_id.id, 'company_id': self.company_id.id,
            'vehicle_id': self.vehicle_id.id, 'vehicle_plate': self.vehicle_id.plate,
            'car_size_id': (source.car_size_id or self.vehicle_id.car_size_id).id,
            'warranty_claim_id': self.id,
            'customer_notes': _('من أمر التغيير على الضمان %s (سطور غير مشمولة).') % self.name,
        }
        for field in ('vehicle_vin', 'vehicle_manufacturer_id', 'vehicle_model_id', 'vehicle_year_id',
                      'vehicle_color_id'):
            value = source[field]
            if value:
                vals[field] = value.id if hasattr(value, 'id') else value
        order = self.env['wof.installation.order'].create(vals)
        for line in lines:
            line._wof_add_to_paid_order(order)
        self._wof_internal().write({'paid_order_id': order.id})
        self._message_log(body=_('أُنشئ أمر تركيب مدفوع %s للسطور غير المشمولة.') % order.name)
        return self.action_open_paid_order()

    def action_open_paid_order(self):
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'res_model': 'wof.installation.order',
                'res_id': self.paid_order_id.id, 'view_mode': 'form', 'name': self.paid_order_id.name}

    def action_print_inspection(self):
        self.ensure_one()
        return self.env.ref('yousentech_wo_v4.action_report_wof_warranty_claim').report_action(self)

    def action_open_picking(self):
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'res_model': 'stock.picking', 'res_id': self.picking_id.id,
                'view_mode': 'form'}

    # ------------------------------------------------------------ execution
    def _wof_create_picking(self):
        self.ensure_one()
        lines = self._wof_stock_lines().filtered(lambda line: line.decision == 'covered')
        if not lines:
            return False
        dest = self.partner_id.property_stock_customer or self.env.ref('stock.stock_location_customers')
        moves = []
        for line in lines:
            moves.append((0, 0, {
                'name': _('%s · %s') % (self.name, line.warranty_line_id.service_label),
                'product_id': line.product_id.id, 'product_uom_qty': line.product_qty,
                'product_uom': line.product_id.uom_id.id, 'location_id': self.stock_location_id.id,
                'location_dest_id': dest.id, 'company_id': self.company_id.id,
            }))
        picking = self.env['stock.picking'].create({
            'picking_type_id': self.picking_type_id.id, 'location_id': self.stock_location_id.id,
            'location_dest_id': dest.id, 'partner_id': self.partner_id.id, 'origin': self.name,
            'company_id': self.company_id.id, 'move_ids': moves,
        })
        picking.action_confirm()
        picking.action_assign()
        self._wof_internal().write({'picking_id': picking.id})
        return picking

    def _wof_commission(self):
        """Technicians' commission by the rule fixed on the change order."""
        self.ensure_one()
        if self.commission_mode == 'none':
            return
        ledger = self.env['wof.commission.engine']._wof_ledger()
        source = _('أمر تغيير على الضمان %s') % self.name
        for line in self.line_ids.filtered(lambda rec: rec.decision == 'covered'):
            originals = line._wof_original_entries()
            if self.commission_mode == 'deduct_original':
                for entry in originals:
                    remaining = entry.amount - entry._wof_returned()
                    if remaining > 0:
                        reversal = entry._wof_reverse_amount(remaining, source, reason=_('خصم إعادة تركيب على الضمان'))
                        reversal.write({'warranty_claim_id': self.id})
                continue
            total = sum(originals.mapped('amount'))
            if not total:
                continue
            techs = line.technician_ids
            share = self.company_id.currency_id.round(total / len(techs))
            order_line = line.warranty_line_id.order_line_id
            for index, employee in enumerate(techs):
                amount = share if index < len(techs) - 1 else total - share * (len(techs) - 1)
                ledger.create({
                    'company_id': self.company_id.id, 'order_id': order_line.order_id.id,
                    'line_id': order_line.id, 'employee_id': employee.id, 'entry_type': 'adjustment',
                    'state': 'approved', 'car_part_id': line.warranty_line_id.car_part_id.id,
                    'distribution': 'equal', 'service_commission': total, 'amount': amount,
                    'source': source, 'reason': _('إعادة تركيب على الضمان'),
                    'approved_at': fields.Datetime.now(), 'approved_by_id': self.env.uid,
                    'warranty_claim_id': self.id,
                })


class WofWarrantyClaimLine(models.Model):
    _name = 'wof.warranty.claim.line'
    _description = 'سطر أمر تغيير على الضمان'
    _order = 'id'

    claim_id = fields.Many2one('wof.warranty.claim', string='أمر التغيير', required=True, ondelete='cascade',
                               index=True)
    company_id = fields.Many2one(related='claim_id.company_id', store=True)
    claim_state = fields.Selection(related='claim_id.state')
    vehicle_id = fields.Many2one(related='claim_id.vehicle_id')
    warranty_line_id = fields.Many2one(
        'wof.warranty.line', string='سطر الضمان', required=True, ondelete='restrict', index=True,
        domain="[('vehicle_id', '=', vehicle_id), ('state', '=', 'active')]")
    warranty_id = fields.Many2one(related='warranty_line_id.warranty_id', string='الشهادة')
    old_film_id = fields.Many2one(related='warranty_line_id.film_category_id', string='الفيلم الحالي')
    date_end = fields.Date(related='warranty_line_id.date_end', string='ينتهي')
    issue = fields.Selection(CLAIM_ISSUES, string='المشكلة', required=True, default='bubbles')
    issue_note = fields.Char(string='وصف المشكلة')
    decision = fields.Selection(DECISIONS, string='القرار', required=True, default='pending')
    # What the supervisor clicks in the line itself (no save needed first): empty = pending.
    decision_choice = fields.Selection(DECISIONS[1:], string='القرار ', compute='_compute_decision_choice',
                                       inverse='_inverse_decision_choice')
    reason = fields.Char(string='سبب القرار')
    allowed_film_ids = fields.Many2many('wof.film.category', compute='_compute_allowed_films')
    new_film_id = fields.Many2one('wof.film.category', string='الفيلم البديل',
                                  domain="[('id', 'in', allowed_film_ids)]")
    product_id = fields.Many2one('product.product', string='الصنف المصروف',
                                 domain="[('type', 'in', ('product', 'consu'))]")
    product_qty = fields.Float(string='الكمية', digits='Product Unit of Measure')
    technician_ids = fields.Many2many('hr.employee', 'wof_warranty_claim_line_technician_rel', 'line_id',
                                      'employee_id', string='الفنيون')
    available_technician_ids = fields.Many2many('hr.employee', compute='_compute_available_technicians')
    new_line_id = fields.Many2one('wof.warranty.line', string='سطر الضمان الجديد', readonly=True, copy=False)
    can_decide = fields.Boolean(compute='_compute_can_decide')

    @api.depends('decision')
    def _compute_decision_choice(self):
        for line in self:
            line.decision_choice = line.decision if line.decision != 'pending' else False

    def _inverse_decision_choice(self):
        for line in self:
            decision = line.decision_choice or 'pending'
            if line.decision != decision:
                line.decision = decision

    @api.depends('claim_id.state')
    @api.depends_context('uid')
    def _compute_can_decide(self):
        supervisor = self.env.user.has_group(GROUP_SUPERVISOR)
        for line in self:
            line.can_decide = supervisor and (line.claim_id.state or 'draft') == 'draft'

    @api.depends('warranty_line_id')
    def _compute_allowed_films(self):
        profile = self.env['wof.company.profile']._wof_get_profile()
        other = profile.warranty_allow_other_film if profile else False
        Film = self.env['wof.film.category']
        for line in self:
            film = line.warranty_line_id.film_category_id
            if other and line.warranty_line_id.service_type_id:
                line.allowed_film_ids = Film.search([
                    ('service_type_id', '=', line.warranty_line_id.service_type_id.id),
                    ('active', '=', True)]) | film
            else:
                line.allowed_film_ids = film

    @api.depends('claim_id.company_id')
    def _compute_available_technicians(self):
        Team = self.env['wof.team.member']
        for line in self:
            line.available_technician_ids = Team._wof_employees(line.claim_id.company_id, 'technician')

    @api.onchange('warranty_line_id')
    def _onchange_warranty_line_id(self):
        for line in self:
            warranty_line = line.warranty_line_id
            line.new_film_id = warranty_line.film_category_id
            product, qty = line._wof_original_stock()
            line.product_id = product
            line.product_qty = qty

    @api.onchange('new_film_id')
    def _onchange_new_film_id(self):
        for line in self:
            if line.new_film_id and line.new_film_id != line.warranty_line_id.film_category_id:
                line.product_id = line.new_film_id.default_product_id

    def _wof_original_stock(self):
        """(product, qty) the original service took from stock for this part."""
        self.ensure_one()
        warranty_line = self.warranty_line_id
        order_line = warranty_line.order_line_id
        if not order_line:
            return self.env['product.product'], 0.0
        part = order_line.part_line_ids.filtered(lambda rec: rec.part_id == warranty_line.car_part_id)[:1]
        if part:
            return part.product_id, part.product_qty
        return (warranty_line.product_id or order_line.film_product_id), order_line.film_product_qty

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            claim = self.env['wof.warranty.claim'].browse(vals.get('claim_id'))
            if claim.exists() and claim.state != 'draft':
                raise UserError(_('تُضاف السطور وأمر التغيير مسودة فقط.'))
            if vals.get('decision', 'pending') != 'pending' or vals.get('reason'):
                self._wof_check_decider()
        lines = super().create(vals_list)
        for line in lines:
            missing = {}
            if not line.new_film_id:
                missing['new_film_id'] = line.warranty_line_id.film_category_id.id
            if not line.product_id and not line.product_qty:
                product, qty = line._wof_original_stock()
                missing.update(product_id=product.id, product_qty=qty)
            if missing:
                super(WofWarrantyClaimLine, line).write(missing)
        return lines

    def write(self, vals):
        if DECISION_KEYS & set(vals):
            self._wof_check_decider()
            if any(line.claim_id.state != 'draft' for line in self):
                raise UserError(_('القرار يتغير قبل اعتماده فقط.'))
        if any(line.claim_id.state in ('done', 'cancelled') for line in self):
            raise UserError(_('أمر التغيير منفّذ أو ملغى ولا تُعدَّل سطوره.'))
        if any(line.claim_id.state == 'approved' for line in self) and set(vals) - EXECUTION_KEYS:
            raise UserError(_('بعد اعتماد القرار يتغير فقط الفيلم البديل والصنف والكمية والفنيون.'))
        return super().write(vals)

    def unlink(self):
        if any(line.claim_id.state != 'draft' for line in self):
            raise UserError(_('تُحذف السطور وأمر التغيير مسودة فقط.'))
        return super().unlink()

    def _wof_set_decision(self, decision):
        for line in self:
            if line.claim_id.state != 'draft':
                raise UserError(_('القرار يتغير قبل اعتماده فقط.'))
            if decision == 'not_covered' and not line.reason:
                raise ValidationError(_('اكتب «سبب القرار» للسطر «%s» ثم اضغط «غير مشمول».') % (
                    line.warranty_line_id.service_label))
            line.write({'decision': decision})
        return True

    def action_mark_covered(self):
        return self._wof_set_decision('covered')

    def action_mark_not_covered(self):
        return self._wof_set_decision('not_covered')

    def _wof_check_decider(self):
        if not self.env.user.has_group(GROUP_SUPERVISOR):
            raise AccessError(_('قرار الضمان (مشمول / غير مشمول) لمشرف الضمان فقط.'))

    def _wof_check_new_film(self):
        self.ensure_one()
        if self.new_film_id not in self.allowed_film_ids:
            raise ValidationError(_('الفيلم «%s» غير مسموح بديلًا لـ «%s». فعّل «السماح بفيلم آخر» في إعدادات الضمان.') % (
                self.new_film_id.name, self.warranty_line_id.service_label))

    def _wof_add_to_paid_order(self, order):
        """This not-covered line as a service of the paid order, with its data."""
        self.ensure_one()
        warranty_line = self.warranty_line_id
        film = self.new_film_id or warranty_line.film_category_id
        original = warranty_line.order_line_id
        part = warranty_line.car_part_id
        if part not in film.film_part_line_ids.car_part_id and warranty_line.area_id:
            part = warranty_line.area_id
        line = self.env['wof.installation.order.line'].create({
            'order_id': order.id, 'service_type_id': warranty_line.service_type_id.id,
            'film_category_id': film.id, 'car_part_id': part.id,
        })
        if line.part_line_ids:
            # A service area: grade, item and technicians on the matching parts.
            for target in line.part_line_ids:
                source = original.part_line_ids.filtered(lambda rec: rec.part_id == target.part_id)[:1]
                values = {}
                if source.grade_id and film == warranty_line.film_category_id:
                    values['grade_id'] = source.grade_id.id
                if target.part_id == warranty_line.car_part_id:
                    if self.product_id:
                        values.update(product_id=self.product_id.id, product_qty=self.product_qty)
                    if self.technician_ids:
                        values['technician_ids'] = self.technician_ids.ids
                if values:
                    line.wof_area_update(target.ids, values)
            return line
        values = {}
        if original.film_category_line_id and film == warranty_line.film_category_id:
            values['film_category_line_id'] = original.film_category_line_id.id
        if self.product_id and film.is_effected_in_inventory:
            values.update(film_product_id=self.product_id.id, film_product_qty=self.product_qty)
        if self.technician_ids:
            values['technician_ids'] = self.technician_ids.ids
        if values:
            line.wof_line_update(values)
        return line

    def _wof_original_entries(self):
        """Live normal commission entries of the original service for this part."""
        self.ensure_one()
        warranty_line = self.warranty_line_id
        order_line = warranty_line.order_line_id
        if not order_line:
            return self.env['wof.technician.commission']
        entries = order_line._wof_entries(types=('normal',), states=('approved', 'paid', 'pending'))
        if warranty_line.area_id:
            entries = entries.filtered(lambda entry: entry.car_part_id == warranty_line.car_part_id)
        return entries

    def _wof_replace_warranty(self, today):
        """Old line → «مستبدل»; a new line in the same certificate."""
        self.ensure_one()
        old = self.warranty_line_id
        claim = self.claim_id
        if claim.redo_policy == 'continue':
            period, unit, end = old.period, old.unit, old.date_end
        else:
            period, unit, _source = self.new_film_id._wof_part_warranty(old.car_part_id)
            if not period:
                period, unit = old.period, old.unit
            end = warranty_end(today, period, unit)
        Line = self.env['wof.warranty.line'].with_context(wof_warranty_token=WARRANTY_TOKEN)
        new = Line.create({
            'warranty_id': old.warranty_id.id, 'order_line_id': old.order_line_id.id,
            'service_type_id': old.service_type_id.id, 'film_category_id': self.new_film_id.id,
            'car_part_id': old.car_part_id.id, 'area_id': old.area_id.id,
            'product_id': self.product_id.id or old.product_id.id, 'period': period, 'unit': unit,
            'date_start': today, 'date_end': end, 'claim_id': claim.id,
        })
        old.with_context(wof_warranty_token=WARRANTY_TOKEN).write({'state': 'replaced', 'replaced_by_id': new.id})
        super(WofWarrantyClaimLine, self).write({'new_line_id': new.id})
        film_note = '' if self.new_film_id == old.film_category_id else _(' بفيلم %s') % self.new_film_id.name
        old.warranty_id._wof_log('change', lines=[new], note=_('%s: أُعيد التركيب مجانًا%s · %s حتى %s') % (
            claim.name, film_note, dict(claim._fields['redo_policy'].selection)[claim.redo_policy],
            end.strftime('%d/%m/%Y')))
        return new


class WofWarrantyLineClaim(models.Model):
    _inherit = 'wof.warranty.line'

    claim_id = fields.Many2one('wof.warranty.claim', string='من أمر تغيير', readonly=True, ondelete='set null')
    claim_line_ids = fields.One2many('wof.warranty.claim.line', 'warranty_line_id', string='أوامر التغيير')


class WofWarrantyClaimOpen(models.Model):
    _inherit = 'wof.warranty'

    claim_count = fields.Integer(string='أوامر التغيير', compute='_compute_claim_count')

    def _compute_claim_count(self):
        for warranty in self:
            warranty.claim_count = len(warranty.line_ids.claim_line_ids.claim_id)

    def action_new_claim(self):
        self.ensure_one()
        return self.vehicle_id._wof_new_claim_action(self.line_ids.filtered(lambda line: line.state == 'active'),
                                                     self.partner_id)

    def action_view_claims(self):
        self.ensure_one()
        claims = self.line_ids.claim_line_ids.claim_id
        return {'type': 'ir.actions.act_window', 'name': _('أوامر التغيير على الضمان'),
                'res_model': 'wof.warranty.claim', 'view_mode': 'tree,form', 'domain': [('id', 'in', claims.ids)]}


class WofVehicleClaim(models.Model):
    _inherit = 'wof.vehicle'

    def _wof_new_claim_action(self, lines=None, partner=None):
        self.ensure_one()
        context = {'default_vehicle_id': self.id,
                   'default_partner_id': (partner or self.partner_id).id}
        return {'type': 'ir.actions.act_window', 'name': _('أمر تغيير على الضمان'), 'res_model': 'wof.warranty.claim',
                'view_mode': 'form', 'target': 'current', 'context': context}

    def action_new_warranty_claim(self):
        return self._wof_new_claim_action()


class WofCommissionClaim(models.Model):
    _inherit = 'wof.technician.commission'

    warranty_claim_id = fields.Many2one('wof.warranty.claim', string='أمر تغيير على الضمان', readonly=True,
                                        index=True, ondelete='restrict')


class WofOrderWarrantyClaim(models.Model):
    _inherit = 'wof.installation.order'

    warranty_claim_id = fields.Many2one('wof.warranty.claim', string='من أمر تغيير على الضمان', readonly=True,
                                        copy=False, index=True, ondelete='set null')

    warranty_claim_note = fields.Text(compute='_compute_warranty_claim_note')

    @api.depends('warranty_claim_id')
    def _compute_warranty_claim_note(self):
        for order in self:
            claim = order.warranty_claim_id
            lines = claim.line_ids.filtered(lambda line: line.decision == 'not_covered')
            order.warranty_claim_note = '، '.join(
                '%s (%s)' % (line.warranty_line_id.service_label, line.reason or '') for line in lines) or False

    def write(self, vals):
        before = {order.id: order.state for order in self if order.warranty_claim_id} if 'state' in vals else {}
        result = super().write(vals)
        states = dict(self._fields['state'].selection)
        for order in self.filtered(lambda rec: rec.id in before and before[rec.id] != rec.state):
            # _message_log needs no access to the change order itself.
            order.warranty_claim_id._message_log(body=_('أمر التركيب المدفوع %s: %s.') % (order.name, states[order.state]))
        return result

    def unlink(self):
        for order in self.filtered('warranty_claim_id'):
            order.warranty_claim_id._message_log(body=_('حُذف أمر التركيب المدفوع %s.') % order.name)
        return super().unlink()

    def action_open_warranty_claim(self):
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'res_model': 'wof.warranty.claim',
                'res_id': self.warranty_claim_id.id, 'view_mode': 'form', 'name': self.warranty_claim_id.name}
