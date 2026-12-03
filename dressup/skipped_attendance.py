# Copyright (c) 2026, Prime Technology of Bangladesh and contributors
# For license information, please see license.txt

"""Recheck and fix Employee Checkins whose *skip_auto_attendance* flag was set
because an auto-Absent attendance already existed when late biometric punches arrived.

Key design feature:
    Does NOT cancel the Attendance record! Updates it directly in-place:
    - Status changes from Absent -> Present / Half Day
    - Working hours, in_time, out_time, shift, overtime properly calculated & saved
    - Employee Checkin records are linked to the Attendance and un-skipped
    - Full audit comment logged on the Attendance doc
    - Works even if Salary Slip is linked (no cancel errors)
"""

from __future__ import annotations

from datetime import datetime, timedelta
from itertools import groupby

import frappe
from frappe import _
from frappe.utils import add_days, cint, flt, get_datetime, getdate, today

from hrms.hr.doctype.employee_checkin.employee_checkin import (
	get_overtime_data,
	mark_attendance_and_link_log,
)
from hrms.hr.doctype.shift_assignment.shift_assignment import get_employee_shift


# ---------------------------------------------------------------------------
# Public APIs
# ---------------------------------------------------------------------------

@frappe.whitelist()
def recheck_skipped_attendance(
	shift_type: str | None = None,
	from_date: str = "",
	to_date: str = "",
	employee: str | None = None,
	dry_run: int | bool = 1,
	check_all: int | bool = 0,  # New parameter: check all attendance records, not just skipped
) -> dict:
	"""Bulk scan and update checkins in-place without cancelling Attendance.

	Can be triggered from Shift Type or Attendance List View.
	
	Args:
		check_all: If True, checks all Absent attendance records (not just skipped checkins)
	"""
	dry_run = int(dry_run)
	check_all = int(check_all)

	if shift_type:
		shift_doc = frappe.get_doc("Shift Type", shift_type)
		shift_doc.check_permission("write")
	else:
		frappe.has_permission("Attendance", "write", throw=True)

	# If check_all mode, fetch all Absent attendance records and their checkins
	if check_all:
		return _recheck_all_absent_attendance(
			shift_type, from_date, to_date, employee, dry_run
		)

	return _recheck_skipped_checkins_internal(
		shift_type, from_date, to_date, employee, dry_run
	)


def _recheck_skipped_checkins_internal(
	shift_type: str | None,
	from_date: str,
	to_date: str,
	employee: str | None,
	dry_run: int,
) -> dict:
	"""Scan skipped Employee Checkins and update/create Attendance in-place."""
	# Original logic: Fetch only skipped checkins
	logs = _get_skipped_checkins(shift_type, from_date, to_date, employee)
	if not logs:
		return {
			"dry_run": dry_run,
			"to_fix": [],
			"untouched": [],
			"failed": [],
			"process_message": _("No skipped checkins found for the given filters."),
		}

	# 2. Group by (employee, attendance_date)
	group_key = lambda log: (log.employee, getdate(log.shift_start or log.time))
	sorted_logs = sorted(logs, key=group_key)

	to_fix: list[dict] = []
	untouched: list[dict] = []
	failed: list[dict] = []

	for (emp, att_date), group_iter in groupby(sorted_logs, key=group_key):
		group_logs = list(group_iter)
		emp_name = group_logs[0].employee_name
		checkin_names = [l.name for l in group_logs]

		# Resolve shift for this group
		resolved_shift = _resolve_shift(shift_type, group_logs, emp, att_date)
		if not resolved_shift:
			failed.append(
				_row(
					emp,
					emp_name,
					att_date,
					checkin_names,
					None,
					_("Cannot determine Shift Type"),
				)
			)
			continue

		# Calculate what the attendance would be from these checkins
		(
			calc_status,
			working_hours,
			late_entry,
			early_exit,
			in_time,
			out_time,
		) = _calculate_attendance(resolved_shift, emp, att_date, group_logs)

		# Find existing attendance for this employee + date
		attendance = _get_submitted_attendance(emp, att_date)

		if not attendance:
			# No attendance existed at all
			target_remark = _("No Attendance → will mark {0} ({1}h)").format(
				calc_status, working_hours
			)
			to_fix.append(
				_row(emp, emp_name, att_date, checkin_names, None, target_remark)
			)
			if not dry_run:
				try:
					overtime_type = group_logs[0].get("overtime_type")
					mark_attendance_and_link_log(
						group_logs,
						calc_status,
						att_date,
						working_hours,
						late_entry,
						early_exit,
						in_time,
						out_time,
						resolved_shift.name,
						overtime_type,
					)
				except Exception as exc:
					failed.append(
						_row(emp, emp_name, att_date, checkin_names, None, str(exc))
					)
			continue

		# If an Attendance exists: check if it's Half Day with Other Half Absent or auto-marked Absent
		if _is_half_day_absent_other_half(attendance):
			if calc_status == "Absent":
				untouched.append(
					_row(
						emp,
						emp_name,
						att_date,
						checkin_names,
						attendance.name,
						_("Half Day (Other Half: Correctly Absent ({0}h))").format(working_hours),
					)
				)
				continue

			target_remark = _("Half Day (Other Half: Absent → will update to Present ({0}h))").format(
				working_hours
			)
			to_fix.append(
				_row(emp, emp_name, att_date, checkin_names, attendance.name, target_remark)
			)
			if not dry_run:
				try:
					_update_attendance_in_place(
						attendance.name,
						resolved_shift,
						"Half Day",
						working_hours,
						late_entry,
						early_exit,
						in_time,
						out_time,
						checkin_names,
						group_logs,
						half_day_status="Present",
					)
				except Exception as exc:
					failed.append(
						_row(emp, emp_name, att_date, checkin_names, attendance.name, str(exc))
					)
			continue

		if not _is_auto_marked_absent(attendance):
			# Present / Half Day / On Leave / manual Absent — keep untouched
			untouched.append(
				_row(
					emp,
					emp_name,
					att_date,
					checkin_names,
					attendance.name,
					_("Kept as-is ({0})").format(attendance.status),
				)
			)
			continue

		# Auto-marked Absent found — update it in-place!
		target_remark = _("Auto-Absent → will update to {0} ({1}h)").format(
			calc_status, working_hours
		)
		to_fix.append(
			_row(emp, emp_name, att_date, checkin_names, attendance.name, target_remark)
		)

		if not dry_run:
			try:
				_update_attendance_in_place(
					attendance.name,
					resolved_shift,
					calc_status,
					working_hours,
					late_entry,
					early_exit,
					in_time,
					out_time,
					checkin_names,
					group_logs,
				)
			except Exception as exc:
				failed.append(
					_row(
						emp,
						emp_name,
						att_date,
						checkin_names,
						attendance.name,
						str(exc),
					)
				)

	if not dry_run and not frappe.flags.in_test:
		frappe.db.commit()  # nosemgrep

	process_message = ""
	if dry_run:
		if to_fix:
			process_message = _(
				"{0} record(s) can be updated to Present/Half Day. Click 'Fix Now' to apply."
			).format(len(to_fix))
		else:
			process_message = _("Nothing to fix.")
	else:
		process_message = _(
			"Successfully updated {0} attendance record(s) in-place."
		).format(len(to_fix) - len(failed))

	return {
		"dry_run": dry_run,
		"to_fix": to_fix,
		"untouched": untouched,
		"failed": failed,
		"process_message": process_message,
	}


@frappe.whitelist()
def recheck_all_attendance(
	from_date: str = "",
	to_date: str = "",
	employee: str | None = None,
	department: str | None = None,
	shift_type: str | None = None,
	dry_run: int | bool = 1,
) -> dict:
	"""Recheck ALL attendance records (not just skipped) in date range and fix status based on checkins.
	
	This is more comprehensive than recheck_skipped_attendance:
	- Checks ALL submitted attendance records in date range
	- Looks for matching checkins (linked or unlinked)
	- Recalculates status, working hours, times
	- Updates if different from current status
	- Works for Absent records that should be Present/Half Day
	"""
	dry_run = int(dry_run)
	frappe.has_permission("Attendance", "write", throw=True)

	# Build filters for attendance records
	attendance_filters = {
		"docstatus": 1,
		"attendance_date": ("between", [from_date, to_date]),
	}
	if employee:
		attendance_filters["employee"] = employee
	if department:
		attendance_filters["department"] = department
	if shift_type:
		attendance_filters["shift"] = shift_type

	# Fetch all submitted attendance records in range
	attendance_records = frappe.get_all(
		"Attendance",
		filters=attendance_filters,
		fields=[
			"name",
			"employee",
			"employee_name",
			"attendance_date",
			"status",
			"half_day_status",
			"leave_application",
			"shift",
		],
		order_by="attendance_date, employee",
	)

	if not attendance_records:
		return {
			"dry_run": dry_run,
			"to_fix": [],
			"untouched": [],
			"failed": [],
			"process_message": _("No attendance records found for the given filters."),
		}

	to_fix: list[dict] = []
	untouched: list[dict] = []
	failed: list[dict] = []

	# Process each attendance record
	for att_record in attendance_records:
		emp = att_record.employee
		emp_name = att_record.employee_name
		att_date = att_record.attendance_date
		att_name = att_record.name
		current_status = att_record.status

		try:
			# Fetch all checkins for this employee on this date
			logs = frappe.get_all(
				"Employee Checkin",
				filters={
					"employee": emp,
					"time": (
						"between",
						[
							datetime.combine(getdate(att_date), datetime.min.time()),
							datetime.combine(getdate(att_date), datetime.max.time()),
						],
					),
				},
				fields=[
					"name",
					"employee",
					"employee_name",
					"shift_start",
					"shift_end",
					"shift_actual_start",
					"shift_actual_end",
					"log_type",
					"time",
					"shift",
					"device_id",
					"overtime_type",
					"skip_auto_attendance",
					"attendance",
				],
				order_by="time",
			)

			# Filter: Keep only unlinked OR linked to this specific attendance
			logs = [
				log for log in logs
				if not log.get("attendance") or log.get("attendance") == att_name
			]

			if not logs:
				# No checkins found - skip this record
				untouched.append(
					_row(
						emp,
						emp_name,
						att_date,
						[],
						att_name,
						_("No checkins found - kept as {0}").format(current_status),
					)
				)
				continue

			# Resolve shift
			resolved_shift = _resolve_shift(att_record.shift, logs, emp, att_date)
			if not resolved_shift:
				failed.append(
					_row(
						emp,
						emp_name,
						att_date,
						[l.name for l in logs],
						att_name,
						_("Cannot determine Shift Type"),
					)
				)
				continue

			# Calculate attendance from checkins
			(
				calc_status,
				working_hours,
				late_entry,
				early_exit,
				in_time,
				out_time,
			) = _calculate_attendance(resolved_shift, emp, att_date, logs)

			checkin_names = [l.name for l in logs]

			if _is_half_day_absent_other_half(att_record):
				if calc_status == "Absent":
					untouched.append(
						_row(
							emp,
							emp_name,
							att_date,
							checkin_names,
							att_name,
							_("Half Day (Other Half: Correctly Absent ({0}h))").format(working_hours),
						)
					)
					continue

				target_remark = _("Half Day (Other Half: Absent → will update to Present ({0}h))").format(
					working_hours
				)
				to_fix.append(
					_row(emp, emp_name, att_date, checkin_names, att_name, target_remark)
				)

				if not dry_run:
					try:
						_update_attendance_in_place(
							att_name,
							resolved_shift,
							"Half Day",
							working_hours,
							late_entry,
							early_exit,
							in_time,
							out_time,
							checkin_names,
							logs,
							half_day_status="Present",
						)
					except Exception as exc:
						failed.append(
							_row(
								emp,
								emp_name,
								att_date,
								checkin_names,
								att_name,
								str(exc),
							)
						)
				continue

			# Check if status needs update
			if calc_status == current_status:
				# Status is already correct
				untouched.append(
					_row(
						emp,
						emp_name,
						att_date,
						checkin_names,
						att_name,
						_("Already correct ({0}, {1}h)").format(current_status, working_hours),
					)
				)
				continue

			# Status mismatch - needs update
			target_remark = _("{0} → will update to {1} ({2}h)").format(
				current_status, calc_status, working_hours
			)
			to_fix.append(
				_row(emp, emp_name, att_date, checkin_names, att_name, target_remark)
			)

			if not dry_run:
				try:
					_update_attendance_in_place(
						att_name,
						resolved_shift,
						calc_status,
						working_hours,
						late_entry,
						early_exit,
						in_time,
						out_time,
						checkin_names,
						logs,
					)
				except Exception as exc:
					failed.append(
						_row(
							emp,
							emp_name,
							att_date,
							checkin_names,
							att_name,
							str(exc),
						)
					)

		except Exception as exc:
			failed.append(
				_row(
					emp,
					emp_name,
					att_date,
					[],
					att_name,
					_("Error: {0}").format(str(exc)),
				)
			)

	if not dry_run and not frappe.flags.in_test:
		frappe.db.commit()  # nosemgrep

	process_message = ""
	if dry_run:
		if to_fix:
			process_message = _(
				"{0} record(s) need status update based on checkins. Click 'Fix Now' to apply."
			).format(len(to_fix))
		else:
			process_message = _("All attendance records are correct.")
	else:
		process_message = _(
			"Successfully updated {0} attendance record(s) based on checkins."
		).format(len(to_fix) - len(failed))

	return {
		"dry_run": dry_run,
		"to_fix": to_fix,
		"untouched": untouched,
		"failed": failed,
		"process_message": process_message,
	}


@frappe.whitelist()
def recheck_single_attendance(attendance_name: str, dry_run: int | bool = 1) -> dict:
	"""Recheck skipped checkins for a specific Attendance document and update it in-place."""
	dry_run = int(dry_run)

	att = frappe.get_doc("Attendance", attendance_name)
	att.check_permission("write")

	if att.docstatus != 1:
		frappe.throw(_("Attendance must be submitted to recheck."))

	att_date = att.attendance_date
	emp = att.employee

	# Fetch checkins for this employee on this date
	# Include both unlinked and already linked to this attendance
	logs = frappe.get_all(
		"Employee Checkin",
		filters={
			"employee": emp,
			"time": (
				"between",
				[
					datetime.combine(getdate(att_date), datetime.min.time()),
					datetime.combine(getdate(att_date), datetime.max.time()),
				],
			),
		},
		fields=[
			"name",
			"employee",
			"employee_name",
			"shift_start",
			"shift_end",
			"shift_actual_start",
			"shift_actual_end",
			"log_type",
			"time",
			"shift",
			"device_id",
			"overtime_type",
			"skip_auto_attendance",
			"attendance",
		],
		order_by="time",
	)

	# Filter: Keep only unlinked OR linked to this specific attendance
	logs = [
		log for log in logs 
		if not log.get("attendance") or log.get("attendance") == att.name
	]

	if not logs:
		return {
			"found": False,
			"message": _("No check-in logs found for this employee on {0}.").format(
				att_date
			),
		}

	resolved_shift = _resolve_shift(att.shift, logs, emp, att_date)
	if not resolved_shift:
		frappe.throw(_("Could not determine Shift Type for employee {0}.").format(emp))

	(
		calc_status,
		working_hours,
		late_entry,
		early_exit,
		in_time,
		out_time,
	) = _calculate_attendance(resolved_shift, emp, att_date, logs)

	checkin_names = [l.name for l in logs]
	is_half_day_other_absent = _is_half_day_absent_other_half(att)

	if is_half_day_other_absent:
		current_label = _("Half Day (Other Half: Absent)")
		if calc_status == "Absent":
			target_status = "Half Day"
			target_half_day_status = "Absent"
			new_label = _("Half Day (Other Half: Absent)")
		else:
			target_status = "Half Day"
			target_half_day_status = "Present"
			new_label = _("Half Day (Other Half: Present)")
	else:
		current_label = att.status
		target_status = calc_status
		target_half_day_status = None
		new_label = calc_status

	if dry_run:
		return {
			"found": True,
			"dry_run": 1,
			"attendance": att.name,
			"current_status": current_label,
			"new_status": new_label,
			"working_hours": working_hours,
			"in_time": str(in_time) if in_time else "",
			"out_time": str(out_time) if out_time else "",
			"late_entry": bool(late_entry),
			"early_exit": bool(early_exit),
			"checkin_count": len(logs),
			"shift": resolved_shift.name,
		}

	if is_half_day_other_absent and calc_status == "Absent":
		return {
			"found": True,
			"dry_run": 0,
			"success": False,
			"new_status": new_label,
			"working_hours": working_hours,
			"message": _(
				"Working hours ({0} hrs) are below threshold; Other Half remains Absent."
			).format(working_hours),
		}

	# Apply in-place update
	_update_attendance_in_place(
		att.name,
		resolved_shift,
		target_status,
		working_hours,
		late_entry,
		early_exit,
		in_time,
		out_time,
		checkin_names,
		logs,
		half_day_status=target_half_day_status,
	)

	if not frappe.flags.in_test:
		frappe.db.commit()  # nosemgrep

	return {
		"found": True,
		"dry_run": 0,
		"success": True,
		"new_status": new_label,
		"working_hours": working_hours,
		"message": _(
			"Attendance {0} updated to {1} ({2} hrs) and {3} checkin log(s) linked."
		).format(att.name, new_label, working_hours, len(logs)),
	}


# ---------------------------------------------------------------------------
# Automatic Hooks & Scheduled Jobs
# ---------------------------------------------------------------------------

def on_checkin_insert(doc, method=None):
	"""Hook on Employee Checkin `after_insert`: if an Absent Attendance already
	exists for this employee + date, enqueue an in-place recheck in the background.
	"""
	if not doc.employee or not doc.time or cint(doc.offshift):
		return

	att_date = getdate(doc.shift_start or doc.time)
	att_name = frappe.db.get_value(
		"Attendance",
		{
			"employee": doc.employee,
			"attendance_date": att_date,
			"docstatus": 1,
			"status": "Absent",
		},
		"name",
	)
	if att_name:
		frappe.enqueue(
			"dressup.skipped_attendance.recheck_single_attendance_bg",
			attendance_name=att_name,
			queue="short",
			enqueue_after_commit=True,
		)


def recheck_single_attendance_bg(attendance_name: str):
	"""Background worker wrapper to recheck a single Absent Attendance."""
	try:
		att = frappe.get_doc("Attendance", attendance_name)
		if att.docstatus != 1 or att.status != "Absent":
			return
		recheck_single_attendance(attendance_name=attendance_name, dry_run=0)
	except Exception:
		frappe.log_error(
			title=f"Auto-recheck failed for Attendance {attendance_name}",
			message=frappe.get_traceback(),
		)


def auto_fix_skipped_attendance(lookback_days: int = 30):
	"""Scheduled job (hourly): automatically fix Absent / skipped checkins
	over the last `lookback_days` days (handles delayed biometric syncs).
	"""
	to_date = today()
	from_date = add_days(to_date, -cint(lookback_days))

	# 1. Fix any checkins explicitly flagged with skip_auto_attendance=1
	_recheck_skipped_checkins_internal(
		shift_type=None,
		from_date=from_date,
		to_date=to_date,
		employee=None,
		dry_run=0,
	)

	# 2. Fix any remaining Absent Attendance records that have valid checkins
	_recheck_all_absent_attendance(
		shift_type=None,
		from_date=from_date,
		to_date=to_date,
		employee=None,
		dry_run=0,
	)


# ---------------------------------------------------------------------------
# Internal Helpers
# ---------------------------------------------------------------------------

def _recheck_all_absent_attendance(
	shift_type: str | None,
	from_date: str,
	to_date: str,
	employee: str | None,
	dry_run: int,
) -> dict:
	"""Check all Absent attendance records and fix based on checkins."""
	
	# Build filters for Absent attendance (including Half Day Leave with Other Half Absent)
	attendance_filters = {
		"docstatus": 1,
		"status": ("in", ["Absent", "Half Day"]),
		"attendance_date": ("between", [from_date, to_date]),
	}
	if employee:
		attendance_filters["employee"] = employee
	if shift_type:
		attendance_filters["shift"] = shift_type

	# Fetch candidate attendance records
	attendance_records = frappe.get_all(
		"Attendance",
		filters=attendance_filters,
		fields=[
			"name",
			"employee",
			"employee_name",
			"attendance_date",
			"status",
			"half_day_status",
			"shift",
		],
		order_by="attendance_date, employee",
	)
	attendance_records = [
		r for r in attendance_records
		if r.status == "Absent" or _is_half_day_absent_other_half(r)
	]

	if not attendance_records:
		return {
			"dry_run": dry_run,
			"to_fix": [],
			"untouched": [],
			"failed": [],
			"process_message": _("No Absent attendance records found for the given filters."),
		}

	to_fix: list[dict] = []
	untouched: list[dict] = []
	failed: list[dict] = []

	for att_record in attendance_records:
		emp = att_record.employee
		emp_name = att_record.employee_name
		att_date = att_record.attendance_date
		att_name = att_record.name

		try:
			# Fetch all checkins for this employee on this date
			logs = frappe.get_all(
				"Employee Checkin",
				filters={
					"employee": emp,
					"time": (
						"between",
						[
							datetime.combine(getdate(att_date), datetime.min.time()),
							datetime.combine(getdate(att_date), datetime.max.time()),
						],
					),
				},
				fields=[
					"name",
					"employee",
					"employee_name",
					"shift_start",
					"shift_end",
					"shift_actual_start",
					"shift_actual_end",
					"log_type",
					"time",
					"shift",
					"device_id",
					"overtime_type",
					"skip_auto_attendance",
					"attendance",
				],
				order_by="time",
			)

			# Filter: Keep only unlinked OR linked to this specific attendance
			logs = [
				log for log in logs
				if not log.get("attendance") or log.get("attendance") == att_name
			]

			if not logs:
				# No checkins found
				untouched.append(
					_row(
						emp,
						emp_name,
						att_date,
						[],
						att_name,
						_("No checkins - kept Absent"),
					)
				)
				continue

			# Resolve shift
			resolved_shift = _resolve_shift(att_record.shift, logs, emp, att_date)
			if not resolved_shift:
				failed.append(
					_row(
						emp,
						emp_name,
						att_date,
						[l.name for l in logs],
						att_name,
						_("Cannot determine Shift Type"),
					)
				)
				continue

			# Calculate attendance from checkins
			(
				calc_status,
				working_hours,
				late_entry,
				early_exit,
				in_time,
				out_time,
			) = _calculate_attendance(resolved_shift, emp, att_date, logs)

			checkin_names = [l.name for l in logs]
			is_half_day_other_absent = _is_half_day_absent_other_half(att_record)

			# Check if status should change
			if calc_status == "Absent":
				# Still Absent - keep as-is
				untouched.append(
					_row(
						emp,
						emp_name,
						att_date,
						checkin_names,
						att_name,
						(
							_("Half Day (Other Half: Correctly Absent ({0}h < threshold))").format(working_hours)
							if is_half_day_other_absent
							else _("Correctly Absent ({0}h < threshold)").format(working_hours)
						),
					)
				)
				continue

			target_status = "Half Day" if is_half_day_other_absent else calc_status
			target_half_day_status = "Present" if is_half_day_other_absent else None

			# Status should change from Absent to Present/Half Day (or Other Half Absent -> Present)
			target_remark = (
				_("Half Day (Other Half: Absent → will update to Present ({0}h))").format(working_hours)
				if is_half_day_other_absent
				else _("Absent → will update to {0} ({1}h)").format(calc_status, working_hours)
			)
			to_fix.append(
				_row(emp, emp_name, att_date, checkin_names, att_name, target_remark)
			)

			if not dry_run:
				try:
					_update_attendance_in_place(
						att_name,
						resolved_shift,
						target_status,
						working_hours,
						late_entry,
						early_exit,
						in_time,
						out_time,
						checkin_names,
						logs,
						half_day_status=target_half_day_status,
					)
				except Exception as exc:
					failed.append(
						_row(
							emp,
							emp_name,
							att_date,
							checkin_names,
							att_name,
							str(exc),
						)
					)

		except Exception as exc:
			failed.append(
				_row(
					emp,
					emp_name,
					att_date,
					[],
					att_name,
					_("Error: {0}").format(str(exc)),
				)
			)

	if not dry_run and not frappe.flags.in_test:
		frappe.db.commit()  # nosemgrep

	process_message = ""
	if dry_run:
		if to_fix:
			process_message = _(
				"{0} Absent record(s) can be updated to Present/Half Day. Click 'Fix Now' to apply."
			).format(len(to_fix))
		else:
			process_message = _("All Absent records are correct - no checkins found or working hours below threshold.")
	else:
		process_message = _(
			"Successfully updated {0} attendance record(s) from Absent to Present/Half Day."
		).format(len(to_fix) - len(failed))

	return {
		"dry_run": dry_run,
		"to_fix": to_fix,
		"untouched": untouched,
		"failed": failed,
		"process_message": process_message,
	}


def _to_shift_datetime(attendance_date, shift_time) -> datetime:
	"""Combine attendance_date with a Shift Type Time field (timedelta or time/str)."""
	base = datetime.combine(getdate(attendance_date), datetime.min.time())
	if isinstance(shift_time, timedelta):
		return base + shift_time
	return get_datetime(f"{getdate(attendance_date)} {shift_time}")


def _calculate_attendance(shift_doc, employee: str, attendance_date, logs: list):
	"""Calculate attendance status and timings using First In and Last Out."""
	working_hours_threshold_for_half_day = flt(shift_doc.working_hours_threshold_for_half_day)
	working_hours_threshold_for_absent = flt(shift_doc.working_hours_threshold_for_absent)

	if shift_doc.is_half_holiday(employee, attendance_date):
		working_hours_threshold_for_half_day = working_hours_threshold_for_half_day / 2
		working_hours_threshold_for_absent = working_hours_threshold_for_absent / 2

	sorted_logs = sorted(logs, key=lambda l: get_datetime(l.get("time")))
	in_time = get_datetime(sorted_logs[0].get("time"))
	out_time = get_datetime(sorted_logs[-1].get("time")) if len(sorted_logs) >= 2 else None

	if out_time and out_time > in_time:
		working_hours = flt((out_time - in_time).total_seconds() / 3600.0, 2)
	else:
		working_hours = 0.0

	if working_hours_threshold_for_absent and working_hours < working_hours_threshold_for_absent:
		status = "Absent"
	elif working_hours_threshold_for_half_day and working_hours < working_hours_threshold_for_half_day:
		status = "Half Day"
	else:
		status = "Present"

	late_entry = False
	early_exit = False

	if shift_doc.start_time is not None and shift_doc.end_time is not None:
		shift_start = _to_shift_datetime(attendance_date, shift_doc.start_time)
		shift_end = _to_shift_datetime(attendance_date, shift_doc.end_time)
		if shift_end < shift_start:
			shift_end = shift_end + timedelta(days=1)

		if cint(shift_doc.enable_late_entry_marking):
			grace_in = timedelta(minutes=cint(shift_doc.late_entry_grace_period))
			late_entry = in_time > (shift_start + grace_in)

		if cint(shift_doc.enable_early_exit_marking) and out_time:
			grace_out = timedelta(minutes=cint(shift_doc.early_exit_grace_period))
			early_exit = out_time < (shift_end - grace_out)

	return status, working_hours, late_entry, early_exit, in_time, out_time


def _update_attendance_in_place(
	attendance_name: str,
	shift_doc,
	status: str,
	working_hours: float,
	late_entry: int | bool,
	early_exit: int | bool,
	in_time,
	out_time,
	checkin_names: list[str],
	logs: list[dict],
	half_day_status: str | None = None,
):
	"""Update Attendance record in-place without cancelling, and link checkins."""
	update_values = {
		"status": status,
		"working_hours": working_hours,
		"late_entry": cint(late_entry),
		"early_exit": cint(early_exit),
		"in_time": in_time,
		"out_time": out_time,
		"shift": shift_doc.name,
	}
	if half_day_status is not None:
		update_values["half_day_status"] = half_day_status

	# Check overtime if Present
	overtime_type = logs[0].get("overtime_type")
	if overtime_type and status == "Present":
		overtime_data = get_overtime_data(shift_doc.name, working_hours)
		if overtime_data:
			update_values.update({
				"overtime_type": overtime_type,
				"standard_working_hours": overtime_data.get("standard_working_hours"),
				"actual_overtime_duration": overtime_data.get("actual_overtime_duration"),
			})

	# 1. Update Attendance row directly in DB
	frappe.db.set_value("Attendance", attendance_name, update_values)

	# 2. Link checkins and reset skip flag
	EmployeeCheckin = frappe.qb.DocType("Employee Checkin")
	(
		frappe.qb.update(EmployeeCheckin)
		.set("attendance", attendance_name)
		.set("skip_auto_attendance", 0)
		.where(EmployeeCheckin.name.isin(checkin_names))
	).run()

	# 3. Add audit comment
	comment_text = _(
		"Attendance updated in-place from {0} skipped Employee Checkin(s). "
		"Status: {1}, Working Hours: {2}."
	).format(
		len(checkin_names),
		frappe.bold(status),
		frappe.bold(str(working_hours)),
	)
	frappe.get_doc({
		"doctype": "Comment",
		"comment_type": "Comment",
		"reference_doctype": "Attendance",
		"reference_name": attendance_name,
		"content": comment_text,
	}).insert(ignore_permissions=True)


def _resolve_shift(shift_type: str | None, logs: list[dict], employee: str, attendance_date):
	"""Determine Shift Type from parameter, checkin logs, or employee's shift assignment."""
	shift_name = shift_type or (logs[0].get("shift") if logs else None)

	if not shift_name:
		timestamp = datetime.combine(getdate(attendance_date), datetime.min.time())
		shift_details = get_employee_shift(employee, timestamp, True)
		if shift_details and shift_details.shift_type:
			shift_name = shift_details.shift_type.name

	if not shift_name:
		shift_name = frappe.db.get_value("Employee", employee, "default_shift")

	if shift_name:
		return frappe.get_doc("Shift Type", shift_name)
	return None


def _get_skipped_checkins(
	shift_type: str | None,
	from_date: str,
	to_date: str,
	employee: str | None = None,
) -> list[dict]:
	"""Return Employee Checkin records that were skipped by HRMS."""
	filters = {
		"skip_auto_attendance": 1,
		"attendance": ("is", "not set"),
		"offshift": 0,
	}
	if shift_type:
		filters["shift"] = shift_type
	if employee:
		filters["employee"] = employee

	start_dt = datetime.combine(getdate(from_date), datetime.min.time())
	end_dt = datetime.combine(getdate(to_date), datetime.max.time())
	filters["time"] = ("between", [start_dt, end_dt])

	return frappe.get_all(
		"Employee Checkin",
		filters=filters,
		fields=[
			"name",
			"employee",
			"employee_name",
			"shift_start",
			"shift_end",
			"shift_actual_start",
			"shift_actual_end",
			"log_type",
			"time",
			"shift",
			"device_id",
			"overtime_type",
		],
		order_by="employee, time",
	)


def _is_half_day_absent_other_half(att_record) -> bool:
	"""Return True if Attendance is Half Day (Leave) with Status for Other Half = Absent."""
	return (
		att_record.get("status") == "Half Day"
		and att_record.get("half_day_status") == "Absent"
	)


def _get_submitted_attendance(employee: str, attendance_date) -> dict | None:
	records = frappe.get_all(
		"Attendance",
		filters={
			"employee": employee,
			"attendance_date": attendance_date,
			"docstatus": 1,
		},
		fields=["name", "status", "half_day_status"],
		limit=1,
	)
	return records[0] if records else None


def _is_auto_marked_absent(attendance: dict) -> bool:
	"""Check if an attendance record is auto-marked Absent created by HRMS."""
	if attendance.status != "Absent":
		return False

	# Check if there are linked checkins
	has_linked_checkin = frappe.db.exists(
		"Employee Checkin", {"attendance": attendance.name}
	)
	
	# If checkins are linked, check if they were skipped initially
	if has_linked_checkin:
		# Check if any linked checkins had skip_auto_attendance flag set
		skipped_checkins = frappe.db.count(
			"Employee Checkin",
			{
				"attendance": attendance.name,
				"skip_auto_attendance": 1
			}
		)
		# If there were skipped checkins, allow update
		# Otherwise, this is a normal absent that shouldn't be changed
		if skipped_checkins > 0:
			return True
		return False

	# Check for auto-marked comment
	has_comment = frappe.db.exists(
		"Comment",
		{
			"reference_doctype": "Attendance",
			"reference_name": attendance.name,
			"content": ("like", "%missing Employee Checkins%"),
		},
	)
	return bool(has_comment)


def _row(
	employee: str,
	employee_name: str,
	date,
	checkins: list[str],
	attendance: str | None,
	status: str,
) -> dict:
	return {
		"employee": employee,
		"employee_name": employee_name,
		"date": str(date),
		"checkins": len(checkins),
		"attendance": attendance or "",
		"status": status,
	}
