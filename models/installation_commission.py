# -*- coding: utf-8 -*-
"""Technician commission ledger.

One entry per technician and service. Entries are never edited by hand nor
deleted: every change goes through the events below and is written in the
entry history.

* Sending the order to quality creates the entries as *pending* (estimates
  that follow the technicians and the settings).
* The commission event of the film (delivery, or invoice posting) freezes them
  as *approved*: amount, distribution and technician weights at that moment.
  On delivery, only technicians who finished their tasks share it.
* A credit note reverses the frozen entries in the same proportions they were
  approved with (whatever the settings became): an unpaid entry fully returned
  is cancelled, otherwise a negative *reversal* entry is added.
* Cancelling the order cancels what is not paid and reverses what is.
* The manager may recalculate an order from the latest settings (with a
  reason): unpaid entries are *replaced*, paid ones get an *adjustment* for the
  difference. He may also add a manual adjustment.

The ledger is system managed: users only read it (supervisors their branches,
managers all), and every write goes through ``_wof_ledger()``.
"""

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tools import float_compare, float_is_zero

from .installation_commission_split import DISTRIBUTIONS

LIVE_STATES = ('pending', 'approved', 'paid')
INTERNAL_KEY = 'wof_commission_internal'


class WofTechnicianCommission(models.Model):
    _name = 'wof.technician.commission'
    _description = 'عمولة فني'
    _inherit = ['mail.thread']
    _order = 'id desc'

    name = fields.Char(string='المرجع', readonly=True, copy=False, default='/')
    company_id = fields.Many2one('res.company', string='الفرع', required=True, readonly=True, index=True)
    currency_id = fields.Many2one(related='company_id.currency_id', string='العملة')
    order_id = fields.Many2one('wof.installation.order', string='أمر التركيب', readonly=True, index=True,
                               ondelete='restrict')
    line_id = fields.Many2one('wof.installation.order.line', string='الخدمة', readonly=True, index=True,
                              ondelete='restrict')
    employee_id = fields.Many2one('hr.employee', string='الفني', required=True, readonly=True, index=True,
                                  ondelete='restrict')
    film_category_id = fields.Many2one(related='line_id.film_category_id', store=True, string='الفيلم/الخدمة')
    service_part_id = fields.Many2one(related='line_id.car_part_id', store=True, string='الخدمة')
    part_line_id = fields.Many2one('wof.installation.order.line.part', string='جزء منطقة الخدمة', readonly=True,
                                   index=True, ondelete='restrict')
    car_part_id = fields.Many2one('wof.car.parts', string='الجزء المنفّذ', readonly=True, index=True,
                                  help='الجزء الذي تخصه هذه العمولة: جزء من منطقة الخدمة عند التوزيع حسب الجزء، '
                                       'وإلا مكوّن الخدمة نفسه.')
    part_share = fields.Monetary(string='عمولة الجزء', readonly=True,
                                 help='نصيب هذا الجزء من عمولة الخدمة، قبل قسمته على فنييه.')
    part_technician_count = fields.Integer(string='عدد فنيي الجزء', readonly=True)
    part_rule = fields.Selection([('equal', 'بالتساوي'), ('by_technician_ratio', 'حسب نسبة الفني')],
                                 string='توزيع الجزء', readonly=True,
                                 help='كيف قُسمت عمولة الجزء بين فنييه، حسب تهيئة الجزء في الفيلم.')
    weight_total = fields.Float(string='مجموع الأوزان', readonly=True)
    vehicle_plate = fields.Char(related='order_id.vehicle_plate', store=True, string='اللوحة')
    entry_type = fields.Selection([
        ('normal', 'عمولة'), ('reversal', 'عكس'), ('adjustment', 'تسوية'),
    ], string='النوع', required=True, readonly=True, default='normal', tracking=True)
    state = fields.Selection([
        ('pending', 'معلّقة'), ('approved', 'معتمدة'), ('paid', 'مدفوعة'),
        ('cancelled', 'ملغاة'), ('replaced', 'مستبدلة'),
    ], string='الحالة', required=True, readonly=True, default='pending', index=True, tracking=True)
    distribution = fields.Selection(
        DISTRIBUTIONS + [('manual', 'يدوي')], string='طريقة التوزيع', readonly=True, tracking=True)
    weight = fields.Float(string='الوزن', readonly=True, tracking=True,
                          help='وزن الفني عند التوزيع حسب نسبة الفني (نسبته في فريق العمل وقتها).')
    service_commission = fields.Monetary(string='عمولة الخدمة', readonly=True, tracking=True,
                                         help='عمولة الخدمة كاملة قبل توزيعها على الفنيين.')
    amount = fields.Monetary(string='نصيب الفني', readonly=True, tracking=True)
    commission_event = fields.Selection(
        [('delivery', 'عند التسليم'), ('invoice', 'عند ترحيل الفاتورة')], string='الاستحقاق', readonly=True)
    approved_at = fields.Datetime(string='تاريخ الاعتماد', readonly=True, tracking=True)
    approved_by_id = fields.Many2one('res.users', string='اعتمدها', readonly=True)
    source = fields.Char(string='المصدر', readonly=True, tracking=True)
    reason = fields.Text(string='السبب', readonly=True)
    reversed_entry_id = fields.Many2one('wof.technician.commission', string='تعكس العمولة', readonly=True,
                                        index=True, ondelete='restrict')
    reversal_ids = fields.One2many('wof.technician.commission', 'reversed_entry_id', string='قيود العكس')
    refund_move_id = fields.Many2one('account.move', string='الإشعار الدائن', readonly=True, index=True,
                                     ondelete='restrict')
    state_before_cancel = fields.Char(readonly=True, copy=False)

    # ------------------------------------------------------------ guards
    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.context.get(INTERNAL_KEY):
            raise AccessError(_('سجل العمولات يُدار تلقائيًا من أوامر التركيب ولا يُنشأ يدويًا.'))
        for vals in vals_list:
            if vals.get('name', '/') == '/':
                vals['name'] = self.env['ir.sequence'].next_by_code('wof.technician.commission') or '/'
        return super().create(vals_list)

    def write(self, vals):
        if not self.env.context.get(INTERNAL_KEY) and set(vals) - {'message_main_attachment_id'}:
            raise AccessError(_('العمولة لا تُعدَّل يدويًا. للتصحيح استخدم «إعادة احتساب العمولة» أو «تسوية عمولة».'))
        return super().write(vals)

    def unlink(self):
        raise UserError(_('لا تُحذف العمولات؛ كل تغيير يبقى في سجلها.'))

    def _wof_log(self, body):
        for entry in self:
            entry.message_post(body=body, message_type='comment', subtype_xmlid='mail.mt_note')

    def action_open_order(self):
        self.ensure_one()
        return self.order_id.get_formview_action() if self.order_id else False


class WofCommissionEngine(models.AbstractModel):
    """Shared helpers: the single privileged access to the ledger."""
    _name = 'wof.commission.engine'
    _description = 'محرك العمولات'

    @api.model
    def _wof_ledger(self):
        # The only privileged access of the commission engine: entries are
        # written by the order events (delivery, invoice posting by an
        # accountant, credit notes...) for users who may not read the ledger.
        return self.env['wof.technician.commission'].sudo().with_context(**{INTERNAL_KEY: True})


class WofOrderLineCommission(models.Model):
    _inherit = 'wof.installation.order.line'

    commission_entry_ids = fields.One2many('wof.technician.commission', 'line_id', string='عمولات الفنيين',
                                           groups='yousentech_wo_v4.group_wo_supervisor,yousentech_wo_v4.group_wo_manager')

    def _wof_commission_label(self):
        self.ensure_one()
        return ' · '.join(name for name in (self.film_category_id.name, self.car_part_id.name) if name)

    # ------------------------------------------------------------ amounts
    def _wof_commission_total(self, per_unit=None):
        """Commission of the whole service, following the setup."""
        self.ensure_one()
        profile = self.env['wof.company.profile']._wof_get_profile()
        currency = self.currency_id or self.order_id.company_id.currency_id
        qty = self.quantity or 1.0
        net = self.unit_price * qty - (self.discount_amount or 0.0)
        if profile and profile.commission_free_service == 'none' and float_compare(
                net, 0.0, precision_rounding=currency.rounding) <= 0:
            return 0.0
        per_unit = self.configured_commission if per_unit is None else per_unit
        rule = self._wof_rule_line()
        if profile and profile.commission_percent_base == 'actual' and rule.commission_value_type == 'percent' \
                and self.configured_unit_price:
            return currency.round(max(net, 0.0) * per_unit / self.configured_unit_price)
        return currency.round(per_unit * qty)

    def _wof_open_tasks(self):
        """{(part id or False, employee id)} of the unfinished tasks of this service."""
        self.ensure_one()
        tasks = self.env['wof.technician.task'].search([('line_id', '=', self.id), ('done', '=', False)])
        return {(task.part_id.id or False, task.employee_id.id) for task in tasks}

    def _wof_commission_plan(self, total=None, completed_only=False):
        """(rule, {(part line id or False, employee id): (amount, weight)}) rounded to the total."""
        self.ensure_one()
        total = self._wof_commission_total() if total is None else total
        open_tasks = self._wof_open_tasks() if completed_only else set()
        meta = {}
        rule, shares, weights = self._wof_commission_shares(total, excluded=open_tasks, meta=meta)
        currency = self.currency_id or self.order_id.company_id.currency_id
        rounded = {key: currency.round(amount) for key, amount in shares.items()}

        def settle(keys, target):
            # The cents of a split go to its biggest share, so the parts sum up exactly.
            diff = currency.round(target - sum(rounded[key] for key in keys))
            if keys and not float_is_zero(diff, precision_rounding=currency.rounding):
                biggest = max(keys, key=lambda key: (rounded[key], -key[1]))
                rounded[biggest] = currency.round(rounded[biggest] + diff)

        groups = {}
        for key in rounded:
            groups.setdefault(key[0], []).append(key)
        if len(groups) > 1:
            for keys in groups.values():
                settle(keys, currency.round(sum(shares[key] for key in keys)))
        settle(list(rounded), currency.round(total))
        return rule, {key: (amount, weights.get(key, 0.0), meta.get(key, {})) for key, amount in rounded.items()}

    def _wof_part_details(self, plan):
        """{part line id: (part share, technician count)} of a plan."""
        details = {}
        for (part_id, _emp), (amount, *_rest) in plan.items():
            share, count = details.get(part_id, (0.0, 0))
            details[part_id] = (share + amount, count + 1)
        return details

    def _wof_refunded_fraction(self, upto=None):
        """Share of the service returned by posted credit notes (0..1); ``upto``: only up to that one."""
        self.ensure_one()
        qty = 0.0
        for refund in self.order_id._wof_posted_refunds():
            if upto is None or refund.id <= upto.id:
                qty += refund._wof_refund_service_qty().get(self, 0.0)
        return min(1.0, qty / (self.quantity or 1.0))

    # ------------------------------------------------------------ ledger ops
    def _wof_entries(self, types=('normal',), states=LIVE_STATES):
        ledger = self.env['wof.commission.engine']._wof_ledger()
        return ledger.search([('line_id', 'in', self.ids), ('entry_type', 'in', types), ('state', 'in', states)])

    def _wof_entry_values(self, key, amount, weight, rule, total, state, source, details=None, info=None):
        self.ensure_one()
        part_line_id, employee_id = key
        part_line = self.env['wof.installation.order.line.part'].browse(part_line_id) if part_line_id else None
        share, count = (details or {}).get(part_line_id, (0.0, 0))
        return {
            'company_id': self.order_id.company_id.id, 'order_id': self.order_id.id, 'line_id': self.id,
            'employee_id': employee_id, 'entry_type': 'normal', 'state': state,
            'part_line_id': part_line_id or False,
            'car_part_id': part_line.part_id.id if part_line else self.car_part_id.id,
            'part_share': share if part_line else 0.0, 'part_technician_count': count if part_line else 0,
            'part_rule': (info or {}).get('part_rule') or False, 'weight_total': (info or {}).get('weight_total') or 0.0,
            'distribution': rule, 'weight': weight, 'service_commission': total, 'amount': amount,
            'commission_event': self.commission_event or 'delivery', 'source': source,
        }

    @api.model
    def _wof_entry_key(self, entry):
        return (entry.part_line_id.id or False, entry.employee_id.id)

    def _wof_commission_sync(self, approve=False, source=False):
        """Pending entries follow the service; ``approve`` freezes them."""
        ledger = self.env['wof.commission.engine']._wof_ledger()
        now = fields.Datetime.now()
        for line in self:
            if not line.id or not line.film_category_id:
                continue
            entries = line._wof_entries()
            if entries.filtered(lambda entry: entry.state in ('approved', 'paid')):
                continue  # frozen: only reversal, recalculation or adjustment change it
            # Freeze only once the technicians are locked (sent to quality); an
            # invoice posted earlier (payment first) approves at that moment.
            freeze = (approve or line.commission_state == 'approved') \
                and line.order_id.state in ('quality', 'ready', 'delivered')
            if line._wof_entries(types=('normal', 'reversal'), states=LIVE_STATES + ('cancelled',)).filtered(
                    'refund_move_id'):
                # Already partly returned by a credit note: the split stays as returned,
                # what is left is still approved by the commission event.
                if freeze:
                    line._wof_entries(states=('pending',)).write({
                        'state': 'approved', 'approved_at': now, 'approved_by_id': self.env.user.id,
                        'source': source or _('الاعتماد')})
                continue
            completed_only = freeze and (line.commission_event or 'delivery') == 'delivery' \
                and not self.env.context.get('wof_commission_no_task_check')
            total = line._wof_commission_total()
            rule, plan = line._wof_commission_plan(total, completed_only=completed_only)
            if freeze and total and not plan and line.technician_ids:
                line.order_id.message_post(body=_(
                    'لم تُعتمد عمولة «%s»: لا يوجد فني أنهى مهامه في هذه الخدمة. راجعها من «إعادة احتساب العمولة».'
                ) % line._wof_commission_label())
                continue
            details = line._wof_part_details(plan)
            by_key = {self._wof_entry_key(entry): entry for entry in entries}
            for key, (amount, weight, info) in plan.items():
                if float_is_zero(amount, precision_rounding=line.currency_id.rounding or 0.01):
                    continue
                entry = by_key.pop(key, None)
                values = line._wof_entry_values(key, amount, weight, rule, total, 'pending',
                                                source or _('إرسال الأمر للجودة'), details, info)
                if entry:
                    tracked = ('distribution', 'weight', 'service_commission', 'amount', 'part_share',
                               'part_technician_count', 'car_part_id', 'part_rule', 'weight_total')
                    changed = {name: values[name] for name in tracked
                               if (entry[name].id if name == 'car_part_id' else entry[name]) != values[name]}
                    if changed:
                        entry.write(changed)
                else:
                    ledger.create(values)
            for entry in by_key.values():
                entry.write({'state': 'cancelled', 'source': _('خرج الفني من الخدمة أو لم يُنجز مهامه')})
            if freeze:
                pending = line._wof_entries(states=('pending',))
                pending.write({'state': 'approved', 'approved_at': now, 'approved_by_id': self.env.user.id,
                               'source': source or _('الاعتماد')})

    def _wof_engine_lines(self):
        """These services read with the engine rights (the event may come from an accountant)."""
        return self.env['wof.commission.engine']._wof_ledger().env['wof.installation.order.line'].browse(self.ids)

    def _wof_set_commission(self, event, approved):
        target = 'approved' if approved else 'pending'
        lines = self.filtered(lambda line: (line.commission_event or 'delivery') == event
                              and line.commission_state != target)
        result = super()._wof_set_commission(event, approved)
        if lines:
            default = _('تسليم السيارة') if event == 'delivery' else _('ترحيل الفاتورة')
            source = self.env.context.get('wof_commission_source') or default
            engine = lines._wof_engine_lines()
            if approved:
                engine._wof_commission_sync(approve=True, source=source)
            else:
                engine._wof_commission_unapprove(source)
        return result

    def _wof_commission_unapprove(self, source):
        """Invoice back to draft or cancelled: approved returns to pending, paid is reversed."""
        for entry in self._wof_entries(states=('approved', 'paid')):
            if entry.state == 'approved':
                entry.write({'state': 'pending', 'approved_at': False, 'approved_by_id': False, 'source': source})
            else:
                left = entry.currency_id.round(entry.amount - entry._wof_returned())
                if not float_is_zero(left, precision_rounding=entry.currency_id.rounding):
                    entry._wof_reverse_amount(left, source)

    def _wof_reversible_entries(self):
        """Entries a credit note returns: the commissions and their recalculation adjustments."""
        return self._wof_entries(types=('normal', 'adjustment'))

    def _wof_commission_reverse(self, move, entries=None, upto=None):
        """Return the share of each frozen entry sold back by the credit notes.

        Cumulative: each entry is returned up to (its amount x returned share of
        the service, up to ``upto``), so several partial credit notes add up to
        exactly the whole commission and a later recalculation keeps returning
        the right share. Cents are settled on the service, so the parts of a
        service area always add up.
        """
        for line in self:
            currency = line.currency_id or line.order_id.company_id.currency_id
            share = line._wof_refunded_fraction(upto=upto)
            todo = (entries if entries is not None else line._wof_reversible_entries()).filtered(
                lambda entry: entry.line_id == line)
            if not todo or float_is_zero(share, precision_digits=6):
                continue
            plan = {}
            for entry in todo:
                plan[entry] = currency.round(entry.amount * share) - entry._wof_returned()
            target = currency.round(sum(todo.mapped('amount')) * share) - sum(entry._wof_returned() for entry in todo)
            diff = currency.round(target - sum(plan.values()))
            if not float_is_zero(diff, precision_rounding=currency.rounding):
                biggest = max(todo, key=lambda entry: (abs(entry.amount), -entry.id))
                plan[biggest] = plan[biggest] + diff
            for entry, amount in plan.items():
                amount = currency.round(amount)
                if float_is_zero(amount, precision_rounding=currency.rounding):
                    continue
                if entry.state == 'pending' and entry.entry_type == 'normal' and not entry._wof_returned() \
                        and float_compare(amount, entry.amount, precision_rounding=currency.rounding) >= 0:
                    # Not approved yet: nothing was due, the estimate is simply cancelled.
                    entry.write({'state': 'cancelled', 'state_before_cancel': entry.state,
                                 'refund_move_id': move.id, 'source': _('مرتجع: %s') % move.name})
                else:
                    # Approved or paid: the original stays, a negative entry returns it.
                    entry._wof_reverse_amount(amount, _('مرتجع: %s') % move.name, move=move)


class WofTechnicianCommissionOps(models.Model):
    _inherit = 'wof.technician.commission'

    def _wof_returned(self):
        """Amount of this entry already returned by live reversals."""
        self.ensure_one()
        return -sum(self.reversal_ids.filtered(lambda rev: rev.state in LIVE_STATES).mapped('amount'))

    def _wof_reverse_amount(self, amount, source, move=None, reason=False):
        """Negative entry returning ``amount`` of this entry (same technician and service)."""
        self.ensure_one()
        reversal = self.env['wof.commission.engine']._wof_ledger().create({
            'company_id': self.company_id.id, 'order_id': self.order_id.id, 'line_id': self.line_id.id,
            'employee_id': self.employee_id.id, 'entry_type': 'reversal', 'state': 'approved',
            'part_line_id': self.part_line_id.id, 'car_part_id': self.car_part_id.id,
            'part_share': self.part_share, 'part_technician_count': self.part_technician_count,
            'part_rule': self.part_rule, 'weight_total': self.weight_total,
            'distribution': self.distribution, 'weight': self.weight,
            'service_commission': self.service_commission, 'amount': -amount,
            'commission_event': self.commission_event, 'reversed_entry_id': self.id,
            'refund_move_id': move.id if move else False, 'source': source, 'reason': reason,
            'approved_at': fields.Datetime.now(), 'approved_by_id': self.env.uid,
        })
        self._wof_log(_('عُكس منها %(amount)s — %(source)s (%(ref)s).') % {
            'amount': amount, 'source': source, 'ref': reversal.name})
        return reversal


class WofOrderCommission(models.Model):
    _inherit = 'wof.installation.order'

    commission_entry_ids = fields.One2many('wof.technician.commission', 'order_id', string='عمولات الفنيين',
                                           groups='yousentech_wo_v4.group_wo_supervisor,yousentech_wo_v4.group_wo_manager')
    commission_count = fields.Integer(compute='_compute_commission_totals', string='العمولات',
                                      groups='yousentech_wo_v4.group_wo_supervisor,yousentech_wo_v4.group_wo_manager')
    commission_net = fields.Monetary(compute='_compute_commission_totals', string='صافي العمولات',
                                     groups='yousentech_wo_v4.group_wo_supervisor,yousentech_wo_v4.group_wo_manager')
    commission_summary_html = fields.Html(compute='_compute_commission_totals', string='نصيب الفنيين', sanitize=False,
                                          groups='yousentech_wo_v4.group_wo_supervisor,yousentech_wo_v4.group_wo_manager')

    def _compute_commission_totals(self):
        ledger = self.env['wof.commission.engine']._wof_ledger()
        for order in self:
            entries = ledger.search([('order_id', '=', order.id)]) if order.id else ledger
            live = entries.filtered(lambda entry: entry.state in LIVE_STATES)
            order.commission_count = len(entries)
            order.commission_net = sum(live.mapped('amount'))
            order.commission_summary_html = order._wof_commission_summary(live)

    def _wof_commission_summary(self, live):
        if not live:
            return '<p class="text-muted mb-0">لا توجد عمولات بعد؛ تُنشأ عند إرسال الأمر لفحص الجودة.</p>'
        from markupsafe import escape
        states = dict(self.env['wof.technician.commission']._fields['state'].selection)
        types = dict(self.env['wof.technician.commission']._fields['entry_type'].selection)
        symbol = self.currency_id.symbol or ''
        by_employee = {}
        for entry in live.sorted(lambda rec: (rec.employee_id.name or '', rec.id)):
            by_employee.setdefault(entry.employee_id, []).append(entry)
        body = ''
        for employee, entries in by_employee.items():
            total = sum(entry.amount for entry in entries)
            body += '<tr class="wof_com_emp"><td colspan="3"><strong>%s</strong></td><td class="text-end"><strong>%.2f %s</strong></td></tr>' % (
                escape(employee.name or ''), total, symbol)
            for entry in entries:
                source = entry.film_category_id.name or ''
                if entry.part_line_id:
                    what = '%s ← %s' % (escape(entry.service_part_id.name or ''), escape(entry.car_part_id.name or ''))
                    if entry.part_rule == 'by_technician_ratio':
                        how = 'عمولة الجزء %.2f حسب نسبة الفني (وزنه %g من %g)' % (
                            entry.part_share, entry.weight, entry.weight_total)
                    else:
                        how = 'عمولة الجزء %.2f ÷ %s فني بالتساوي' % (entry.part_share, entry.part_technician_count or 1)
                else:
                    what = escape(entry.car_part_id.name or entry.service_part_id.name or entry.source or '')
                    how = escape(dict(entry._fields['distribution'].selection).get(entry.distribution, '') or '')
                    if entry.distribution == 'by_technician_ratio' and entry.weight_total:
                        how += ' (وزنه %g من %g)' % (entry.weight, entry.weight_total)
                if entry.entry_type != 'normal':
                    how = '%s: %s' % (types.get(entry.entry_type), escape(entry.source or ''))
                body += ('<tr><td class="ps-4">%s<div class="text-muted small">%s</div></td><td class="small">%s</td>'
                         '<td><span class="badge text-bg-light">%s</span></td><td class="text-end">%.2f</td></tr>') % (
                    what, escape(source), how, states.get(entry.state, ''), entry.amount)
        return ('<table class="table table-sm wof_com_table mb-0"><thead><tr><th>الفني / الجزء</th>'
                '<th>طريقة الحساب</th><th>الحالة</th><th class="text-end">المبلغ</th></tr></thead>'
                '<tbody>%s</tbody></table>') % body

    def _wof_posted_refunds(self):
        """Posted credit notes of this order (linked directly, by the reversed invoice or the sale order)."""
        self.ensure_one()
        engine = self.env['wof.commission.engine']._wof_ledger().env
        sale_lines = engine['sale.order.line'].search([('order_id.wof_order_id', '=', self.id)])
        return engine['account.move'].search([
            ('move_type', '=', 'out_refund'), ('state', '=', 'posted'), '|', '|',
            ('wof_order_id', '=', self.id), ('reversed_entry_id.wof_order_id', '=', self.id),
            ('invoice_line_ids.sale_line_ids', 'in', sale_lines.ids),
        ])

    # ------------------------------------------------------------ events
    def action_submit_quality(self):
        result = super().action_submit_quality()
        for order in self.filtered(lambda rec: rec.state in ('quality', 'ready', 'delivered')):
            order.line_ids._wof_engine_lines()._wof_commission_sync(source=_('إرسال الأمر للجودة'))
        return result

    def action_cancel(self):
        result = super().action_cancel()
        for order in self.filtered(lambda rec: rec.state == 'cancelled'):
            source = _('إلغاء الأمر: %s') % (order.cancellation_reason or '')
            ledger = self.env['wof.commission.engine']._wof_ledger()
            entries = ledger.search([('order_id', '=', order.id), ('state', 'in', LIVE_STATES)])
            for entry in entries:
                if entry.state == 'paid':
                    if entry.entry_type != 'reversal':
                        returned = -sum(entry.reversal_ids.filtered(
                            lambda rev: rev.state in LIVE_STATES).mapped('amount'))
                        if entry.amount - returned > 0:
                            entry._wof_reverse_amount(entry.amount - returned, source)
                else:
                    entry.write({'state': 'cancelled', 'state_before_cancel': entry.state, 'source': source})
        return result

    # ------------------------------------------------------------ actions
    def _wof_commission_manager(self):
        if not self.env.user.has_group('yousentech_wo_v4.group_wo_manager'):
            raise AccessError(_('إعادة احتساب العمولة وتسويتها لمدير المركز فقط.'))

    def action_view_commissions(self):
        self.ensure_one()
        action = self.env['ir.actions.act_window']._for_xml_id('yousentech_wo_v4.action_wof_commissions')
        action['domain'] = [('order_id', '=', self.id)]
        action['context'] = {'search_default_live': 1}
        return action

    def action_open_commission_recalc(self):
        self.ensure_one()
        self._wof_commission_manager()
        if self.state in ('draft', 'scheduled', 'cancelled'):
            raise ValidationError(_('إعادة الاحتساب متاحة بعد بدء العمل وقبل الإلغاء.'))
        wizard = self.env['wof.commission.recalc.wizard'].create({'order_id': self.id})
        wizard._wof_fill_preview()
        return {
            'type': 'ir.actions.act_window', 'name': _('إعادة احتساب العمولة'),
            'res_model': 'wof.commission.recalc.wizard', 'res_id': wizard.id,
            'view_mode': 'form', 'target': 'new',
        }

    def action_open_commission_adjust(self):
        self.ensure_one()
        self._wof_commission_manager()
        return {
            'type': 'ir.actions.act_window', 'name': _('تسوية عمولة'),
            'res_model': 'wof.commission.adjust.wizard', 'view_mode': 'form', 'target': 'new',
            'context': {'default_order_id': self.id},
        }

    def _wof_commission_recalc_plan(self):
        """[{line, key, employee_id, old, new, paid, ...}] from the latest settings."""
        self.ensure_one()
        engine_lines = self.env['wof.commission.engine']._wof_ledger().env['wof.installation.order.line']
        plan = []
        for line in engine_lines.browse(self.line_ids.ids):
            if not line.film_category_id:
                continue
            _part_line, price, commission, _source = line._pricing_configuration()
            per_unit = line._resolved_configured_commission(price, commission)
            accrued = line.commission_state == 'approved'
            completed_only = accrued and (line.commission_event or 'delivery') == 'delivery'
            returned = line._wof_refunded_fraction()
            currency = line.currency_id or self.company_id.currency_id
            total = line._wof_commission_total(per_unit=per_unit)
            # Shares of the whole commission; what credit notes sold back is returned from them.
            rule, shares = line._wof_commission_plan(total, completed_only=completed_only)
            details = line._wof_part_details(shares)
            live = line._wof_entries(types=('normal', 'reversal', 'adjustment'))
            keys = set(shares) | {self.env['wof.installation.order.line']._wof_entry_key(entry) for entry in live}
            for key in sorted(keys, key=lambda item: (item[0] or 0, item[1])):
                mine = live.filtered(lambda entry: (entry.part_line_id.id or False, entry.employee_id.id) == key)
                gross, weight, info = shares.get(key, (0.0, 0.0, {}))
                plan.append({
                    'line': line, 'key': key, 'employee_id': key[1], 'old': sum(mine.mapped('amount')),
                    'new': currency.round(gross - currency.round(gross * returned)), 'gross': gross,
                    'weight': weight, 'info': info, 'rule': rule, 'total': total, 'per_unit': per_unit,
                    'details': details,
                    'paid': bool(mine.filtered(lambda entry: entry.state == 'paid')),
                    'state': 'approved' if accrued else 'pending',
                })
        return plan

    def _wof_commission_recalc_apply(self, reason):
        self.ensure_one()
        self._wof_commission_manager()
        reason = (reason or '').strip()
        if not reason:
            raise ValidationError(_('اكتب سبب إعادة احتساب العمولة.'))
        ledger = self.env['wof.commission.engine']._wof_ledger()
        source = _('إعادة احتساب: %s') % reason
        now = fields.Datetime.now()
        plan = self._wof_commission_recalc_plan()
        changes = []
        created = ledger.browse()
        for line in {row['line'] for row in plan}:
            per_unit = next(row['per_unit'] for row in plan if row['line'] == line)
            if line.configured_commission != per_unit:
                line._write_line_internal({'configured_commission': per_unit})
            # Credit-note links are settled by the new figures (already net of returns).
            line._wof_entries(types=('normal',), states=('cancelled',)).filtered('refund_move_id').write(
                {'state_before_cancel': False})
        for row in plan:
            line, emp = row['line'], row['employee_id']
            currency = line.currency_id
            diff = currency.round(row['new'] - row['old'])
            if float_is_zero(diff, precision_rounding=currency.rounding):
                continue
            key = row['key']
            live = line._wof_entries(types=('normal', 'reversal', 'adjustment')).filtered(
                lambda entry: (entry.part_line_id.id or False, entry.employee_id.id) == key)
            part_line = self.env['wof.installation.order.line.part'].browse(key[0]) if key[0] else None
            if row['paid']:
                # Paid stays as it is: the difference of the whole commission is
                # adjusted, and credit notes return their share of it too.
                base = sum(live.filtered(lambda entry: entry.entry_type in ('normal', 'adjustment')).mapped('amount'))
                gross_diff = currency.round(row['gross'] - base)
                if not float_is_zero(gross_diff, precision_rounding=currency.rounding):
                    created |= ledger.create({
                        'company_id': self.company_id.id, 'order_id': self.id, 'line_id': line.id,
                        'part_line_id': key[0] or False,
                        'car_part_id': part_line.part_id.id if part_line else line.car_part_id.id,
                        'employee_id': emp, 'entry_type': 'adjustment', 'state': 'approved',
                        'distribution': row['rule'], 'weight': row['weight'], 'service_commission': row['total'],
                        'amount': gross_diff, 'commission_event': line.commission_event or 'delivery',
                        'source': source, 'reason': reason, 'approved_at': now, 'approved_by_id': self.env.uid,
                    })
            else:
                new_entry = ledger.browse()
                if not float_is_zero(row['gross'], precision_rounding=currency.rounding):
                    values = line._wof_entry_values(key, row['gross'], row['weight'], row['rule'], row['total'],
                                                    row['state'], source, row['details'], row['info'])
                    values['reason'] = reason
                    if row['state'] == 'approved':
                        values.update(approved_at=now, approved_by_id=self.env.uid)
                    new_entry = ledger.create(values)
                    created |= new_entry
                live.write({'state': 'replaced', 'source': source})
                for old in live:
                    old._wof_log(_('استُبدلت بـ %s — %s') % (new_entry.name or _('لا شيء'), reason))
            changes.append('%s: %.2f ← %.2f' % (line._wof_employee_names([emp]).get(emp, ''), row['new'], row['old']))
        # The new figures are whole commissions: each credit note returns its share again.
        for line in created.line_id:
            mine = created.filtered(lambda entry: entry.line_id == line)
            for refund in self.with_env(ledger.env)._wof_posted_refunds().sorted('id'):
                if line in refund._wof_refund_service_qty():
                    line._wof_commission_reverse(refund, entries=mine, upto=refund)
        self._log_business_event('order.commission_recalculated', note=reason)
        self.message_post(body=_('أُعيد احتساب العمولة (%s). %s') % (
            reason, ' · '.join(changes) if changes else _('لا تغيير في المبالغ.')))
        return changes


class WofCommissionRecalcWizard(models.TransientModel):
    _name = 'wof.commission.recalc.wizard'
    _description = 'إعادة احتساب عمولة أمر تركيب'

    order_id = fields.Many2one('wof.installation.order', string='أمر التركيب', required=True, readonly=True)
    currency_id = fields.Many2one(related='order_id.currency_id')
    reason = fields.Text(string='السبب')
    line_ids = fields.One2many('wof.commission.recalc.wizard.line', 'wizard_id', string='المعاينة', readonly=True)
    has_paid = fields.Boolean(compute='_compute_has_paid')

    @api.depends('line_ids.paid')
    def _compute_has_paid(self):
        for wizard in self:
            wizard.has_paid = any(wizard.line_ids.mapped('paid'))

    def _wof_fill_preview(self):
        self.ensure_one()
        rows = self.order_id._wof_commission_recalc_plan()
        names = self.env['wof.installation.order.line']._wof_employee_names([row['employee_id'] for row in rows])
        self.line_ids = [(5, 0, 0)] + [(0, 0, {
            'service': row['line']._wof_commission_label() + (
                ' ← %s' % self.env['wof.installation.order.line.part'].browse(row['key'][0]).part_id.name
                if row['key'][0] else ''), 'employee_name': names.get(row['employee_id'], ''),
            'old_amount': row['old'], 'new_amount': row['new'], 'paid': row['paid'],
        }) for row in rows]

    def action_confirm(self):
        self.ensure_one()
        self.order_id._wof_commission_recalc_apply(self.reason)
        return {'type': 'ir.actions.act_window_close'}


class WofCommissionRecalcWizardLine(models.TransientModel):
    _name = 'wof.commission.recalc.wizard.line'
    _description = 'معاينة إعادة احتساب العمولة'

    wizard_id = fields.Many2one('wof.commission.recalc.wizard', required=True, ondelete='cascade')
    currency_id = fields.Many2one(related='wizard_id.currency_id')
    service = fields.Char(string='الخدمة')
    employee_name = fields.Char(string='الفني')
    old_amount = fields.Monetary(string='الحالي')
    new_amount = fields.Monetary(string='بعد الاحتساب')
    diff_amount = fields.Monetary(string='الفرق', compute='_compute_diff')
    paid = fields.Boolean(string='مدفوعة')

    @api.depends('old_amount', 'new_amount')
    def _compute_diff(self):
        for row in self:
            row.diff_amount = row.new_amount - row.old_amount


class WofCommissionAdjustWizard(models.TransientModel):
    _name = 'wof.commission.adjust.wizard'
    _description = 'تسوية عمولة فني'

    order_id = fields.Many2one('wof.installation.order', string='أمر التركيب', readonly=True)
    company_id = fields.Many2one('res.company', compute='_compute_company')
    currency_id = fields.Many2one(related='company_id.currency_id')
    employee_id = fields.Many2one('hr.employee', string='الفني', required=True,
                                  domain="[('company_id', 'in', [company_id, False])]")
    amount = fields.Monetary(string='المبلغ', required=True,
                             help='موجب يضاف للفني، وسالب يخصم منه.')
    reason = fields.Text(string='السبب', required=True)

    @api.depends('order_id')
    def _compute_company(self):
        for wizard in self:
            wizard.company_id = wizard.order_id.company_id or self.env.company

    def action_confirm(self):
        self.ensure_one()
        if not self.env.user.has_group('yousentech_wo_v4.group_wo_manager'):
            raise AccessError(_('تسوية العمولة لمدير المركز فقط.'))
        if float_is_zero(self.amount, precision_rounding=self.currency_id.rounding):
            raise ValidationError(_('أدخل مبلغ التسوية (موجب للإضافة، سالب للخصم).'))
        reason = (self.reason or '').strip()
        if not reason:
            raise ValidationError(_('اكتب سبب التسوية.'))
        members = self.env['wof.team.member']._wof_employees(self.company_id, 'technician')
        if self.employee_id not in members:
            raise ValidationError(_('«%s» ليس فنيًا في فريق فرع «%s».') % (self.employee_id.name, self.company_id.name))
        entry = self.env['wof.commission.engine']._wof_ledger().create({
            'company_id': self.company_id.id, 'order_id': self.order_id.id or False,
            'employee_id': self.employee_id.id, 'entry_type': 'adjustment', 'state': 'approved',
            'distribution': 'manual', 'amount': self.amount, 'source': _('تسوية يدوية'), 'reason': reason,
            'approved_at': fields.Datetime.now(), 'approved_by_id': self.env.uid,
        })
        if self.order_id:
            self.order_id._log_business_event('order.commission_adjusted', note=reason)
            self.order_id.message_post(body=_('تسوية عمولة %s للفني %s: %s') % (entry.name, self.employee_id.name, reason))
        return {'type': 'ir.actions.act_window_close'}


class AccountMoveCommission(models.Model):
    _inherit = 'account.move'

    def _wof_refund_order(self):
        """Installation order of a credit note, whatever way it was made."""
        self.ensure_one()
        engine = self.env['wof.commission.engine']._wof_ledger().env
        move = engine['account.move'].browse(self.id)
        origin = move.reversed_entry_id
        order = move.wof_order_id or origin.wof_order_id \
            or move.invoice_line_ids.sale_line_ids.order_id.wof_order_id[:1] \
            or origin.invoice_line_ids.sale_line_ids.order_id.wof_order_id[:1]
        if not order and move.invoice_origin:
            names = [name.strip() for name in move.invoice_origin.split(',')]
            order = engine['sale.order'].search([('name', 'in', names)]).wof_order_id[:1] \
                or engine['account.move'].search([('name', 'in', names)]).wof_order_id[:1]
        return order

    def _wof_refund_service_qty(self):
        """{service line: returned quantity} of a credit note.

        Lines are matched by their sale order line; when the credit note was
        made without it, by the same product on the reversed invoice, then on
        the services of the order.
        """
        self.ensure_one()
        engine = self.env['wof.commission.engine']._wof_ledger().env
        move = engine['account.move'].browse(self.id)
        order = move._wof_refund_order()
        origin_lines = move.reversed_entry_id.invoice_line_ids
        result = {}
        for aml in move.invoice_line_ids:
            if aml.display_type != 'product' or not aml.quantity:
                continue
            sale_lines = aml.sale_line_ids or origin_lines.filtered(
                lambda line: line.product_id == aml.product_id).sale_line_ids
            service = sale_lines.wof_order_line_id[:1]
            if not service and order:
                service = order.line_ids.filtered(
                    lambda line: line.service_product_id == aml.product_id and line.film_category_id)[:1]
            if service:
                result[service] = result.get(service, 0.0) + aml.quantity
        return result

    def _wof_commission_apply_refund(self):
        """Reverse the commissions returned by this posted credit note (once)."""
        ledger = self.env['wof.commission.engine']._wof_ledger()
        for move in self.filtered(lambda rec: rec.move_type == 'out_refund' and rec.state == 'posted'):
            if move._wof_refund_applied():
                continue  # already applied
            services = move._wof_refund_service_qty()
            for service in services:
                service._wof_commission_reverse(move)
            order = move._wof_refund_order()
            if order and not services and ledger.search_count(
                    [('order_id', '=', order.id), ('state', 'in', ('approved', 'paid'))]):
                order.message_post(body=_(
                    'لم يُطابَق المرتجع %s مع خدمات الأمر، فلم تُعكس العمولة تلقائيًا. '
                    'راجعها بـ«إعادة احتساب العمولة» أو «تسوية عمولة».') % move.name)

    def _wof_refund_applied(self):
        """Whether this credit note's return is in the ledger (a paid return undone nets to zero)."""
        self.ensure_one()
        ledger = self.env['wof.commission.engine']._wof_ledger()
        if ledger.search_count([('refund_move_id', '=', self.id), ('state', '=', 'cancelled'),
                                ('state_before_cancel', '!=', False)]):
            return True
        live = ledger.search([('refund_move_id', '=', self.id), ('state', 'in', LIVE_STATES)])
        currency = self.company_id.currency_id
        return bool(live) and not float_is_zero(sum(live.mapped('amount')), precision_rounding=currency.rounding)

    def _post(self, soft=True):
        posted = super()._post(soft=soft)
        self._wof_commission_apply_refund()
        return posted

    def _wof_commission_undo_refund(self):
        refunds = self.filtered(lambda rec: rec.move_type == 'out_refund')
        if not refunds:
            return
        ledger = self.env['wof.commission.engine']._wof_ledger()
        for entry in ledger.search([('refund_move_id', 'in', refunds.ids)]):
            source = _('أُلغي أثر المرتجع %s') % entry.refund_move_id.name
            if entry.entry_type == 'normal' and entry.state == 'cancelled' and entry.state_before_cancel:
                entry.write({'state': entry.state_before_cancel, 'state_before_cancel': False,
                             'refund_move_id': False, 'source': source})
            elif entry.entry_type == 'reversal' and entry.state == 'approved':
                entry.write({'state': 'cancelled', 'source': source})
        # A return already deducted in a payout stays paid: it is given back in the next payout.
        for refund in refunds:
            live = ledger.search([('refund_move_id', '=', refund.id), ('entry_type', '=', 'reversal'),
                                  ('state', 'in', LIVE_STATES)])
            for original in live.reversed_entry_id:
                net = sum(live.filtered(lambda rev: rev.reversed_entry_id == original).mapped('amount'))
                if float_compare(net, 0.0, precision_rounding=original.currency_id.rounding) < 0:
                    original._wof_reverse_amount(net, _('أُلغي أثر المرتجع %s بعد صرفه') % refund.name, move=refund)

    def button_draft(self):
        result = super().button_draft()
        self._wof_commission_undo_refund()
        return result

    def button_cancel(self):
        result = super().button_cancel()
        self._wof_commission_undo_refund()
        return result
