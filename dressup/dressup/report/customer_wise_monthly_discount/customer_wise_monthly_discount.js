// Copyright (c) 2026, DressUp and contributors
// For license information, please see license.txt

frappe.query_reports["Customer Wise Monthly Discount"] = {
    filters: [
        {
            fieldname: "document_type",
            label: __("Document Type"),
            fieldtype: "Select",
            options: ["Sales Order", "Delivery Note", "Sales Invoice"],
            default: "Sales Invoice",
            reqd: 1,
        },
        {
            fieldname: "docstatus",
            label: __("Docstatus"),
            fieldtype: "Select",
            options: ["Submitted", "Draft", "Cancelled", "All"],
            default: "Submitted",
            reqd: 1,
        },
        {
            fieldname: "group_by",
            label: __("Group By"),
            fieldtype: "Select",
            options: [
                "Customer",
                "Customer Group",
                "Item Group",
                "Item",
                "Brand",
                "Sales Person",
                "Territory",
                "Warehouse",
                "Cost Center",
            ],
            default: "Customer",
            reqd: 1,
        },
        {
            fieldname: "period",
            label: __("Period"),
            fieldtype: "Select",
            options: ["Daily", "Weekly", "Monthly", "Quarterly", "Yearly"],
            default: "Monthly",
            reqd: 1,
        },
        {
            fieldname: "compare_with",
            label: __("Compare With"),
            fieldtype: "Select",
            options: ["None", "Previous Period", "Same Period Last Year"],
            default: "None",
        },
        {
            fieldname: "company",
            label: __("Company"),
            fieldtype: "Link",
            options: "Company",
            default: frappe.defaults.get_user_default("Company"),
            reqd: 1,
        },
        {
            fieldname: "from_date",
            label: __("From Date"),
            fieldtype: "Date",
            default: frappe.datetime.year_start(),
            reqd: 1,
        },
        {
            fieldname: "to_date",
            label: __("To Date"),
            fieldtype: "Date",
            default: frappe.datetime.get_today(),
            reqd: 1,
        },
        {
            fieldname: "customer",
            label: __("Customer"),
            fieldtype: "Link",
            options: "Customer",
        },
        {
            fieldname: "customer_group",
            label: __("Customer Group"),
            fieldtype: "Link",
            options: "Customer Group",
        },
        {
            fieldname: "sales_person",
            label: __("Sales Person"),
            fieldtype: "Link",
            options: "Sales Person",
        },
        {
            fieldname: "item_group",
            label: __("Item Group"),
            fieldtype: "Link",
            options: "Item Group",
        },
        {
            fieldname: "min_discount_percent",
            label: __("Min Discount %"),
            fieldtype: "Float",
        },
        {
            fieldname: "top_n",
            label: __("Top N"),
            fieldtype: "Int",
        },
        {
            fieldname: "alert_threshold",
            label: __("Alert Threshold %"),
            fieldtype: "Float",
            default: 10,
        },
        {
            fieldname: "chart_type",
            label: __("Chart Type"),
            fieldtype: "Select",
            options: ["Bar", "Line", "Pie"],
            default: "Bar",
        },
        {
            fieldname: "include_returns",
            label: __("Include Returns"),
            fieldtype: "Check",
            default: 0,
            depends_on: "eval:doc.document_type !== 'Sales Order'",
        },
        {
            fieldname: "exclude_closed",
            label: __("Exclude Closed Orders"),
            fieldtype: "Check",
            default: 1,
            depends_on: "eval:doc.document_type === 'Sales Order'",
        },
    ],

    onload: function (report) {
        // Document Count-এ ক্লিক করলে সংশ্লিষ্ট ডকুমেন্টের List View খুলবে
        $(report.page.main).on("click", ".discount-drilldown", function (e) {
            e.preventDefault();
            const period_val = $(this).attr("data-period");
            const group_val = $(this).attr("data-group");
            const doc_type = frappe.query_report.get_filter_value("document_type");
            const group_by = frappe.query_report.get_filter_value("group_by");
            const period_type = frappe.query_report.get_filter_value("period");
            const company = frappe.query_report.get_filter_value("company");
            const docstatus_label = frappe.query_report.get_filter_value("docstatus") || "Submitted";

            const docstatus_map = {
                Draft: 0,
                Submitted: 1,
                Cancelled: 2,
                All: ["in", [0, 1, 2]],
            };
            const route_filters = { docstatus: docstatus_map[docstatus_label] ?? 1 };
            if (company) route_filters.company = company;

            const date_field = doc_type === "Sales Order" ? "transaction_date" : "posting_date";
            const date_range = get_period_date_range(period_val, period_type);
            if (date_range) {
                route_filters[date_field] = ["between", [date_range.start, date_range.end]];
            }

            // Document-level group হলে সরাসরি ফিল্ড ফিল্টার যোগ করা হয়
            const doc_field_map = {
                Customer: "customer",
                "Customer Group": "customer_group",
                Territory: "territory",
                "Cost Center": "cost_center",
            };
            if (doc_field_map[group_by] && group_val && group_val !== "Not Set") {
                route_filters[doc_field_map[group_by]] = group_val;
            }

            frappe.set_route("List", doc_type, route_filters);
        });
    },

    formatter: function (value, row, column, data, default_formatter) {
        value = default_formatter(value, row, column, data);
        if (!data || !data.period) {
            return value;
        }

        // Document Count-কে ক্লিকেবল লিংকে রূপান্তর
        if (column.fieldname === "document_count" && flt(data.document_count) > 0) {
            const p = frappe.utils.escape_html(data.period || "");
            const g = frappe.utils.escape_html(data.group_value || "");
            value = `<a href="#" class="discount-drilldown" data-period="${p}" data-group="${g}">${value}</a>`;
        }

        // Document ID-গুলো কমা দিয়ে দেখানো এবং প্রতিটি ID-তে ক্লিক করলে নতুন ট্যাবে ডকুমেন্ট খোলা
        if (column.fieldname === "document_ids" && data.document_ids) {
            const doc_type = frappe.query_report.get_filter_value("document_type") || "Sales Invoice";
            const slug = frappe.router.slug(doc_type);
            value = String(data.document_ids)
                .split(",")
                .map((id) => id.trim())
                .filter(Boolean)
                .map((id) => {
                    const safe_id = frappe.utils.escape_html(id);
                    const href = `/app/${slug}/${encodeURIComponent(id)}`;
                    return `<a href="${href}" target="_blank" rel="noopener noreferrer">${safe_id}</a>`;
                })
                .join(", ");
        }

        // Alert Threshold %-এর বেশি হলে পুরো রো লাল ও bold হবে
        const threshold = flt(frappe.query_report.get_filter_value("alert_threshold") ?? 10);
        if (flt(data.discount_percent) > threshold) {
            value = `<span style="color: #dc2626; font-weight: bold;">${value}</span>`;
        }

        return value;
    },
};

function get_period_date_range(period_val, period_type) {
    if (!period_val) return null;

    if (period_type === "Daily") {
        return { start: period_val, end: period_val };
    }
    if (period_type === "Monthly") {
        const start = `${period_val}-01`;
        return { start: start, end: frappe.datetime.month_end(start) };
    }
    if (period_type === "Yearly") {
        return { start: `${period_val}-01-01`, end: `${period_val}-12-31` };
    }
    if (period_type === "Quarterly") {
        const parts = period_val.split("-Q");
        if (parts.length === 2) {
            const year = parts[0];
            const q = cint(parts[1]);
            const start_month = String((q - 1) * 3 + 1).padStart(2, "0");
            const end_month = String(q * 3).padStart(2, "0");
            const start = `${year}-${start_month}-01`;
            const end = frappe.datetime.month_end(`${year}-${end_month}-01`);
            return { start, end };
        }
    }
    if (period_type === "Weekly") {
        const match = period_val.match(/^(\d{4})-W(\d{2})$/);
        if (match) {
            const start = moment().isoWeekYear(cint(match[1])).isoWeek(cint(match[2])).startOf("isoWeek").format("YYYY-MM-DD");
            const end = moment().isoWeekYear(cint(match[1])).isoWeek(cint(match[2])).endOf("isoWeek").format("YYYY-MM-DD");
            return { start, end };
        }
    }
    return null;
}
