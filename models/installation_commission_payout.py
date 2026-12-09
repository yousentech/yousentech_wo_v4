# -*- coding: utf-8 -*-
"""Payout of technician commissions.

A payout belongs to one branch (an Odoo journal entry is on one company).
It takes every *approved* entry up to its date (commissions, credit-note
reversals and adjustments), for all the technicians of the branch or for one
of them, and pays each technician his net:

* a technician whose net is zero or negative is left out; his balance is
  deducted from a later payout;
* confirming marks the entries *paid* and linked to the payout and, when the
  setup asks for it, posts a journal entry: commission expense against the
  cash/bank journal, or against each technician's salary account;
* cancelling (with a reason) gives the entries back as approved and reverses
  the journal entry. Nothing is deleted.

Confirming and cancelling need the «تأكيد صرف العمولات» right.
"""

from datetime import datetime, time, timedelta

import pytz

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tools import float_compare, float_is_zero

PAYOUT_GROUP = 'yousentech_wo_v4.group_wo_commission_payout'


class WofTechnicianCommissionPayoutLink(models.Model):
    _inherit = 'wof.technician.commission'

    payout_id = fields.Many2one('wof.commission.payout', string='صرف العمولة', readonly=True, index=True,
                                ondelete='restrict', copy=False)


class WofCommissionPayout(models.Model):
    _name = 'wof.commission.payout'
    _description = 'صرف عمولات الفنيين'
    _inherit = ['mail.thread']
    _order = 'id desc'

    name = fields.Char(string='الرقم', readonly=True, copy=False, default='/')
    company_id = fields.Many2one('res.company', string='الفرع', required=True, index=True,
                                 default=lambda self: self.env.company)
    currency_id = fields.Many2one(related='company_id.currency_id', string='العملة')
    date = fields.Date(string='تاريخ الصرف', required=True, default=fields.Date.context_today, tracking=True)
    date_to = fields.Date(string='العمولات المعتمدة حتى', required=True, default=fields.Date.context_today,
                          tracking=True)
    employee_id = fields.Many2one('hr.employee', string='الفني', tracking=True,
                                  help='اتركه فارغًا لصرف عمولات كل فنيي الفرع، أو اختر فنيًا لصرف عمولاته وحده.')
    method = fields.Selection([('cash', 'نقدًا / تحويل'), ('salary', 'مع الراتب')], string='طريقة الصرف',
                              required=True, default='cash', tracking=True)
    journal_id = fields.Many2one('account.journal', string='الدفتر', compute='_compute_journal', store=True,
                                 readonly=False, tracking=True,
                                 domain="[('company_id', '=', company_id), ('type', 'in', journal_types)]")
    journal_types = fields.Json(compute='_compute_journal_types')
    with_entry = fields.Boolean(string='بقيد محاسبي', compute='_compute_with_entry')
    reference = fields.Char(string='المرجع', tracking=True, help='رقم الحوالة أو السند أو مسير الرواتب.')
    state = fields.Selection([('draft', 'مسودة'), ('confirmed', 'مؤكد'), ('cancelled', 'ملغى')],
                             string='الحالة', required=True, default='draft', readonly=True, tracking=True, index=True)
    line_ids = fields.One2many('wof.commission.payout.line', 'payout_id', string='الفنيون', readonly=True)
    entry_ids = fields.One2many('wof.technician.commission', 'payout_id', string='العمولات المصروفة', readonly=True)
    amount_total = fields.Monetary(string='إجمالي الصرف', compute='_compute_amount_total', store=True)
    move_id = fields.Many2one('account.move', string='القيد المحاسبي', readonly=True, copy=False)
    reverse_move_id = fields.Many2one('account.move', string='قيد الإلغاء', readonly=True, copy=False)
    confirmed_at = fields.Datetime(string='تاريخ التأكيد', readonly=True, copy=False)
    confirmed_by_id = fields.Many2one('res.users', string='أكده', readonly=True, copy=False)
    cancel_reason = fields.Text(string='سبب الإلغاء', readonly=True, copy=False)
    skipped_note = fields.Text(string='فنيون لم يدخلوا الصرف', readonly=True, copy=False)

    @api.depends('method')
    def _compute_journal_types(self):
        for payout in self:
            payout.journal_types = ['cash', 'bank'] if payout.method == 'cash' else ['general']

    @api.depends('method', 'company_id')
    def _compute_journal(self):
        for payout in self:
            if payout.state != 'draft':
                continue
            profile = self.env['wof.company.profile']._wof_get_profile().with_company(payout.company_id)
            journal = profile.commission_cash_journal_id if payout.method == 'cash' \
                else profile.commission_salary_journal_id
            payout.journal_id = journal if journal.company_id == payout.company_id else False

    def _compute_with_entry(self):
        profile = self.env['wof.company.profile']._wof_get_profile()
        for payout in self:
            payout.with_entry = bool(profile) and profile.commission_payout_entry == 'entry'

    @api.depends('line_ids.amount')
    def _compute_amount_total(self):
        for payout in self:
            payout.amount_total = sum(payout.line_ids.mapped('amount'))

    # ------------------------------------------------------------ guards
    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('name', '/') == '/':
                vals['name'] = self.env['ir.sequence'].next_by_code('wof.commission.payout') or '/'
        payouts = super().create(vals_list)
        payouts._wof_load()
        return payouts

    def write(self, vals):
        locked = {'company_id', 'date', 'date_to', 'employee_id', 'method', 'journal_id'}
        if locked & set(vals) and any(payout.state != 'draft' for payout in self):
            raise UserError(_('لا يُعدَّل صرف مؤكد أو ملغى. ألغِه وأنشئ صرفًا جديدًا.'))
        result = super().write(vals)
        if {'company_id', 'date_to', 'employee_id'} & set(vals):
            self.filtered(lambda payout: payout.state == 'draft')._wof_load()
        return result

    def unlink(self):
        if any(payout.state != 'draft' for payout in self):
            raise UserError(_('لا يُحذف صرف مؤكد أو ملغى؛ يبقى في السجل.'))
        return super().unlink()

    @api.model
    def _wof_check_right(self):
        if not self.env.user.has_group(PAYOUT_GROUP):
            raise AccessError(_('تأكيد صرف العمولات وإلغاؤه يحتاج صلاحية «تأكيد صرف العمولات».'))

    # ------------------------------------------------------------ loading
    def _wof_until(self):
        """End of ``date_to`` in the user's time zone, as a UTC datetime."""
        self.ensure_one()
        tz = pytz.timezone(self.env.user.tz or 'Asia/Riyadh')
        local = tz.localize(datetime.combine(self.date_to + timedelta(days=1), time.min))
        return local.astimezone(pytz.utc).replace(tzinfo=None)

    def _wof_candidates(self):
        """Approved entries of the branch up to the date, not taken by another payout."""
        self.ensure_one()
        ledger = self.env['wof.commission.engine']._wof_ledger()
        domain = [('company_id', '=', self.company_id.id), ('state', '=', 'approved'),
                  ('approved_at', '<', self._wof_until())]
        if self.employee_id:
            domain.append(('employee_id', '=', self.employee_id.id))
        entries = ledger.search(domain)
        taken = self.env['wof.commission.payout.line']._wof_taken_entries(self)
        return entries - taken

    def _wof_plan(self):
        """([line values], skipped note): one line per technician with a positive net."""
        self.ensure_one()
        currency = self.currency_id or self.company_id.currency_id
        by_employee = {}
        for entry in self._wof_candidates():
            by_employee.setdefault(entry.employee_id, []).append(entry.id)
        values, skipped = [], []
        ledger = self.env['wof.commission.engine']._wof_ledger()
        for employee, ids in sorted(by_employee.items(), key=lambda item: item[0].name or ''):
            net = currency.round(sum(ledger.browse(ids).mapped('amount')))
            if float_compare(net, 0.0, precision_rounding=currency.rounding) > 0:
                values.append({'employee_id': employee.id, 'entry_ids': [(6, 0, ids)]})
            else:
                skipped.append('%s: %.2f' % (employee.name, net))
        note = _('رصيد غير موجب يُرحَّل للصرف القادم — %s') % ' · '.join(skipped) if skipped else False
        return values, note

    def _wof_load(self):
        """Fill the technicians; the others carry their balance forward."""
        Line = self.env['wof.commission.payout.line']
        for payout in self:
            if payout.state != 'draft':
                continue
            payout.line_ids.unlink()
            values, note = payout._wof_plan()
            Line.create([dict(vals, payout_id=payout.id) for vals in values])
            payout.skipped_note = note

    @api.onchange('company_id', 'date_to', 'employee_id')
    def _onchange_wof_preview(self):
        """Show the technicians while the draft is edited (saved again on create/write)."""
        if self.state != 'draft' or not self.date_to or not self.company_id:
            return
        values, note = self._wof_plan()
        self.line_ids = [(5, 0, 0)] + [(0, 0, vals) for vals in values]
        self.skipped_note = note

    def action_load(self):
        for payout in self:
            if payout.state != 'draft':
                raise UserError(_('التحميل متاح للمسودة فقط.'))
        self._wof_load()
        return True

    # ------------------------------------------------------------ confirm
    def action_confirm(self):
        self._wof_check_right()
        ledger = self.env['wof.commission.engine']._wof_ledger()
        for payout in self:
            if payout.state != 'draft':
                raise UserError(_('الصرف %s ليس مسودة.') % payout.name)
            if not payout.line_ids:
                raise ValidationError(_('لا توجد عمولات معتمدة للصرف حتى %s.') % payout.date_to)
            entries = ledger.browse(payout.line_ids.entry_ids.ids)
            changed = entries.filtered(lambda entry: entry.state != 'approved' or entry.payout_id)
            if changed:
                raise ValidationError(_(
                    'تغيرت بعض العمولات منذ تحميل الصرف (%s). اضغط «تحميل العمولات» ثم أكّد.'
                ) % ', '.join(changed.mapped('name')))
            for line in payout.line_ids:
                if float_compare(line.amount, 0.0, precision_rounding=payout.currency_id.rounding) <= 0:
                    raise ValidationError(_('صافي %s ليس موجبًا. اضغط «تحميل العمولات».') % line.employee_id.name)
            move = payout._wof_post_move() if payout.with_entry else False
            entries.write({'state': 'paid', 'payout_id': payout.id})
            entries._wof_log(_('صُرفت في %s.') % payout.name)
            payout.write({'state': 'confirmed', 'move_id': move.id if move else False,
                          'confirmed_at': fields.Datetime.now(), 'confirmed_by_id': self.env.uid})
            payout.message_post(body=_('أُكد صرف %(amount).2f لـ %(count)s فني.') % {
                'amount': payout.amount_total, 'count': len(payout.line_ids)})
        return True

    def _wof_post_move(self):
        """Commission expense against the cash journal, or against each technician's salary account."""
        self.ensure_one()
        engine = self.env['wof.commission.engine']._wof_ledger().env
        company = self.company_id
        profile = engine['wof.company.profile']._wof_get_profile().with_company(company)
        expense = profile.commission_expense_account_id
        if not expense or expense.company_id != company:
            raise ValidationError(_('حدد «حساب مصروف عمولات الفنيين» لفرع %s في تهيئة النظام.') % company.name)
        if not self.journal_id:
            raise ValidationError(_('اختر الدفتر في الصرف.'))
        label = _('عمولات الفنيين %s') % self.name
        lines = [(0, 0, {'account_id': expense.id, 'name': label, 'debit': self.amount_total, 'credit': 0.0})]
        if self.method == 'cash':
            account = self.journal_id.default_account_id
            if not account:
                raise ValidationError(_('الدفتر «%s» ليس له حساب افتراضي.') % self.journal_id.name)
            lines.append((0, 0, {'account_id': account.id, 'name': label, 'debit': 0.0, 'credit': self.amount_total}))
        else:
            missing = self.line_ids.filtered(
                lambda line: not line.employee_id.wof_salary_account_id
                or line.employee_id.wof_salary_account_id.company_id != company)
            if missing:
                raise ValidationError(_(
                    'حدد «حساب راتب الموظف» في بطاقة الموظف (تبويب نظام الأفلام) لـ: %s'
                ) % '، '.join(missing.mapped('employee_id.name')))
            for line in self.line_ids:
                employee = line.employee_id
                lines.append((0, 0, {
                    'account_id': employee.wof_salary_account_id.id,
                    'partner_id': employee.work_contact_id.id or False,
                    'name': '%s — %s' % (label, employee.name), 'debit': 0.0, 'credit': line.amount,
                }))
        move = engine['account.move'].with_company(company).create({
            'move_type': 'entry', 'journal_id': self.journal_id.id, 'date': self.date, 'company_id': company.id,
            'ref': ' — '.join(part for part in (self.name, self.reference) if part), 'line_ids': lines,
        })
        move.action_post()
        return move

    # ------------------------------------------------------------ cancel
    def _wof_cancel(self, reason):
        self._wof_check_right()
        reason = (reason or '').strip()
        if not reason:
            raise ValidationError(_('اكتب سبب إلغاء الصرف.'))
        ledger = self.env['wof.commission.engine']._wof_ledger()
        for payout in self:
            if payout.state == 'cancelled':
                continue
            reverse = False
            if payout.state == 'confirmed':
                entries = ledger.browse(payout.entry_ids.ids)
                entries.write({'state': 'approved', 'payout_id': False})
                entries._wof_log(_('أُلغي صرفها في %s: %s') % (payout.name, reason))
                if payout.move_id and payout.move_id.state == 'posted':
                    move = ledger.env['account.move'].browse(payout.move_id.id)
                    reverse = move._reverse_moves([{'ref': _('إلغاء %s: %s') % (payout.name, reason),
                                                    'date': fields.Date.context_today(self)}])
                    reverse.action_post()
            payout.write({'state': 'cancelled', 'cancel_reason': reason,
                          'reverse_move_id': reverse.id if reverse else False})
            payout.message_post(body=_('أُلغي الصرف: %s') % reason)
        return True

    def action_open_cancel(self):
        self.ensure_one()
        self._wof_check_right()
        return {
            'type': 'ir.actions.act_window', 'name': _('إلغاء صرف العمولات'),
            'res_model': 'wof.commission.payout.cancel.wizard', 'view_mode': 'form', 'target': 'new',
            'context': {'default_payout_id': self.id},
        }

    def action_view_entries(self):
        self.ensure_one()
        action = self.env['ir.actions.act_window']._for_xml_id('yousentech_wo_v4.action_wof_commissions')
        ids = self.entry_ids.ids if self.state == 'confirmed' else self.line_ids.entry_ids.ids
        action.update({'domain': [('id', 'in', ids)], 'context': {'search_default_by_employee': 1},
                       'name': _('عمولات %s') % self.name})
        return action

    def action_print(self):
        return self.env.ref('yousentech_wo_v4.action_report_commission_payout').report_action(self)


class WofCommissionPayoutLine(models.Model):
    _name = 'wof.commission.payout.line'
    _description = 'فني في صرف العمولات'
    _order = 'employee_name, id'

    payout_id = fields.Many2one('wof.commission.payout', required=True, ondelete='cascade', index=True)
    company_id = fields.Many2one(related='payout_id.company_id', store=True)
    currency_id = fields.Many2one(related='payout_id.currency_id')
    employee_id = fields.Many2one('hr.employee', string='الفني', required=True, readonly=True)
    employee_name = fields.Char(related='employee_id.name', store=True, string='اسم الفني')
    entry_ids = fields.Many2many('wof.technician.commission', 'wof_commission_payout_line_entry_rel',
                                 'line_id', 'entry_id', string='العمولات', readonly=True)
    entry_count = fields.Integer(string='عدد القيود', compute='_compute_amounts', store=True)
    commission_amount = fields.Monetary(string='العمولات', compute='_compute_amounts', store=True)
    deduction_amount = fields.Monetary(string='المرتجعات والخصومات', compute='_compute_amounts', store=True)
    amount = fields.Monetary(string='الصافي', compute='_compute_amounts', store=True)
    salary_account_id = fields.Many2one(related='employee_id.wof_salary_account_id', string='حساب الراتب')

    @api.depends('entry_ids.amount')
    def _compute_amounts(self):
        for line in self:
            amounts = line._wof_entry_amounts()
            line.entry_count = len(amounts)
            line.commission_amount = sum(value for value in amounts if value > 0)
            line.deduction_amount = sum(value for value in amounts if value < 0)
            line.amount = sum(amounts)

    def _wof_entry_amounts(self):
        """Amounts of the line entries, read with the engine rights."""
        self.ensure_one()
        ledger = self.env['wof.commission.engine']._wof_ledger()
        return ledger.browse(self.entry_ids.ids).mapped('amount')

    @api.model
    def _wof_taken_entries(self, payout):
        """Entries already in another payout that is not cancelled."""
        ledger = self.env['wof.commission.engine']._wof_ledger()
        lines = ledger.env['wof.commission.payout.line'].search([
            ('payout_id', '!=', payout._origin.id or False), ('payout_id.state', '!=', 'cancelled'),
            ('company_id', '=', payout.company_id.id)])
        return ledger.browse(lines.entry_ids.ids)


class WofCommissionPayoutCancelWizard(models.TransientModel):
    _name = 'wof.commission.payout.cancel.wizard'
    _description = 'إلغاء صرف العمولات'

    payout_id = fields.Many2one('wof.commission.payout', required=True, readonly=True)
    reason = fields.Text(string='السبب', required=True)

    def action_confirm(self):
        self.ensure_one()
        self.payout_id._wof_cancel(self.reason)
        return {'type': 'ir.actions.act_window_close'}


class HrEmployeeCommissionPayout(models.Model):
    _inherit = 'hr.employee'

    wof_salary_account_id = fields.Many2one(
        'account.account', string='حساب راتب الموظف', groups='hr.group_hr_user,yousentech_wo_v4.group_wo_manager',
        domain="[('deprecated', '=', False)]",
        help='يُستخدم عند صرف عمولات الفني «مع الراتب»: يُقيَّد صافي عمولته دائنًا على هذا الحساب.')
