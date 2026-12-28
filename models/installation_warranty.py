# -*- coding: utf-8 -*-
"""Warranty of installation orders (phase 1).

* A certificate (``wof.warranty``) is issued for an order when the car is
  delivered: one line per warranted service and part, with its own period,
  start and end. A service area gives one line per part it covered.
* Period: the film's default, overridden per component in the film matrix,
  then per order line before delivery (warranty supervisor). Every change is
  logged with who, when, old and new.
* A new warranty for the same car, part and activity replaces the older active
  line automatically; cancelling the order (return) cancels its certificate
  and gives the replaced lines back.
* Lines expire by date (daily job). Events are append-only.
* The certificate print is blocked while the order owes money (setup
  choice), credit customers excepted.
"""

from dateutil.relativedelta import relativedelta
from markupsafe import Markup

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tools import float_is_zero
from odoo.tools.misc import formatLang

from .warranty_common import (  # noqa: F401
    EVENT_TYPES, GROUP_SUPERVISOR, LINE_STATES, UNIT_PLURALS, WARRANTY_DURATION_KEYS, WARRANTY_TOKEN,
    WARRANTY_UNITS, warranty_end, warranty_label,
)


def _internal(env):
    return env.context.get('wof_warranty_token') is WARRANTY_TOKEN


class WofWarrantyImmutable(models.AbstractModel):
    """Rows written only by the warranty service, never edited or deleted."""
    _name = 'wof.warranty.immutable'
    _description = 'سجل ضمان غير قابل للتعديل'

    @api.model_create_multi
    def create(self, vals_list):
        if not _internal(self.env):
            raise AccessError(_('سجلات الضمان ينشئها النظام فقط.'))
        return super().create(vals_list)

    def write(self, vals):
        raise UserError(_('سجلات الضمان لا تُعدَّل.'))

    def unlink(self):
        raise UserError(_('سجلات الضمان لا تُحذف.'))


class WofWarranty(models.Model):
    _name = 'wof.warranty'
    _description = 'شهادة ضمان'
    _order = 'issue_date desc, id desc'
    _check_company_auto = True

    name = fields.Char(string='رقم الشهادة', required=True, readonly=True, copy=False, index=True)
    company_id = fields.Many2one('res.company', string='الفرع', required=True, readonly=True, index=True)
    order_id = fields.Many2one('wof.installation.order', string='أمر التركيب', required=True, readonly=True,
                               ondelete='restrict', index=True, check_company=True)
    partner_id = fields.Many2one('res.partner', string='العميل', required=True, readonly=True, ondelete='restrict')
    vehicle_id = fields.Many2one('wof.vehicle', string='السيارة', readonly=True, ondelete='restrict', index=True)
    vehicle_plate = fields.Char(string='اللوحة', readonly=True)
    issue_date = fields.Date(string='تاريخ الإصدار', required=True, readonly=True)
    state = fields.Selection([('active', 'سارية'), ('cancelled', 'ملغاة')], string='الحالة',
                             required=True, readonly=True, default='active')
    status = fields.Selection([('active', 'سارية'), ('expired', 'منتهية'), ('cancelled', 'ملغاة')],
                              string='الوضع', compute='_compute_status')
    line_ids = fields.One2many('wof.warranty.line', 'warranty_id', string='سطور الضمان', readonly=True)
    event_ids = fields.One2many('wof.warranty.event', 'warranty_id', string='الأحداث', readonly=True)
    timeline_html = fields.Html(string='الخط الزمني', compute='_compute_timeline_html', sanitize=False)
    active_count = fields.Integer(string='سطور سارية', compute='_compute_counts')
    expiring_count = fields.Integer(string='تنتهي خلال 90 يوم', compute='_compute_counts')
    next_end = fields.Date(string='أقرب انتهاء', compute='_compute_counts')
    cancel_reason = fields.Char(string='سبب الإلغاء', readonly=True)

    _sql_constraints = [
        ('warranty_name_unique', 'unique(name)', 'رقم شهادة الضمان مستخدم مسبقًا.'),
    ]

    @api.depends('state', 'line_ids.state')
    def _compute_status(self):
        for warranty in self:
            if warranty.state == 'cancelled':
                warranty.status = 'cancelled'
            else:
                warranty.status = 'active' if 'active' in warranty.line_ids.mapped('state') else 'expired'

    @api.depends('line_ids.state', 'line_ids.date_end')
    def _compute_counts(self):
        today = fields.Date.context_today(self)
        soon = today + relativedelta(days=90)
        for warranty in self:
            active = warranty.line_ids.filtered(lambda line: line.state == 'active')
            warranty.active_count = len(active)
            warranty.expiring_count = len(active.filtered(lambda line: line.date_end <= soon))
            warranty.next_end = min(active.mapped('date_end')) if active else False

    TIMELINE_KINDS = {
        'duration': ('is-violet', 'fa-clock-o'), 'issue': ('is-teal', 'fa-certificate'),
        'replace': ('is-blue', 'fa-exchange'), 'restore': ('is-blue', 'fa-undo'),
        'expire': ('is-amber', 'fa-hourglass-end'), 'cancel': ('is-red', 'fa-ban'),
        'claim': ('is-amber', 'fa-search'), 'change': ('is-teal', 'fa-refresh'),
    }

    def _wof_timeline_entries(self):
        """The certificate's story, oldest first: period changes on its order
        before delivery, then every event of the certificate."""
        self.ensure_one()
        entries = []
        logs = self.env['wof.warranty.duration.log'].search([('order_id', '=', self.order_id.id)])
        for log in logs:
            entries.append({
                'at': log.changed_at, 'id': log.id, 'kind': 'duration',
                'title': _('تغيير مدة الضمان · %s') % (log.car_part_id.name or ''),
                'note': _('من %s إلى %s') % (log.old_value or '', log.new_value or ''),
                'user': log.user_id.name,
            })
        events = dict(EVENT_TYPES)
        for event in self.event_ids:
            title = events.get(event.event_type, '')
            if event.line_id:
                title = '%s · %s' % (title, event.line_id.service_label)
            entries.append({
                'at': event.occurred_at, 'id': event.id + 10 ** 9, 'kind': event.event_type,
                'title': title, 'note': event.note or '', 'user': event.user_id.name,
            })
        return sorted(entries, key=lambda entry: (entry['at'], entry['id']))

    @api.depends('event_ids', 'order_id')
    def _compute_timeline_html(self):
        for warranty in self:
            rows = []
            for entry in warranty._wof_timeline_entries():
                tone, icon = self.TIMELINE_KINDS.get(entry['kind'], ('is-teal', 'fa-circle'))
                when = fields.Datetime.context_timestamp(warranty, entry['at']).strftime('%d/%m/%Y %H:%M')
                rows.append(Markup(
                    '<li class="wof_tl_item %s"><span class="wof_tl_dot"><i class="fa %s" aria-hidden="true"></i></span>'
                    '<div class="wof_tl_body"><b>%s</b><span>%s</span><small>%s · %s</small></div></li>'
                ) % (tone, icon, entry['title'], entry['note'], when, entry['user'] or ''))
            warranty.timeline_html = Markup('<ol class="wof_tl">%s</ol>') % Markup('').join(rows) if rows else False

    @api.model_create_multi
    def create(self, vals_list):
        if not _internal(self.env):
            raise AccessError(_('شهادة الضمان تصدر تلقائيًا عند تسليم السيارة.'))
        return super().create(vals_list)

    def write(self, vals):
        if not _internal(self.env):
            raise UserError(_('شهادة الضمان لا تُعدَّل مباشرة؛ كل تغيير يتم بإجراء ويُسجَّل في أحداثها.'))
        return super().write(vals)

    def unlink(self):
        raise UserError(_('شهادة الضمان لا تُحذف؛ تُلغى ويبقى سجلها.'))

    # -------------------------------------------------------------- printing
    def _wof_print_block_reason(self):
        """Why the certificate may not be printed now, or ''."""
        self.ensure_one()
        if self.state == 'cancelled':
            return _('شهادة الضمان %s ملغاة.') % self.name
        order = self.order_id
        profile = self.env['wof.company.profile']._wof_get_profile()
        if profile and not profile.warranty_print_block_unpaid:
            return ''
        currency = order.currency_id or order.company_id.currency_id
        if order.amount_residual <= 0 or float_is_zero(order.amount_residual, precision_rounding=currency.rounding):
            return ''
        if order._wof_is_credit_customer():
            return ''
        return _('لا يمكن طباعة شهادة الضمان: على أمر التركيب %s مبلغ متبقٍ %s. سجّل الدفعة أولًا.') % (
            order.name, formatLang(self.env, order.amount_residual, currency_obj=currency))

    def action_print_certificate(self):
        self.ensure_one()
        reason = self._wof_print_block_reason()
        if reason:
            raise ValidationError(reason)
        return self.env.ref('yousentech_wo_v4.action_report_wof_warranty').report_action(self)

    def _wof_terms(self):
        profile = self.env['wof.company.profile']._wof_get_profile()
        if not profile:
            return {'mode': 'html', 'html': False, 'image': False, 'header': False}
        return {
            'mode': profile.warranty_terms_mode, 'html': profile.warranty_terms_html,
            'image': profile.warranty_terms_image, 'header': profile.warranty_header_image,
        }

    # --------------------------------------------------------------- helpers
    def _wof_log(self, event_type, note=False, lines=None, details=False):
        Event = self.env['wof.warranty.event'].with_context(wof_warranty_token=WARRANTY_TOKEN)
        values = []
        for warranty in self:
            for line in (lines or [False]):
                values.append({
                    'warranty_id': warranty.id, 'line_id': line.id if line else False,
                    'event_type': event_type, 'note': note or False, 'details': details or False,
                    'user_id': self.env.user.id,
                })
        return Event.create(values)

    def action_view_vehicle_lines(self):
        self.ensure_one()
        return self.vehicle_id.action_view_warranty_lines()


class WofWarrantyLine(models.Model):
    _name = 'wof.warranty.line'
    _description = 'سطر ضمان'
    _order = 'date_end desc, id'
    _check_company_auto = True

    warranty_id = fields.Many2one('wof.warranty', string='الشهادة', required=True, readonly=True,
                                  ondelete='cascade', index=True)
    company_id = fields.Many2one(related='warranty_id.company_id', store=True, index=True)
    order_id = fields.Many2one(related='warranty_id.order_id', store=True, index=True, string='أمر التركيب')
    vehicle_id = fields.Many2one(related='warranty_id.vehicle_id', store=True, index=True, string='السيارة')
    partner_id = fields.Many2one(related='warranty_id.partner_id', store=True, string='العميل')
    order_line_id = fields.Many2one('wof.installation.order.line', string='خدمة الأمر', readonly=True,
                                    ondelete='set null')
    service_type_id = fields.Many2one('wof.service.type', string='النشاط', readonly=True, ondelete='restrict')
    film_category_id = fields.Many2one('wof.film.category', string='الفيلم / الخدمة', readonly=True,
                                       ondelete='restrict')
    car_part_id = fields.Many2one('wof.car.parts', string='الجزء', readonly=True, ondelete='restrict', index=True)
    area_id = fields.Many2one('wof.car.parts', string='منطقة الخدمة', readonly=True, ondelete='restrict')
    product_id = fields.Many2one('product.product', string='المادة', readonly=True, ondelete='set null')
    period = fields.Integer(string='المدة', readonly=True)
    unit = fields.Selection(WARRANTY_UNITS, string='الوحدة', readonly=True)
    period_label = fields.Char(string='مدة الضمان', compute='_compute_labels')
    service_label = fields.Char(string='الخدمة / الجزء', compute='_compute_labels')
    date_start = fields.Date(string='من', required=True, readonly=True)
    date_end = fields.Date(string='إلى', required=True, readonly=True, index=True)
    state = fields.Selection(LINE_STATES, string='الحالة', required=True, readonly=True, default='active',
                             index=True)
    replaced_by_id = fields.Many2one('wof.warranty.line', string='استُبدل بـ', readonly=True, ondelete='set null')
    replaced_ids = fields.One2many('wof.warranty.line', 'replaced_by_id', string='استبدل', readonly=True)
    days_left = fields.Integer(string='المتبقي (يوم)', compute='_compute_days_left')

    @api.depends('period', 'unit', 'service_type_id', 'car_part_id', 'area_id')
    def _compute_labels(self):
        for line in self:
            line.period_label = warranty_label(line.period, line.unit)
            part = line.car_part_id.name or ''
            if line.area_id and line.area_id != line.car_part_id:
                part = '%s (%s)' % (part, line.area_id.name)
            line.service_label = ' · '.join(filter(None, [line.service_type_id.name, part]))

    @api.depends('service_label', 'warranty_id.name')
    def _compute_display_name(self):
        for line in self:
            line.display_name = '%s · %s' % (line.warranty_id.name or '', line.service_label or '')

    @api.depends('date_end', 'state')
    def _compute_days_left(self):
        today = fields.Date.context_today(self)
        for line in self:
            line.days_left = max((line.date_end - today).days, 0) if line.state == 'active' and line.date_end else 0

    @api.model_create_multi
    def create(self, vals_list):
        if not _internal(self.env):
            raise AccessError(_('سطور الضمان تُنشأ مع الشهادة فقط.'))
        return super().create(vals_list)

    def write(self, vals):
        if not _internal(self.env):
            raise UserError(_('سطور الضمان لا تُعدَّل مباشرة.'))
        return super().write(vals)

    def unlink(self):
        raise UserError(_('سطور الضمان لا تُحذف.'))

    @api.model
    def _wof_cron_expire(self):
        """Daily: active lines past their end date become expired (logged)."""
        today = fields.Date.context_today(self)
        lines = self.search([('state', '=', 'active'), ('date_end', '<', today)])
        lines._wof_expire()
        return len(lines)

    def _wof_expire(self):
        internal = self.with_context(wof_warranty_token=WARRANTY_TOKEN)
        internal.write({'state': 'expired'})
        for warranty, lines in self.grouped('warranty_id').items():
            warranty._wof_log('expire', note=_('انتهت مدة الضمان'), lines=list(lines))


class WofWarrantyEvent(models.Model):
    _name = 'wof.warranty.event'
    _inherit = ['wof.warranty.immutable']
    _description = 'حدث ضمان'
    _order = 'occurred_at desc, id desc'

    warranty_id = fields.Many2one('wof.warranty', string='الشهادة', required=True, readonly=True,
                                  ondelete='cascade', index=True)
    line_id = fields.Many2one('wof.warranty.line', string='السطر', readonly=True, ondelete='set null')
    company_id = fields.Many2one(related='warranty_id.company_id', store=True, index=True)
    vehicle_id = fields.Many2one(related='warranty_id.vehicle_id', store=True, index=True, string='السيارة')
    event_type = fields.Selection(EVENT_TYPES, string='الحدث', required=True, readonly=True, index=True)
    note = fields.Char(string='التفاصيل', readonly=True)
    details = fields.Char(string='ملاحظة', readonly=True)
    user_id = fields.Many2one('res.users', string='المستخدم', required=True, readonly=True, ondelete='restrict')
    occurred_at = fields.Datetime(string='الوقت', required=True, readonly=True, default=fields.Datetime.now)


class WofWarrantyDurationLog(models.Model):
    """Who changed a warranty period, at film, component or order level."""
    _name = 'wof.warranty.duration.log'
    _inherit = ['wof.warranty.immutable']
    _description = 'سجل تغيير مدة الضمان'
    _order = 'changed_at desc, id desc'

    scope = fields.Selection([('film', 'الفيلم'), ('film_part', 'مكوّن في الفيلم'), ('order_line', 'أمر التركيب')],
                             string='المستوى', required=True, readonly=True)
    film_id = fields.Many2one('wof.film.category', string='الفيلم', readonly=True, ondelete='cascade', index=True)
    car_part_id = fields.Many2one('wof.car.parts', string='المكوّن', readonly=True, ondelete='set null')
    order_id = fields.Many2one('wof.installation.order', string='أمر التركيب', readonly=True, ondelete='cascade',
                               index=True)
    order_line_id = fields.Many2one('wof.installation.order.line', string='الخدمة', readonly=True,
                                    ondelete='set null')
    company_id = fields.Many2one('res.company', string='الفرع', readonly=True)
    old_value = fields.Char(string='من', readonly=True)
    new_value = fields.Char(string='إلى', readonly=True)
    user_id = fields.Many2one('res.users', string='المستخدم', required=True, readonly=True,
                              default=lambda self: self.env.user, ondelete='restrict')
    changed_at = fields.Datetime(string='الوقت', required=True, readonly=True, default=fields.Datetime.now)

    @api.model
    def _wof_add(self, values):
        return self.with_context(wof_warranty_token=WARRANTY_TOKEN).create(dict(values, user_id=self.env.user.id))


class WofWarrantySettingLog(models.Model):
    _name = 'wof.warranty.setting.log'
    _inherit = ['wof.warranty.immutable']
    _description = 'سجل تغييرات إعدادات الضمان'
    _order = 'changed_at desc, id desc'

    setting = fields.Char(string='الإعداد', required=True, readonly=True)
    old_value = fields.Char(string='من', readonly=True)
    new_value = fields.Char(string='إلى', readonly=True)
    user_id = fields.Many2one('res.users', string='المستخدم', required=True, readonly=True, ondelete='restrict')
    changed_at = fields.Datetime(string='الوقت', required=True, readonly=True, default=fields.Datetime.now)


# ====================================================================== order
class WofOrderLineWarranty(models.Model):
    _inherit = 'wof.installation.order.line'

    warranty_custom = fields.Boolean(string='مدة خاصة لهذا الأمر', copy=False)
    warranty_custom_period = fields.Integer(string='المدة', copy=False)
    warranty_custom_unit = fields.Selection(WARRANTY_UNITS, string='الوحدة', copy=False)
    warranty_period = fields.Integer(string='مدة الضمان', compute='_compute_warranty')
    warranty_unit = fields.Selection(WARRANTY_UNITS, string='وحدة الضمان', compute='_compute_warranty')
    warranty_label = fields.Char(string='مدة الضمان', compute='_compute_warranty')
    warranty_source = fields.Selection([('film', 'من الفيلم'), ('part', 'من المكوّن'), ('order', 'خاصة بالأمر')],
                                       string='مصدر المدة', compute='_compute_warranty')
    warranty_default_label = fields.Char(string='المدة الافتراضية', compute='_compute_warranty')
    warranty_can_edit = fields.Boolean(compute='_compute_warranty')

    @api.depends('film_category_id', 'car_part_id', 'warranty_custom', 'warranty_custom_period',
                 'warranty_custom_unit', 'order_id.state')
    @api.depends_context('uid')
    def _compute_warranty(self):
        supervisor = self.env.user.has_group(GROUP_SUPERVISOR)
        for line in self:
            period, unit, source = (0, 'year', 'film')
            if line.film_category_id:
                period, unit, source = line.film_category_id._wof_part_warranty(line.car_part_id)
            line.warranty_default_label = warranty_label(period, unit)
            if line.warranty_custom:
                period, unit, source = line.warranty_custom_period, line.warranty_custom_unit or 'year', 'order'
            line.warranty_period = period
            line.warranty_unit = unit
            line.warranty_source = source
            line.warranty_label = warranty_label(period, unit)
            line.warranty_can_edit = supervisor and line.order_id.state not in ('delivered', 'cancelled')

    @api.onchange('warranty_custom')
    def _onchange_warranty_custom(self):
        for line in self:
            if line.warranty_custom and not line.warranty_custom_unit:
                period, unit, _source = line.film_category_id._wof_part_warranty(line.car_part_id) \
                    if line.film_category_id else (0, 'year', 'film')
                line.warranty_custom_period = period
                line.warranty_custom_unit = unit

    def write(self, vals):
        keys = WARRANTY_DURATION_KEYS & set(vals)
        if not keys:
            return super().write(vals)
        if not self.env.user.has_group(GROUP_SUPERVISOR):
            raise AccessError(_('تغيير مدة الضمان في أمر التركيب متاح لمشرف الضمان فقط.'))
        vals = dict(vals)
        if vals.get('warranty_custom') is False:
            vals.update({'warranty_custom_period': 0, 'warranty_custom_unit': False})
        if 'warranty_custom_period' in vals and (vals['warranty_custom_period'] or 0) < 0:
            raise ValidationError(_('مدة الضمان لا يمكن أن تكون سالبة.'))
        before = {}
        for line in self:
            if line.order_id.state in ('delivered', 'cancelled'):
                raise ValidationError(_('لا تتغير مدة الضمان بعد تسليم السيارة؛ صدرت الشهادة بمدتها.'))
            before[line.id] = line.warranty_label
        result = super().write(vals)
        Log = self.env['wof.warranty.duration.log']
        for line in self:
            if before[line.id] != line.warranty_label:
                Log._wof_add({
                    'scope': 'order_line', 'film_id': line.film_category_id.id, 'car_part_id': line.car_part_id.id,
                    'order_id': line.order_id.id, 'order_line_id': line.id, 'company_id': line.company_id.id,
                    'old_value': before[line.id],
                    'new_value': line.warranty_label + ('' if line.warranty_custom else _(' (الافتراضية)')),
                })
        return result


class WofOrderWarranty(models.Model):
    _inherit = 'wof.installation.order'

    warranty_id = fields.Many2one('wof.warranty', string='شهادة الضمان', readonly=True, copy=False,
                                  ondelete='restrict')
    warranty_line_count = fields.Integer(string='خدمات عليها ضمان', compute='_compute_warranty_info')
    warranty_print_block = fields.Char(string='منع طباعة الضمان', compute='_compute_warranty_info')
    warranty_duration_log_ids = fields.One2many('wof.warranty.duration.log', 'order_id',
                                                string='تغييرات مدة الضمان', readonly=True)

    @api.depends('line_ids.film_category_id', 'line_ids.car_part_id', 'line_ids.warranty_custom',
                 'line_ids.warranty_custom_period', 'warranty_id', 'state')
    def _compute_warranty_info(self):
        for order in self:
            order.warranty_line_count = len(order.line_ids.filtered(lambda line: line.warranty_period > 0))
            order.warranty_print_block = order.warranty_id._wof_print_block_reason() if order.warranty_id else False

    def write(self, vals):
        if 'warranty_id' in vals and self.env.context.get('wof_warranty_token') is not WARRANTY_TOKEN:
            raise ValidationError(_('شهادة الضمان تُربط بالأمر تلقائيًا عند التسليم.'))
        commands = vals.get('line_ids')
        if commands and all(
            isinstance(command, (list, tuple)) and (
                command[0] == 4 or (command[0] == 1 and command[2] and set(command[2]) <= WARRANTY_DURATION_KEYS))
            for command in commands
        ):
            # Warranty periods edited from the warranty tab: each line checks its own rules.
            vals = dict(vals)
            vals.pop('line_ids')
            for command in commands:
                if command[0] == 1:
                    line = self.line_ids.filtered(lambda rec: rec.id == command[1])
                    if not line:
                        raise ValidationError(_('الخدمة ليست من هذا الأمر.'))
                    line.write(command[2])
            if not vals:
                return True
        return super().write(vals)

    def action_deliver(self):
        result = super().action_deliver()
        for order in self.filtered(lambda rec: rec.state == 'delivered' and not rec.warranty_id):
            order._wof_issue_warranty()
        return result

    def action_cancel(self):
        delivered = self.filtered(lambda rec: rec.state == 'delivered')
        result = super().action_cancel()
        for order in delivered.filtered(lambda rec: rec.state == 'cancelled' and rec.warranty_id):
            order.warranty_id._wof_cancel(_('إلغاء أمر التركيب %s: %s') % (order.name, order.cancellation_reason or ''))
        return result

    def _wof_warranty_line_values(self, start):
        """One value dict per warranted service (one per part for a service area)."""
        self.ensure_one()
        values = []
        for line in self.line_ids:
            period, unit = line.warranty_period, line.warranty_unit
            if period <= 0 or not line.film_category_id:
                continue
            common = {
                'order_line_id': line.id, 'service_type_id': line.service_type_id.id,
                'film_category_id': line.film_category_id.id, 'period': period, 'unit': unit,
                'date_start': start, 'date_end': warranty_end(start, period, unit),
            }
            if line.part_line_ids:
                for part in line.part_line_ids:
                    values.append(dict(common, car_part_id=part.part_id.id, area_id=line.car_part_id.id,
                                       product_id=part.product_id.id or line.film_product_id.id or False))
            else:
                values.append(dict(common, car_part_id=line.car_part_id.id,
                                   product_id=line.film_product_id.id or False))
        return values

    def _wof_issue_warranty(self):
        self.ensure_one()
        start = fields.Date.context_today(self, self.delivered_at) if self.delivered_at \
            else fields.Date.context_today(self)
        values = self._wof_warranty_line_values(start)
        internal = self.with_context(wof_warranty_token=WARRANTY_TOKEN)
        if not values:
            internal._transition_write({'warranty_status': 'not_applicable'})
            return False
        Warranty = self.env['wof.warranty'].with_context(wof_warranty_token=WARRANTY_TOKEN)
        name = self.env['ir.sequence'].with_company(self.company_id).next_by_code('wof.warranty') or self.name
        warranty = Warranty.create({
            'name': name, 'company_id': self.company_id.id, 'order_id': self.id,
            'partner_id': self.partner_id.id, 'vehicle_id': self.vehicle_id.id or False,
            'vehicle_plate': self.vehicle_plate or False, 'issue_date': start,
            'line_ids': [(0, 0, vals) for vals in values],
        })
        warranty._wof_log('issue', note=_('صدرت الشهادة عند تسليم أمر التركيب %s (%s سطر)') % (
            self.name, len(warranty.line_ids)))
        warranty.line_ids._wof_replace_older()
        internal._transition_write({'warranty_id': warranty.id, 'warranty_status': 'issued',
                                    'warranty_reference': warranty.name})
        return warranty

    def action_open_warranty(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window', 'name': _('شهادة الضمان'), 'res_model': 'wof.warranty',
            'view_mode': 'form', 'res_id': self.warranty_id.id,
        }

    def action_print_warranty(self):
        self.ensure_one()
        if not self.warranty_id:
            raise ValidationError(_('تصدر شهادة الضمان عند تسليم السيارة.'))
        return self.warranty_id.action_print_certificate()


class WofWarrantyLineReplace(models.Model):
    _inherit = 'wof.warranty.line'

    def _wof_replace_older(self):
        """Older active lines of the same car, part and activity are replaced by these."""
        for line in self:
            if not line.warranty_id.vehicle_id:
                continue
            older = self.search([
                ('vehicle_id', '=', line.warranty_id.vehicle_id.id), ('car_part_id', '=', line.car_part_id.id),
                ('service_type_id', '=', line.service_type_id.id), ('state', '=', 'active'),
                ('warranty_id', '!=', line.warranty_id.id),
            ])
            if not older:
                continue
            older.with_context(wof_warranty_token=WARRANTY_TOKEN).write(
                {'state': 'replaced', 'replaced_by_id': line.id})
            for warranty, lines in older.grouped('warranty_id').items():
                warranty._wof_log('replace', lines=list(lines), note=_('استُبدل بـ %s (أمر %s)') % (
                    line.warranty_id.name, line.order_id.name))


class WofWarrantyCancel(models.Model):
    _inherit = 'wof.warranty'

    def _wof_cancel(self, reason):
        """Cancel the certificate and give back the lines it replaced."""
        today = fields.Date.context_today(self)
        for warranty in self.filtered(lambda rec: rec.state != 'cancelled'):
            internal = warranty.with_context(wof_warranty_token=WARRANTY_TOKEN)
            lines = warranty.line_ids
            restored = lines.replaced_ids.filtered(lambda line: line.state == 'replaced')
            internal.write({'state': 'cancelled', 'cancel_reason': reason})
            lines.with_context(wof_warranty_token=WARRANTY_TOKEN).write({'state': 'cancelled'})
            warranty._wof_log('cancel', note=reason)
            for line in restored:
                state = 'active' if line.date_end >= today else 'expired'
                line.with_context(wof_warranty_token=WARRANTY_TOKEN).write(
                    {'state': state, 'replaced_by_id': False})
                line.warranty_id._wof_log('restore', lines=[line], note=_('عاد %s بعد إلغاء %s') % (
                    dict(LINE_STATES)[state], warranty.name))


class WofVehicleWarranty(models.Model):
    _inherit = 'wof.vehicle'

    warranty_line_ids = fields.One2many('wof.warranty.line', 'vehicle_id', string='سطور الضمان', readonly=True)
    warranty_active_count = fields.Integer(string='ضمانات سارية', compute='_compute_warranty_count')

    def _compute_warranty_count(self):
        data = self.env['wof.warranty.line']._read_group(
            [('vehicle_id', 'in', self.ids), ('state', '=', 'active')], ['vehicle_id'], ['__count'])
        counts = {vehicle.id: count for vehicle, count in data}
        for vehicle in self:
            vehicle.warranty_active_count = counts.get(vehicle.id, 0)

    def action_view_warranty_lines(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window', 'name': _('ضمانات السيارة %s') % (self.plate or self.name),
            'res_model': 'wof.warranty.line', 'view_mode': 'tree,form',
            'domain': [('vehicle_id', '=', self.id)],
            'context': {'search_default_group_state': 1},
        }


class WofWarrantyReport(models.AbstractModel):
    """The print rule holds for every way of printing, not only the button."""
    _name = 'report.yousentech_wo_v4.report_wof_warranty'
    _description = 'طباعة شهادة الضمان'

    @api.model
    def _get_report_values(self, docids, data=None):
        docs = self.env['wof.warranty'].browse(docids)
        for warranty in docs:
            reason = warranty._wof_print_block_reason()
            if reason:
                raise ValidationError(reason)
        return {'doc_ids': docs.ids, 'doc_model': 'wof.warranty', 'docs': docs}
