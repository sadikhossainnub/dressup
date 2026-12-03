frappe.pages["fix-attendance"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({
		parent: wrapper,
		title: __("Fix Attendance"),
		single_column: true,
	});

	$(wrapper).find(".layout-main-section").addClass("fix-attendance-page");
	wrapper.fix_attendance = new FixAttendancePage(wrapper, page);
};

class FixAttendancePage {
	constructor(wrapper, page) {
		this.wrapper = $(wrapper);
		this.page = page;
		this.state = {
			result: null,
			active_tab: "to_fix",
			search: "",
			fixed_rows: {},
		};
		this.setup_actions();
		this.setup_filters();
		this.setup_body();
		this.toggle_department_filter();
	}

	setup_actions() {
		this.page.set_primary_action(__("Scan / Preview"), () => this.run_check(1), "search");

		this.$fix_all_btn = this.page.set_secondary_action(__("Fix All"), () => {
			this.confirm_and_fix_all();
		});

		this.page.add_inner_button(__("Attendance List"), () => {
			frappe.set_route("List", "Attendance");
		});
	}

	setup_filters() {
		const today = frappe.datetime.get_today();
		const seven_days_ago = frappe.datetime.add_days(today, -7);

		this.filters = {};

		this.filters.mode = this.page.add_field({
			fieldname: "mode",
			label: __("Mode"),
			fieldtype: "Select",
			options: [
				"Fix All Attendance by Checkins",
				"Recheck All Absent Records",
				"Recheck Skipped Checkins Only",
			],
			default: "Fix All Attendance by Checkins",
			change: () => this.toggle_department_filter(),
		});

		this.filters.from_date = this.page.add_field({
			fieldname: "from_date",
			label: __("From Date"),
			fieldtype: "Date",
			default: seven_days_ago,
			reqd: 1,
		});

		this.filters.to_date = this.page.add_field({
			fieldname: "to_date",
			label: __("To Date"),
			fieldtype: "Date",
			default: today,
			reqd: 1,
		});

		this.filters.employee = this.page.add_field({
			fieldname: "employee",
			label: __("Employee"),
			fieldtype: "Link",
			options: "Employee",
		});

		this.filters.department = this.page.add_field({
			fieldname: "department",
			label: __("Department"),
			fieldtype: "Link",
			options: "Department",
		});

		this.filters.shift_type = this.page.add_field({
			fieldname: "shift_type",
			label: __("Shift Type"),
			fieldtype: "Link",
			options: "Shift Type",
		});
	}

	toggle_department_filter() {
		const is_fix_all = this.get_filter_value("mode") === "Fix All Attendance by Checkins";
		if (this.filters.department && this.filters.department.$wrapper) {
			this.filters.department.$wrapper.toggle(is_fix_all);
		}
	}

	get_filter_value(name) {
		return this.filters[name] ? this.filters[name].get_value() : "";
	}

	get_filter_values() {
		const mode = this.get_filter_value("mode") || "Fix All Attendance by Checkins";
		const from_date = this.get_filter_value("from_date");
		const to_date = this.get_filter_value("to_date");

		if (!from_date || !to_date) {
			frappe.msgprint(__("Please select both From Date and To Date."));
			return null;
		}
		if (from_date > to_date) {
			frappe.msgprint(__("From Date cannot be after To Date."));
			return null;
		}

		return {
			mode,
			from_date,
			to_date,
			employee: this.get_filter_value("employee") || undefined,
			department: this.get_filter_value("department") || undefined,
			shift_type: this.get_filter_value("shift_type") || undefined,
		};
	}

	setup_body() {
		this.$container = this.wrapper.find(".layout-main-section").empty();
		this.$results = $(`<div class="fa-results-root"></div>`).appendTo(this.$container);
		this.render_initial_state();
	}

	render_initial_state() {
		this.$results.html(`
			<div class="fa-empty-state">
				<i class="fa fa-calendar-check-o fa-3x text-muted mb-3"></i>
				<h4>${__("Attendance Fixer")}</h4>
				<p class="mb-2">
					${__("Select a date range and optional filters above, then click <strong>Scan / Preview</strong> to inspect attendance mismatches.")}
				</p>
				<p class="text-muted small mb-0">
					${__("Updates submitted Attendance records in-place from Employee Checkins without cancelling documents.")}
				</p>
			</div>
		`);
	}

	confirm_and_fix_all() {
		const values = this.get_filter_values();
		if (!values) return;

		const pending_count =
			this.state.result && this.state.result.dry_run && Array.isArray(this.state.result.to_fix)
				? this.state.result.to_fix.length
				: null;

		const msg =
			pending_count !== null
				? __("Update {0} attendance record(s) in-place for {1} to {2}?", [
						pending_count,
						frappe.datetime.str_to_user(values.from_date),
						frappe.datetime.str_to_user(values.to_date),
				  ])
				: __("Scan and fix matching attendance records in-place for {0} to {1}?", [
						frappe.datetime.str_to_user(values.from_date),
						frappe.datetime.str_to_user(values.to_date),
				  ]);

		frappe.confirm(msg, () => this.run_check(0));
	}

	run_check(dry_run) {
		const values = this.get_filter_values();
		if (!values) return;

		let method = "dressup.skipped_attendance.recheck_all_attendance";
		let args = {
			from_date: values.from_date,
			to_date: values.to_date,
			employee: values.employee,
			shift_type: values.shift_type,
			dry_run: dry_run ? 1 : 0,
		};

		if (values.mode === "Fix All Attendance by Checkins") {
			args.department = values.department;
		} else {
			method = "dressup.skipped_attendance.recheck_skipped_attendance";
			args.check_all = values.mode === "Recheck All Absent Records" ? 1 : 0;
		}

		frappe.call({
			method,
			args,
			freeze: true,
			freeze_message: dry_run
				? __("Scanning attendance records…")
				: __("Updating attendance records in-place…"),
			callback: (r) => {
				if (!r.message) return;
				this.state.result = r.message;
				this.state.fixed_rows = {};
				this.state.search = "";

				if (r.message.to_fix && r.message.to_fix.length) {
					this.state.active_tab = "to_fix";
				} else if (r.message.failed && r.message.failed.length) {
					this.state.active_tab = "failed";
				} else {
					this.state.active_tab = "untouched";
				}

				this.render_results();

				if (!dry_run) {
					const fixed_count = (r.message.to_fix || []).length;
					frappe.show_alert({
						message: __("Updated {0} attendance record(s).", [fixed_count]),
						indicator: "green",
					});
				}
			},
		});
	}

	render_results() {
		const res = this.state.result;
		if (!res) {
			this.render_initial_state();
			return;
		}

		const esc = frappe.utils.escape_html;
		const to_fix = res.to_fix || [];
		const untouched = res.untouched || [];
		const failed = res.failed || [];
		const is_dry_run = Boolean(res.dry_run);

		const to_fix_label = is_dry_run ? __("To Fix") : __("Fixed");
		const untouched_label = __("Already Correct");
		const failed_label = __("Failed");

		const active = this.state.active_tab;

		let html = `
			<div class="fa-summary-grid">
				<div class="fa-kpi-card ${active === "to_fix" ? "active" : ""}" data-tab="to_fix">
					<div class="fa-kpi-label">${esc(to_fix_label)}</div>
					<div class="fa-kpi-value text-green">${to_fix.length}</div>
				</div>
				<div class="fa-kpi-card ${active === "untouched" ? "active" : ""}" data-tab="untouched">
					<div class="fa-kpi-label">${esc(untouched_label)}</div>
					<div class="fa-kpi-value text-blue">${untouched.length}</div>
				</div>
				<div class="fa-kpi-card ${active === "failed" ? "active" : ""}" data-tab="failed">
					<div class="fa-kpi-label">${esc(failed_label)}</div>
					<div class="fa-kpi-value text-red">${failed.length}</div>
				</div>
			</div>
		`;

		if (res.process_message) {
			html += `
				<div class="fa-info-banner">
					<span><strong>${is_dry_run ? __("Preview") : __("Completed")}:</strong> ${esc(res.process_message)}</span>
					${
						is_dry_run && to_fix.length
							? `<button class="btn btn-xs btn-primary fa-inline-fix-all">${__("Fix All ({0})", [to_fix.length])}</button>`
							: ""
					}
				</div>
			`;
		} else if (is_dry_run && to_fix.length) {
			html += `
				<div class="fa-info-banner">
					<span>${__("{0} record(s) ready to update in-place.", [to_fix.length])}</span>
					<button class="btn btn-xs btn-primary fa-inline-fix-all">${__("Fix All ({0})", [to_fix.length])}</button>
				</div>
			`;
		}

		html += `
			<div class="fa-toolbar">
				<div class="fa-tabs">
					<button type="button" class="fa-tab-btn ${active === "to_fix" ? "active" : ""}" data-tab="to_fix">
						${esc(to_fix_label)} (${to_fix.length})
					</button>
					<button type="button" class="fa-tab-btn ${active === "untouched" ? "active" : ""}" data-tab="untouched">
						${esc(untouched_label)} (${untouched.length})
					</button>
					<button type="button" class="fa-tab-btn ${active === "failed" ? "active" : ""}" data-tab="failed">
						${esc(failed_label)} (${failed.length})
					</button>
				</div>
				<input type="text" class="form-control input-sm fa-search-input"
					placeholder="${__("Filter by employee, date, status…")}"
					value="${esc(this.state.search)}">
			</div>
			<div class="fa-table-container"></div>
		`;

		this.$results.html(html);
		this.bind_result_events();
		this.render_table();
	}

	bind_result_events() {
		this.$results.find(".fa-kpi-card, .fa-tab-btn").on("click", (e) => {
			const tab = $(e.currentTarget).data("tab");
			if (tab && tab !== this.state.active_tab) {
				this.state.active_tab = tab;
				this.render_results();
			}
		});

		this.$results.find(".fa-inline-fix-all").on("click", () => {
			this.confirm_and_fix_all();
		});

		this.$results.find(".fa-search-input").on("input", (e) => {
			this.state.search = (e.target.value || "").trim().toLowerCase();
			this.render_table();
		});
	}

	render_table() {
		const res = this.state.result;
		const rows = (res && res[this.state.active_tab]) || [];
		const q = this.state.search;
		const filtered = q
			? rows.filter((r) => {
					const haystack = [
						r.employee,
						r.employee_name,
						r.date,
						r.attendance,
						r.status,
					]
						.join(" ")
						.toLowerCase();
					return haystack.includes(q);
			  })
			: rows;

		const $container = this.$results.find(".fa-table-container");
		if (!filtered.length) {
			$container.html(`
				<div class="fa-empty-state">
					<p class="mb-0">${__("No records in this category.")}</p>
				</div>
			`);
			return;
		}

		const esc = frappe.utils.escape_html;
		const show_single_action = Boolean(res.dry_run) && this.state.active_tab === "to_fix";

		let body = "";
		filtered.forEach((row, idx) => {
			const row_key = `${row.employee}__${row.date}__${row.attendance || ""}`;
			const fixed_info = this.state.fixed_rows[row_key];

			const emp_link = `<a href="/app/employee/${encodeURIComponent(row.employee)}" target="_blank">${esc(row.employee)}</a>`;
			const att_link = row.attendance
				? `<a href="/app/attendance/${encodeURIComponent(row.attendance)}" target="_blank">${esc(row.attendance)}</a>`
				: `<span class="text-muted">—</span>`;

			let action_cell = "";
			if (show_single_action) {
				if (fixed_info) {
					action_cell = `<td><span class="indicator-pill green">${esc(fixed_info)}</span></td>`;
				} else if (row.attendance) {
					action_cell = `
						<td>
							<button type="button" class="btn btn-xs btn-default fa-fix-single-btn"
								data-attendance="${esc(row.attendance)}"
								data-row-key="${esc(row_key)}">
								${__("Fix")}
							</button>
						</td>`;
				} else {
					action_cell = `<td><span class="text-muted small">${__("Use Fix All")}</span></td>`;
				}
			}

			body += `
				<tr>
					<td class="text-muted">${idx + 1}</td>
					<td>${emp_link}</td>
					<td>${esc(row.employee_name || "")}</td>
					<td>${esc(row.date || "")}</td>
					<td>${esc(String(row.checkins ?? 0))}</td>
					<td>${att_link}</td>
					<td>${esc(row.status || "")}</td>
					${action_cell}
				</tr>
			`;
		});

		$container.html(`
			<div class="fa-table-wrap">
				<table class="table table-bordered table-hover">
					<thead>
						<tr>
							<th style="width: 48px;">#</th>
							<th>${__("Employee")}</th>
							<th>${__("Name")}</th>
							<th>${__("Date")}</th>
							<th>${__("Checkins")}</th>
							<th>${__("Attendance")}</th>
							<th>${__("Status / Details")}</th>
							${show_single_action ? `<th style="width: 110px;">${__("Action")}</th>` : ""}
						</tr>
					</thead>
					<tbody>${body}</tbody>
				</table>
			</div>
		`);

		if (show_single_action) {
			$container.find(".fa-fix-single-btn").on("click", (e) => {
				const $btn = $(e.currentTarget);
				const attendance_name = $btn.data("attendance");
				const row_key = $btn.data("row-key");
				this.fix_single_row(attendance_name, row_key, $btn);
			});
		}
	}

	fix_single_row(attendance_name, row_key, $btn) {
		$btn.prop("disabled", true).text(__("Fixing…"));
		frappe.call({
			method: "dressup.skipped_attendance.recheck_single_attendance",
			args: {
				attendance_name,
				dry_run: 0,
			},
			callback: (r) => {
				if (r.message && r.message.success) {
					this.state.fixed_rows[row_key] = r.message.new_status || __("Fixed");
					frappe.show_alert({
						message: r.message.message || __("Attendance updated."),
						indicator: "green",
					});
					this.render_table();
				} else {
					$btn.prop("disabled", false).text(__("Fix"));
					if (r.message && r.message.message) {
						frappe.msgprint(r.message.message);
					}
				}
			},
			error: () => {
				$btn.prop("disabled", false).text(__("Fix"));
			},
		});
	}
}
