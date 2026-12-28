# -*- coding: utf-8 -*-
"""Warranty setup: the «الضمان» step of the setup screen (policy, warranty-order
commission, print rule, terms and print header, with a change log) and the
warranty period of each film component (film editor)."""

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

from ..models.warranty_common import WARRANTY_TOKEN, WARRANTY_UNITS, warranty_label
from .setup_flow import FLOW_SCALARS

FLOW_SCALARS.update({
    'warranty_redo_policy': ('continue', 'restart'),
    'warranty_order_commission': ('none', 'redo_tech', 'deduct_original'),
    'warranty_print_block_unpaid': 'bool',
    'warranty_allow_other_film': 'bool',
})
LOGGED_SETTINGS = ('warranty_redo_policy', 'warranty_order_commission', 'warranty_print_block_unpaid',
                   'warranty_allow_other_film',
                   'warranty_terms_mode', 'warranty_terms_html', 'warranty_terms_image', 'warranty_header_image')


class WofProfileWarranty(models.Model):
    _inherit = 'wof.company.profile'

    warranty_redo_policy = fields.Selection(
        [('continue', 'يكمل الباقي'), ('restart', 'يبدأ من جديد')],
        string='مدة الضمان بعد إعادة التركيب', default='continue', required=True,
        help='يكمل الباقي: الجزء يحافظ على تاريخ نهاية ضمانه. يبدأ من جديد: مدة كاملة من تسليم أمر الضمان.')
    warranty_order_commission = fields.Selection(
        [('none', 'بدون عمولة'), ('redo_tech', 'للفني المعيد'), ('deduct_original', 'خصم من الفني الأصلي')],
        string='عمولة أمر الضمان', default='none', required=True)
    warranty_print_block_unpaid = fields.Boolean(
        string='منع طباعة الشهادة مع وجود متبقي', default=True,
        help='عملاء الآجل مستثنون دائمًا.')
    warranty_allow_other_film = fields.Boolean(
        string='السماح بفيلم بديل آخر في التغيير على الضمان', default=False,
        help='موقوف: يُعاد التركيب بنفس الفيلم فقط. مفعّل: يُسمح بأي فيلم من نفس النشاط، مجانًا أيضًا.')
    warranty_terms_mode = fields.Selection(
        [('html', 'نص منسق'), ('image', 'صورة')], string='شروط الضمان', default='html', required=True)
    warranty_terms_html = fields.Html(string='نص شروط الضمان', sanitize=True)
    warranty_terms_image = fields.Image(string='صورة شروط الضمان', max_width=2480, max_height=3508)
    warranty_header_image = fields.Image(string='صورة ترويسة مطبوعات الضمان', max_width=2480, max_height=800)

    def _wof_setting_text(self, name):
        self.ensure_one()
        field = self._fields[name]
        value = self[name]
        if field.type == 'selection':
            return dict(field._description_selection(self.env)).get(value, '')
        if field.type == 'boolean':
            return _('مفعّل') if value else _('موقوف')
        if field.type in ('binary', 'image'):
            return _('مرفوعة') if value else _('لا يوجد')
        return _('نص') if value else _('فارغ')

    def write(self, vals):
        watched = [name for name in LOGGED_SETTINGS if name in vals]
        if watched:
            self._ensure_can_configure()
        before = {(rec.id, name): rec._wof_setting_text(name) for rec in self for name in watched}
        old_html = {rec.id: rec.warranty_terms_html for rec in self} if 'warranty_terms_html' in vals else {}
        result = super().write(vals)
        Log = self.env['wof.warranty.setting.log'].with_context(wof_warranty_token=WARRANTY_TOKEN)
        rows = []
        for rec in self:
            for name in watched:
                old, new = before[(rec.id, name)], rec._wof_setting_text(name)
                changed = old != new
                if name == 'warranty_terms_html':
                    changed = (old_html[rec.id] or '') != (rec.warranty_terms_html or '')
                    old, new = old, _('عُدِّل النص') if rec.warranty_terms_html else new
                elif name in ('warranty_terms_image', 'warranty_header_image') and vals.get(name):
                    changed, new = True, _('صورة جديدة')
                if changed:
                    rows.append({'setting': rec._fields[name].string, 'old_value': old, 'new_value': new,
                                 'user_id': self.env.user.id})
        if rows:
            Log.create(rows)
        return result

    def _wof_flow_snapshot(self):
        data = super()._wof_flow_snapshot()
        data['warranty'] = {
            'redo': self.warranty_redo_policy,
            'commission': self.warranty_order_commission,
            'print_block': self.warranty_print_block_unpaid,
            'other_film': self.warranty_allow_other_film,
            'terms_mode': self.warranty_terms_mode,
            'has_terms': bool(self.warranty_terms_image if self.warranty_terms_mode == 'image'
                              else self.warranty_terms_html),
            'has_header': bool(self.warranty_header_image),
            'log_count': self.env['wof.warranty.setting.log'].search_count([]),
        }
        return data

    def action_wof_warranty_terms(self):
        self.ensure_one()
        self._ensure_can_configure()
        return {
            'type': 'ir.actions.act_window', 'name': _('شروط الضمان وترويسة المطبوعات'),
            'res_model': 'wof.company.profile', 'res_id': self.id, 'view_mode': 'form', 'target': 'new',
            'views': [(self.env.ref('yousentech_wo_v4.view_wof_warranty_terms_form').id, 'form')],
        }

    def action_wof_warranty_setting_log(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window', 'name': _('سجل تغييرات إعدادات الضمان'),
            'res_model': 'wof.warranty.setting.log', 'view_mode': 'tree', 'target': 'new',
        }


class WofFilmWarranty(models.Model):
    _inherit = 'wof.film.category'

    def write(self, vals):
        watch = {'warranty_period', 'warranty_unit'} & set(vals)
        before = {film.id: film._wof_warranty_label() for film in self} if watch else {}
        result = super().write(vals)
        if watch:
            Log = self.env['wof.warranty.duration.log']
            for film in self:
                after = film._wof_warranty_label()
                if before[film.id] != after:
                    Log._wof_add({'scope': 'film', 'film_id': film.id,
                                  'old_value': before[film.id], 'new_value': after})
        return result

    def _wof_warranty_label(self):
        self.ensure_one()
        return warranty_label(self.warranty_period, self.warranty_unit)

    def _wof_part_warranty(self, part):
        """(period, unit, source) of ``part`` on this film: the component's own or the film's."""
        self.ensure_one()
        line = self.film_part_line_ids.filtered(lambda rec: rec.car_part_id == part)[:1]
        if line and line.warranty_custom:
            return line.warranty_period, line.warranty_unit, 'part'
        return self.warranty_period, self.warranty_unit, 'film'

    # Film editor: a component's own period (shield button on its row).
    def wof_film_apply(self, op, payload=None):
        if op == 'comp_warranty':
            self.ensure_one()
            self._wof_flow_can_read()
            self._wof_matrix_check_access()
            self._wof_op_comp_warranty(payload or {})
            return self.wof_film_load()
        return super().wof_film_apply(op, payload)

    def action_wof_warranty_duration_log(self):
        self.ensure_one()
        action = self.env['ir.actions.act_window']._for_xml_id('yousentech_wo_v4.action_wof_warranty_duration_log')
        action.update({'domain': [('film_id', '=', self.id)], 'name': _('سجل تغيير مدد الضمان · %s') % self.name,
                       'context': {'search_default_group_scope': 1}})
        return action

    def _wof_op_comp_warranty(self, payload):
        line = self.film_part_line_ids.filtered(lambda rec: rec.id == payload.get('line_id'))
        if not line:
            raise ValidationError(_('تعذر العثور على المكوّن في هذا الفيلم.'))
        if not payload.get('custom'):
            line.write({'warranty_custom': False})
            return
        try:
            period = int(payload.get('period') or 0)
        except (TypeError, ValueError):
            raise ValidationError(_('مدة الضمان يجب أن تكون رقمًا.'))
        unit = payload.get('unit') or 'year'
        if period < 0:
            raise ValidationError(_('مدة الضمان لا يمكن أن تكون سالبة.'))
        if unit not in dict(WARRANTY_UNITS):
            raise ValidationError(_('وحدة الضمان غير صحيحة.'))
        line.write({'warranty_custom': True, 'warranty_period': period, 'warranty_unit': unit})

    def wof_film_load(self):
        data = super().wof_film_load()
        lines = {line.id: line for line in self.film_part_line_ids}
        for component in data.get('components', []):
            line = lines.get(component.get('line_id'))
            if line:
                component['warranty'] = {
                    'custom': line.warranty_custom, 'period': line.warranty_period, 'unit': line.warranty_unit,
                    'label': line._wof_effective_warranty_label(),
                }
        data.setdefault('film', {})['warranty_label'] = self._wof_warranty_label()
        return data


class WofFilmPartWarranty(models.Model):
    _inherit = 'wof.film.parts.lines'

    warranty_custom = fields.Boolean(string='مدة ضمان خاصة بالمكوّن')
    warranty_period = fields.Integer(string='مدة ضمان المكوّن', default=1)
    warranty_unit = fields.Selection(WARRANTY_UNITS, string='وحدة ضمان المكوّن', default='year', required=True)

    _sql_constraints = [
        ('film_part_warranty_nonnegative', 'check(warranty_period >= 0)', 'مدة الضمان لا يمكن أن تكون سالبة.'),
    ]

    def _wof_effective_warranty_label(self):
        self.ensure_one()
        if self.warranty_custom:
            return warranty_label(self.warranty_period, self.warranty_unit)
        return self.header_id._wof_warranty_label()

    def write(self, vals):
        watch = {'warranty_custom', 'warranty_period', 'warranty_unit'} & set(vals)
        before = {line.id: line._wof_effective_warranty_label() for line in self} if watch else {}
        result = super().write(vals)
        if watch:
            Log = self.env['wof.warranty.duration.log']
            for line in self:
                after = line._wof_effective_warranty_label()
                if before[line.id] != after:
                    Log._wof_add({
                        'scope': 'film_part', 'film_id': line.header_id.id, 'car_part_id': line.car_part_id.id,
                        'old_value': before[line.id], 'new_value': after + ('' if line.warranty_custom else _(' (من الفيلم)')),
                    })
        return result
