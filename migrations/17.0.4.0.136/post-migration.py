# -*- coding: utf-8 -*-
"""Warranty (phase 1): orders delivered before the warranty existed get their
certificate, dated at their delivery, oldest first so that a newer warranty on
the same part replaces the older one. Lines already past their end expire."""

from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    orders = env['wof.installation.order'].with_context(active_test=False).search(
        [('state', '=', 'delivered'), ('warranty_id', '=', False)], order='delivered_at, id')
    for order in orders:
        order.with_company(order.company_id)._wof_issue_warranty()
    env['wof.warranty.line']._wof_cron_expire()
