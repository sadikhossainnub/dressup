# Copyright (c) 2026, DressUp and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.utils import add_days, add_years, cint, date_diff, flt, getdate

# Document Type ম্যাপিং (whitelist হিসেবে ব্যবহৃত)
DOCTYPE_CONFIG = {
    "Sales Order": {
        "item_table": "Sales Order Item",
        "date_field": "transaction_date",
        "has_return": False,
        "has_closed_status": True,
    },
    "Delivery Note": {
        "item_table": "Delivery Note Item",
        "date_field": "posting_date",
        "has_return": True,
        "has_closed_status": False,
    },
    "Sales Invoice": {
        "item_table": "Sales Invoice Item",
        "date_field": "posting_date",
        "has_return": True,
        "has_closed_status": False,
    },
}

# Group By ম্যাপিং (whitelist হিসেবে ব্যবহৃত)
GROUP_BY_CONFIG = {
    "Customer": {
        "level": "document",
        "label": "Customer",
        "link_doctype": "Customer",
        "expr": "p.customer",
        "filter_field": "customer",
    },
    "Customer Group": {
        "level": "document",
        "label": "Customer Group",
        "link_doctype": "Customer Group",
        "expr": "COALESCE(NULLIF(c.customer_group, ''), p.customer_group, 'Not Set')",
        "filter_field": "customer_group",
    },
    "Territory": {
        "level": "document",
        "label": "Territory",
        "link_doctype": "Territory",
        "expr": "COALESCE(NULLIF(p.territory, ''), NULLIF(c.territory, ''), 'Not Set')",
        "filter_field": "territory",
    },
    "Cost Center": {
        "level": "document",
        "label": "Cost Center",
        "link_doctype": "Cost Center",
        "expr": "COALESCE(NULLIF(p.cost_center, ''), 'Not Set')",
        "filter_field": "cost_center",
    },
    "Item Group": {
        "level": "item",
        "label": "Item Group",
        "link_doctype": "Item Group",
        "expr": "COALESCE(NULLIF(i.item_group, ''), 'Not Set')",
    },
    "Item": {
        "level": "item",
        "label": "Item",
        "link_doctype": "Item",
        "expr": "i.item_code",
    },
    "Brand": {
        "level": "item",
        "label": "Brand",
        "link_doctype": "Brand",
        "expr": "COALESCE(NULLIF(i.brand, ''), 'Not Set')",
    },
    "Warehouse": {
        "level": "item",
        "label": "Warehouse",
        "link_doctype": "Warehouse",
        "expr": "COALESCE(NULLIF(i.warehouse, ''), 'Not Set')",
    },
    "Sales Person": {
        "level": "sales_team",
        "label": "Sales Person",
        "link_doctype": "Sales Person",
        "expr": "COALESCE(NULLIF(st.sales_person, ''), 'Unassigned')",
    },
}

# Period অনুযায়ী SQL তারিখ ফরম্যাট ম্যাপিং
PERIOD_CONFIG = {
    "Daily": "DATE_FORMAT(p.{date_field}, '%%Y-%%m-%%d')",
    "Weekly": "DATE_FORMAT(p.{date_field}, '%%x-W%%v')",
    "Monthly": "DATE_FORMAT(p.{date_field}, '%%Y-%%m')",
    "Quarterly": "CONCAT(YEAR(p.{date_field}), '-Q', QUARTER(p.{date_field}))",
    "Yearly": "DATE_FORMAT(p.{date_field}, '%%Y')",
}

# Docstatus ম্যাপিং (whitelist হিসেবে ব্যবহৃত)
DOCSTATUS_MAP = {
    "Submitted": (1,),
    "Draft": (0,),
    "Cancelled": (2,),
    "All": (0, 1, 2),
}


def execute(filters=None):
    filters = frappe._dict(filters or {})
    document_type, group_by, period, compare_with = validate_filters(filters)
    company_currency = get_company_currency(filters)

    columns = get_columns(group_by, compare_with)
    data = get_data(filters, document_type, group_by, period, company_currency)

    if not data:
        return columns, [], None, None, []

    if compare_with != "None":
        apply_comparison(data, filters, document_type, group_by, period, compare_with, company_currency)

    # Top N ফিল্টার (Total Discount অনুযায়ী শীর্ষ N রো)
    top_n = cint(filters.get("top_n"))
    if top_n > 0:
        data = sorted(data, key=lambda r: -flt(r.get("total_discount")))[:top_n]

    chart = get_chart_data(data, document_type, filters.get("chart_type") or "Bar")
    report_summary = get_report_summary(data, company_currency)
    message = _("Showing {0} discount summary from <b>{1}</b> grouped by <b>{2}</b>").format(
        frappe.utils.escape_html(period.lower()),
        frappe.utils.escape_html(document_type),
        frappe.utils.escape_html(group_by),
    )

    return columns, data, message, chart, report_summary


def validate_filters(filters):
    """Document Type, Group By, Period whitelist এবং তারিখের সীমা যাচাই করে।"""
    document_type = filters.get("document_type") or "Sales Invoice"
    if document_type not in DOCTYPE_CONFIG:
        frappe.throw(_("Invalid Document Type: {0}").format(document_type))

    group_by = filters.get("group_by") or "Customer"
    if group_by not in GROUP_BY_CONFIG:
        frappe.throw(_("Invalid Group By: {0}").format(group_by))

    period = filters.get("period") or "Monthly"
    if period not in PERIOD_CONFIG:
        frappe.throw(_("Invalid Period: {0}").format(period))

    compare_with = filters.get("compare_with") or "None"
    if compare_with not in ("None", "Previous Period", "Same Period Last Year"):
        frappe.throw(_("Invalid Compare With option: {0}").format(compare_with))

    docstatus_label = filters.get("docstatus") or "Submitted"
    if docstatus_label not in DOCSTATUS_MAP:
        frappe.throw(_("Invalid Docstatus: {0}").format(docstatus_label))

    if filters.get("from_date") and filters.get("to_date"):
        if getdate(filters.from_date) > getdate(filters.to_date):
            frappe.throw(_("From Date cannot be greater than To Date."))

    return document_type, group_by, period, compare_with


def get_company_currency(filters):
    """নির্বাচিত কোম্পানির default currency রিটার্ন করে।"""
    company = filters.get("company") or frappe.defaults.get_user_default("Company")
    if company:
        currency = frappe.get_cached_value("Company", company, "default_currency")
        if currency:
            return currency
    return frappe.db.get_single_value("Global Defaults", "default_currency") or "BDT"


def get_columns(group_by, compare_with):
    group_cfg = GROUP_BY_CONFIG[group_by]

    columns = [
        {
            "label": _("Period"),
            "fieldname": "period",
            "fieldtype": "Data",
            "width": 100,
        },
        {
            "label": _(group_cfg["label"]),
            "fieldname": "group_value",
            "fieldtype": "Link",
            "options": group_cfg["link_doctype"],
            "width": 170,
        },
    ]

    if group_by == "Customer":
        columns.append(
            {
                "label": _("Customer Name"),
                "fieldname": "customer_name",
                "fieldtype": "Data",
                "width": 170,
            }
        )

    columns.extend(
        [
            {
                "label": _("Document Count"),
                "fieldname": "document_count",
                "fieldtype": "Int",
                "width": 120,
            },
            {
                "label": _("Document ID"),
                "fieldname": "document_ids",
                "fieldtype": "Data",
                "width": 220,
            },
            {
                "label": _("Gross Amount"),
                "fieldname": "gross_amount",
                "fieldtype": "Currency",
                "options": "currency",
                "width": 140,
            },
            {
                "label": _("Document Discount"),
                "fieldname": "document_discount",
                "fieldtype": "Currency",
                "options": "currency",
                "width": 140,
            },
            {
                "label": _("Item Discount"),
                "fieldname": "item_discount",
                "fieldtype": "Currency",
                "options": "currency",
                "width": 140,
            },
            {
                "label": _("Total Discount"),
                "fieldname": "total_discount",
                "fieldtype": "Currency",
                "options": "currency",
                "width": 140,
            },
            {
                "label": _("Net Amount"),
                "fieldname": "net_amount",
                "fieldtype": "Currency",
                "options": "currency",
                "width": 140,
            },
            {
                "label": _("Discount %"),
                "fieldname": "discount_percent",
                "fieldtype": "Percent",
                "width": 110,
            },
        ]
    )

    if compare_with != "None":
        columns.extend(
            [
                {
                    "label": _("Previous Discount"),
                    "fieldname": "previous_discount",
                    "fieldtype": "Currency",
                    "options": "currency",
                    "width": 140,
                },
                {
                    "label": _("Difference"),
                    "fieldname": "difference",
                    "fieldtype": "Currency",
                    "options": "currency",
                    "width": 130,
                },
                {
                    "label": _("Growth %"),
                    "fieldname": "growth_percent",
                    "fieldtype": "Percent",
                    "width": 110,
                },
            ]
        )

    return columns


def build_common_conditions(filters, document_type, date_field, group_level):
    """সব ডিসকাউন্ট কোয়েরির জন্য parameterized WHERE ক্লজ ও User Permission তৈরি করে।"""
    config = DOCTYPE_CONFIG[document_type]
    docstatus_label = filters.get("docstatus") or "Submitted"
    conditions = ["p.docstatus IN %(docstatus_values)s"]
    values = {
        "document_type": document_type,
        "docstatus_values": DOCSTATUS_MAP[docstatus_label],
    }

    if filters.get("company"):
        conditions.append("p.company = %(company)s")
        values["company"] = filters.get("company")

    if filters.get("from_date"):
        conditions.append(f"p.{date_field} >= %(from_date)s")
        values["from_date"] = filters.get("from_date")

    if filters.get("to_date"):
        conditions.append(f"p.{date_field} <= %(to_date)s")
        values["to_date"] = filters.get("to_date")

    if filters.get("customer"):
        conditions.append("p.customer = %(customer)s")
        values["customer"] = filters.get("customer")

    if filters.get("customer_group"):
        conditions.append("COALESCE(NULLIF(c.customer_group, ''), p.customer_group) = %(customer_group)s")
        values["customer_group"] = filters.get("customer_group")

    if config["has_return"] and not filters.get("include_returns"):
        conditions.append("COALESCE(p.is_return, 0) = 0")

    if config["has_closed_status"] and filters.get("exclude_closed"):
        conditions.append("p.status != 'Closed'")

    # Company এবং Customer Group-এর User Permission প্রয়োগ
    user_perms = frappe.defaults.get_user_permissions(frappe.session.user)
    allowed_companies = [d.doc for d in user_perms.get("Company", [])]
    if allowed_companies:
        conditions.append("p.company IN %(allowed_companies)s")
        values["allowed_companies"] = tuple(allowed_companies)

    allowed_cgroups = [d.doc for d in user_perms.get("Customer Group", [])]
    if allowed_cgroups:
        conditions.append(
            "COALESCE(NULLIF(c.customer_group, ''), p.customer_group) IN %(allowed_cgroups)s"
        )
        values["allowed_cgroups"] = tuple(allowed_cgroups)

    # Sales Person ফিল্টার (duplicate এড়াতে document/item লেভেলে EXISTS ব্যবহার)
    if filters.get("sales_person"):
        values["sales_person"] = filters.get("sales_person")
        if group_level == "sales_team":
            conditions.append("st.sales_person = %(sales_person)s")
        else:
            conditions.append(
                "EXISTS (SELECT 1 FROM `tabSales Team` st_f "
                "WHERE st_f.parent = p.name AND st_f.parenttype = %(document_type)s "
                "AND st_f.sales_person = %(sales_person)s)"
            )

    # Item Group ফিল্টার
    item_table = config["item_table"]
    if filters.get("item_group"):
        values["item_group"] = filters.get("item_group")
        if group_level == "item":
            conditions.append("i.item_group = %(item_group)s")
        else:
            conditions.append(
                f"EXISTS (SELECT 1 FROM `tab{item_table}` it_f "
                "WHERE it_f.parent = p.name AND it_f.item_group = %(item_group)s)"
            )

    return " AND ".join(conditions), values


def get_data(filters, document_type, group_by, period, company_currency):
    doc_cfg = DOCTYPE_CONFIG[document_type]
    group_cfg = GROUP_BY_CONFIG[group_by]
    item_table = doc_cfg["item_table"]
    date_field = doc_cfg["date_field"]
    period_expr = PERIOD_CONFIG[period].format(date_field=date_field)

    where_clause, values = build_common_conditions(
        filters, document_type, date_field, group_cfg["level"]
    )

    # Item-level subquery: price_list_rate 0 হলে নেগেটিভ ডিসকাউন্ট এড়াতে guard রাখা হয়েছে
    item_group_subfilter = "WHERE item_group = %(item_group)s" if filters.get("item_group") else ""

    if group_cfg["level"] == "item":
        # Item-level grouping: document-level base_discount_amount প্রতিটি item-এর net amount অনুপাতে ভাগ হয়
        query = f"""
            SELECT
                {period_expr} AS period,
                {group_cfg["expr"]} AS group_value,
                COUNT(DISTINCT p.name) AS document_count,
                GROUP_CONCAT(DISTINCT p.name ORDER BY p.name SEPARATOR ', ') AS document_ids,
                SUM(
                    CASE WHEN COALESCE(i.base_price_list_rate, 0) > 0
                        THEN i.base_price_list_rate * COALESCE(i.qty, 0)
                        ELSE COALESCE(i.base_rate, 0) * COALESCE(i.qty, 0)
                    END
                ) AS gross_amount,
                SUM(
                    CASE
                        WHEN pt.total_item_net > 0
                            THEN COALESCE(p.base_discount_amount, 0) * (COALESCE(i.base_net_amount, 0) / pt.total_item_net)
                        WHEN pt.item_count > 0
                            THEN COALESCE(p.base_discount_amount, 0) / pt.item_count
                        ELSE 0
                    END
                ) AS document_discount,
                SUM(
                    CASE WHEN COALESCE(i.base_price_list_rate, 0) > 0
                        THEN (i.base_price_list_rate - COALESCE(i.base_rate, 0)) * COALESCE(i.qty, 0)
                        ELSE 0
                    END
                ) AS item_discount,
                SUM(COALESCE(i.base_net_amount, 0)) AS net_amount
            FROM `tab{document_type}` p
            INNER JOIN `tab{item_table}` i
                ON i.parent = p.name
            LEFT JOIN `tabCustomer` c
                ON c.name = p.customer
            INNER JOIN (
                SELECT
                    parent,
                    SUM(COALESCE(base_net_amount, 0)) AS total_item_net,
                    COUNT(*) AS item_count
                FROM `tab{item_table}`
                GROUP BY parent
            ) pt
                ON pt.parent = p.name
            WHERE {where_clause}
            GROUP BY {period_expr}, {group_cfg["expr"]}
        """

    elif group_cfg["level"] == "sales_team":
        # Sales Person grouping: item_agg আগে parent অনুযায়ী sum করা হয়, তারপর allocated_percentage দিয়ে ভাগ হয়
        query = f"""
            SELECT
                {period_expr} AS period,
                {group_cfg["expr"]} AS group_value,
                COUNT(DISTINCT p.name) AS document_count,
                GROUP_CONCAT(DISTINCT p.name ORDER BY p.name SEPARATOR ', ') AS document_ids,
                SUM(COALESCE(ia.item_gross, 0) * COALESCE(st.allocated_percentage, 100) / 100.0) AS gross_amount,
                SUM(COALESCE(p.base_discount_amount, 0) * COALESCE(st.allocated_percentage, 100) / 100.0) AS document_discount,
                SUM(COALESCE(ia.item_discount, 0) * COALESCE(st.allocated_percentage, 100) / 100.0) AS item_discount,
                SUM(COALESCE(ia.item_net, 0) * COALESCE(st.allocated_percentage, 100) / 100.0) AS net_amount
            FROM `tab{document_type}` p
            LEFT JOIN `tabSales Team` st
                ON st.parent = p.name AND st.parenttype = %(document_type)s
            LEFT JOIN `tabCustomer` c
                ON c.name = p.customer
            LEFT JOIN (
                SELECT
                    parent,
                    SUM(
                        CASE WHEN COALESCE(base_price_list_rate, 0) > 0
                            THEN base_price_list_rate * COALESCE(qty, 0)
                            ELSE COALESCE(base_rate, 0) * COALESCE(qty, 0)
                        END
                    ) AS item_gross,
                    SUM(
                        CASE WHEN COALESCE(base_price_list_rate, 0) > 0
                            THEN (base_price_list_rate - COALESCE(base_rate, 0)) * COALESCE(qty, 0)
                            ELSE 0
                        END
                    ) AS item_discount,
                    SUM(COALESCE(base_net_amount, 0)) AS item_net
                FROM `tab{item_table}`
                {item_group_subfilter}
                GROUP BY parent
            ) ia
                ON ia.parent = p.name
            WHERE {where_clause}
            GROUP BY {period_expr}, {group_cfg["expr"]}
        """

    else:
        # Document-level grouping (Customer, Customer Group, Territory, Cost Center)
        customer_name_select = "MAX(p.customer_name) AS customer_name," if group_by == "Customer" else ""
        query = f"""
            SELECT
                {period_expr} AS period,
                {group_cfg["expr"]} AS group_value,
                {customer_name_select}
                COUNT(DISTINCT p.name) AS document_count,
                GROUP_CONCAT(DISTINCT p.name ORDER BY p.name SEPARATOR ', ') AS document_ids,
                SUM(COALESCE(ia.item_gross, 0)) AS gross_amount,
                SUM(COALESCE(p.base_discount_amount, 0)) AS document_discount,
                SUM(COALESCE(ia.item_discount, 0)) AS item_discount,
                SUM(COALESCE(ia.item_net, 0)) AS net_amount
            FROM `tab{document_type}` p
            LEFT JOIN `tabCustomer` c
                ON c.name = p.customer
            LEFT JOIN (
                SELECT
                    parent,
                    SUM(
                        CASE WHEN COALESCE(base_price_list_rate, 0) > 0
                            THEN base_price_list_rate * COALESCE(qty, 0)
                            ELSE COALESCE(base_rate, 0) * COALESCE(qty, 0)
                        END
                    ) AS item_gross,
                    SUM(
                        CASE WHEN COALESCE(base_price_list_rate, 0) > 0
                            THEN (base_price_list_rate - COALESCE(base_rate, 0)) * COALESCE(qty, 0)
                            ELSE 0
                        END
                    ) AS item_discount,
                    SUM(COALESCE(base_net_amount, 0)) AS item_net
                FROM `tab{item_table}`
                {item_group_subfilter}
                GROUP BY parent
            ) ia
                ON ia.parent = p.name
            WHERE {where_clause}
            GROUP BY {period_expr}, {group_cfg["expr"]}
        """

    # Min Discount % থাকলে parameterized HAVING ক্লজ যোগ করা
    min_disc_pct = filters.get("min_discount_percent")
    if min_disc_pct not in (None, ""):
        values["min_discount_percent"] = flt(min_disc_pct)
        query += """
            HAVING (
                CASE WHEN gross_amount > 0
                    THEN ((document_discount + item_discount) / gross_amount * 100.0)
                    ELSE 0
                END
            ) >= %(min_discount_percent)s
        """

    rows = frappe.db.sql(query, values, as_dict=True)

    for row in rows:
        gross_amount = flt(row.gross_amount)
        doc_discount = flt(row.document_discount)
        item_discount = flt(row.item_discount)
        total_discount = doc_discount + item_discount

        row["gross_amount"] = gross_amount
        row["document_discount"] = doc_discount
        row["item_discount"] = item_discount
        row["total_discount"] = total_discount
        row["net_amount"] = flt(row.net_amount)
        row["discount_percent"] = (total_discount / gross_amount * 100.0) if gross_amount else 0.0
        row["currency"] = company_currency

    rows.sort(key=lambda r: (r["period"] or "", -flt(r["total_discount"])))
    return rows


def apply_comparison(data, filters, document_type, group_by, period, compare_with, company_currency):
    """Previous Period বা Same Period Last Year-এর সাথে তুলনা করে।"""
    if not (filters.get("from_date") and filters.get("to_date")):
        return

    from_date = getdate(filters.from_date)
    to_date = getdate(filters.to_date)

    if compare_with == "Same Period Last Year":
        prev_from = add_years(from_date, -1)
        prev_to = add_years(to_date, -1)
    else:
        days_span = date_diff(to_date, from_date) + 1
        prev_to = add_days(from_date, -1)
        prev_from = add_days(prev_to, -(days_span - 1))

    prev_filters = frappe._dict(filters.copy())
    prev_filters["from_date"] = str(prev_from)
    prev_filters["to_date"] = str(prev_to)
    prev_filters["min_discount_percent"] = None  # তুলনার জন্য আগের সব রো আনা

    prev_rows = get_data(prev_filters, document_type, group_by, period, company_currency)

    # পিরিয়ড অনুযায়ী এবং group অনুযায়ী ম্যাপ তৈরি
    curr_periods = sorted({r["period"] for r in data if r.get("period")})
    prev_periods = sorted({r["period"] for r in prev_rows if r.get("period")})

    prev_by_period_group = {}
    prev_by_group = {}
    for r in prev_rows:
        p_key = (r.get("period"), r.get("group_value"))
        prev_by_period_group[p_key] = prev_by_period_group.get(p_key, 0.0) + flt(r.get("total_discount"))
        g_key = r.get("group_value")
        prev_by_group[g_key] = prev_by_group.get(g_key, 0.0) + flt(r.get("total_discount"))

    period_map = {}
    if len(curr_periods) == len(prev_periods):
        period_map = dict(zip(curr_periods, prev_periods))

    for row in data:
        g_val = row.get("group_value")
        if row.get("period") in period_map:
            prev_disc = flt(prev_by_period_group.get((period_map[row["period"]], g_val), 0.0))
        elif len(curr_periods) == 1:
            prev_disc = flt(prev_by_group.get(g_val, 0.0))
        else:
            prev_disc = 0.0

        curr_disc = flt(row.get("total_discount"))
        diff = curr_disc - prev_disc
        growth = (diff / prev_disc * 100.0) if prev_disc else 0.0

        row["previous_discount"] = prev_disc
        row["difference"] = diff
        row["growth_percent"] = growth


def get_chart_data(data, document_type, chart_type):
    """নির্বাচিত Chart Type (Bar / Line / Pie) অনুযায়ী চার্ট তৈরি করে।"""
    if chart_type == "Pie":
        group_totals = {}
        for row in data:
            label = row.get("group_value") or "Not Set"
            group_totals[label] = group_totals.get(label, 0.0) + flt(row.get("total_discount"))

        sorted_groups = sorted(group_totals.items(), key=lambda x: -x[1])
        top_10 = sorted_groups[:10]
        others_total = sum(v for _, v in sorted_groups[10:])

        labels = [k for k, _ in top_10]
        values = [flt(v, 2) for _, v in top_10]
        if others_total > 0:
            labels.append(_("Others"))
            values.append(flt(others_total, 2))

        return {
            "data": {
                "labels": labels,
                "datasets": [{"name": _("Total Discount ({0})").format(document_type), "values": values}],
            },
            "type": "pie",
        }

    period_gross = {}
    period_discount = {}
    for row in data:
        p = row.get("period")
        if not p:
            continue
        period_gross[p] = period_gross.get(p, 0.0) + flt(row.get("gross_amount"))
        period_discount[p] = period_discount.get(p, 0.0) + flt(row.get("total_discount"))

    labels = sorted(period_gross.keys())
    return {
        "data": {
            "labels": labels,
            "datasets": [
                {
                    "name": _("Gross Amount ({0})").format(document_type),
                    "values": [flt(period_gross[m], 2) for m in labels],
                },
                {
                    "name": _("Total Discount ({0})").format(document_type),
                    "values": [flt(period_discount[m], 2) for m in labels],
                },
            ],
        },
        "type": "line" if chart_type == "Line" else "bar",
        "colors": ["#94A3B8", "#4F46E5"],
    }


def get_report_summary(data, company_currency):
    """রিপোর্টের ওপরে Summary Card তৈরি করে।"""
    total_gross = sum(flt(r.get("gross_amount")) for r in data)
    total_discount = sum(flt(r.get("total_discount")) for r in data)
    avg_discount_pct = (total_discount / total_gross * 100.0) if total_gross else 0.0

    return [
        {
            "value": total_gross,
            "label": _("Total Gross"),
            "datatype": "Currency",
            "currency": company_currency,
        },
        {
            "value": total_discount,
            "label": _("Total Discount"),
            "datatype": "Currency",
            "currency": company_currency,
            "indicator": "Red",
        },
        {
            "value": flt(avg_discount_pct, 2),
            "label": _("Average Discount %"),
            "datatype": "Percent",
            "indicator": "Orange" if avg_discount_pct > 10 else "Green",
        },
    ]
