# -*- coding: utf-8 -*-
"""Remove the old user-form view of «مركز العناية» before the module loads.

Its fields (wof_stock_location_id, wof_picking_type_id) were removed: the
stock place now comes from yousentech_inventory_default. Odoo rebuilds the
user form while loading the security groups, before it deletes obsolete
views, so the old view must go first or the upgrade fails with «Field
"wof_picking_type_id" does not exist in model "res.users"». Idempotent.
"""


def migrate(cr, version):
    cr.execute("""
        SELECT res_id FROM ir_model_data
         WHERE module = 'yousentech_wo_v4' AND name = 'view_users_form_wof_stock' AND model = 'ir.ui.view'
    """)
    view_ids = [row[0] for row in cr.fetchall()]
    if view_ids:
        # Views inheriting from it (none expected) go with it.
        cr.execute("DELETE FROM ir_ui_view WHERE inherit_id = ANY(%s)", (view_ids,))
        cr.execute("DELETE FROM ir_ui_view WHERE id = ANY(%s)", (view_ids,))
    cr.execute("""
        DELETE FROM ir_model_data
         WHERE module = 'yousentech_wo_v4' AND name = 'view_users_form_wof_stock' AND model = 'ir.ui.view'
    """)
