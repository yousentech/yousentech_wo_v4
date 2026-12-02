# -*- coding: utf-8 -*-
"""An area with its own commission no longer splits «كل جزء حسب تهيئته».

Such areas split equally between all their technicians; pending commissions
of their services are rebuilt (approved ones stay frozen).
"""

from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    areas = env['wof.film.parts.lines'].search([
        ('car_part_id.part_type', '=', 'service_area'),
        ('service_commission_source', '!=', 'from_parts'),
        ('technician_commission_distribution', '=', 'by_part'),
    ])
    if not areas:
        return
    areas.write({'technician_commission_distribution': 'equal'})
    ledger = env['wof.commission.engine']._wof_ledger()
    pending = ledger.search([('entry_type', '=', 'normal'), ('state', '=', 'pending'),
                             ('part_line_id', '!=', False)])
    for line in pending.line_id:
        if line.film_category_id not in areas.header_id or line.car_part_id not in areas.car_part_id:
            continue
        if ledger.search_count([('line_id', '=', line.id), ('state', 'in', ('approved', 'paid'))]):
            continue
        pending.filtered(lambda entry: entry.line_id == line).write(
            {'state': 'replaced', 'source': 'المنطقة توزع عمولتها على كل فنييها'})
        line._wof_engine_lines()._wof_commission_sync(source='المنطقة توزع عمولتها على كل فنييها')
