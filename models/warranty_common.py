# -*- coding: utf-8 -*-
"""Warranty constants and helpers shared by the order models and the setup
(no models here, so importing it never changes the model loading order)."""

from dateutil.relativedelta import relativedelta

from odoo import _

WARRANTY_TOKEN = object()
WARRANTY_UNITS = [('day', 'يوم'), ('month', 'شهر'), ('year', 'سنة')]
UNIT_PLURALS = {'day': 'أيام', 'month': 'أشهر', 'year': 'سنوات'}
LINE_STATES = [('active', 'ساري'), ('expired', 'منتهي'), ('replaced', 'مستبدل'), ('cancelled', 'ملغى')]
EVENT_TYPES = [
    ('issue', 'إصدار الشهادة'),
    ('replace', 'استبدال تلقائي'),
    ('restore', 'استعادة بعد إلغاء'),
    ('expire', 'انتهاء الضمان'),
    ('cancel', 'إلغاء'),
    ('claim', 'فحص مشكلة'),
    ('change', 'تغيير على الضمان'),
]
WARRANTY_DURATION_KEYS = {'warranty_custom', 'warranty_custom_period', 'warranty_custom_unit'}
GROUP_SUPERVISOR = 'yousentech_wo_v4.group_wo_warranty_supervisor'


def warranty_label(period, unit):
    period = int(period or 0)
    if not period:
        return _('بدون ضمان')
    if period == 1:
        return dict(WARRANTY_UNITS).get(unit, '')
    if period == 2:
        return {'day': 'يومان', 'month': 'شهران', 'year': 'سنتان'}.get(unit, '')
    word = UNIT_PLURALS.get(unit, '') if period <= 10 else dict(WARRANTY_UNITS).get(unit, '')
    return '%s %s' % (period, word)


def warranty_end(start, period, unit):
    period = int(period or 0)
    delta = {'day': relativedelta(days=period), 'month': relativedelta(months=period)}.get(
        unit, relativedelta(years=period))
    return start + delta

CLAIM_ISSUES = [
    ('bubbles', 'فقاعات'), ('peeling', 'تقشر / انفصال'), ('discoloration', 'تغير لون'),
    ('cracks', 'تشقق'), ('scratches', 'خدوش'), ('other', 'أخرى'),
]
GROUP_CLAIM = 'yousentech_wo_v4.group_wo_warranty_claim'
GROUP_MANAGER = 'yousentech_wo_v4.group_wo_warranty_manager'
