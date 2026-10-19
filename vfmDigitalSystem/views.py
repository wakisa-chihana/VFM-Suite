from django.shortcuts import render, redirect, get_object_or_404
from django.urls import reverse
from django.views.decorators.http import require_http_methods
from userManagement.decorators import app_view
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse, HttpResponse, Http404
from django.db.models import Q, Prefetch, Count
from django.core.paginator import Paginator
from django.db import transaction
from django.utils import timezone
from datetime import datetime, timedelta, date
from django.utils.dateparse import parse_datetime
from decimal import Decimal, InvalidOperation
from io import BytesIO
import base64
import os
from .models import (Schedule, ScheduleMember, ScheduleOverride, ScheduleInstance, OverriddenInstance, COBReports, UnauthorisedAmount, COBConfig, IncidentReport)
from .forms import ScheduleForm, ScheduleMemberForm, ScheduleOverrideForm, IncidentReportForm
import json


try:
    import holidays
except ImportError: 
    holidays = None
try:
    from reportlab.lib.pagesizes import letter, A4
    from reportlab.lib import colors
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.lib.units import inch
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer, PageBreak, Image
    from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT
    HAS_REPORTLAB = True
except ImportError:
    HAS_REPORTLAB = False

try:
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
    HAS_OPENPYXL = True
except ImportError:
    HAS_OPENPYXL = False


def _create_cob_report_excel(draft, form_data):
    """Generate Excel workbook matching SLRS template exactly (single sheet)."""
    if not HAS_OPENPYXL:
        return None
    
    wb = Workbook()
    ws = wb.active
    ws.title = 'SLRS Report'
    
    # ---- Set column widths exactly as in screenshots ----
    ws.column_dimensions['A'].width = 32
    ws.column_dimensions['B'].width = 16
    ws.column_dimensions['C'].width = 16
    ws.column_dimensions['D'].width = 18
    ws.column_dimensions['E'].width = 18
    ws.column_dimensions['F'].width = 18
    ws.column_dimensions['G'].width = 18
    ws.column_dimensions['H'].width = 20
    ws.column_dimensions['I'].width = 35

    # ---- Styles ----
    thin_border = Border(
        left=Side(style='thin'),
        right=Side(style='thin'),
        top=Side(style='thin'),
        bottom=Side(style='thin')
    )
    
    section_fill = PatternFill(start_color='D9D9D9', end_color='D9D9D9', fill_type='solid')  # light gray
    light_blue_fill = PatternFill(start_color='DDEBF7', end_color='DDEBF7', fill_type='solid')
    
    bold_font = Font(bold=True, size=10, name='Arial')
    normal_font = Font(size=10, name='Arial')
    small_font = Font(size=9, name='Arial')
    
    center_align = Alignment(horizontal='center', vertical='center', wrap_text=True)
    left_align = Alignment(horizontal='left', vertical='top', wrap_text=True)
    right_align = Alignment(horizontal='right', vertical='center', wrap_text=True)

    row = 1

    # ============ SECTION 1: HEADER ============
    ws[f'A{row}'] = 'VisionFund'
    ws[f'A{row}'].font = Font(bold=True, size=14, name='Arial')
    ws.merge_cells(f'A{row}:C{row}')

    ws[f'D{row}'] = 'Service Level Reporting System (SLRS)'
    ws[f'D{row}'].font = Font(bold=True, size=12, name='Arial')
    ws.merge_cells(f'D{row}:G{row}')

    ws[f'H{row}'] = 'T24 Version: R14'
    ws[f'H{row}'].font = Font(bold=True, size=10, name='Arial')
    ws.merge_cells(f'H{row}:I{row}')
    row += 2

    ws[f'D{row}'] = 'VisionFund Malawi (VFM)'
    ws[f'D{row}'].font = Font(bold=True, size=11, name='Arial')
    ws.merge_cells(f'D{row}:F{row}')
    row += 2

    # Time difference
    ws[f'A{row}'] = 'Time difference between VFM and the PUB:'
    ws[f'B{row}'] = '8:00'
    row += 1

    ws[f'A{row}'] = 'EOD summary for (mm/dd/yyyy):'
    ws[f'B{row}'] = (draft.for_date or date.today()).strftime('%m/%d/%Y')
    row += 1

    ws[f'A{row}'] = 'EOD processes completed by:'
    ws[f'B{row}'] = draft.completed_by or (draft.user.get_full_name() if draft.user else 'Gray Nasala')
    row += 2

    # ============ SECTION 2: EOD STATUS ============
    ws[f'A{row}'] = 'EOD Status'
    ws[f'A{row}'].font = bold_font
    ws[f'A{row}'].fill = section_fill
    ws.merge_cells(f'A{row}:I{row}')
    for col in range(1, 10):
        ws.cell(row=row, column=col).border = thin_border
    row += 1

    headers = ['Status Description', 'VFM Time', 'Duration', 'Comment', '', '', '', '', '']
    for col_idx, h in enumerate(headers):
        cell = ws.cell(row=row, column=col_idx+1)
        cell.value = h
        cell.fill = section_fill
        cell.font = bold_font
        cell.border = thin_border
        cell.alignment = center_align
    row += 1

    eod_rows = [
        ('Time system scheduled to be available for EOD', '8:00PM', '', ''),
        ('Time system became available for EOD', '8:00PM', '', ''),
        ('Was the EOD process delayed by VFM? (Y/N)', 'N', '', ''),
        ('How long was it delayed? (HH:MM:SS)', '', '', ''),
        ('Who authorized the delay?', '', '', ''),
        ('Did EOD Complete (Y/N)?', 'Y', '', ''),
        ('Did errors or problems occur during EOD (Y/N)?', 'N', '', ''),
        ('Were the errors or problems resolved (Y/N)?', '', '', ''),
        ('Time system online for VFM:', '8:00PM', '', ''),
    ]
    for desc, time_val, duration, comment in eod_rows:
        ws[f'A{row}'] = desc
        ws[f'B{row}'] = time_val
        ws[f'C{row}'] = duration
        ws[f'H{row}'] = comment
        for col in range(1, 10):
            ws.cell(row=row, column=col).border = thin_border
            ws.cell(row=row, column=col).alignment = left_align
        row += 1
    row += 1

    # ============ SECTION 3: DATABASE & ARCHIVE SIZE ============
    ws[f'A{row}'] = 'Database & Archive Size Summary'
    ws[f'A{row}'].font = bold_font
    ws[f'A{row}'].fill = section_fill
    ws.merge_cells(f'A{row}:I{row}')
    for col in range(1, 10):
        ws.cell(row=row, column=col).border = thin_border
    row += 1

    db_headers = ['', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday', 'Comments']
    for col_idx, h in enumerate(db_headers):
        cell = ws.cell(row=row, column=col_idx+1)
        cell.value = h
        cell.fill = section_fill
        cell.font = bold_font
        cell.border = thin_border
        cell.alignment = center_align
    row += 1

    db_items = [
        ('ENK EOD Backup Size (GB)', '383.64', '387.23', '385.50', '380.00', '383.87', '348.17', ''),
        ('Last ENK Directory Size (GB)', '', '', '', '', '', '', ''),
        ('ENK SOD Backup Size (GB)', '341.33', '333.12', '336.81', '328.90', '322.93', '315.32', ''),
        ('SCFS Size (GB)', '', '', '', '', '', '', ''),
        ('T24 Document Output Size (MB)', '', '', '', '', '', '', ''),
        ('Total Daily Archive Size (GB)', '710.67', '706.41', '702.31', '688.90', '678.80', '664.09', '0.00'),
    ]
    for item, mon, tue, wed, thu, fri, sat, comment in db_items:
        ws[f'A{row}'] = item
        ws[f'B{row}'] = mon
        ws[f'C{row}'] = tue
        ws[f'D{row}'] = wed
        ws[f'E{row}'] = thu
        ws[f'F{row}'] = fri
        ws[f'G{row}'] = sat
        ws[f'I{row}'] = comment
        for col in range(1, 10):
            ws.cell(row=row, column=col).border = thin_border
        row += 1
    row += 1

    # ============ SECTION 4: EOD PROCESS DETAILS ============
    ws[f'A{row}'] = 'EOD Process Details'
    ws[f'A{row}'].font = bold_font
    ws[f'A{row}'].fill = section_fill
    ws.merge_cells(f'A{row}:I{row}')
    for col in range(1, 10):
        ws.cell(row=row, column=col).border = thin_border
    row += 1

    proc_headers = ['Process', 'VFM Time', 'Duration', 'Comments', '', '', '', '', '']
    for col_idx, h in enumerate(proc_headers):
        cell = ws.cell(row=row, column=col_idx+1)
        cell.value = h
        cell.fill = section_fill
        cell.font = bold_font
        cell.border = thin_border
        cell.alignment = center_align
    row += 1

    proc_data = [
        ('Normal EOD Start Time:', '22:00PM', '', ''),
        ('Pre-Check Start Time:', '19:30PM', '', ''),
        ('Pre-Batch Start Time:', '19:30PM', '30minutes', ''),
        ('TODAY (dd/mm/yyyy):', '', '', '25/04/2026'),
        ('LAST WORKING DAY (dd/mm/yyyy):', '', '', '24/04/2026'),
        ('NEXT WORKING DAY (dd/mm/yyyy):', '', '', '26/04/2026'),
        ('Pre-Batch End Time:', '', '', '#REF!'),
        ('EOD Backup - Start', '20:07pm', '', '#REF!'),
        ('COB-Auto-Batch - Start', '21:20pm', '60minutes', ''),
        ('SOD Backup - Start', '22:27pm', '60minutes', ''),
        ('SOD Backup - Finish', '23:27pm', '', ''),
        ('Total Batch Process Time:', '', '', ''),
        ('Post-Batch Start Time:', '', '', '#REF!'),
        ('TODAY (dd/mm/yyyy):', '', '', ''),
        ('LAST WORKING DAY (dd/mm/yyyy):', '', '', ''),
        ('NEXT WORKING DAY (dd/mm/yyyy):', '', '', ''),
        ('Post-Batch End Time:', '', '', '#REF!'),
        ('EOD End Time:', '', '', '#REF!'),
    ]
    for proc, time_val, duration, comment in proc_data:
        ws[f'A{row}'] = proc
        ws[f'B{row}'] = time_val
        ws[f'C{row}'] = duration
        ws[f'I{row}'] = comment
        for col in range(1, 10):
            ws.cell(row=row, column=col).border = thin_border
        row += 1
    row += 1

    # ============ SECTION 5: HARD DRIVE SUMMARY ============
    ws[f'A{row}'] = 'Hard Drive Summary'
    ws[f'A{row}'].font = bold_font
    ws[f'A{row}'].fill = section_fill
    ws.merge_cells(f'A{row}:G{row}')
    for col in range(1, 8):
        ws.cell(row=row, column=col).border = thin_border
    row += 1

    hd_headers = ['Server Name', 'Drive Partition', 'Total Disk (GB)', 'Total Free (GB)', 'Percent Free', 'Health Check', '']
    for col_idx, h in enumerate(hd_headers):
        cell = ws.cell(row=row, column=col_idx+1)
        cell.value = h
        cell.fill = section_fill
        cell.font = bold_font
        cell.border = thin_border
        cell.alignment = center_align
    row += 1

    hd_data = [
        ('T24 Live Server', '', '20.00', '2.00', '18.00', '90.0%', '✓'),
        ('T24 Live Server', '/k24', '1300.00', '342.00', '958.00', '73.7%', '✓'),
        ('T24 Live Server', '/var/lib/mysql', '99.00', '40.00', '59.00', '40.4%', '✓'),
    ]
    for server, partition, total, used, free, percent, health in hd_data:
        ws[f'A{row}'] = server
        ws[f'B{row}'] = partition
        ws[f'C{row}'] = total
        ws[f'D{row}'] = used
        ws[f'E{row}'] = free
        ws[f'F{row}'] = percent
        ws[f'G{row}'] = health
        for col in range(1, 8):
            ws.cell(row=row, column=col).border = thin_border
        row += 1
    row += 1

    # ============ SECTION 6: DAILY TRANSACTION SUMMARY ============
    ws[f'A{row}'] = 'Daily Transaction Summary'
    ws[f'A{row}'].font = bold_font
    ws[f'A{row}'].fill = section_fill
    ws.merge_cells(f'A{row}:D{row}')
    for col in range(1, 5):
        ws.cell(row=row, column=col).border = thin_border
    row += 1

    trans_headers = ['Description', 'Count', 'Comments', '']
    for col_idx, h in enumerate(trans_headers):
        cell = ws.cell(row=row, column=col_idx+1)
        cell.value = h
        cell.fill = section_fill
        cell.font = bold_font
        cell.border = thin_border
    row += 1

    trans_data = [
        ('New Customer Records Entered', '5', '', ''),
        ('New Account Opened', '73', '', ''),
    ]
    for desc, count, comment, _ in trans_data:
        ws[f'A{row}'] = desc
        ws[f'B{row}'] = count
        ws[f'C{row}'] = comment
        for col in range(1, 5):
            ws.cell(row=row, column=col).border = thin_border
        row += 1
    row += 1

    # ============ SECTION 7: MISMATCHES ============
    ws[f'A{row}'] = 'Mismatches Between the CRB and the Actual Transaction Entries'
    ws[f'A{row}'].font = bold_font
    ws[f'A{row}'].fill = section_fill
    ws.merge_cells(f'A{row}:G{row}')
    for col in range(1, 8):
        ws.cell(row=row, column=col).border = thin_border
    row += 1

    mismatch_headers = ["Mismatch Types:", "Previous Day's Total Mismatches", "Today's Total Mismatches", "New Mismatches Today", "Ticket & Date Opened & Pass #", '', '']
    for col_idx, h in enumerate(mismatch_headers):
        cell = ws.cell(row=row, column=col_idx+1)
        cell.value = h
        cell.fill = section_fill
        cell.font = bold_font
        cell.border = thin_border
        cell.alignment = center_align
    row += 1

    mismatch_rows = ['AC', 'LD', 'PD', 'AA', 'Other', 'Total']
    for mtype in mismatch_rows:
        ws[f'A{row}'] = mtype
        for col in range(2, 8):
            ws.cell(row=row, column=col).border = thin_border
        row += 1
    row += 1

    # ============ SECTION 8: T24 GL SUMMARY ============
    ws[f'A{row}'] = 'T24 General Ledger Complete System Summary for all Accounts and Dates'
    ws[f'A{row}'].font = bold_font
    ws[f'A{row}'].fill = section_fill
    ws.merge_cells(f'A{row}:F{row}')
    for col in range(1, 7):
        ws.cell(row=row, column=col).border = thin_border
    row += 1

    gl_headers = ['Description', 'DR Amount (LCY)', 'CR Amount (LCY)', 'LCY Exception Amount', 'Ticket & Date Opened', '']
    for col_idx, h in enumerate(gl_headers):
        cell = ws.cell(row=row, column=col_idx+1)
        cell.value = h
        cell.fill = section_fill
        cell.font = bold_font
        cell.border = thin_border
    row += 1

    gl_data = [
        ('Last Working Day\'s EB System Summary', '-218,484,183.46', '218,268,750.10', '-215,439.36', '#2394 - 4/24/2025', ''),
        ('Today\'s EB System Summary', '-255,847,316.81', '255,631,877.46', '-215,439.36', '', ''),
    ]
    for desc, dr, cr, exception, ticket, _ in gl_data:
        ws[f'A{row}'] = desc
        ws[f'B{row}'] = dr
        ws[f'C{row}'] = cr
        ws[f'D{row}'] = exception
        ws[f'E{row}'] = ticket
        for col in range(1, 7):
            ws.cell(row=row, column=col).border = thin_border
        row += 1
    row += 1

    # ============ SECTION 9: T24 DAILY TRANSACTIONS ============
    ws[f'A{row}'] = 'T24 General Ledger System Summary for Todays Transactions Only (This report is only for the applications listed.)'
    ws[f'A{row}'].font = bold_font
    ws[f'A{row}'].fill = section_fill
    ws.merge_cells(f'A{row}:F{row}')
    for col in range(1, 7):
        ws.cell(row=row, column=col).border = thin_border
    row += 1

    daily_headers = ['Application ID', 'Currency', 'Company', 'Date', 'Comments', '']
    for col_idx, h in enumerate(daily_headers):
        cell = ws.cell(row=row, column=col_idx+1)
        cell.value = h
        cell.fill = section_fill
        cell.font = bold_font
        cell.border = thin_border
    row += 1

    ws[f'A{row}'] = 'Application ID'
    ws[f'B{row}'] = 'MWK'
    ws[f'C{row}'] = 'Company'
    ws[f'D{row}'] = 'MWK001000'
    ws[f'E{row}'] = 'Date: 07'
    for col in range(1, 7):
        ws.cell(row=row, column=col).border = thin_border
    row += 1

    ws[f'A{row}'] = 'JAN 2026'
    for col in range(1, 7):
        ws.cell(row=row, column=col).border = thin_border
    row += 2

    # Transaction details
    detail_headers = ['', 'DR Amount (LCY)', 'CR Amount (LCY)', 'LCY Exception Amount', 'Ticket & Date Opened', '']
    for col_idx, h in enumerate(detail_headers):
        cell = ws.cell(row=row, column=col_idx+1)
        cell.value = h
        cell.fill = section_fill
        cell.font = bold_font
        cell.border = thin_border
    row += 1

    trans_details = [
        ('AA', '1,236,074,387.15', '1,236,074,387.15-', '0.00', ''),
        ('AC', '2,973,949,070.76', '2,973,949,070.76-', '0.00', ''),
        ('FT', '1,207,278,904.32', '1,207,278,904.32-', '', ''),
        ('LD', '1,476,550.54', '1,476,550.54-', '0.00', ''),
        ('TT', '178,368,680.00', '178,368,680.00-', '', ''),
        ('', '', '', '', ''),
        ('Total', '5,597,147,532.77', '5,597,147,532.77-', '0.00', ''),
    ]
    for app_id, dr, cr, amount, ticket in trans_details:
        ws[f'A{row}'] = app_id
        ws[f'B{row}'] = dr
        ws[f'C{row}'] = cr
        ws[f'D{row}'] = amount
        ws[f'E{row}'] = ticket
        for col in range(1, 7):
            ws.cell(row=row, column=col).border = thin_border
        row += 1
    row += 1

    # ============ SECTION 10: DATABASE HEALTH CHECK ============
    ws[f'A{row}'] = 'Database Health Check'
    ws[f'A{row}'].font = bold_font
    ws[f'A{row}'].fill = section_fill
    ws.merge_cells(f'A{row}:E{row}')
    for col in range(1, 6):
        ws.cell(row=row, column=col).border = thin_border
    row += 1

    health_data = [
        ('Date Checked', '25/04/2026', 'Comments', 'Please reference the JSTAT tab for detailed health check status results.', ''),
        ('Checked by:', 'Gray Nasala', '', '', ''),
        ('Status:', 'Passed', '', '', ''),
        ('Ticket & Date Opened:', 'N/A', '', '', ''),
    ]
    for label1, value1, label2, value2, _ in health_data:
        ws[f'A{row}'] = label1
        ws[f'B{row}'] = value1
        ws[f'C{row}'] = label2
        ws[f'D{row}'] = value2
        for col in range(1, 6):
            ws.cell(row=row, column=col).border = thin_border
        row += 1
    row += 1

    # ============ SECTION 11: LARGE FILE CHECK ============
    ws[f'A{row}'] = 'Large File Check & Needed Database Resizing'
    ws[f'A{row}'].font = bold_font
    ws[f'A{row}'].fill = section_fill
    ws.merge_cells(f'A{row}:F{row}')
    for col in range(1, 7):
        ws.cell(row=row, column=col).border = thin_border
    row += 1

    ws[f'A{row}'] = 'The file check was good. No resizing was needed.'
    ws[f'D{row}'] = 'Files Resized Today'
    ws.merge_cells(f'A{row}:C{row}')
    ws.merge_cells(f'D{row}:F{row}')
    for col in range(1, 7):
        ws.cell(row=row, column=col).border = thin_border
    row += 1

    # Large file rows (sample of those shown in image)
    file_paths = [
        '13G /t24/database/live/fnbk.bnk.data/fbnk_RE_CONSOL_SPEC_ENTRY',
        '90G /t24/database/live/fnbk.bnk.data/fbnk_CATEG_ENTRY',
        '53G /t24/database/live/fnbk.bnk.data/fbnk_STMT_ENTRY',
        '41G /t24/database/live/fnbk.bnk.data/aa/fbnk_AA_PROCESS_DETAILS',
    ]
    for path in file_paths:
        ws[f'A{row}'] = path
        for col in range(1, 7):
            ws.cell(row=row, column=col).border = thin_border
        row += 1
    row += 1

    # ============ SECTION 12: HOLIDAY TABLE ============
    ws[f'A{row}'] = 'Holiday Table'
    ws[f'A{row}'].font = bold_font
    ws[f'A{row}'].fill = section_fill
    ws.merge_cells(f'A{row}:F{row}')
    for col in range(1, 7):
        ws.cell(row=row, column=col).border = thin_border
    row += 1

    holiday_headers = ['Dates that the Bank is scheduled to be closed:', '01', '15', 'Date holiday table was last checked:', '25/04/2026', '']
    for col_idx, h in enumerate(holiday_headers):
        cell = ws.cell(row=row, column=col_idx+1)
        cell.value = h
        cell.fill = section_fill
        cell.font = bold_font
        cell.border = thin_border
    row += 1

    holiday_months = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December']
    for month in holiday_months:
        ws[f'A{row}'] = month
        for col in range(2, 7):
            ws.cell(row=row, column=col).border = thin_border
        row += 1
    row += 1

    # ============ SECTION 13: INSTALLED T24 PATCHES ============
    ws[f'A{row}'] = 'Installed T24 Patches'
    ws[f'A{row}'].font = bold_font
    ws[f'A{row}'].fill = section_fill
    ws.merge_cells(f'A{row}:F{row}')
    for col in range(1, 7):
        ws.cell(row=row, column=col).border = thin_border
    row += 1

    patch_headers = ['Date Checked:', '25/04/2026', 'Comments:', 'Please reference the PATCHES tab for additional details.', '', '']
    for col_idx, h in enumerate(patch_headers):
        cell = ws.cell(row=row, column=col_idx+1)
        cell.value = h
        cell.fill = section_fill
        cell.font = bold_font
        cell.border = thin_border
    row += 1

    ws[f'A{row}'] = 'Checked by:'
    ws[f'B{row}'] = 'Gray Nasala'
    ws[f'C{row}'] = 'Ticket & Date Opened:'
    ws[f'D{row}'] = 'N/A'
    for col in range(1, 7):
        ws.cell(row=row, column=col).border = thin_border
    row += 1
    row += 1

    # ============ SECTION 14: EB.EOD.ERROR.STATUS ============
    ws[f'A{row}'] = 'EB.EOD.ERROR.Status'
    ws[f'A{row}'].font = bold_font
    ws[f'A{row}'].fill = section_fill
    ws.merge_cells(f'A{row}:F{row}')
    for col in range(1, 7):
        ws.cell(row=row, column=col).border = thin_border
    row += 1

    error_headers = ['TIME/DATE', 'DESCRIPTION', 'APPLICATION ID', 'FIX REQUIRED?', 'Ticket & Date Opened', '']
    for col_idx, h in enumerate(error_headers):
        cell = ws.cell(row=row, column=col_idx+1)
        cell.value = h
        cell.fill = section_fill
        cell.font = bold_font
        cell.border = thin_border
        cell.alignment = center_align
    row += 1

    error_rows = [
        ('10/30/2025 9:34 AM', 'Self Balancing Entry Raised Contract AAAC123456 IFF 7H0L49 Amount=16557.6', 'AA', 'NO', '#2736 - 05/31/2025', ''),
        ('1/7/2026 11:13 PM', 'INVALID ACCOUNT OFFICER FOR CUSTOMER', 'LIMIT.REPORTS.EOD-LIMIT.REP.KEYS', 'YES', '#2820 - 10/23/2025', ''),
    ]
    for time_val, desc, app_id, fix, ticket, _ in error_rows:
        ws[f'A{row}'] = time_val
        ws[f'B{row}'] = desc
        ws[f'C{row}'] = app_id
        ws[f'D{row}'] = fix
        ws[f'E{row}'] = ticket
        for col in range(1, 7):
            ws.cell(row=row, column=col).border = thin_border
        row += 1
    row += 1

    # ============ SECTION 15: UNALLOCATED LINES ============
    ws[f'A{row}'] = 'Unallocated Lines'
    ws[f'A{row}'].font = bold_font
    ws[f'A{row}'].fill = section_fill
    ws.merge_cells(f'A{row}:E{row}')
    for col in range(1, 6):
        ws.cell(row=row, column=col).border = thin_border
    row += 1

    unalloc_data = [
        ('Date Checked:', '25/04/2026', 'Comments:', 'Please reference the UNALLOCATED LINES tab for additional details.', ''),
        ('Checked by:', 'Gray Nasala', '', '', ''),
        ('Status:', 'No Un-Allocated Lines Detected', '', '', ''),
        ('Ticket & Date Opened:', 'N/A', '', '', ''),
    ]
    for label1, value1, label2, value2, _ in unalloc_data:
        ws[f'A{row}'] = label1
        ws[f'B{row}'] = value1
        ws[f'C{row}'] = label2
        ws[f'D{row}'] = value2
        for col in range(1, 6):
            ws.cell(row=row, column=col).border = thin_border
        row += 1
    row += 1

    # ============ SECTION 16: AUTOMATIC SERVICE PARAMETERS ============
    ws[f'A{row}'] = 'Automatic Service Parameters After COB:'
    ws[f'A{row}'].font = bold_font
    ws[f'A{row}'].fill = section_fill
    ws.merge_cells(f'A{row}:E{row}')
    for col in range(1, 6):
        ws.cell(row=row, column=col).border = thin_border
    row += 1

    service_headers = ['Auto Services', 'Services Checked', 'Comments', '', '']
    for col_idx, h in enumerate(service_headers):
        cell = ws.cell(row=row, column=col_idx+1)
        cell.value = h
        cell.fill = section_fill
        cell.font = bold_font
        cell.border = thin_border
    row += 1

    services = [
        'AA.SIMULATION.SERVICE', 'AC.HVT.MERGE.SERVICE', 'AC.LOCK.API', 'DO.PROCESS.BULK',
        'DO.PROCESS.LOCAL', 'DOPRINTOUT', 'EM.FT.BULK.PROCESS', 'EM.LO.PROCESS',
        'EM.TM.PROCESS', 'FA.PAYMENT.PROCESS', 'FA.PAYMENT.SERVICE', 'IFS.MESSAGE.SERVICE',
        'RC.CYCLER.ONLINE.SERVICE', 'bpos', 'tafc_agent.start -p 20000'
    ]
    for service in services:
        ws[f'A{row}'] = service
        ws[f'B{row}'] = '✓ Reviewed'
        for col in range(1, 6):
            ws.cell(row=row, column=col).border = thin_border
        row += 1

    return wb

@login_required
@app_view(
    app_slug='digital-system',
    app_name='Digital System',
    app_description='COB operations and workflows',
    icon='fas fa-chart-line',
    url_name='vfmDigitalSystem:dashboard',
    color_from='from-orange-500',
    color_to='to-orange-600',
    order=0,
)
def dashboard(request):
    return render(request, 'vfmDigitalSystem/dashboard.html')


def _incident_report_status_filter(raw_status):
    return (raw_status or 'all').strip().lower()


def _incident_reports_filtered_qs(status_filter, search_term=None):
    base_reports = IncidentReport.objects.all()
    if status_filter == 'trashed':
        filtered_reports = base_reports.filter(is_trashed=True)
    else:
        filtered_reports = base_reports.filter(is_trashed=False)
        if status_filter in {
            IncidentReport.STATUS_SUBMITTED,
            IncidentReport.STATUS_UNDER_REVIEW,
            IncidentReport.STATUS_RESOLVED,
            IncidentReport.STATUS_DRAFT,
        }:
            filtered_reports = filtered_reports.filter(status=status_filter)
    filtered_reports = filtered_reports.order_by('-created_at')
    return _incident_reports_apply_search(filtered_reports, search_term)


def _incident_reports_apply_search(queryset, search_term):
    term = (search_term or '').strip()
    if not term:
        return queryset

    search_q = (
        Q(ir_ref_no__icontains=term)
        | Q(branch_department__icontains=term)
        | Q(incident_description__icontains=term)
        | Q(corrective_actions__icontains=term)
        | Q(signatory_name__icontains=term)
        | Q(notes__icontains=term)
        | Q(reputational_risk_description__icontains=term)
        | Q(reputational_risk_level__icontains=term)
        | Q(status__icontains=term)
        | Q(submitted_by__username__icontains=term)
        | Q(submitted_by__first_name__icontains=term)
        | Q(submitted_by__last_name__icontains=term)
    )

    for status_code, status_label in IncidentReport.STATUS_CHOICES:
        if term.lower() in status_label.lower() or term.lower() in status_code.replace('_', ' '):
            search_q |= Q(status=status_code)

    if term.isdigit() and len(term) == 4:
        search_q |= Q(report_date__year=int(term))

    return queryset.filter(search_q).distinct()


def _incident_report_dashboard_stats():
    base_reports = IncidentReport.objects.all()
    status_qs = base_reports.filter(is_trashed=False).values('status').annotate(count=Count('id'))
    status_counts = {item['status']: item['count'] for item in status_qs}
    return {
        'total': base_reports.filter(is_trashed=False).count(),
        'submitted': status_counts.get(IncidentReport.STATUS_SUBMITTED, 0),
        'under_review': status_counts.get(IncidentReport.STATUS_UNDER_REVIEW, 0),
        'resolved': status_counts.get(IncidentReport.STATUS_RESOLVED, 0),
        'draft': status_counts.get(IncidentReport.STATUS_DRAFT, 0),
        'trashed': base_reports.filter(is_trashed=True).count(),
    }


def _incident_report_dashboard_chart_series(filtered_reports_qs):
    today = timezone.localdate()
    labels = []
    counts = []
    for i in range(6, -1, -1):
        day = today - timedelta(days=i)
        labels.append(day.strftime('%d %b'))
        counts.append(filtered_reports_qs.filter(created_at__date=day).count())
    return labels, counts


@login_required
def reports(request):
    """Display incident reports and handle form submission."""
    if request.method == 'POST':
        form = IncidentReportForm(request.POST)
        if form.is_valid():
            report = form.save(commit=False)
            report.submitted_by = request.user
            report.signatory_name = request.user.get_full_name().strip() or request.user.username
            report.submitted_at = timezone.now()
            report.status = IncidentReport.STATUS_SUBMITTED
            report.save()
            messages.success(request, f'Incident report {report.ir_ref_no} submitted successfully.')
            return redirect('vfmDigitalSystem:reports')
        else:
            messages.error(request, 'Incident report could not be submitted. Please fix the highlighted errors and try again.')
    else:
        form = IncidentReportForm()
    
    status_filter = _incident_report_status_filter(request.GET.get('status'))
    page_number = request.GET.get('page') or 1

    filtered_reports = _incident_reports_filtered_qs(status_filter)

    paginator = Paginator(filtered_reports, 10)
    page_obj = paginator.get_page(page_number)
    incident_reports = page_obj.object_list

    report_stats = _incident_report_dashboard_stats()
    labels, counts = _incident_report_dashboard_chart_series(filtered_reports)

    context = {
        'form': form,
        'incident_reports': incident_reports,
        'page_obj': page_obj,
        'report_stats': report_stats,
        'current_status': status_filter,
        'chart_labels': labels,
        'chart_counts': counts,
        'chart_labels_json': json.dumps(labels),
        'chart_counts_json': json.dumps(counts),
    }
    return render(request, 'vfmDigitalSystem/reports.html', context)


@login_required
def api_incident_reports_dashboard_stats(request):
    if request.method != 'GET':
        return JsonResponse({'error': 'Method not allowed'}, status=405)
    try:
        stats = _incident_report_dashboard_stats()
        return JsonResponse({'success': True, 'stats': stats})
    except Exception as exc:
        return JsonResponse({'success': False, 'error': str(exc)}, status=500)


@login_required
def api_incident_reports_dashboard_chart(request):
    if request.method != 'GET':
        return JsonResponse({'error': 'Method not allowed'}, status=405)
    try:
        status_filter = _incident_report_status_filter(request.GET.get('status'))
        filtered_reports = _incident_reports_filtered_qs(status_filter)
        labels, counts = _incident_report_dashboard_chart_series(filtered_reports)
        return JsonResponse({'success': True, 'labels': labels, 'counts': counts})
    except Exception as exc:
        return JsonResponse({'success': False, 'error': str(exc)}, status=500)


@login_required
def api_incident_reports_dashboard_table(request):
    if request.method != 'GET':
        return JsonResponse({'error': 'Method not allowed'}, status=405)
    try:
        status_filter = _incident_report_status_filter(request.GET.get('status'))
        search_term = (request.GET.get('q') or '').strip()
        page_number = request.GET.get('page') or 1
        filtered_reports = _incident_reports_filtered_qs(status_filter, search_term).select_related('submitted_by')
        paginator = Paginator(filtered_reports, 10)
        page_obj = paginator.get_page(page_number)
        rows = []
        for report in page_obj.object_list:
            submitter = report.submitted_by
            if submitter:
                submitted_display = (submitter.get_full_name() or '').strip() or submitter.username
            else:
                submitted_display = 'N/A'
            rows.append({
                'id': str(report.id),
                'ir_ref_no': report.ir_ref_no,
                'report_date': report.report_date.isoformat(),
                'branch_department': report.branch_department,
                'status': report.status,
                'submitted_by_display': submitted_display,
                'can_be_trashed': report.can_be_trashed(),
                'detail_url': reverse('vfmDigitalSystem:incident_report_detail', args=[report.id]),
                'export_pdf_url': reverse('vfmDigitalSystem:incident_report_export_pdf', args=[report.id]),
            })
        return JsonResponse({
            'success': True,
            'current_status': status_filter,
            'search_query': search_term,
            'reports': rows,
            'page': page_obj.number,
            'num_pages': page_obj.paginator.num_pages,
            'total_count': page_obj.paginator.count,
        })
    except Exception as exc:
        return JsonResponse({'success': False, 'error': str(exc)}, status=500)


@login_required
def cob_reports(request):
    today = date.today()
    # Staff users may view all COB drafts; regular users see only their own
    if request.user.is_staff:
        drafts = COBReports.objects.all().order_by('is_completed', '-for_date', '-updated_at')
    else:
        drafts = COBReports.objects.filter(user=request.user).order_by('is_completed', '-for_date', '-updated_at')
    incomplete_drafts = drafts.filter(is_completed=False)
    completed_drafts = drafts.filter(is_completed=True)

    context = {
        'today': today,
        'active_incomplete_draft': incomplete_drafts.first(),
        'drafts': drafts,
        'total_processes': drafts.count(),
        'pending_count': incomplete_drafts.count(),
        'completed_count': completed_drafts.count(),
    }
    return render(request, 'vfmDigitalSystem/cob-reports.html', context)


@login_required
def cob_automation_process(request):
    return render(request, 'vfmDigitalSystem/COB-Atomation/COB-Process.html', {
        'demo_mode': True,
        'config_url': reverse('vfmDigitalSystem:cob_automation_config'),
    })


@login_required
def cob_automation_config(request):
    return render(request, 'vfmDigitalSystem/COB-Atomation/COB-Configurations.html', {
        'demo_mode': True,
        'run_url': reverse('vfmDigitalSystem:cob_automation_process'),
    })


@login_required
def cob_review(request, draft_id):
    drafts_qs = COBReports.objects.select_related('user', 'updated_by').prefetch_related('unauthorised_rows')

    if draft_id:
        if request.user.is_staff:
            draft = get_object_or_404(drafts_qs, id=draft_id)
        else:
            draft = get_object_or_404(drafts_qs, id=draft_id, user=request.user)
    else:
        drafts_qs = drafts_qs.filter(user=request.user)
        if not request.user.is_staff:
            drafts_qs = drafts_qs.filter(is_completed=True)
        draft = drafts_qs.order_by('-completed_at', '-updated_at').first()

    if not draft:
        raise Http404('COB report not found.')

    form_data = _submission_to_form_data(draft)
    eod_fields = [
        {
            'name': field_name,
            'label': field_name.replace('_', ' ').title(),
            'value': form_data.get(field_name, ''),
        }
        for field_name in EOD_COLUMN_FIELDS
    ]
    operator_display = (draft.completed_by or '').strip()
    if not operator_display and draft.user:
        operator_display = (draft.user.get_full_name() or '').strip()
        if not operator_display:
            operator_display = getattr(draft.user, 'username', '')

    context = {
        'today': date.today(),
        'draft': draft,
        'cob_draft': form_data,
        'form_data': form_data,
        'eod_fields': eod_fields,
        'holiday_table_months': HOLIDAY_TABLE_MONTHS,
        'unauthorised_rows': form_data.get('unauthorised', []) or [],
        'operator_display': operator_display,
        'is_completed': bool(draft.is_completed),
    }
    return render(request, 'vfmDigitalSystem/cob-review-details.html', context)


@login_required
def cob_review_export(request, draft_id):
    """Export COB review to Excel file."""
    drafts_qs = COBReports.objects.select_related('user', 'updated_by').prefetch_related('unauthorised_rows')
    
    if request.user.is_staff:
        draft = get_object_or_404(drafts_qs, id=draft_id)
    else:
        draft = get_object_or_404(drafts_qs, id=draft_id, user=request.user)
    
    if not draft:
        raise Http404('COB report not found.')
    
    form_data = _submission_to_form_data(draft)
    wb = _create_cob_report_excel(draft, form_data)
    
    if not wb:
        return JsonResponse({'error': 'Excel export not available'}, status=500)
    
    # Create response
    output = BytesIO()
    wb.save(output)
    output.seek(0)
    
    response = HttpResponse(
        output.read(),
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    )
    response['Content-Disposition'] = f'attachment; filename="COB_Report_{draft.for_date.strftime("%Y%m%d") if draft.for_date else "draft"}_{str(draft.id)[:8]}.xlsx"'
    
    return response


@login_required
def api_cob_reports_table(request):
    if request.method != 'GET':
        return JsonResponse({'error': 'Method not allowed'}, status=405)
    try:
        q = (request.GET.get('q') or '').strip()
        status = (request.GET.get('status') or 'all').strip().lower()
        page_number = int(request.GET.get('page') or 1)

        # Allow staff to query all drafts; otherwise restrict to user's drafts
        if request.user.is_staff:
            qs = COBReports.objects.all().order_by('is_completed', '-for_date', '-updated_at')
        else:
            qs = COBReports.objects.filter(user=request.user).order_by('is_completed', '-for_date', '-updated_at')

        if status == 'pending':
            qs = qs.filter(is_completed=False)
        elif status == 'completed':
            qs = qs.filter(is_completed=True)

        if q:
            # Search by ID/date plus submitted-by identity fields.
            search_q = (
                Q(id__icontains=q)
                | Q(for_date__icontains=q)
                | Q(updated_at__icontains=q)
                | Q(completed_at__icontains=q)
                | Q(user__username__icontains=q)
                | Q(user__first_name__icontains=q)
                | Q(user__last_name__icontains=q)
            )

            q_lower = q.lower()
            if q_lower in {'completed', 'complete', 'done'}:
                search_q |= Q(is_completed=True)
            if q_lower in {'pending', 'in progress', 'in-progress', 'incomplete'}:
                search_q |= Q(is_completed=False)

            parsed_date = None
            for fmt in ('%d %b %Y', '%d %B %Y', '%Y-%m-%d'):
                try:
                    parsed_date = datetime.strptime(q, fmt).date()
                    break
                except ValueError:
                    continue
            if parsed_date:
                search_q |= Q(for_date=parsed_date)
                search_q |= Q(updated_at__date=parsed_date)
                search_q |= Q(completed_at__date=parsed_date)

            # Support full-name searches like "First Last" by matching each token.
            name_tokens = [token for token in q.split() if token]
            if len(name_tokens) > 1:
                token_q = Q()
                for token in name_tokens:
                    token_q &= (
                        Q(user__username__icontains=token)
                        | Q(user__first_name__icontains=token)
                        | Q(user__last_name__icontains=token)
                    )
                search_q |= token_q

            qs = qs.filter(search_q)

        paginator = Paginator(qs, 10)
        page_obj = paginator.get_page(page_number)

        rows = []
        for draft in page_obj.object_list:
            form = _submission_to_form_data(draft) if draft else {}
            rows.append({
                'id': str(draft.id),
                'for_date': draft.for_date.isoformat() if draft.for_date else '',
                'for_date_display': draft.for_date.strftime('%d %b %Y') if draft.for_date else '',
                'operator_name': form.get('operator_name', ''),
                'branch_department': form.get('branch_department', ''),
                'is_completed': bool(draft.is_completed),
                'updated_at': draft.updated_at.isoformat() if draft.updated_at else '',
                'completed_at': draft.completed_at.isoformat() if draft.completed_at else '',
                'detail_url': reverse('vfmDigitalSystem:cob_draft', args=[draft.id]) if draft.id else '',
                'review_url': reverse('vfmDigitalSystem:cob_review', kwargs={'draft_id': draft.id}) if draft.id else '',
                'submitted_by': draft.user.get_full_name() or draft.user.username,
            })

        return JsonResponse({
            'success': True,
            'query': q,
            'status': status,
            'page': page_obj.number,
            'num_pages': page_obj.paginator.num_pages,
            'total_count': page_obj.paginator.count,
            'rows': rows,
        })
    except Exception as exc:
        return JsonResponse({'success': False, 'error': str(exc)}, status=500)


@login_required
def cob_legacy_redirect(request):
    return redirect('cob')

@login_required
def schedules(request):
    return render(request, 'vfmDigitalSystem/schedules.html')


@login_required
def schedules_export_excel(request):
    """Export schedules in a roster layout that matches the sample workbook."""
    schedule_id = request.GET.get('schedule_id')
    schedules = (
        Schedule.objects.filter(id=schedule_id).order_by('name')
        if schedule_id
        else Schedule.objects.all().order_by('name')
    )

    try:
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
        from openpyxl.utils import get_column_letter
    except Exception:
        import csv

        response = HttpResponse(content_type='text/csv')
        response['Content-Disposition'] = 'attachment; filename="schedules.csv"'
        writer = csv.writer(response)
        writer.writerow(['Week', 'Month', 'Date', 'COB Support Officer', 'Alternate Officer', 'EOD Support - Officer Name'])
        for schedule in schedules:
            instances = list(schedule.instances.select_related('member__user').order_by('start_date', 'period_index'))
            backup_member = schedule.schedule_members.filter(is_backup=True).select_related('user').order_by('order').first()
            eod_officer = schedule.eod_support_officer or (backup_member.user if backup_member else None)
            eod_name = (eod_officer.get_full_name() or '').strip() if eod_officer else ''
            for instance in instances:
                next_member = schedule.get_next_member(instance.member)
                writer.writerow([
                    instance.period_index + 1,
                    instance.start_date.strftime('%B, %Y'),
                    f"{instance.start_date.day} - {instance.end_date.day}",
                    instance.user.get_full_name(),
                    next_member.user.get_full_name() if next_member else '',
                    eod_name,
                ])
        return response

    def ordinal_day(value):
        suffix = 'th'
        if value % 100 not in (11, 12, 13):
            suffix = {1: 'st', 2: 'nd', 3: 'rd'}.get(value % 10, 'th')
        return f'{value}{suffix}'

    def compact_range(start_date, end_date):
        return f'{ordinal_day(start_date.day)} - {ordinal_day(end_date.day)}'

    def display_name(user_obj):
        if not user_obj:
            return ''
        return (user_obj.get_full_name() or '').strip() or getattr(user_obj, 'username', '')

    def build_rows_for_schedule(schedule):
        rows = []
        instances = list(
            schedule.instances.select_related('member__user').order_by('start_date', 'period_index')
        )

        if not instances:
            members = list(schedule.schedule_members.select_related('user').order_by('order'))
            if not members:
                return rows

            limit_date = schedule.end_date or (schedule.start_date + timedelta(days=83))
            current_date = schedule.start_date
            period_index = 0
            member_index = 0

            while current_date <= limit_date:
                member = members[member_index % len(members)]
                duration = max(1, member.duration_days)
                period_end = min(limit_date, current_date + timedelta(days=duration - 1))
                rows.append({
                    'week': period_index + 1,
                    'month': current_date.strftime('%B, %Y'),
                    'start_date': current_date,
                    'end_date': period_end,
                    'cob_support': display_name(member.user),
                    'alternate_support': display_name(schedule.get_next_member(member).user) if schedule.get_next_member(member) else '',
                    'eod_support': display_name(schedule.eod_support_officer) if schedule.eod_support_officer else (display_name(schedule.schedule_members.filter(is_backup=True).select_related('user').first().user) if schedule.schedule_members.filter(is_backup=True).exists() else display_name(member.user)),
                })
                period_index += 1
                current_date = period_end + timedelta(days=1)
                member_index += 1

            return rows

        backup_member = schedule.schedule_members.filter(is_backup=True).select_related('user').order_by('order').first()
        eod_name = display_name(schedule.eod_support_officer) if schedule.eod_support_officer else (display_name(backup_member.user) if backup_member else '')

        for instance in instances:
            next_member = schedule.get_next_member(instance.member)
            rows.append({
                'week': (instance.period_index or 0) + 1,
                'month': instance.start_date.strftime('%B, %Y'),
                'start_date': instance.start_date,
                'end_date': instance.end_date,
                'cob_support': display_name(instance.user),
                'alternate_support': display_name(next_member.user) if next_member else '',
                'eod_support': eod_name,
            })

        return rows

    def apply_table_style(ws, start_row, end_row, header_row, data_start_row):
        thin = Side(style='thin', color='000000')
        border = Border(left=thin, right=thin, top=thin, bottom=thin)
        peach = PatternFill('solid', fgColor='F8CBAD')
        white = PatternFill('solid', fgColor='FFFFFF')
        header_font = Font(name='Calibri', bold=True, size=11)
        title_font = Font(name='Calibri', bold=True, size=14)
        body_font = Font(name='Calibri', size=11)

        ws.sheet_view.zoomScale = 90
        ws.sheet_view.showGridLines = False
        ws.sheet_properties.pageSetUpPr.fitToPage = True
        ws.page_setup.orientation = 'landscape'
        ws.page_setup.fitToWidth = 1
        ws.page_setup.fitToHeight = 0
        ws.print_title_rows = '1:4'
        ws.page_margins.left = 0.25
        ws.page_margins.right = 0.25
        ws.page_margins.top = 0.4
        ws.page_margins.bottom = 0.4

        # title row
        ws.merge_cells('A1:F1')
        ws['A1'] = f"Weekly Roster: {schedule_title}"
        ws['A1'].font = title_font
        ws['A1'].alignment = Alignment(horizontal='left', vertical='center')

        # header blocks
        ws.merge_cells('A3:A4')
        ws.merge_cells('B3:B4')
        ws.merge_cells('C3:C4')
        ws.merge_cells('D3:E3')
        ws.merge_cells('F3:F4')

        ws['A3'] = 'Week'
        ws['B3'] = 'Month'
        ws['C3'] = 'Date'
        ws['D3'] = 'On-Site Support Officer'
        ws['D4'] = 'COB Support Officer'
        ws['E4'] = 'Alternate Officer'
        ws['F3'] = 'EOD Support - Officer Name'

        for cell_ref in ('A3', 'B3', 'C3', 'D3', 'D4', 'E4', 'F3'):
            ws[cell_ref].font = header_font
            ws[cell_ref].alignment = Alignment(horizontal='center', vertical='center', wrap_text=True)

        for row in range(3, end_row + 1):
            for col in range(1, 7):
                cell = ws.cell(row=row, column=col)
                cell.border = border
                if row >= data_start_row:
                    cell.font = body_font
                    cell.fill = peach if col >= 3 else white
                else:
                    cell.fill = white

        # Make sure all cells in merged header area are bordered
        for col in range(1, 7):
            for row in (3, 4):
                ws.cell(row=row, column=col).border = border

        ws.row_dimensions[1].height = 22
        ws.row_dimensions[3].height = 20
        ws.row_dimensions[4].height = 20

        for row in range(data_start_row, end_row + 1):
            ws.row_dimensions[row].height = 18
            for col in range(1, 7):
                ws.cell(row=row, column=col).border = border
                ws.cell(row=row, column=col).alignment = Alignment(vertical='center', wrap_text=True)
                ws.cell(row=row, column=col).font = body_font
                if col >= 3:
                    ws.cell(row=row, column=col).fill = peach
                else:
                    ws.cell(row=row, column=col).fill = white

        ws.column_dimensions['A'].width = 12
        ws.column_dimensions['B'].width = 18
        ws.column_dimensions['C'].width = 14
        ws.column_dimensions['D'].width = 19
        ws.column_dimensions['E'].width = 19
        ws.column_dimensions['F'].width = 22
        ws.freeze_panes = 'A5'

        # Apply rotated month labels per contiguous month group.
        month_groups = []
        current_month = None
        group_start = None
        for row in range(data_start_row, end_row + 1):
            month_value = ws.cell(row=row, column=2).value
            if month_value != current_month:
                if current_month is not None:
                    month_groups.append((group_start, row - 1, current_month))
                current_month = month_value
                group_start = row
        if current_month is not None:
            month_groups.append((group_start, end_row, current_month))

        for start_row_idx, end_row_idx, month_value in month_groups:
            if start_row_idx == end_row_idx:
                ws.cell(row=start_row_idx, column=2).alignment = Alignment(
                    horizontal='center', vertical='center', textRotation=45, wrap_text=True
                )
                continue
            ws.merge_cells(start_row=start_row_idx, start_column=2, end_row=end_row_idx, end_column=2)
            month_cell = ws.cell(row=start_row_idx, column=2)
            month_cell.value = month_value
            month_cell.alignment = Alignment(horizontal='center', vertical='center', textRotation=45, wrap_text=True)
            month_cell.border = border
            month_cell.fill = white

    workbook = Workbook()
    workbook.remove(workbook.active)

    export_schedules = list(schedules)
    if not export_schedules:
        export_schedules = []

    for index, schedule in enumerate(export_schedules):
        sheet_name = schedule.name[:31] or f'Schedule {index + 1}'
        worksheet = workbook.create_sheet(title=sheet_name)
        schedule_rows = build_rows_for_schedule(schedule)
        schedule_title = f'{schedule.start_date.strftime("%B")} - {schedule.end_date.strftime("%B, %Y")}' if schedule.end_date else schedule.name

        # Populate the data portion first, then apply the final formatting.
        for row_number, item in enumerate(schedule_rows, start=5):
            worksheet.cell(row=row_number, column=1, value=item['week'])
            worksheet.cell(row=row_number, column=2, value=item['month'])
            worksheet.cell(row=row_number, column=3, value=f"{compact_range(item['start_date'], item['end_date'])}")
            worksheet.cell(row=row_number, column=4, value=item['cob_support'])
            worksheet.cell(row=row_number, column=5, value=item['alternate_support'])
            worksheet.cell(row=row_number, column=6, value=item['eod_support'])

        if schedule_rows:
            apply_table_style(worksheet, 1, 4 + len(schedule_rows), 3, 5)
        else:
            # Empty sheet still keeps the sample-style header structure.
            schedule_title = schedule.name
            apply_table_style(worksheet, 1, 4, 3, 5)

    if not workbook.sheetnames:
        worksheet = workbook.create_sheet(title='Roster')
        schedule_title = 'Schedules'
        apply_table_style(worksheet, 1, 4, 3, 5)

    output = BytesIO()
    workbook.save(output)
    output.seek(0)

    filename = 'schedules-roster.xlsx' if not schedule_id else f'schedule-{schedule_id}-roster.xlsx'
    response = HttpResponse(
        output.getvalue(),
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    )
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    return response


@login_required
def help_contacts(request):
    return render(request, 'vfmDigitalSystem/help-contacts.html')


@login_required
def cob(request, draft_id=None):
    """
    COB (Close of Business) view.
    Accessible if:
    1. User is scheduled for today's COB, OR
    2. User is covering via an active override, OR
    3. User voluntarily performs COB for a colleague (passed as query param)
    """
    from django.shortcuts import render
    from datetime import date
    
    today = date.today()
    scheduled_user = request.user
    is_override = False
    override_reason = None

    requested_draft_id = draft_id or request.GET.get('draft_id')
    draft = None
    if requested_draft_id:
        if request.user.is_staff:
            draft = COBReports.objects.filter(id=requested_draft_id).first()
        else:
            draft = COBReports.objects.filter(
                id=requested_draft_id,
                user=request.user,
            ).first()

    # Staff can view all drafts; regular users see their own
    if request.user.is_staff:
        all_drafts = COBReports.objects.all().order_by('-for_date', '-updated_at')
    else:
        all_drafts = COBReports.objects.filter(user=request.user).order_by('-for_date', '-updated_at')
    incomplete_drafts = all_drafts.filter(is_completed=False)
    completed_drafts = all_drafts.filter(is_completed=True)
    
    # Check if user is attempting to perform COB on behalf of a colleague
    on_behalf_of = request.GET.get('on_behalf_of')
    if on_behalf_of:
        # Only allow when there is an active ScheduleOverride granting the
        # current user permission to cover the colleague for today.
        try:
            original_user = request.user.__class__.objects.get(id=on_behalf_of)
        except request.user.__class__.DoesNotExist:
            context = {'error': 'User not found'}
            return render(request, 'vfmDigitalSystem/COB.html', context, status=403)

        # Verify an active override exists where original_user is the one being
        # replaced and the replacement_user is the current user.
        has_override_for_colleague = ScheduleOverride.objects.filter(
            original_user=original_user,
            replacement_user=request.user,
            start_date__lte=today,
            end_date__gte=today,
            is_active=True
        ).exists()

        if not has_override_for_colleague:
            context = {
                'error': 'Schedule override required to perform COB for a colleague today. Please create an override first.',
                'current_user': request.user,
                'today': today,
                'scheduled_user': None,
                'active_override': None,
                'is_on_behalf_of': False,
                'is_override': False,
                'override_reason': None,
                'cob_draft': {},
                'cob_draft_step': 1,
                'cob_draft_id': '',
                'active_incomplete_draft': None,
                'incomplete_drafts': incomplete_drafts,
                'completed_drafts': completed_drafts,
                'pending_count': incomplete_drafts.count(),
                'completed_count': completed_drafts.count(),
                'precob_submission': None,
                'actual_cob_time_display': '',
                'scheduled_eod_availability_display': '',
                'actual_eod_availability_display': '',
                'eod_delayed_by_vfm': False,
                'eod_delay_duration_display': '00:00:00',
            }
            return render(request, 'vfmDigitalSystem/COB.html', context, status=403)

        # Allowed: treat the context as doing COB on behalf of the original user
        scheduled_user = original_user
        is_override = True
        override = ScheduleOverride.objects.filter(
            original_user=original_user,
            replacement_user=request.user,
            start_date__lte=today,
            end_date__gte=today,
            is_active=True
        ).first()
        override_reason = override.reason if override else None
    
    # Check if the scheduled user has a COB responsibility today
    # (Has a schedule instance covering today)
    has_schedule_today = ScheduleInstance.objects.filter(
        member__user=scheduled_user,
        start_date__lte=today,
        end_date__gte=today
    ).exists()
    
    # Check if user is covering via an active override
    if not has_schedule_today:
        has_override_today = ScheduleOverride.objects.filter(
            replacement_user=scheduled_user,
            start_date__lte=today,
            end_date__gte=today,
            is_active=True
        ).exists()
        
        if has_override_today:
            has_schedule_today = True
            is_override = True
            # Get override reason if available
            override = ScheduleOverride.objects.filter(
                replacement_user=scheduled_user,
                start_date__lte=today,
                end_date__gte=today,
                is_active=True
            ).first()
            if override:
                override_reason = override.reason
    
    if not has_schedule_today and draft is None:
        context = {
            'error': 'You are not scheduled for COB today. COB can only be performed during your scheduled period.',
            'current_user': request.user,
            'today': today,
            'scheduled_user': None,
            'active_override': None,
            'is_on_behalf_of': False,
            'is_override': False,
            'override_reason': None,
            'cob_draft': {},
            'cob_draft_step': 1,
            'cob_draft_id': '',
            'active_incomplete_draft': None,
            'incomplete_drafts': incomplete_drafts,
            'completed_drafts': completed_drafts,
            'pending_count': incomplete_drafts.count(),
            'completed_count': completed_drafts.count(),
            'precob_submission': None,
            'actual_cob_time_display': '',
            'scheduled_eod_availability_display': '',
            'actual_eod_availability_display': '',
            'eod_delayed_by_vfm': False,
            'eod_delay_duration_display': '00:00:00',
        }
        return render(request, 'vfmDigitalSystem/COB.html', context, status=403)

    # If ?new=1 is requested, create a fresh draft upfront with an ID and redirect
    if request.GET.get('new') == '1':
        try:
            # Create a new PreCOBSubmission with an assigned ID
            active_override = ScheduleOverride.objects.filter(
                replacement_user=request.user,
                start_date__lte=today,
                end_date__gte=today,
                is_active=True,
            ).first()
            
            schedule_instance = ScheduleInstance.objects.filter(
                member__user=request.user,
                start_date__lte=today,
                end_date__gte=today,
            ).first()
            
            schedule = active_override.schedule if active_override else (schedule_instance.schedule if schedule_instance else None)
            
            new_draft = COBReports.objects.create(
                user=request.user,
                for_date=today,
                schedule=schedule,
                override=active_override,
                is_override=bool(active_override),
                current_step=1,
                max_unlocked_step=1,
            )
            # Redirect to the draft URL with the new ID (no ?new=1)
            return redirect('cob', draft_id=str(new_draft.id))
        except Exception:
            # If draft creation fails, continue with the render
            pass

    if draft is None and not requested_draft_id:
        draft = COBReports.objects.filter(
            user=request.user,
            for_date=today,
            is_completed=False,
        ).first()

    # Load today's latest Pre-COB submission for the active schedule (if any)
    latest_precob = None
    try:
        precob_ctx = _get_active_cob_context_for_user(scheduled_user)
        latest_precob = COBReports.objects.filter(
            schedule=precob_ctx['schedule'],
            for_date=today,
            max_unlocked_step__gte=2,
        ).order_by('-created_at').first()
    except Exception:
        latest_precob = None

    precob_context = None
    if latest_precob:
        precob_context = {
            'id': str(latest_precob.id),
            'user_display': (latest_precob.user.get_full_name() or latest_precob.user.username),
            'created_at': latest_precob.created_at,
        }

    default_config = COBConfig.get_active_config()
    effective_config = COBConfig.get_config_for_date(today)
    default_label = (default_config.default_cob_time_label if default_config else None) or '20:00 CAT'

    def _config_time_info(config_obj, fallback_label):
        label = (getattr(config_obj, 'default_cob_time_label', '') or '').strip() if config_obj else ''
        time_value = getattr(config_obj, 'default_cob_time', None) if config_obj else None
        timezone_label = (getattr(config_obj, 'timezone_label', '') or '').strip() if config_obj else ''

        if time_value is None and label:
            try:
                time_value = datetime.strptime(label.split()[0], '%H:%M').time()
            except Exception:
                time_value = None

        display_label = label or fallback_label
        if time_value:
            display_label = time_value.strftime('%I:%M %p').lstrip('0')
            if timezone_label:
                display_label = f'{display_label} {timezone_label}'

        return time_value, display_label

    scheduled_source_config = default_config or effective_config
    actual_source_config = effective_config or default_config

    scheduled_time_obj, scheduled_eod_availability_display = _config_time_info(scheduled_source_config, default_label)
    actual_time_obj, actual_eod_availability_display = _config_time_info(actual_source_config, default_label)

    eod_delayed_by_vfm = False
    eod_delay_duration_display = '00:00:00'
    try:
        if scheduled_time_obj and actual_time_obj:
            scheduled_minutes = (scheduled_time_obj.hour * 60) + scheduled_time_obj.minute
            actual_minutes = (actual_time_obj.hour * 60) + actual_time_obj.minute
            if actual_minutes > scheduled_minutes:
                eod_delayed_by_vfm = True
                eod_delay_duration_display = str(timedelta(minutes=actual_minutes - scheduled_minutes))
    except Exception:
        eod_delayed_by_vfm = False
        eod_delay_duration_display = '00:00:00'

    actual_cob_time_display = actual_eod_availability_display

    # Fetch all active users for the Completed By dropdown
    from userManagement.models import User
    system_users = User.objects.filter(is_active=True).order_by('first_name', 'last_name')

    context = {
        'today': today,
        'scheduled_user': scheduled_user,
        'active_override': _get_active_cob_context_for_user(scheduled_user)['active_override'] if scheduled_user else None,
        'is_on_behalf_of': on_behalf_of is not None,
        'is_override': is_override,
        'override_reason': override_reason,
        'cob_draft': _submission_to_form_data(draft) if draft else {},
        'cob_draft_step': draft.current_step if draft else 1,
        'cob_draft_id': str(draft.id) if draft else '',
        'active_incomplete_draft': draft,
        'incomplete_drafts': incomplete_drafts,
        'completed_drafts': completed_drafts,
        'pending_count': incomplete_drafts.count(),
        'completed_count': completed_drafts.count(),
        'precob_submission': precob_context,
        'actual_cob_time_display': actual_cob_time_display,
        'scheduled_eod_availability_display': scheduled_eod_availability_display,
        'actual_eod_availability_display': actual_eod_availability_display,
        'eod_delayed_by_vfm': eod_delayed_by_vfm,
        'eod_delay_duration_display': eod_delay_duration_display,
        'system_users': system_users,
        'current_user': request.user,
    }
    
    return render(request, 'vfmDigitalSystem/COB.html', context)


def _get_active_cob_context_for_user(user):
    today = date.today()
    active_override = ScheduleOverride.objects.filter(
        replacement_user=user,
        start_date__lte=today,
        end_date__gte=today,
        is_active=True,
    ).select_related('schedule').first()

    schedule_instance = ScheduleInstance.objects.filter(
        member__user=user,
        start_date__lte=today,
        end_date__gte=today,
    ).select_related('schedule').first()

    schedule = active_override.schedule if active_override else (schedule_instance.schedule if schedule_instance else None)
    return {
        'today': today,
        'active_override': active_override,
        'schedule': schedule,
    }


EOD_COLUMN_FIELDS = [
    'completed_by', 'eod_date', 't24_version', 'scheduled_avail_time', 'actual_avail_time',
    'delay_duration', 'delay_authorized_by', 'normal_eod_start', 'precheck_start', 'eod_backup_start',
    'prebatch_start', 'prebatch_end', 'prebatch_duration', 'cob_start', 'sod_start', 'cob_duration',
    'sod_finish', 'sod_duration', 'postbatch_start', 'postbatch_end', 'postbatch_duration', 'eod_end',
    'today_date', 'last_working_day', 'next_working_day', 'bnk_eod', 'bnk_eod_comment', 'bnk_dir',
    'bnk_dir_comment', 'bnk_sod', 'bnk_sod_comment', 's3fs', 's3fs_comment', 't24doc', 't24doc_comment',
    'total_archive', 'total_archive_comment', 'new_customers', 'new_accounts', 'teller_to_teller',
    'cash_withdrawal', 'adjust_denominations', 'cash_deposits', 'total_teller', 'accounting_entries',
    'account_transfer', 'salary_payment', 'total_funds_transfer', 'data_capture', 'loans_deposits',
    'loans', 'txn_comments', 'include_mismatch_crb', 'include_gl_summary', 'db_health_date',
    'db_health_checked_by', 'db_health_comments', 'include_eee', 'eee_date_checked', 'eee_checked_by',
    'unallocated_status', 'eee_comments', 'include_large_file',
]

HOLIDAY_TABLE_MONTHS = [
    'Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun',
    'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec',
]


def _coerce_eod_form_value(value):
    if isinstance(value, list):
        for item in reversed(value):
            if item not in (None, ''):
                value = item
                break
        else:
            value = ''
    if value is None:
        return ''
    if value is True:
        return 'on'
    if value is False:
        return ''
    return value


def _apply_eod_columns(submission, form_data):
    for field_name in EOD_COLUMN_FIELDS:
        setattr(submission, field_name, _coerce_eod_form_value(form_data.get(field_name, '')))


def _normalize_cob_form_data(form_data):
    if not isinstance(form_data, dict):
        return {}

    nested_eod_form = form_data.get('eod_form')
    if isinstance(nested_eod_form, dict):
        merged_form_data = dict(form_data)
        merged_form_data.update(nested_eod_form)
        return merged_form_data

    return form_data


def _build_screenshot_payload(form_data):
    labels = form_data.get('screenshot_label[]') or form_data.get('screenshot_label') or []
    data_values = form_data.get('screenshot_data[]') or form_data.get('screenshot_data') or []

    if isinstance(labels, str):
        labels = [labels]
    if isinstance(data_values, str):
        data_values = [data_values]

    payload = []
    max_items = max(len(labels), len(data_values)) if (labels or data_values) else 0
    for index in range(max_items):
        label = ''
        data_value = ''
        if index < len(labels):
            label = str(labels[index] or '').strip()
        if index < len(data_values):
            data_value = str(data_values[index] or '').strip()
        if not label and not data_value:
            continue
        payload.append({'label': label, 'data': data_value})

    return payload


def _save_cob_submission_payload(submission, *, form_data, draft_date, draft_schedule, current_step, latest_precob, owner_user, active_override):
    incoming_form_data = _normalize_cob_form_data(form_data)
    incoming_form_data['screenshot_payload'] = _build_screenshot_payload(incoming_form_data)

    try:
        incoming_form_data['eod_date'] = draft_date.isoformat()
        if latest_precob and getattr(latest_precob, 'user', None):
            incoming_form_data['completed_by'] = (latest_precob.user.get_full_name() or latest_precob.user.username)
        else:
            incoming_form_data['completed_by'] = (owner_user.get_full_name() or owner_user.username)
    except Exception:
        pass

    submission.schedule = draft_schedule
    submission.override = submission.override or active_override
    submission.is_override = bool(submission.override)
    submission.current_step = current_step
    submission.max_unlocked_step = int(incoming_form_data.get('max_unlocked_step') or submission.max_unlocked_step or 1)
    submission.actual_cob_time = (incoming_form_data.get('actual_cob_time') or submission.actual_cob_time or '')
    if not submission.created_by_id:
        submission.created_by = owner_user
    submission.updated_by = owner_user
    submission.screenshot_payload = incoming_form_data.get('screenshot_payload') or submission.screenshot_payload

    # delay fields
    submission.delay_choice = (incoming_form_data.get('checklist_answers') or {}).get('delay', {}).get('choice') or submission.delay_choice
    submission.delay_ticket = (incoming_form_data.get('checklist_answers') or {}).get('delay', {}).get('ticket') or submission.delay_ticket
    try:
        dt = incoming_form_data.get('delay_time') or (incoming_form_data.get('checklist_answers') or {}).get('delay', {}).get('actual_time')
        if dt:
            submission.delay_time = datetime.strptime(dt, '%H:%M').time()
    except Exception:
        pass

    # sysdate
    chk = incoming_form_data.get('checklist_answers') or {}
    sysdate = chk.get('sysdate') or {}
    submission.sysdate_choice = sysdate.get('choice') or submission.sysdate_choice
    try:
        if sysdate.get('today'):
            submission.sysdate_today = datetime.fromisoformat(sysdate.get('today')).date()
    except Exception:
        pass
    try:
        if sysdate.get('last_working_day'):
            submission.sysdate_last_working_day = datetime.fromisoformat(sysdate.get('last_working_day')).date()
    except Exception:
        pass
    try:
        if sysdate.get('next_working_day'):
            submission.sysdate_next_working_day = datetime.fromisoformat(sysdate.get('next_working_day')).date()
    except Exception:
        pass

    # changes
    changes = chk.get('changes') or {}
    submission.changes_choice = changes.get('choice') or submission.changes_choice
    submission.changes_reports = changes.get('reports') or submission.changes_reports
    submission.changes_services = changes.get('services') or submission.changes_services
    submission.changes_holiday_table = changes.get('holiday_table') or submission.changes_holiday_table
    submission.changes_user_errors = changes.get('user_errors') or submission.changes_user_errors

    # unauthorised
    unauth = incoming_form_data.get('unauthorised') or (chk.get('unauthorised') or {}).get('rows') or []
    submission.unauthorised_choice = (chk.get('unauthorised') or {}).get('choice') or submission.unauthorised_choice

    # Flat EOD columns from the stage-2 form
    _apply_eod_columns(submission, incoming_form_data)

    submission.save()

    # Sync unauthorised rows: replace existing rows for this submission
    try:
        submission.unauthorised_rows.all().delete()
        for row in unauth:
            if not isinstance(row, dict):
                continue
            code = str(row.get('code') or '').strip() or 'OTHER'
            other = str(row.get('other') or '').strip()
            raw_amount = str(row.get('amount') or '').strip() or '0'
            try:
                amount = Decimal(raw_amount)
            except (InvalidOperation, ValueError):
                amount = Decimal('0')
            UnauthorisedAmount.objects.create(
                submission=submission,
                code=code,
                other=other,
                amount=amount,
                created_by=owner_user,
                updated_by=owner_user,
            )
    except Exception:
        pass

    return submission


def _submission_to_form_data(submission: COBReports):
    """Build the frontend-compatible form_data dict from a PreCOBSubmission."""
    if not submission:
        return {}

    def fmt_time(t):
        try:
            return t.strftime('%H:%M') if t else ''
        except Exception:
            return str(t) if t else ''

    # unauthorised rows
    unauth_rows = []
    try:
        for r in submission.unauthorised_rows.all():
            unauth_rows.append({
                'code': r.code or '',
                'other': r.other or '',
                'amount': str(r.amount) if r.amount is not None else ''
            })
    except Exception:
        unauth_rows = []

    form = {
        'id': str(submission.id),
        'current_step': submission.current_step or 1,
        'max_unlocked_step': submission.max_unlocked_step or 1,
        'active_step': submission.current_step or 1,
        'actual_cob_time': submission.actual_cob_time or '',
        'delay_time': fmt_time(submission.delay_time),
        'unauthorised': unauth_rows,
        'screenshot_payload': submission.screenshot_payload or [],
        'checklist_answers': {
            'delay': {
                'choice': submission.delay_choice or None,
                'ticket': submission.delay_ticket or '',
                'actual_time': fmt_time(submission.delay_time),
            },
            'unauthorised': {
                'choice': submission.unauthorised_choice or None,
                'rows': unauth_rows,
            },
            'sysdate': {
                'choice': submission.sysdate_choice or None,
                'today': submission.sysdate_today.isoformat() if submission.sysdate_today else '',
                'last_working_day': submission.sysdate_last_working_day.isoformat() if submission.sysdate_last_working_day else '',
                'next_working_day': submission.sysdate_next_working_day.isoformat() if submission.sysdate_next_working_day else '',
            },
            'changes': {
                'choice': submission.changes_choice or None,
                'reports': submission.changes_reports or '',
                'services': submission.changes_services or '',
                'holiday_table': submission.changes_holiday_table or '',
                'user_errors': submission.changes_user_errors or '',
            },
        }
    }

    for field_name in EOD_COLUMN_FIELDS:
        form[field_name] = getattr(submission, field_name, '') or ''
    return form


@login_required
@require_http_methods(["GET"])
def api_cob_progress(request):
    ctx = _get_active_cob_context_for_user(request.user)
    requested_draft_id = request.GET.get('draft_id')
    draft = None
    if requested_draft_id:
        draft = COBReports.objects.filter(
            id=requested_draft_id,
            user=request.user,
        ).first()

    if ctx['schedule'] is None and draft is None:
        return JsonResponse({'success': False, 'error': 'No active COB schedule or override was found for today.'}, status=400)

    if draft is None:
        draft = COBReports.objects.filter(
            user=request.user,
            for_date=ctx['today'],
            is_completed=False,
        ).first()

    return JsonResponse({
        'success': True,
        'draft': {
            'id': str(draft.id) if draft else None,
            'current_step': draft.current_step if draft else 1,
            'form_data': _submission_to_form_data(draft) if draft else {},
            'updated_at': draft.updated_at.isoformat() if draft else None,
        }
    })


@login_required
@require_http_methods(["POST"])
def api_cob_progress_save(request):
    try:
        payload = json.loads(request.body or '{}')
    except json.JSONDecodeError:
        return JsonResponse({'success': False, 'error': 'Invalid JSON payload.'}, status=400)

    ctx = _get_active_cob_context_for_user(request.user)
    requested_draft_id = payload.get('draft_id')
    submission = None
    if requested_draft_id:
        submission = COBReports.objects.filter(id=requested_draft_id, user=request.user).first()

    draft_date = submission.for_date if submission and submission.for_date else ctx['today']
    draft_schedule = submission.schedule if submission and submission.schedule else ctx['schedule']

    if draft_schedule is None and submission is None:
        return JsonResponse({'success': False, 'error': 'No active COB schedule or override was found for today.'}, status=400)

    # Ensure EOD is being performed by the Pre-COB submitter for the draft date and inject Pre-COB values
    latest_precob = COBReports.objects.filter(
        schedule=draft_schedule,
        for_date=draft_date,
        user=request.user,
        max_unlocked_step__gte=2,
    ).order_by('-created_at').first()
    if not latest_precob or latest_precob.user != request.user:
        return JsonResponse({'success': False, 'error': 'EOD may only be performed by the user who submitted the Pre-COB checklist.'}, status=403)

    incoming_form_data = payload.get('form_data') or {}
    if not isinstance(incoming_form_data, dict):
        return JsonResponse({'success': False, 'error': 'form_data must be a JSON object.'}, status=400)

    current_step = payload.get('current_step') or 1
    try:
        current_step = int(current_step)
    except (ValueError, TypeError):
        return JsonResponse({'success': False, 'error': 'current_step must be an integer.'}, status=400)

    if current_step < 1:
        current_step = 1

    if submission is None:
        submission, _ = COBReports.objects.get_or_create(
            user=request.user,
            for_date=draft_date,
            defaults={
                'schedule': draft_schedule,
                'override': ctx['active_override'],
                'is_override': bool(ctx['active_override']),
                'current_step': current_step,
                'created_by': request.user,
                'updated_by': request.user,
            }
        )

    try:
        with transaction.atomic():
            if submission.is_completed:
                submission.is_completed = False
                submission.completed_at = None

            _save_cob_submission_payload(
                submission,
                form_data=incoming_form_data,
                draft_date=draft_date,
                draft_schedule=draft_schedule,
                current_step=current_step,
                latest_precob=latest_precob,
                owner_user=request.user,
                active_override=ctx['active_override'],
            )
    except Exception:
        return JsonResponse({'success': False, 'error': 'Failed to save progress.'}, status=500)

    return JsonResponse({
        'success': True,
        'message': 'Progress saved.',
        'updated_at': submission.updated_at.isoformat(),
    })


@login_required
@require_http_methods(["POST"])
def api_cob_progress_complete(request):
    try:
        payload = json.loads(request.body or '{}')
    except json.JSONDecodeError:
        payload = {}

    ctx = _get_active_cob_context_for_user(request.user)
    requested_draft_id = payload.get('draft_id')
    incoming_form_data = payload.get('form_data') or {}
    if incoming_form_data and not isinstance(incoming_form_data, dict):
        return JsonResponse({'success': False, 'error': 'form_data must be a JSON object.'}, status=400)

    submission = None
    if requested_draft_id:
        submission = COBReports.objects.filter(id=requested_draft_id, is_completed=False).first()

    if ctx['schedule'] is None and submission is None:
        return JsonResponse({'success': False, 'error': 'No active COB schedule or override was found for today.'}, status=400)

    if submission is None:
        submission = COBReports.objects.filter(for_date=ctx['today'], is_completed=False).first()

    if not submission:
        return JsonResponse({'success': True, 'message': 'No draft found to finalize.'})

    draft_date = submission.for_date if submission and submission.for_date else ctx['today']
    draft_schedule = submission.schedule if submission and submission.schedule else ctx['schedule']

    try:
        with transaction.atomic():
            if incoming_form_data:
                _save_cob_submission_payload(
                    submission,
                    form_data=incoming_form_data,
                    draft_date=draft_date,
                    draft_schedule=draft_schedule,
                    current_step=3,
                    latest_precob=None,
                    owner_user=request.user,
                    active_override=ctx['active_override'],
                )

            submission.current_step = 3
            submission.is_completed = True
            submission.completed_at = timezone.now()
            # persist audit info into notes for traceability
            try:
                completed_by = (request.user.get_full_name() or request.user.username)
                if not getattr(submission, 'completed_by', ''):
                    submission.completed_by = completed_by
                submission.notes = (submission.notes or '') + f"\nFinalized by {completed_by} on {submission.completed_at.isoformat()}"
            except Exception:
                pass
            submission.updated_by = request.user
            submission.save(update_fields=['is_completed', 'completed_at', 'current_step', 'notes', 'completed_by', 'updated_by', 'updated_at'])
    except Exception:
        return JsonResponse({'success': False, 'error': 'Failed to finalize draft.'}, status=500)

    return JsonResponse({'success': True, 'message': 'COB draft finalized.'})


@login_required
@require_http_methods(["POST"])
def api_cob_progress_delete(request):
    try:
        payload = json.loads(request.body or '{}')
    except json.JSONDecodeError:
        payload = {}

    draft_id = payload.get('draft_id') or request.POST.get('draft_id')
    if not draft_id:
        return JsonResponse({'success': False, 'error': 'draft_id is required.'}, status=400)

    delete_qs = COBReports.objects.filter(
        id=draft_id,
        is_completed=False,
    )
    if not request.user.is_staff:
        delete_qs = delete_qs.filter(user=request.user)

    submission = delete_qs.first()

    if not submission:
        return JsonResponse({'success': False, 'error': 'Pending draft not found or you do not have permission to delete it.'}, status=404)

    submission.delete()
    return JsonResponse({'success': True, 'message': 'Pending COB draft deleted.'})


@login_required
@require_http_methods(["POST"])
def api_precob_submit(request):
    try:
        payload = json.loads(request.body or '{}')
    except json.JSONDecodeError:
        return JsonResponse({'success': False, 'error': 'Invalid JSON payload.'}, status=400)

    ctx = _get_active_cob_context_for_user(request.user)
    today = ctx['today']
    active_override = ctx['active_override']
    schedule = ctx['schedule']
    if schedule is None:
        return JsonResponse({
            'success': False,
            'error': 'No active COB schedule or override was found for today.'
        }, status=400)

    config = COBConfig.get_config_for_date(today)
    actual_cob_time = str(payload.get('actual_cob_time') or '').strip() or (config.default_cob_time_label if config else '20:00 CAT')
    delay_time_value = str(payload.get('delay_time') or '').strip()
    delay_time = None
    if delay_time_value:
        try:
            delay_time = datetime.strptime(delay_time_value, '%H:%M').time()
        except ValueError:
            return JsonResponse({'success': False, 'error': 'Invalid delay time format.'}, status=400)

    checklist_data = payload.get('checklist_answers') or {}
    unauthorised_rows = payload.get('unauthorised') or []
    requested_draft_id = payload.get('draft_id')

    with transaction.atomic():
        # Reuse the exact draft opened in the browser when possible.
        submission = None
        if requested_draft_id:
            submission = COBReports.objects.filter(
                id=requested_draft_id,
                user=request.user,
                schedule=schedule,
                for_date=today,
            ).first()

        # Fallback to the latest draft for today if no draft_id was supplied.
        if submission is None:
            submission = COBReports.objects.filter(user=request.user, schedule=schedule, for_date=today).first()
        if submission:
            submission.actual_cob_time = actual_cob_time
            submission.delay_time = delay_time
            submission.is_override = bool(active_override)
            submission.schedule = schedule
            submission.override = active_override
            submission.user = request.user
            if not submission.created_by_id:
                submission.created_by = request.user
            submission.updated_by = request.user
        else:
            submission = COBReports.objects.create(
                user=request.user,
                schedule=schedule,
                override=active_override,
                actual_cob_time=actual_cob_time,
                delay_time=delay_time,
                is_override=bool(active_override),
                for_date=today,
                created_by=request.user,
                updated_by=request.user,
            )

        # Map checklist_data into explicit fields where possible
        try:
            chk = checklist_data or {}
            # delay
            delay = chk.get('delay') or {}
            submission.delay_choice = delay.get('choice') or submission.delay_choice
            submission.delay_ticket = delay.get('ticket') or submission.delay_ticket
            try:
                if delay.get('actual_time'):
                    submission.delay_time = datetime.strptime(delay.get('actual_time'), '%H:%M').time()
            except Exception:
                pass

            # sysdate
            sysd = chk.get('sysdate') or {}
            submission.sysdate_choice = sysd.get('choice') or submission.sysdate_choice
            try:
                if sysd.get('today'):
                    submission.sysdate_today = datetime.fromisoformat(sysd.get('today')).date()
            except Exception:
                pass
            try:
                if sysd.get('last_working_day'):
                    submission.sysdate_last_working_day = datetime.fromisoformat(sysd.get('last_working_day')).date()
            except Exception:
                pass
            try:
                if sysd.get('next_working_day'):
                    submission.sysdate_next_working_day = datetime.fromisoformat(sysd.get('next_working_day')).date()
            except Exception:
                pass

            # changes
            ch = chk.get('changes') or {}
            submission.changes_choice = ch.get('choice') or submission.changes_choice
            submission.changes_reports = ch.get('reports') or submission.changes_reports
            submission.changes_services = ch.get('services') or submission.changes_services
            submission.changes_holiday_table = ch.get('holiday_table') or submission.changes_holiday_table
            submission.changes_user_errors = ch.get('user_errors') or submission.changes_user_errors

            # unauthorised choice
            una = chk.get('unauthorised') or {}
            submission.unauthorised_choice = una.get('choice') or submission.unauthorised_choice
        except Exception:
            pass

        submission.save()

        created_rows = []
        for row in unauthorised_rows:
            if not isinstance(row, dict):
                continue
            raw_code = str(row.get('code') or '').strip()
            raw_other = str(row.get('other') or '').strip()
            raw_amount = str(row.get('amount') or '').strip() or '0'

            if not raw_code and not raw_other:
                continue

            code = raw_code.upper() if raw_code else 'OTHER'
            other = raw_other
            if code not in {'AC', 'FT', 'LD', 'CU', 'OTHER'}:
                other = raw_code
                code = 'OTHER'

            try:
                amount = Decimal(raw_amount)
            except (InvalidOperation, ValueError):
                return JsonResponse({'success': False, 'error': f'Invalid amount: {raw_amount}'}, status=400)

            created_rows.append(UnauthorisedAmount.objects.create(
                submission=submission,
                code=code,
                other=other,
                amount=amount,
                created_by=request.user,
                updated_by=request.user,
            ))

        # keep in-progress state persisted for later stages on the PreCOBSubmission
        try:
            submission.current_step = 2
            submission.max_unlocked_step = max(submission.max_unlocked_step or 1, 2)
            submission.actual_cob_time = actual_cob_time
            submission.delay_time = delay_time
            submission.save()
        except Exception:
            pass


    return JsonResponse({
        'success': True,
        'message': 'Pre-COB checklist submitted successfully.',
        'submission_id': str(submission.id),
        'created_unauthorised_rows': len(created_rows),
    })


def _resolve_schedule_coverage(schedule, start_date, end_date):
    """Resolve which scheduled member covers each day in the requested range.
    
    Properly handles variable duration_days per member by simulating the rotation
    sequence from schedule.start_date forward.
    """
    # Prefer persisted ScheduleInstance rows if they exist for this schedule
    instances = ScheduleInstance.objects.filter(
        schedule=schedule,
        start_date__lte=end_date,
        end_date__gte=start_date
    ).select_related('member', 'user').order_by('start_date')

    if instances.exists():
        # Include any explicit overridden segments, but never mutate the base
        # ScheduleInstance rows. OverriddenInstance rows will represent
        # replacements for specific sub-ranges and are displayed alongside
        # the original scheduled instance for auditing and clarity.
        overridden_qs = OverriddenInstance.objects.filter(
            schedule_instance__in=instances,
            start_date__lte=end_date,
            end_date__gte=start_date
        ).select_related('replacement_user', 'schedule_instance', 'override').order_by('start_date')

        overrides_by_instance = {}
        for o in overridden_qs:
            overrides_by_instance.setdefault(str(o.schedule_instance_id), []).append(o)

        coverage = []
        for inst in instances:
            inst_start = max(inst.start_date, start_date)
            inst_end = min(inst.end_date, end_date)
            if inst_start > inst_end:
                continue

            inst_overrides = overrides_by_instance.get(str(inst.id), [])
            if not inst_overrides:
                coverage.append({
                    'member_id': str(inst.member.id),
                    'user_id': str(inst.user.id),
                    'user_name': inst.user.get_full_name(),
                    'start_date': inst_start.isoformat(),
                    'end_date': inst_end.isoformat(),
                    'duration_days': (inst_end - inst_start).days + 1,
                    'instance_id': str(inst.id),
                    'is_override_segment': False,
                })
                continue

            # There are one or more override segments for this instance.
            cursor = inst_start
            for seg in inst_overrides:
                seg_start = max(seg.start_date, inst_start)
                seg_end = min(seg.end_date, inst_end)
                if cursor < seg_start:
                    coverage.append({
                        'member_id': str(inst.member.id),
                        'user_id': str(inst.user.id),
                        'user_name': inst.user.get_full_name(),
                        'start_date': cursor.isoformat(),
                        'end_date': (seg_start - timedelta(days=1)).isoformat(),
                        'duration_days': ((seg_start - timedelta(days=1)) - cursor).days + 1,
                        'instance_id': str(inst.id),
                        'is_override_segment': False,
                    })

                # For the overridden range, include both the original and the replacement
                coverage.append({
                    'member_id': str(inst.member.id),
                    'user_id': str(inst.user.id),
                    'user_name': inst.user.get_full_name(),
                    'start_date': seg_start.isoformat(),
                    'end_date': seg_end.isoformat(),
                    'duration_days': (seg_end - seg_start).days + 1,
                    'instance_id': str(inst.id),
                    'is_override_segment': True,
                    'override_id': str(seg.override.id) if seg.override else None,
                })

                coverage.append({
                    'member_id': str(inst.member.id),
                    'user_id': str(seg.replacement_user.id),
                    'user_name': seg.replacement_user.get_full_name(),
                    'start_date': seg_start.isoformat(),
                    'end_date': seg_end.isoformat(),
                    'duration_days': (seg_end - seg_start).days + 1,
                    'instance_id': str(inst.id),
                    'is_override_segment': True,
                    'override_id': str(seg.override.id) if seg.override else None,
                })

                cursor = seg_end + timedelta(days=1)

            if cursor <= inst_end:
                coverage.append({
                    'member_id': str(inst.member.id),
                    'user_id': str(inst.user.id),
                    'user_name': inst.user.get_full_name(),
                    'start_date': cursor.isoformat(),
                    'end_date': inst_end.isoformat(),
                    'duration_days': (inst_end - cursor).days + 1,
                    'instance_id': str(inst.id),
                    'is_override_segment': False,
                })

        return coverage

    members = list(schedule.schedule_members.select_related('user').order_by('order'))
    if not members:
        return []
    
    # Build a map of each date to the member covering it
    date_to_member = {}
    current_date = schedule.start_date
    member_index = 0
    
    # Simulate rotation until we reach end_date
    while current_date <= end_date:
        member = members[member_index % len(members)]
        duration = member.duration_days or schedule._get_rotation_duration()
        
        # This member covers current_date through current_date + duration - 1
        for day_offset in range(duration):
            day = current_date + timedelta(days=day_offset)
            if day <= end_date:
                date_to_member[day] = member
        
        # Advance to next member's start date
        current_date += timedelta(days=duration)
        member_index += 1
    
    # Now compress contiguous date ranges within the query window
    coverage = []
    current_member = None
    range_start = None
    
    for check_date in (start_date + timedelta(days=n) for n in range((end_date - start_date).days + 1)):
        member = date_to_member.get(check_date)
        
        # If no member for this date (before schedule start), skip
        if member is None:
            if current_member is not None:
                # Flush previous range
                coverage.append({
                    'member_id': str(current_member.id),
                    'user_id': str(current_member.user.id),
                    'user_name': current_member.user.get_full_name(),
                    'start_date': range_start.isoformat(),
                    'end_date': (check_date - timedelta(days=1)).isoformat(),
                    'duration_days': ((check_date - timedelta(days=1)) - range_start).days + 1,
                })
            current_member = None
            range_start = None
            continue
        
        # If member changed, flush previous range and start new one
        if current_member and member.id != current_member.id:
            coverage.append({
                'member_id': str(current_member.id),
                'user_id': str(current_member.user.id),
                'user_name': current_member.user.get_full_name(),
                'start_date': range_start.isoformat(),
                'end_date': (check_date - timedelta(days=1)).isoformat(),
                'duration_days': ((check_date - timedelta(days=1)) - range_start).days + 1,
            })
            current_member = None
            range_start = None
        
        # Start new range if needed
        if current_member is None:
            current_member = member
            range_start = check_date
    
    # Flush final range
    if current_member is not None and range_start is not None:
        coverage.append({
            'member_id': str(current_member.id),
            'user_id': str(current_member.user.id),
            'user_name': current_member.user.get_full_name(),
            'start_date': range_start.isoformat(),
            'end_date': end_date.isoformat(),
            'duration_days': (end_date - range_start).days + 1,
        })
    
    return coverage

@login_required
def get_holidays(request):
    """
    Return Malawi public holidays as JSON for the calendar.
    """
    try:
        if holidays is None:
            return JsonResponse(
                {'success': False, 'error': 'Holiday support package is not installed.'},
                status=500,
            )

        year = int(request.GET.get('year', datetime.now().year))
        country = request.GET.get('country', 'MW').upper()

        holiday_calendar = holidays.country_holidays(country, years=[year])

        holiday_events = []
        for holiday_date, holiday_name in holiday_calendar.items():
            holiday_events.append({
                'title': f'{holiday_name}',
                'start': holiday_date.isoformat(),
                'end': (holiday_date + timedelta(days=1)).isoformat(),
                'backgroundColor': '#6c757d',
                'borderColor': '#6c757d',
                'textColor': '#fff',
                'display': 'background',
                'extendedProps': {
                    'type': 'Holiday',
                    'description': holiday_name,
                    'country': country,
                    'year': year,
                }
            })

        return JsonResponse({'success': True, 'holidays': holiday_events})

    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=500)


# ========================
# SCHEDULE API ENDPOINTS
# ========================

@login_required
@require_http_methods(["GET"])
def api_schedules_list(request):
    """Fetch schedules with optional status filter and current member details."""
    try:
        status = (request.GET.get('status') or 'active').lower()

        def get_display_current_member(schedule, as_of_date):
            members = list(schedule.members())
            if not members:
                return None

            if as_of_date < schedule.start_date:
                return members[0]

            if hasattr(schedule, 'end_date') and schedule.end_date and as_of_date > schedule.end_date:
                return None

            override = schedule._get_active_override(as_of_date)
            if override:
                return members[0]

            days_elapsed = (as_of_date - schedule.start_date).days
            days_per_rotation = schedule._get_rotation_duration()
            current_index = (days_elapsed // days_per_rotation) % len(members)
            return members[current_index]

        schedules = Schedule.objects.all().prefetch_related(
            'schedule_members__user',
            'overrides'
        )

        if status == 'active':
            schedules = schedules.filter(is_active=True)
        elif status in ('inactive', 'paused'):
            schedules = schedules.filter(is_active=False)

        schedules = schedules.order_by('name')

        data = []
        today = date.today()

        for schedule in schedules:
            current_member = schedule.get_current_member(today) if schedule.is_active else get_display_current_member(schedule, today)
            next_member = schedule.get_next_member(current_member) if current_member else None
            next_rotation = schedule.get_next_rotation_date(today)
            is_completed = schedule.is_completed

            data.append({
                'id': str(schedule.id),
                'name': schedule.name,
                'description': schedule.description,
                    'start_date': schedule.start_date.isoformat(),
                    'end_date': schedule.end_date.isoformat() if getattr(schedule, 'end_date', None) else None,
                    'rotation_type': schedule.get_rotation_type_display(),
                'eod_support_officer': {
                    'id': str(schedule.eod_support_officer.id),
                    'username': schedule.eod_support_officer.username,
                    'full_name': schedule.eod_support_officer.get_full_name(),
                } if schedule.eod_support_officer else None,
                'is_active': schedule.is_active,
                'is_completed': is_completed,
                'is_edit_locked': schedule.is_edit_locked(),
                'current_member': {
                    'id': str(current_member.id) if current_member else None,
                    'user': {
                        'id': str(current_member.user.id),
                        'username': current_member.user.username,
                        'full_name': current_member.user.get_full_name(),
                    } if current_member else None,
                    'order': current_member.order if current_member else None,
                    'duration_days': current_member.duration_days if current_member else None,
                } if current_member else None,
                'next_member': {
                    'id': str(next_member.id) if next_member else None,
                    'user': {
                        'id': str(next_member.user.id),
                        'username': next_member.user.username,
                        'full_name': next_member.user.get_full_name(),
                    } if next_member else None,
                } if next_member else None,
                'next_rotation_date': next_rotation.isoformat() if next_rotation else None,
                'member_count': schedule.get_member_count(),
            })

        return JsonResponse({'success': True, 'schedules': data})

    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=500)


@login_required
@require_http_methods(["POST"])
def api_schedule_create(request):
    """Create a new schedule with initial members."""
    try:
        data = json.loads(request.body)
        
        # Create schedule
        form = ScheduleForm(data)
        if not form.is_valid():
            return JsonResponse({
                'success': False,
                'errors': form.errors
            }, status=400)

        schedule = form.save()

        from .models import ActivityLog
        ActivityLog.log_schedule_created(schedule, user=request.user)

        # Add members if provided
        members_data = data.get('members', [])
        saved_members = 0
        for member_data in members_data:
            member_form = ScheduleMemberForm(
                member_data,
                schedule=schedule
            )
            if member_form.is_valid():
                member_form.instance.schedule = schedule
                member_form.save()
                saved_members += 1
            else:
                # Log validation errors for debugging
                import logging
                logger = logging.getLogger(__name__)
                logger.warning(f'Member form validation failed for schedule {schedule.id}: {member_form.errors}')
        
        if not saved_members and members_data:
            return JsonResponse({
                'success': False,
                'error': f'Failed to add members: no valid members could be saved. Check that all users have Digital System app access.',
                'member_errors': [str(m) for m in members_data]
            }, status=400)

        return JsonResponse({
            'success': True,
            'message': f'Schedule "{schedule.name}" created successfully',
            'schedule': {
                'id': str(schedule.id),
                'name': schedule.name,
            }
        })

    except json.JSONDecodeError:
        return JsonResponse({
            'success': False,
            'error': 'Invalid JSON format'
        }, status=400)
    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=500)


@login_required
@require_http_methods(["GET", "POST"])
def api_schedule_detail(request, schedule_id):
    """Get schedule details or update a schedule."""
    try:
        schedule = get_object_or_404(Schedule, id=schedule_id)

        if request.method == 'GET':
            members = schedule.schedule_members.all().select_related('user')
            current_member = schedule.get_current_member(date.today())
            next_member = schedule.get_next_member(current_member) if current_member else None
            members_data = [{
                'id': str(m.id),
                'user': {
                    'id': str(m.user.id),
                    'username': m.user.username,
                    'full_name': m.user.get_full_name(),
                },
                'order': m.order,
                'duration_days': m.duration_days,
                'is_backup': m.is_backup,
            } for m in members]

            return JsonResponse({
                'success': True,
                'schedule': {
                    'id': str(schedule.id),
                    'name': schedule.name,
                    'description': schedule.description,
                    'start_date': schedule.start_date.isoformat(),
                    'end_date': schedule.end_date.isoformat() if getattr(schedule, 'end_date', None) else None,
                    'rotation_type': schedule.rotation_type,
                    'rotation_interval': schedule.rotation_interval,
                    'auto_rotate': schedule.auto_rotate,
                    'skip_weekends': schedule.skip_weekends,
                    'skip_holidays': schedule.skip_holidays,
                    'holiday_country': schedule.holiday_country,
                    'eod_support_officer': {
                        'id': str(schedule.eod_support_officer.id),
                        'username': schedule.eod_support_officer.username,
                        'full_name': schedule.eod_support_officer.get_full_name(),
                    } if schedule.eod_support_officer else None,
                    'is_active': schedule.is_active,
                    'is_completed': schedule.is_completed,
                    'is_edit_locked': schedule.is_edit_locked(),
                    'current_member': {
                        'id': str(current_member.id),
                        'user': {
                            'id': str(current_member.user.id),
                            'username': current_member.user.username,
                            'full_name': current_member.user.get_full_name(),
                        },
                        'order': current_member.order,
                        'duration_days': current_member.duration_days,
                    } if current_member else None,
                    'next_member': {
                        'id': str(next_member.id),
                        'user': {
                            'id': str(next_member.user.id),
                            'username': next_member.user.username,
                            'full_name': next_member.user.get_full_name(),
                        },
                        'order': next_member.order,
                        'duration_days': next_member.duration_days,
                    } if next_member else None,
                    'members': members_data,
                }
            })

        elif request.method == 'POST':
            data = json.loads(request.body)

            if schedule.is_edit_locked():
                return JsonResponse({
                    'success': False,
                    'error': 'This schedule has ended and can no longer be edited.'
                }, status=400)

            form = ScheduleForm(data, instance=schedule)
            if not form.is_valid():
                return JsonResponse({
                    'success': False,
                    'errors': form.errors
                }, status=400)

            members_data = data.get('members', None)
            validated_member_forms = []

            if members_data is not None:
                if not isinstance(members_data, list) or len(members_data) == 0:
                    return JsonResponse({
                        'success': False,
                        'error': 'At least one team member is required'
                    }, status=400)

                for idx, member_data in enumerate(members_data, start=1):
                    payload = {
                        'user': member_data.get('user'),
                        'order': member_data.get('order') or idx,
                        'duration_days': member_data.get('duration_days') or 7,
                        'is_backup': bool(member_data.get('is_backup', False)),
                    }
                    member_form = ScheduleMemberForm(payload, schedule=schedule)
                    if not member_form.is_valid():
                        return JsonResponse({
                            'success': False,
                            'error': f'Invalid member at position {idx}',
                            'member_errors': member_form.errors,
                        }, status=400)
                    validated_member_forms.append(member_form)

            with transaction.atomic():
                schedule = form.save()

                if members_data is not None:
                    schedule.schedule_members.all().delete()
                    for member_form in validated_member_forms:
                        member = member_form.save(commit=False)
                        member.schedule = schedule
                        member.save()

                from .models import ActivityLog
                ActivityLog.objects.create(
                    activity_type='schedule_updated',
                    title='Schedule Updated',
                    description=f'"{schedule.name}" schedule updated',
                    schedule=schedule,
                    user=request.user,
                    metadata={
                        'schedule_name': schedule.name,
                        'member_count': schedule.get_member_count(),
                    }
                )

            return JsonResponse({
                'success': True,
                'message': 'Schedule updated successfully'
            })

    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=500)


@login_required
@require_http_methods(["POST"])
def api_schedule_pause(request, schedule_id):
    """Pause (deactivate) a schedule."""
    try:
        schedule = get_object_or_404(Schedule, id=schedule_id)

        if schedule.is_edit_locked():
            return JsonResponse({
                'success': False,
                'error': 'This schedule has ended and can no longer be modified.'
            }, status=400)

        if not schedule.is_active:
            return JsonResponse({
                'success': True,
                'message': f'Schedule "{schedule.name}" is already paused',
            })

        schedule.is_active = False
        schedule.save(update_fields=['is_active', 'updated_at'])

        from .models import ActivityLog
        ActivityLog.objects.create(
            activity_type='schedule_paused',
            title='Schedule Paused',
            description=f'"{schedule.name}" has been paused',
            schedule=schedule,
            user=request.user,
            metadata={'schedule_name': schedule.name}
        )

        return JsonResponse({
            'success': True,
            'message': f'Schedule "{schedule.name}" paused successfully',
        })

    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=500)


@login_required
@require_http_methods(["POST"])
def api_schedule_resume(request, schedule_id):
    """Resume a paused schedule."""
    try:
        schedule = get_object_or_404(Schedule, id=schedule_id)

        if schedule.is_edit_locked():
            return JsonResponse({
                'success': False,
                'error': 'This schedule has ended and can no longer be modified.'
            }, status=400)

        if schedule.is_active:
            return JsonResponse({
                'success': True,
                'message': f'Schedule "{schedule.name}" is already active',
            })

        schedule.is_active = True
        schedule.save(update_fields=['is_active', 'updated_at'])

        from .models import ActivityLog
        ActivityLog.objects.create(
            activity_type='schedule_resumed',
            title='Schedule Resumed',
            description=f'"{schedule.name}" has been resumed',
            schedule=schedule,
            user=request.user,
            metadata={'schedule_name': schedule.name}
        )

        return JsonResponse({
            'success': True,
            'message': f'Schedule "{schedule.name}" resumed successfully',
        })

    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=500)


@login_required
@require_http_methods(["POST", "DELETE"])
def api_schedule_delete(request, schedule_id):
    """Delete a schedule."""
    try:
        schedule = get_object_or_404(Schedule, id=schedule_id)
        if schedule.is_edit_locked():
            return JsonResponse({
                'success': False,
                'error': 'This schedule has ended and can no longer be deleted.'
            }, status=400)
        schedule_name = schedule.name

        from .models import ActivityLog
        ActivityLog.objects.create(
            activity_type='schedule_deleted',
            title='Schedule Deleted',
            description=f'"{schedule_name}" schedule deleted',
            schedule=None,
            user=request.user,
            metadata={'schedule_name': schedule_name}
        )

        schedule.delete()

        return JsonResponse({
            'success': True,
            'message': f'Schedule "{schedule_name}" deleted successfully',
        })

    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=500)


@login_required
@require_http_methods(["POST"])
def api_schedule_member_add(request, schedule_id):
    """Add a member to a schedule."""
    try:
        schedule = get_object_or_404(Schedule, id=schedule_id)
        if schedule.is_edit_locked():
            return JsonResponse({
                'success': False,
                'error': 'This schedule has ended and can no longer be edited.'
            }, status=400)
        data = json.loads(request.body)

        form = ScheduleMemberForm(data, schedule=schedule)
        if form.is_valid():
            member = form.save(commit=False)
            member.schedule = schedule
            member.save()

            return JsonResponse({
                'success': True,
                'message': f'{member.user.get_full_name()} added to schedule',
                'member': {
                    'id': str(member.id),
                    'user': {
                        'id': str(member.user.id),
                        'username': member.user.username,
                        'full_name': member.user.get_full_name(),
                    },
                    'order': member.order,
                    'duration_days': member.duration_days,
                    'is_backup': member.is_backup,
                }
            })
        else:
            return JsonResponse({
                'success': False,
                'errors': form.errors
            }, status=400)

    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=500)


@login_required
@require_http_methods(["DELETE", "POST"])
def api_schedule_member_remove(request, schedule_id, member_id):
    """Remove a member from a schedule."""
    try:
        schedule = get_object_or_404(Schedule, id=schedule_id)
        if schedule.is_edit_locked():
            return JsonResponse({
                'success': False,
                'error': 'This schedule has ended and can no longer be edited.'
            }, status=400)
        member = get_object_or_404(ScheduleMember, id=member_id, schedule=schedule)

        user_name = member.user.get_full_name()
        member.delete()

        return JsonResponse({
            'success': True,
            'message': f'{user_name} removed from schedule'
        })

    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=500)


@login_required
@require_http_methods(["POST"])
def api_schedule_override_create(request, schedule_id):
    """Create a temporary override for a schedule."""
    try:
        schedule = get_object_or_404(Schedule, id=schedule_id)
        if schedule.is_edit_locked():
            return JsonResponse({
                'success': False,
                'error': 'This schedule has ended and can no longer be edited.'
            }, status=400)
        data = json.loads(request.body)
        data['schedule'] = schedule.id

        # If original user is not explicitly provided, derive it from the selected date range.
        if not data.get('original_user') and data.get('start_date') and data.get('end_date'):
            try:
                start_date = datetime.fromisoformat(data['start_date']).date()
                end_date = datetime.fromisoformat(data['end_date']).date()
                coverage = _resolve_schedule_coverage(schedule, start_date, end_date)
                if coverage:
                    data['original_user'] = coverage[0]['user_id']
                    data['original_member'] = coverage[0]['member_id']
            except ValueError:
                pass

        # Ensure the model instance has `schedule` set before validation so
        # model.clean() and overlap checks can reference it safely.
        form = ScheduleOverrideForm(data, instance=ScheduleOverride(schedule=schedule), schedule=schedule)
        if form.is_valid():
            # Save and link instances atomically to avoid partial state
            try:
                with transaction.atomic():
                    override = form.save(commit=False)
                    override.schedule = schedule
                    override.created_by = request.user
                    override.save()

                    overlapping_instances = ScheduleInstance.objects.filter(
                        schedule=schedule,
                        start_date__lte=override.end_date,
                        end_date__gte=override.start_date,
                    )
                    if overlapping_instances.exists():
                        override.affected_instances.set(overlapping_instances)

                        # Create OverriddenInstance rows for the exact overlapping ranges
                        for inst in overlapping_instances:
                            seg_start = max(inst.start_date, override.start_date)
                            seg_end = min(inst.end_date, override.end_date)
                            if seg_start <= seg_end:
                                OverriddenInstance.objects.create(
                                    schedule_instance=inst,
                                    override=override,
                                    replacement_user=override.replacement_user,
                                    start_date=seg_start,
                                    end_date=seg_end,
                                )

                    # Log activity
                    try:
                        from .models import ActivityLog
                        ActivityLog.log_override_created(override, user=request.user)
                    except Exception:
                        pass

            except Exception as exc:
                import logging, traceback
                logger = logging.getLogger(__name__)
                logger.exception('[api_schedule_override_create] Failed to create override atomically')
                tb = traceback.format_exc()
                return JsonResponse({'success': False, 'error': 'Failed to create override', 'traceback': tb}, status=500)

            duration = override.duration_days

            return JsonResponse({
                'success': True,
                'message': f'Override created: {override.replacement_user.get_full_name()} '
                          f'({duration} days)',
                'override': {
                    'id': str(override.id),
                    'replacement_user': {
                        'id': str(override.replacement_user.id),
                        'full_name': override.replacement_user.get_full_name(),
                    },
                    'start_date': override.start_date.isoformat(),
                    'end_date': override.end_date.isoformat(),
                    'reason': override.reason,
                    'is_active': override.is_active,
                    'duration_days': duration,
                }
            })
        else:
            # Provide clearer debug information to frontend to aid troubleshooting
            import logging
            logger = logging.getLogger(__name__)
            try:
                payload_preview = json.dumps(data)
            except Exception:
                payload_preview = str(data)

            logger.warning(f'[api_schedule_override_create] Validation failed for schedule {schedule_id}: %s', form.errors)
            # Return errors and a concise message for the UI
            first_err = None
            try:
                # Get first field error if present
                for k, v in form.errors.items():
                    if v:
                        first_err = f"{k}: {', '.join(v)}"
                        break
            except Exception:
                first_err = None

            return JsonResponse({
                'success': False,
                'error': first_err or 'Validation failed',
                'errors': form.errors,
                'payload': payload_preview,
            }, status=400)

    except Exception as e:
        import traceback, logging
        logger = logging.getLogger(__name__)
        logger.exception('[api_schedule_override_create] Exception creating override')
        tb = traceback.format_exc()
        return JsonResponse({'success': False, 'error': str(e), 'traceback': tb}, status=500)


@login_required
@require_http_methods(["POST"])
def api_schedule_override_update(request, schedule_id, override_id):
    """Update an existing temporary override for a schedule."""
    try:
        schedule = get_object_or_404(Schedule, id=schedule_id)
        if schedule.is_edit_locked():
            return JsonResponse({
                'success': False,
                'error': 'This schedule has ended and can no longer be edited.'
            }, status=400)

        override = get_object_or_404(ScheduleOverride, id=override_id, schedule=schedule)
        data = json.loads(request.body)
        data['schedule'] = schedule.id

        # Optimistic locking: ensure client has current record
        client_updated_at = data.get('updated_at') or data.get('client_updated_at')
        if client_updated_at:
            try:
                client_dt = parse_datetime(client_updated_at)
                if client_dt is not None:
                    if timezone.is_naive(client_dt):
                        client_dt = timezone.make_aware(client_dt, timezone.get_current_timezone())
                    if getattr(override, 'updated_at', None) and override.updated_at > client_dt:
                        return JsonResponse({'success': False, 'error': 'stale', 'message': 'This override has changed since you opened it. Please reload and try again.'}, status=409)
            except Exception:
                pass

        if not data.get('original_user') and data.get('start_date') and data.get('end_date'):
            try:
                start_date = datetime.fromisoformat(data['start_date']).date()
                end_date = datetime.fromisoformat(data['end_date']).date()
                coverage = _resolve_schedule_coverage(schedule, start_date, end_date)
                if coverage:
                    data['original_user'] = coverage[0]['user_id']
                    data['original_member'] = coverage[0]['member_id']
            except ValueError:
                pass

        form = ScheduleOverrideForm(data, instance=override, schedule=schedule)
        if form.is_valid():
            try:
                with transaction.atomic():
                    override = form.save(commit=False)
                    override.schedule = schedule
                    override.updated_by = request.user
                    override.save()

                    # Rebuild affected instances and overridden segments atomically
                    override.affected_instances.clear()
                    OverriddenInstance.objects.filter(override=override).delete()

                    overlapping_instances = ScheduleInstance.objects.filter(
                        schedule=schedule,
                        start_date__lte=override.end_date,
                        end_date__gte=override.start_date,
                    )
                    if overlapping_instances.exists():
                        override.affected_instances.set(overlapping_instances)
                        for inst in overlapping_instances:
                            seg_start = max(inst.start_date, override.start_date)
                            seg_end = min(inst.end_date, override.end_date)
                            if seg_start <= seg_end:
                                OverriddenInstance.objects.create(
                                    schedule_instance=inst,
                                    override=override,
                                    replacement_user=override.replacement_user,
                                    start_date=seg_start,
                                    end_date=seg_end,
                                )

                    # Log update activity
                    try:
                        from .models import ActivityLog
                        ActivityLog.objects.create(
                            activity_type='schedule_updated',
                            title='Override Updated',
                            description=f'Override {override.id} updated',
                            schedule=override.schedule,
                            user=request.user,
                            metadata={'override_id': str(override.id), 'replacement': override.replacement_user.get_full_name()},
                        )
                    except Exception:
                        pass
            except Exception as exc:
                import logging, traceback
                logger = logging.getLogger(__name__)
                logger.exception('[api_schedule_override_update] Failed to update override atomically')
                tb = traceback.format_exc()
                return JsonResponse({'success': False, 'error': 'Failed to update override', 'traceback': tb}, status=500)

            duration = override.duration_days
            return JsonResponse({
                'success': True,
                'message': f'Override updated: {override.replacement_user.get_full_name()} ({duration} days)',
                'override': {
                    'id': str(override.id),
                    'replacement_user': {
                        'id': str(override.replacement_user.id),
                        'full_name': override.replacement_user.get_full_name(),
                    },
                    'start_date': override.start_date.isoformat(),
                    'end_date': override.end_date.isoformat(),
                    'reason': override.reason,
                    'original_user': override.original_user.get_full_name() if override.original_user else None,
                }
            })

        else:
            import logging
            logger = logging.getLogger(__name__)
            try:
                payload_preview = json.dumps(data)
            except Exception:
                payload_preview = str(data)

            logger.warning(f'[api_schedule_override_update] Validation failed for override {override_id}: %s', form.errors)
            first_err = None
            try:
                for k, v in form.errors.items():
                    if v:
                        first_err = f"{k}: {', '.join(v)}"
                        break
            except Exception:
                first_err = None

            return JsonResponse({
                'success': False,
                'error': first_err or 'Validation failed',
                'errors': form.errors,
                'payload': payload_preview,
            }, status=400)

    except Exception as e:
        import traceback, logging
        logger = logging.getLogger(__name__)
        logger.exception('[api_schedule_override_update] Exception updating override')
        tb = traceback.format_exc()
        return JsonResponse({'success': False, 'error': str(e), 'traceback': tb}, status=500)


@login_required
@require_http_methods(["GET"])
def api_schedule_override_preview(request, schedule_id):
    """Preview which scheduled users are covered by an override date range."""
    try:
        schedule = get_object_or_404(Schedule, id=schedule_id)
        start_date_raw = request.GET.get('start_date')
        end_date_raw = request.GET.get('end_date')

        if not start_date_raw or not end_date_raw:
            return JsonResponse({'success': False, 'error': 'Start and end dates are required.'}, status=400)

        try:
            start_date = datetime.fromisoformat(start_date_raw).date()
            end_date = datetime.fromisoformat(end_date_raw).date()
        except ValueError:
            return JsonResponse({'success': False, 'error': 'Invalid date format.'}, status=400)

        if end_date < start_date:
            return JsonResponse({'success': False, 'error': 'End date must be on or after start date.'}, status=400)

        coverage = _resolve_schedule_coverage(schedule, start_date, end_date)
        unique_users = []
        seen_user_ids = set()
        for item in coverage:
            if item['user_id'] in seen_user_ids:
                continue
            seen_user_ids.add(item['user_id'])
            unique_users.append({
                'user_id': item['user_id'],
                'user_name': item['user_name'],
            })

        # Compute days covered per user and choose a primary user (most days)
        days_by_user = {}
        for item in coverage:
            uid = item['user_id']
            days_by_user[uid] = days_by_user.get(uid, 0) + item.get('duration_days', 0)

        primary_user = None
        if days_by_user:
            primary_user = max(days_by_user.items(), key=lambda x: x[1])[0]

        # Attach counts to unique_users for client convenience
        for u in unique_users:
            u['covered_days'] = days_by_user.get(u['user_id'], 0)

        return JsonResponse({
            'success': True,
            'coverage': coverage,
            'users': unique_users,
            'multiple_users': len(unique_users) > 1,
            'primary_user': primary_user,
            'days_by_user': days_by_user,
        })

    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=500)


@login_required
@require_http_methods(["DELETE", "POST"])
def api_schedule_override_delete(request, schedule_id, override_id):
    """Delete or deactivate an override."""
    try:
        schedule = get_object_or_404(Schedule, id=schedule_id)
        if schedule.is_edit_locked():
            return JsonResponse({
                'success': False,
                'error': 'This schedule has ended and can no longer be edited.'
            }, status=400)
        override = get_object_or_404(ScheduleOverride, id=override_id, schedule=schedule)

        # Prevent deletion of overrides that have already ended
        from django.utils import timezone
        today = timezone.now().date()
        if override.end_date and override.end_date < today:
            return JsonResponse({
                'success': False,
                'error': 'Cannot delete an override that has already ended. You may deactivate future overrides instead.'
            }, status=400)

        # Delete or just mark as inactive
        action = request.GET.get('action', 'delete')  # 'delete' or 'deactivate'

        if action == 'deactivate':
            override.is_active = False
            override.save()
            message = 'Override deactivated'
        else:
            override.delete()
            message = 'Override deleted'

        return JsonResponse({
            'success': True,
            'message': message
        })

    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=500)


@login_required
@require_http_methods(["GET"])
def api_active_overrides_count(request):
    """Get count of all overridden instances."""
    try:
        total_overrides = OverriddenInstance.objects.count()
        return JsonResponse({
            'success': True,
            'count': total_overrides
        })
    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=500)


@login_required
@require_http_methods(["POST"])
def api_swap_request(request):
    """Request or apply a schedule-period swap between two members in the same schedule."""
    try:
        from .models import ActivityLog

        data = json.loads(request.body)
        member_a_id = data.get('member_a')
        member_b_id = data.get('member_b')
        swap_date_raw = data.get('swap_date')
        duration_days = int(data.get('duration_days') or 0)
        requires_approval = bool(data.get('requires_approval', True))

        if not member_a_id or not member_b_id:
            return JsonResponse({'success': False, 'error': 'Both User A and User B are required.'}, status=400)

        if member_a_id == member_b_id:
            return JsonResponse({'success': False, 'error': 'User A and User B must be different.'}, status=400)

        if not swap_date_raw:
            return JsonResponse({'success': False, 'error': 'Swap date is required.'}, status=400)

        try:
            swap_date = datetime.fromisoformat(swap_date_raw).date()
        except ValueError:
            return JsonResponse({'success': False, 'error': 'Invalid swap date format.'}, status=400)

        if duration_days < 1:
            return JsonResponse({'success': False, 'error': 'Duration must be at least 1 day.'}, status=400)

        if duration_days > 31:
            return JsonResponse({'success': False, 'error': 'Duration cannot exceed 31 days.'}, status=400)

        member_a = get_object_or_404(ScheduleMember.objects.select_related('user', 'schedule'), id=member_a_id)
        member_b = get_object_or_404(ScheduleMember.objects.select_related('user', 'schedule'), id=member_b_id)

        if member_a.schedule_id != member_b.schedule_id:
            return JsonResponse({
                'success': False,
                'error': 'Swap must be between members in the same schedule.'
            }, status=400)

        end_date = swap_date + timedelta(days=duration_days - 1)

        if requires_approval:
            ActivityLog.objects.create(
                activity_type='swap_requested',
                title='Shift Swap Requested',
                description=(
                    f'{member_a.user.get_full_name()} ↔ {member_b.user.get_full_name()} '
                    f'requested ({swap_date.isoformat()} to {end_date.isoformat()})'
                ),
                schedule=member_a.schedule,
                user=request.user,
                metadata={
                    'member_a_id': str(member_a.id),
                    'member_b_id': str(member_b.id),
                    'member_a_name': member_a.user.get_full_name(),
                    'member_b_name': member_b.user.get_full_name(),
                    'swap_date': swap_date.isoformat(),
                    'end_date': end_date.isoformat(),
                    'duration_days': duration_days,
                    'requires_approval': True,
                }
            )

            return JsonResponse({
                'success': True,
                'message': 'Swap request submitted and pending approval.',
            })

        # Auto-apply the schedule-period swap by creating reciprocal overrides for the same window.
        override_a = ScheduleOverride.objects.create(
            schedule=member_a.schedule,
            original_member=member_a,
            original_user=member_a.user,
            replacement_user=member_b.user,
            start_date=swap_date,
            end_date=end_date,
            reason='Shift Swap',
            is_active=True,
            created_by=request.user,
        )

        override_b = ScheduleOverride.objects.create(
            schedule=member_b.schedule,
            original_member=member_b,
            original_user=member_b.user,
            replacement_user=member_a.user,
            start_date=swap_date,
            end_date=end_date,
            reason='Shift Swap',
            is_active=True,
            created_by=request.user,
        )

        ActivityLog.log_swap_approved(member_a, member_b, swap_date, user=request.user)

        return JsonResponse({
            'success': True,
            'message': 'Shift period swap applied successfully.',
            'swap': {
                'member_a': member_a.user.get_full_name(),
                'member_b': member_b.user.get_full_name(),
                'swap_date': swap_date.isoformat(),
                'end_date': end_date.isoformat(),
                'duration_days': duration_days,
                'requires_approval': False,
                'overrides': [str(override_a.id), str(override_b.id)],
            }
        })

    except json.JSONDecodeError:
        return JsonResponse({'success': False, 'error': 'Invalid JSON format'}, status=400)
    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=500)


@login_required
@require_http_methods(["GET"])
def api_schedule_rotation_preview(request, schedule_id):
    """Get upcoming rotation schedule for the next 90 days."""
    try:
        schedule = get_object_or_404(Schedule, id=schedule_id)
        
        if not schedule.is_active:
            return JsonResponse({
                'success': False,
                'error': 'Schedule is inactive'
            }, status=400)

        rotation_preview = []
        start_date = date.today()
        end_date = start_date + timedelta(days=90)

        current_date = start_date
        while current_date <= end_date:
            member = schedule.get_current_member(current_date)
            
            # Check for override
            override = schedule._get_active_override(current_date)
            if override:
                replacement = override.replacement_user
                rotation_preview.append({
                    'date': current_date.isoformat(),
                    'user': replacement.get_full_name(),
                    'type': 'override',
                    'is_holiday': schedule.is_holiday(current_date),
                })
            elif member:
                rotation_preview.append({
                    'date': current_date.isoformat(),
                    'user': member.user.get_full_name(),
                    'type': 'regular',
                    'is_holiday': schedule.is_holiday(current_date),
                })

            current_date += timedelta(days=1)

        return JsonResponse({
            'success': True,
            'preview': rotation_preview
        })

    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=500)


@login_required
@require_http_methods(["POST"])
def api_schedule_rotate_now(request, schedule_id):
    """Manually trigger rotation to the next member."""
    try:
        schedule = get_object_or_404(Schedule, id=schedule_id)

        if schedule.is_edit_locked():
            return JsonResponse({
                'success': False,
                'error': 'This schedule has ended and can no longer be modified.'
            }, status=400)
        
        current = schedule.get_current_member()
        next_member = schedule.get_next_member(current)

        if not next_member:
            return JsonResponse({
                'success': False,
                'error': 'No next member available'
            }, status=400)

        return JsonResponse({
            'success': True,
            'message': f'Rotation to {next_member.user.get_full_name()} triggered',
            'next_member': {
                'id': str(next_member.id),
                'full_name': next_member.user.get_full_name(),
            }
        })

    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=500)


@login_required
@require_http_methods(["GET"])
def api_users(request):
    """Fetch users who have access to the Digital System app."""
    try:
        from userManagement.models import User
        from userManagement.modelsComponents.app import App
        
        # Get the Digital System app
        digital_system_app = App.objects.filter(slug='digital-system').first()
        
        if digital_system_app:
            # Only users explicitly assigned to the Digital System app directly or via roles.
            users = User.objects.filter(
                Q(apps=digital_system_app) | Q(roles__apps=digital_system_app),
                is_active=True
            ).distinct().order_by('first_name', 'last_name').values(
                'id', 'first_name', 'last_name', 'username', 'email'
            )
        else:
            users = User.objects.none().values('id', 'first_name', 'last_name', 'username', 'email')

        data = [
            {
                'id': str(user['id']),
                'first_name': user['first_name'],
                'last_name': user['last_name'],
                'username': user['username'],
                'email': user.get('email', ''),
                'full_name': f"{(user['first_name'] or '').strip()} {(user['last_name'] or '').strip()}".strip() or user['username'],
            }
            for user in users
        ]

        return JsonResponse({
            'success': True,
            'users': data,
        })

    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=500)


@login_required
@require_http_methods(["GET"])
def api_activity_log(request):
    """Fetch recent activity logs for the activity feed."""
    try:
        from .models import ActivityLog
        from django.utils import timezone
        from datetime import timedelta

        def _relative_time(dt):
            now = timezone.now()
            diff = now - dt
            if diff < timedelta(minutes=1):
                return 'Just now'
            if diff < timedelta(hours=1):
                mins = max(1, diff.seconds // 60)
                return f'{mins} minute{"s" if mins != 1 else ""} ago'
            if diff < timedelta(days=1):
                hrs = max(1, diff.seconds // 3600)
                return f'{hrs} hour{"s" if hrs != 1 else ""} ago'
            if diff < timedelta(days=2):
                return 'Yesterday'
            days = diff.days
            return f'{days} days ago'

        # Optional hour filter (for backward compatibility). If omitted, return all activity.
        hours_raw = request.GET.get('hours')
        hours = None
        if hours_raw not in (None, ''):
            try:
                hours = int(hours_raw)
            except (TypeError, ValueError):
                hours = None
            if hours is not None:
                hours = max(1, min(hours, 24 * 90))

        # Pagination for lazy loading.
        try:
            page = int(request.GET.get('page', 1))
        except (TypeError, ValueError):
            page = 1
        try:
            page_size = int(request.GET.get('page_size', 20))
        except (TypeError, ValueError):
            page_size = 20

        page = max(1, page)
        page_size = max(1, min(page_size, 100))

        activities_qs = ActivityLog.objects.select_related('schedule', 'user').order_by('-created_at')
        if hours is not None:
            cutoff = timezone.now() - timedelta(hours=hours)
            activities_qs = activities_qs.filter(created_at__gte=cutoff)

        paginator = Paginator(activities_qs, page_size)
        page_obj = paginator.get_page(page)
        data = []
        for activity in page_obj.object_list:
            data.append({
                'id': str(activity.id),
                'activity_type': activity.activity_type,
                'title': activity.title,
                'description': activity.description,
                'schedule': {
                    'id': str(activity.schedule.id),
                    'name': activity.schedule.name,
                } if activity.schedule else None,
                'user': {
                    'id': str(activity.user.id),
                    'full_name': (activity.user.get_full_name() or activity.user.username),
                } if activity.user else None,
                'created_at': activity.created_at.isoformat(),
                'created_at_relative': _relative_time(activity.created_at),
                'metadata': activity.metadata or {},
            })

        return JsonResponse({
            'success': True,
            'activities': data,
            'pagination': {
                'page': page_obj.number,
                'page_size': page_size,
                'total': paginator.count,
                'total_pages': paginator.num_pages,
                'has_next': page_obj.has_next(),
                'has_previous': page_obj.has_previous(),
            },
        })

    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=500)


@login_required
@require_http_methods(["GET"])
def api_calendar_events(request):
    """Fetch calendar events from all active schedules."""
    try:
        from datetime import datetime, timedelta
        
        # Get date range from query params
        start_date_str = request.GET.get('start')
        end_date_str = request.GET.get('end')
        
        if start_date_str:
            start_date = datetime.fromisoformat(start_date_str).date()
        else:
            start_date = date.today() - timedelta(days=30)
            
        if end_date_str:
            end_date = datetime.fromisoformat(end_date_str).date()
        else:
            end_date = start_date + timedelta(days=90)
        
        # Get all active schedules
        schedules = Schedule.objects.filter(is_active=True).prefetch_related(
            'schedule_members__user',
            'overrides'
        )
        
        events = []
        color_map = {
            'daily': '#E66239',
            'weekly': '#198754',
            'biweekly': '#0dcaf0',
            'monthly': '#6f42c1',
            'custom': '#fd7e14',
        }

        for schedule in schedules:
            schedule_id = str(schedule.id)
            instances = list(
                ScheduleInstance.objects.filter(
                    schedule=schedule,
                    start_date__lte=end_date,
                    end_date__gte=start_date,
                ).select_related('member', 'user').order_by('start_date', 'period_index')
            )
            if not instances:
                continue

            overridden_segments = list(
                OverriddenInstance.objects.filter(
                    schedule_instance__schedule=schedule,
                    start_date__lte=end_date,
                    end_date__gte=start_date,
                ).select_related('schedule_instance', 'replacement_user', 'override').order_by('start_date', 'created_at')
            )

            overrides_by_instance = {}
            for segment in overridden_segments:
                overrides_by_instance.setdefault(str(segment.schedule_instance_id), []).append(segment)

            for instance in instances:
                instance_start = max(instance.start_date, start_date)
                instance_end = min(instance.end_date, end_date)
                if instance_start > instance_end:
                    continue

                rotation_key = (instance.rotation_type or schedule.rotation_type or '').lower()
                if rotation_key not in color_map:
                    display_key = schedule.get_rotation_type_display().lower() if hasattr(schedule, 'get_rotation_type_display') else ''
                    display_key = ''.join(c for c in display_key if c.isalnum())
                    if display_key in color_map:
                        rotation_key = display_key
                    else:
                        rotation_key = ''.join(c for c in rotation_key if c.isalnum())

                try:
                    import hashlib

                    def hsl_to_hex(h, s, l):
                        s /= 100.0
                        l /= 100.0
                        c = (1 - abs(2 * l - 1)) * s
                        x = c * (1 - abs((h / 60.0) % 2 - 1))
                        m = l - c / 2.0
                        if h < 60:
                            r1, g1, b1 = c, x, 0
                        elif h < 120:
                            r1, g1, b1 = x, c, 0
                        elif h < 180:
                            r1, g1, b1 = 0, c, x
                        elif h < 240:
                            r1, g1, b1 = 0, x, c
                        elif h < 300:
                            r1, g1, b1 = x, 0, c
                        else:
                            r1, g1, b1 = c, 0, x
                        r = int((r1 + m) * 255)
                        g = int((g1 + m) * 255)
                        b = int((b1 + m) * 255)
                        return '#{:02x}{:02x}{:02x}'.format(r, g, b)

                    digest = hashlib.md5(str(instance.user_id).encode('utf-8')).hexdigest()
                    hue = int(digest[:8], 16) % 360
                    base_color = hsl_to_hex(hue, 65, 48)
                except Exception:
                    base_color = color_map.get(rotation_key, '#E66239')

                # Use a softer tint for regular schedule events so the calendar reads as less saturated.
                schedule_bg_color = base_color
                schedule_border_color = base_color
                schedule_text_color = '#fff'
                try:
                    if base_color.startswith('#') and len(base_color) == 7:
                        red = int(base_color[1:3], 16)
                        green = int(base_color[3:5], 16)
                        blue = int(base_color[5:7], 16)
                        softened = (
                            min(255, int(red + (255 - red) * 0.28)),
                            min(255, int(green + (255 - green) * 0.28)),
                            min(255, int(blue + (255 - blue) * 0.28)),
                        )
                        schedule_bg_color = '#{:02x}{:02x}{:02x}'.format(*softened)
                        schedule_border_color = '#{:02x}{:02x}{:02x}'.format(
                            max(0, int(red * 0.82)),
                            max(0, int(green * 0.82)),
                            max(0, int(blue * 0.82)),
                        )
                        schedule_text_color = '#1f2937'
                except Exception:
                    pass

                instance_segments = overrides_by_instance.get(str(instance.id), [])
                if not instance_segments:
                    events.append({
                        'id': f'schedule_instance_{instance.id}',
                        'title': instance.user.get_full_name(),
                        'start': instance_start.isoformat(),
                        'end': (instance_end + timedelta(days=1)).isoformat(),
                        'backgroundColor': schedule_bg_color,
                        'borderColor': schedule_border_color,
                        'textColor': schedule_text_color,
                        'extendedProps': {
                            'operator': instance.user.get_full_name(),
                            'role': f'#{instance.member.order} in rotation',
                            'type': 'COB',
                            'status': 'Scheduled',
                            'schedule': schedule.name,
                            'schedule_id': schedule_id,
                            'duration': instance.member.duration_days,
                            'instance_id': str(instance.id),
                        }
                    })
                    continue

                cursor = instance_start
                for segment in instance_segments:
                    seg_start = max(segment.start_date, instance_start)
                    seg_end = min(segment.end_date, instance_end)
                    if seg_start > seg_end:
                        continue

                    if cursor < seg_start:
                        events.append({
                            'id': f'schedule_instance_{instance.id}_{cursor.isoformat()}',
                            'title': instance.user.get_full_name(),
                            'start': cursor.isoformat(),
                            'end': seg_start.isoformat(),
                            'backgroundColor': schedule_bg_color,
                            'borderColor': schedule_border_color,
                            'textColor': schedule_text_color,
                            'extendedProps': {
                                'operator': instance.user.get_full_name(),
                                'role': f'#{instance.member.order} in rotation',
                                'type': 'COB',
                                'status': 'Scheduled',
                                'schedule': schedule.name,
                                'schedule_id': schedule_id,
                                'duration': instance.member.duration_days,
                                'instance_id': str(instance.id),
                            }
                        })

                    original_user = instance.user
                    events.append({
                        'id': f'override_covered_{segment.id}',
                        'title': f'{original_user.get_full_name()} (Covered)',
                        'start': seg_start.isoformat(),
                        'end': (seg_end + timedelta(days=1)).isoformat(),
                        'backgroundColor': '#f6f7f9',
                        'borderColor': '#cfd6de',
                        'textColor': '#596575',
                        'extendedProps': {
                            'operator': original_user.get_full_name(),
                            'role': 'Originally Scheduled',
                            'type': 'Covered by Override',
                            'status': 'Covered',
                            'schedule': schedule.name,
                            'schedule_id': schedule_id,
                            'covered_by': segment.replacement_user.get_full_name(),
                            'covered_by_user_id': str(segment.replacement_user.id),
                            'user_id': str(original_user.id),
                            'original_user_id': str(segment.override.original_user_id) if segment.override and segment.override.original_user_id else str(original_user.id),
                            'replacement_user_id': str(segment.override.replacement_user_id) if segment.override and segment.override.replacement_user_id else str(segment.replacement_user.id),
                            'reason': segment.override.reason if segment.override else '',
                            'instance_id': str(instance.id),
                            'override_id': str(segment.override.id) if segment.override else None,
                            'updated_at': (segment.override.updated_at.isoformat() if segment.override and getattr(segment.override, 'updated_at', None) else None),
                        }
                    })

                    events.append({
                        'id': f'override_{segment.id}',
                        'title': f'{segment.replacement_user.get_full_name()} (Override)',
                        'start': seg_start.isoformat(),
                        'end': (seg_end + timedelta(days=1)).isoformat(),
                        'backgroundColor': '#ffe8a3',
                        'borderColor': '#d5be7a',
                        'textColor': '#5a4b26',
                        'extendedProps': {
                            'operator': segment.replacement_user.get_full_name(),
                            'role': 'Override Replacement',
                            'type': 'Temporary Override',
                            'status': 'Active',
                            'schedule': schedule.name,
                            'schedule_id': schedule_id,
                            'covering_for': original_user.get_full_name(),
                            'user_id': str(original_user.id),
                            'original_user_id': str(segment.override.original_user_id) if segment.override and segment.override.original_user_id else str(original_user.id),
                            'replacement_user_id': str(segment.override.replacement_user_id) if segment.override and segment.override.replacement_user_id else str(segment.replacement_user.id),
                            'reason': segment.override.reason if segment.override else '',
                            'instance_id': str(instance.id),
                            'override_id': str(segment.override.id) if segment.override else None,
                            'updated_at': (segment.override.updated_at.isoformat() if segment.override and getattr(segment.override, 'updated_at', None) else None),
                        }
                    })

                    cursor = seg_end + timedelta(days=1)

                if cursor <= instance_end:
                    events.append({
                        'id': f'schedule_instance_{instance.id}_{cursor.isoformat()}',
                        'title': instance.user.get_full_name(),
                        'start': cursor.isoformat(),
                        'end': (instance_end + timedelta(days=1)).isoformat(),
                        'backgroundColor': schedule_bg_color,
                        'borderColor': schedule_border_color,
                        'textColor': schedule_text_color,
                        'extendedProps': {
                            'operator': instance.user.get_full_name(),
                            'role': f'#{instance.member.order} in rotation',
                            'type': 'COB',
                            'status': 'Scheduled',
                            'schedule': schedule.name,
                            'schedule_id': schedule_id,
                            'duration': instance.member.duration_days,
                            'instance_id': str(instance.id),
                        }
                    })
        
        # Also add holidays if requested
        if request.GET.get('include_holidays', 'false').lower() == 'true':
            try:
                import holidays as holidays_lib
                if holidays_lib:
                    country = request.GET.get('holiday_country', 'MW').upper()
                    # Get all years covered in the date range
                    years_to_check = set(range(start_date.year, end_date.year + 1))
                    
                    holiday_calendar = holidays_lib.country_holidays(country, years=list(years_to_check))
                    
                    for holiday_date, holiday_name in holiday_calendar.items():
                        if start_date <= holiday_date <= end_date:
                            events.append({
                                'id': f'holiday_{holiday_date}',
                                'title': holiday_name,
                                'start': holiday_date.isoformat(),
                                'end': (holiday_date + timedelta(days=1)).isoformat(),
                                'backgroundColor': '#6c757d',
                                'borderColor': '#5a6268',
                                'textColor': '#fff',
                                'extendedProps': {
                                    'type': 'Holiday',
                                    'description': holiday_name,
                                    'country': country,
                                }
                            })
            except Exception as e:
                print(f'Error loading holidays: {e}')
                pass
        
        return JsonResponse({
            'success': True,
            'events': events,
        })

    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=500)


@login_required
@require_http_methods(["GET"])
def api_schedule_instances(request, schedule_id):
    """Get all schedule instances for a given schedule."""
    try:
        schedule = get_object_or_404(Schedule, id=schedule_id)
        
        instances = ScheduleInstance.objects.filter(
            schedule=schedule
        ).select_related('user', 'member').order_by('start_date')
        
        data = [
            {
                'id': str(inst.id),
                'user_id': str(inst.user.id),
                'user_name': inst.user.get_full_name(),
                'member_id': str(inst.member.id),
                'start_date': inst.start_date.isoformat(),
                'end_date': inst.end_date.isoformat(),
                'period_index': inst.period_index,
            }
            for inst in instances
        ]
        
        return JsonResponse({
            'success': True,
            'instances': data,
        })
    
    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=500)


def _normalize_swap_mode(data):
    mode = (data.get('swap_mode') or data.get('swap_type') or 'full').lower()
    if mode == 'user_pair':
        return 'full'
    if mode == 'partial':
        return 'range'
    return mode


def _resolve_swap_context(schedule, data):
    from userManagement.models import User

    mode = _normalize_swap_mode(data)
    user_a_id = data.get('user_a_id')
    user_b_id = data.get('user_b_id')
    today = date.today()

    if not user_a_id or not user_b_id:
        return {'success': False, 'error': 'Both users are required.'}

    if user_a_id == user_b_id:
        return {'success': False, 'error': 'Choose two different users.'}

    user_a = User.objects.filter(id=user_a_id).first()
    user_b = User.objects.filter(id=user_b_id).first()

    if not user_a or not user_b:
        return {'success': False, 'error': 'One or both users are invalid.'}

    member_a = ScheduleMember.objects.filter(schedule=schedule, user=user_a).select_related('user').first()
    member_b = ScheduleMember.objects.filter(schedule=schedule, user=user_b).select_related('user').first()

    if not member_a or not member_b:
        return {
            'success': False,
            'error': 'One or both users are not assigned to this schedule.'
        }

    if not ScheduleInstance.objects.filter(schedule=schedule).exists():
        return {
            'success': False,
            'error': 'This schedule has no generated instances yet.'
        }

    base_qs = ScheduleInstance.objects.filter(schedule=schedule).select_related('member', 'user')
    window_start = None
    window_end = None

    try:
        if mode == 'full':
            instances_a = list(base_qs.filter(user=user_a, start_date__gt=today).order_by('start_date', 'period_index'))
            instances_b = list(base_qs.filter(user=user_b, start_date__gt=today).order_by('start_date', 'period_index'))

            if not instances_a or not instances_b:
                return {
                    'success': False,
                    'error': 'Both users must have upcoming rotations that have not started yet.'
                }

            window_start = min(inst.start_date for inst in instances_a + instances_b)
            window_end = max(inst.end_date for inst in instances_a + instances_b)

        elif mode == 'single':
            # Check if specific instance IDs are provided (new UI flow)
            instance_a_id = data.get('instance_a_id')
            instance_b_id = data.get('instance_b_id')
            
            if instance_a_id and instance_b_id:
                # Use provided instance IDs directly
                instance_a = base_qs.filter(id=instance_a_id, user=user_a).first()
                instance_b = base_qs.filter(id=instance_b_id, user=user_b).first()
                
                if not instance_a or not instance_b:
                    return {
                        'success': False,
                        'error': 'One or both instance IDs are invalid or do not belong to the selected users.'
                    }

                if instance_a.start_date <= today or instance_b.start_date <= today:
                    return {
                        'success': False,
                        'error': 'You can only swap rotations that have not started yet.'
                    }
            else:
                # Fall back to date-based lookup (legacy behavior)
                swap_date_raw = data.get('swap_date')
                if not swap_date_raw:
                    return {'success': False, 'error': 'Swap date or instance IDs are required for single shift swaps.'}

                swap_date = datetime.fromisoformat(swap_date_raw).date()
                if swap_date < schedule.start_date:
                    return {'success': False, 'error': 'Swap date is before the schedule starts.'}
                if getattr(schedule, 'end_date', None) and swap_date > schedule.end_date:
                    return {'success': False, 'error': 'Swap date is after the schedule ends.'}

                instance_a = base_qs.filter(
                    user=user_a,
                    start_date__lte=swap_date,
                    end_date__gte=swap_date,
                ).order_by('start_date', 'period_index').first()
                instance_b = base_qs.filter(
                    user=user_b,
                    start_date__lte=swap_date,
                    end_date__gte=swap_date,
                ).order_by('start_date', 'period_index').first()

                if not instance_a or not instance_b:
                    return {
                        'success': False,
                        'error': 'One or both users do not have an instance on that date.'
                    }

                if instance_a.start_date <= today or instance_b.start_date <= today:
                    return {
                        'success': False,
                        'error': 'You can only swap rotations that have not started yet.'
                    }

            instances_a = [instance_a]
            instances_b = [instance_b]
            window_start = min(instance_a.start_date, instance_b.start_date)
            window_end = max(instance_a.end_date, instance_b.end_date)

        elif mode == 'range':
            start_date_raw = data.get('start_date')
            end_date_raw = data.get('end_date')

            if not start_date_raw or not end_date_raw:
                return {'success': False, 'error': 'Start and end dates are required for range swaps.'}

            start_date = datetime.fromisoformat(start_date_raw).date()
            end_date = datetime.fromisoformat(end_date_raw).date()

            if end_date < start_date:
                return {'success': False, 'error': 'End date must be on or after start date.'}
            if start_date < schedule.start_date:
                return {'success': False, 'error': 'Start date is before the schedule starts.'}
            if getattr(schedule, 'end_date', None) and end_date > schedule.end_date:
                return {'success': False, 'error': 'End date is after the schedule ends.'}

            instances_a = list(base_qs.filter(
                user=user_a,
                start_date__lte=end_date,
                end_date__gte=start_date,
            ).order_by('start_date', 'period_index'))
            instances_b = list(base_qs.filter(
                user=user_b,
                start_date__lte=end_date,
                end_date__gte=start_date,
            ).order_by('start_date', 'period_index'))

            if not instances_a or not instances_b:
                return {
                    'success': False,
                    'error': 'One or both users have no generated instances in that date range.'
                }

            if any(inst.start_date <= today for inst in instances_a + instances_b):
                return {
                    'success': False,
                    'error': 'You can only swap rotations that have not started yet.'
                }

            window_start = start_date
            window_end = end_date

        else:
            return {'success': False, 'error': f'Unsupported swap mode: {mode}'}
    except ValueError:
        return {'success': False, 'error': 'Invalid date format.'}

    def _instance_dates(instances):
        if not instances:
            return (None, None)
        return (min(inst.start_date for inst in instances), max(inst.end_date for inst in instances))

    user_a_first, user_a_last = _instance_dates(instances_a)
    user_b_first, user_b_last = _instance_dates(instances_b)

    return {
        'success': True,
        'mode': mode,
        'mode_label': {
            'full': 'Full swap preview ready',
            'single': 'Single shift preview ready',
            'range': 'Date range preview ready',
        }.get(mode, 'Preview ready'),
        'schedule': schedule,
        'user_a': user_a,
        'user_b': user_b,
        'member_a': member_a,
        'member_b': member_b,
        'instances_a': instances_a,
        'instances_b': instances_b,
        'window_start': window_start.isoformat() if window_start else None,
        'window_end': window_end.isoformat() if window_end else None,
        'user_a_summary': {
            'id': str(user_a.id),
            'name': user_a.get_full_name() or user_a.username,
            'give_up_count': len(instances_a),
            'receive_count': len(instances_b),
            'first_affected_date': user_a_first.isoformat() if user_a_first else None,
            'last_affected_date': user_a_last.isoformat() if user_a_last else None,
        },
        'user_b_summary': {
            'id': str(user_b.id),
            'name': user_b.get_full_name() or user_b.username,
            'give_up_count': len(instances_b),
            'receive_count': len(instances_a),
            'first_affected_date': user_b_first.isoformat() if user_b_first else None,
            'last_affected_date': user_b_last.isoformat() if user_b_last else None,
        },
    }


@login_required
@require_http_methods(["POST"])
def api_schedules_swap_preview(request):
    try:
        data = json.loads(request.body)
        schedule_id = data.get('schedule_id')
        if not schedule_id:
            return JsonResponse({'success': False, 'error': 'Schedule is required.'}, status=400)

        schedule = get_object_or_404(Schedule, id=schedule_id)

        if schedule.is_edit_locked():
            return JsonResponse({
                'success': False,
                'error': 'This schedule has ended and cannot be modified.'
            }, status=400)

        preview = _resolve_swap_context(schedule, data)
        if not preview['success']:
            return JsonResponse(preview, status=400)

        return JsonResponse({
            'success': True,
            'mode': preview['mode'],
            'mode_label': preview['mode_label'],
            'window_start': preview['window_start'],
            'window_end': preview['window_end'],
            'user_a': preview['user_a_summary'],
            'user_b': preview['user_b_summary'],
            'message': 'Preview generated successfully.',
        })
    except (ValueError, KeyError, ObjectDoesNotExist) as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=400)

@login_required
def incident_report_detail(request, report_id):
    """Display details of a specific incident report."""
    report = get_object_or_404(IncidentReport.objects.select_related('submitted_by'), id=report_id, is_trashed=False)

    wants_json = (
        request.headers.get('X-Requested-With') == 'XMLHttpRequest'
        or 'application/json' in (request.headers.get('Accept') or '')
    )

    if wants_json:
        submitter = report.submitted_by
        if submitter:
            submitted_by_display = (submitter.get_full_name() or '').strip() or submitter.username
        else:
            submitted_by_display = 'N/A'

        return JsonResponse({
            'success': True,
            'report': {
                'id': str(report.id),
                'ir_ref_no': report.ir_ref_no,
                'report_date': report.report_date.isoformat() if report.report_date else '',
                'branch_department': report.branch_department,
                'incident_description': report.incident_description,
                'corrective_actions': report.corrective_actions,
                'signature_data': report.signature_data,
                'evidence_image_data': report.evidence_image_data,
                'signatory_name': report.signatory_name,
                'notes': report.notes,
                'potential_loss_local': str(report.potential_loss_local),
                'potential_loss_foreign': str(report.potential_loss_foreign),
                'actual_loss_local': str(report.actual_loss_local),
                'actual_loss_foreign': str(report.actual_loss_foreign),
                'amount_recovered_local': str(report.amount_recovered_local),
                'amount_recovered_foreign': str(report.amount_recovered_foreign),
                'reputational_risk_level': report.reputational_risk_level,
                'reputational_risk_description': report.reputational_risk_description,
                'status': report.status,
                'status_display': report.get_status_display(),
                'submitted_by_display': submitted_by_display,
                'submitted_at': report.submitted_at.isoformat() if report.submitted_at else '',
                'can_be_trashed': report.can_be_trashed(),
                'detail_url': request.build_absolute_uri(reverse('vfmDigitalSystem:incident_report_detail', args=[report.id])),
                'export_pdf_url': request.build_absolute_uri(reverse('vfmDigitalSystem:incident_report_export_pdf', args=[report.id])),
            }
        })

    context = {'report': report}
    return render(request, 'vfmDigitalSystem/incident-report-detail.html', context)




# ---------------------------------------------------------------------------
# Colour constants matching the DOCX form
# ---------------------------------------------------------------------------
ORANGE_HEADER = colors.HexColor("#FFCC99")   # Title row background (peach/orange)
GREY_SECTION  = colors.HexColor("#BFBFBF")   # Section heading rows (grey)
WHITE         = colors.white
BORDER        = colors.black

# Page content width with 0.75" margins on a Letter page
CONTENT_WIDTH = letter[0] - 1.5 * inch       # 7.25 inches


def _logo_image(logo_rel_path: str, height: float = 0.55 * inch) -> Image | None:
    """
    Resolve *logo_rel_path* relative to Django's BASE_DIR (or STATIC_ROOT)
    and return a ReportLab Image sized to *height* (aspect-ratio preserved).
    Returns None if the file cannot be found.
    """
    from django.conf import settings

    static_root = getattr(settings, "STATIC_ROOT", None)

    candidates = [os.path.join(settings.BASE_DIR, logo_rel_path)]
    if static_root:
        candidates.append(os.path.join(static_root, logo_rel_path))
    candidates.append(
        os.path.join(
            settings.BASE_DIR,
            "staticfiles",
            "vfmDigitalSystem",
            "assets",
            "images",
            "incident-report-logo.png",
        )
    )
    for path in candidates:
        if os.path.isfile(path):
            img = Image(path)
            # Scale keeping aspect ratio
            aspect = img.imageWidth / img.imageHeight
            img.drawHeight = height
            img.drawWidth  = height * aspect
            img.hAlign     = "RIGHT"
            return img
    return None


@login_required
def incident_report_export_pdf(request, report_id):
    """Export incident report as PDF that matches the DOCX form layout."""
    if not HAS_REPORTLAB:
        return JsonResponse({"error": "PDF export requires reportlab package"}, status=400)

    report = get_object_or_404(IncidentReport, id=report_id, is_trashed=False)

    pdf_buffer = BytesIO()

    doc = SimpleDocTemplate(
        pdf_buffer,
        pagesize=letter,
        rightMargin=0.75 * inch,
        leftMargin=0.75 * inch,
        topMargin=0.60 * inch,
        bottomMargin=0.75 * inch,
    )

    styles  = getSampleStyleSheet()
    story   = []

    # ------------------------------------------------------------------
    # Shared paragraph styles
    # ------------------------------------------------------------------
    cell_normal = ParagraphStyle(
        "CellNormal",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=9,
        leading=12,
        spaceAfter=0,
        spaceBefore=0,
    )
    cell_bold = ParagraphStyle(
        "CellBold",
        parent=cell_normal,
        fontName="Helvetica-Bold",
    )
    cell_italic = ParagraphStyle(
        "CellItalic",
        parent=cell_normal,
        fontName="Helvetica-Oblique",
        fontSize=8,
    )
    section_heading = ParagraphStyle(
        "SectionHeading",
        parent=cell_bold,
        fontSize=9,
        textColor=colors.black,
    )

    # ------------------------------------------------------------------
    # Logo (drawn on every page in the same top-right position)
    # ------------------------------------------------------------------
    LOGO_REL = r"staticfiles\vfmDigitalSystem\assets\images\incident-report-logo.png"
    from django.conf import settings

    logo_candidates = [
        os.path.join(settings.BASE_DIR, LOGO_REL),
        os.path.join(settings.BASE_DIR, "staticfiles", "vfmDigitalSystem", "assets", "images", "incident-report-logo.png"),
    ]
    logo_path = next((path for path in logo_candidates if os.path.isfile(path)), None)

    def draw_page_header(canvas, doc_obj):
        if not logo_path:
            return
        canvas.drawImage(
            logo_path,
            doc_obj.pagesize[0] - doc_obj.rightMargin - 1.45 * inch,
            doc_obj.pagesize[1] - 0.60 * inch,
            width=1.35 * inch,
            height=0.45 * inch,
            preserveAspectRatio=True,
            mask="auto",
        )

    # ------------------------------------------------------------------
    # Helper: thin border style reused throughout
    # ------------------------------------------------------------------
    THIN = 0.5

    def _border(*args):
        return ("BOX", (0, 0), (-1, -1), THIN, BORDER)

    def _grid(col_span=(-1, -1)):
        return ("INNERGRID", (0, 0), col_span, THIN, BORDER)

    # ==================================================================
    # MAIN FORM TABLE  (mirrors the single large table in the DOCX)
    # Col widths:  col-0 ~61 %  |  col-1 ~10 %  |  col-2 ~29 %
    # ==================================================================
    C0 = CONTENT_WIDTH * 0.610
    C1 = CONTENT_WIDTH * 0.100
    C2 = CONTENT_WIDTH * 0.290
    col_widths = [C0, C1, C2]

    def _p(text, style=cell_normal):
        return Paragraph(str(text) if text else "", style)

    def _money(val):
        try:
            return f"{float(val):,.2f}"
        except (TypeError, ValueError):
            return "0.00"

    # ------------------------------------------------------------------
    # Row helpers
    # ------------------------------------------------------------------
    def title_row():
        """Orange title row spanning all 3 columns."""
        return [_p("INCIDENT REPORT FORM", cell_bold), "", ""]

    def blank_row():
        return ["", "", ""]

    def ir_ref_row():
        return [_p("IR REF NO:", cell_normal), "", _p(report.ir_ref_no or "", cell_normal)]

    def ir_note_row():
        return [_p("", cell_italic), "", ""]

    def spacer_row():
        return ["", "", ""]

    def report_date_row():
        date_str = report.report_date.strftime("%d %B %Y") if report.report_date else ""
        return [_p("Report Date:", cell_normal), "", _p(date_str, cell_normal)]

    def branch_row():
        return [_p("Branch/Department", cell_normal), "", _p(report.branch_department or "", cell_normal)]

    def section_heading_row(label):
        return [_p(label, section_heading), "", ""]

    def description_row():
        text = (report.incident_description or "").replace("\n", "<br/>")
        return [_p(text, cell_normal), "", ""]

    def corrective_section_heading_row():
        return [_p("Corrective/Preventive Actions taken to-date", section_heading), "", ""]

    def corrective_row():
        text = (report.corrective_actions or "").replace("\n", "<br/>")
        return [_p(text, cell_normal), "", ""]

    def corrective_spacer_rows():
        return [["", "", ""], ["", "", ""], ["", "", ""]]

    def financial_heading_row():
        return [_p("Financial/Reputational Impact", section_heading), "", ""]

    def financial_sub_header_row():
        return ["", _p("Local Currency", cell_bold), _p("Foreign Currency", cell_bold)]

    def financial_data_row(label, local_val, foreign_val):
        return [_p(label, cell_bold), _p(_money(local_val), cell_normal), _p(_money(foreign_val), cell_normal)]

    def rep_risk_row():
        risk_label = report.get_reputational_risk_level_display() if hasattr(report, "get_reputational_risk_level_display") else (report.reputational_risk_level or "")
        return [_p("Reputational Risk", cell_bold), _p(risk_label, cell_normal), ""]

    def rep_risk_scale_row():
        return [_p("(High, Medium, Low)", cell_italic), "", ""]

    def spacer2():
        return ["", "", ""]

    # Signature row
    def sign_label_row():
        return [_p("sign:", cell_normal), "", ""]

    def sign_image_row():
        """Returns the row; signature image goes in col-0 spanning all cols."""
        if report.signature_data:
            try:
                payload = report.signature_data
                if payload.startswith("data:image/") and "," in payload:
                    payload = payload.split(",", 1)[1]
                sig_bytes  = base64.b64decode(payload)
                sig_stream = BytesIO(sig_bytes)
                sig_img    = Image(sig_stream, width=2.2 * inch, height=0.75 * inch)
                sig_img.hAlign = "LEFT"
                return [sig_img, "", ""]
            except Exception:
                return [_p("(Signature submitted but could not be rendered)", cell_italic), "", ""]
        return ["", "", ""]

    def name_row():
        full_name = (report.signatory_name or (report.submitted_by.get_full_name() if report.submitted_by else ""))
        return [_p(f"Name: {full_name}", cell_normal), "", ""]

    def additional_notes_heading_row():
        return [_p("Additional Notes", section_heading), "", ""]

    def additional_notes_row():
        text = (report.notes or "").replace("\n", "<br/>")
        return [_p(text, cell_normal), "", ""]

    def notes_rows():
        return [
            [
                _p("Notes:", cell_normal),
                _p(
                    "1) Report to Operational Risk all incidents that come to your knowledge with 24 hours by telephone",
                    cell_normal,
                ),
                "",
            ],
            [
                "",
                _p(
                    "2) Submit a signed copy report to operational Risk Manager and an electronic copy to Head of department.",
                    cell_normal,
                ),
                "",
            ],
            [
                "",
                _p(
                    "3) The Incident report should be factual and Brief. Attach supportive documents where applicable",
                    cell_normal,
                ),
                "",
            ],
        ]

    # ------------------------------------------------------------------
    # Assemble all rows and track which rows need special formatting
    # ------------------------------------------------------------------
    data = []
    row_meta = []  # list of dicts describing merge/shading per row

    def add(row, span_all=False, bg=None, span_12=False, height=None):
        """Append a row and its metadata."""
        data.append(row)
        row_meta.append({"span_all": span_all, "bg": bg, "span_12": span_12, "height": height})

    # Row 0 – title
    add(title_row(),            span_all=True,  bg=ORANGE_HEADER, height=18)
    # Row 1 – blank spacer
    add(blank_row(),            span_all=True,  height=10)
    # Row 2 – IR REF NO (spans col 0+1, col 2 separate blank)
    add(ir_ref_row(),           height=14)
    # Row 3 – IR note
    add(ir_note_row(),          height=12)
    # Row 4 – spacer
    add(spacer_row(),           span_all=True,  height=8)
    # Row 5 – Report date
    add(report_date_row(),      height=14)
    # Row 6 – Branch
    add(branch_row(),           height=14)
    # Row 7 – Description section heading
    add(section_heading_row("Description  of the incident:(Include Date/time incident occurred/Discovered by)"),
        span_all=True, bg=GREY_SECTION, height=14)
    # Row 8 – Description content (tall)
    add(description_row(),      span_all=True,  height=60)
    # Row 9 – blank
    add(blank_row(),            span_all=True,  height=8)
    # Row 10 – blank
    add(blank_row(),            span_all=True,  height=8)
    # Row 11 – Corrective heading
    add(corrective_section_heading_row(), span_all=True, bg=GREY_SECTION, height=14)
    # Row 12 – Corrective content (tall)
    add(corrective_row(),       span_all=True,  height=55)
    # Row 13-15 – extra blank rows under corrective
    add(blank_row(),            span_all=True,  height=12)
    add(blank_row(),            span_all=True,  height=12)
    add(blank_row(),            span_all=True,  height=12)
    # Row 16 – Financial heading
    add(financial_heading_row(), span_all=True, bg=GREY_SECTION, height=14)
    # Row 17 – Sub-header  (blank | Local | Foreign)
    add(financial_sub_header_row(), height=14)
    # Row 18-21 – Financial data rows
    add(financial_data_row("Potential Loss",    report.potential_loss_local,    report.potential_loss_foreign),  height=14)
    add(financial_data_row("Actual Loss",       report.actual_loss_local,       report.actual_loss_foreign),     height=14)
    add(financial_data_row("Amount Recovered",  report.amount_recovered_local,  report.amount_recovered_foreign), height=14)
    add(rep_risk_row(),         height=14)
    # Row 22 – (High, Medium, Low)
    add(rep_risk_scale_row(),   height=12)
    # Row 23 – spacer
    add(spacer2(),              span_all=True,  height=8)
    # Row 24 – sign label
    add(sign_label_row(),       height=14)
    # Row 25 – signature image
    add(sign_image_row(),       span_all=True,  height=50)
    # Row 26 – Name
    add(name_row(),             height=14)
    # Row 27 – Additional notes (optional)
    if report.notes:
        add(additional_notes_heading_row(), span_all=True, bg=GREY_SECTION, height=14)
        add(additional_notes_row(),         span_all=True, height=28)
    # Rows 28-30 – Notes
    for nr in notes_rows():
        add(nr, span_12=True,   height=28)

    # ------------------------------------------------------------------
    # Build TableStyle commands
    # ------------------------------------------------------------------
    ts_cmds = [
        # Overall box and grid
        ("BOX",       (0, 0), (-1, -1), THIN, BORDER),
        ("INNERGRID", (0, 0), (-1, -1), THIN, BORDER),
        # Global alignment and padding
        ("VALIGN",    (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING",  (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING",   (0, 0), (-1, -1), 2),
        ("BOTTOMPADDING",(0, 0), (-1, -1), 2),
    ]

    for i, meta in enumerate(row_meta):
        if meta["bg"]:
            ts_cmds.append(("BACKGROUND", (0, i), (-1, i), meta["bg"]))
        if meta["span_all"]:
            ts_cmds.append(("SPAN", (0, i), (2, i)))
            ts_cmds.append(("ALIGN", (0, i), (2, i), "CENTER" if meta["bg"] == ORANGE_HEADER else "LEFT"))
        if meta["span_12"]:
            ts_cmds.append(("SPAN", (1, i), (2, i)))
        if meta["height"]:
            ts_cmds.append(("ROWHEIGHT", (0, i), (-1, i), meta["height"]))

    # Row 0 – title: centre text
    ts_cmds.append(("ALIGN", (0, 0), (2, 0), "CENTER"))

    # Financial sub-header: right-align the two currency columns
    ts_cmds.append(("ALIGN", (1, 17), (2, 17), "CENTER"))

    # Financial data rows: right-align values
    for r in range(18, 23):
        ts_cmds.append(("ALIGN", (1, r), (2, r), "RIGHT"))

    # Notes column-1 spans col 1+2
    # (already handled by span_12 above for rows 27-29)

    # ------------------------------------------------------------------
    # Row heights – explicit minimum row heights via ROWHEIGHT
    # (ReportLab respects these as minimums when content is taller)
    # ------------------------------------------------------------------

    main_table = Table(data, colWidths=col_widths, repeatRows=0)
    main_table.setStyle(TableStyle(ts_cmds))

    story.append(main_table)

    if report.evidence_image_data:
        try:
            evidence_payload = report.evidence_image_data
            if evidence_payload.startswith("data:image/") and "," in evidence_payload:
                evidence_payload = evidence_payload.split(",", 1)[1]
            evidence_bytes = base64.b64decode(evidence_payload)
            evidence_stream = BytesIO(evidence_bytes)
            evidence_title = Paragraph("Evidence Screenshot", section_heading)
            evidence_image = Image(evidence_stream, width=4.8 * inch, height=2.8 * inch)
            evidence_image.hAlign = "LEFT"
            story.append(Spacer(1, 0.18 * inch))
            story.append(evidence_title)
            story.append(Spacer(1, 0.08 * inch))
            story.append(evidence_image)
        except Exception:
            story.append(Spacer(1, 0.18 * inch))
            story.append(Paragraph("Evidence screenshot was provided but could not be rendered.", cell_italic))

    # ------------------------------------------------------------------
    # Footer – generation timestamp (centred, small grey text)
    # ------------------------------------------------------------------
    story.append(Spacer(1, 0.15 * inch))
    story.append(
        Paragraph(
            f"Generated on {timezone.now().strftime('%Y-%m-%d %H:%M:%S')}",
            ParagraphStyle(
                "Footer",
                parent=styles["Normal"],
                fontSize=7,
                textColor=colors.grey,
                alignment=TA_CENTER,
            ),
        )
    )

    # ------------------------------------------------------------------
    # Build and return
    # ------------------------------------------------------------------
    doc.build(story, onFirstPage=draw_page_header, onLaterPages=draw_page_header)
    pdf_buffer.seek(0)

    response = HttpResponse(pdf_buffer.getvalue(), content_type="application/pdf")
    response["Content-Disposition"] = (
        f'attachment; filename="incident-report-{report.ir_ref_no}.pdf"'
    )
    return response


@login_required
def api_incident_reports_list(request):
    """API endpoint to list incident reports."""
    if request.method != 'GET':
        return JsonResponse({'error': 'Method not allowed'}, status=405)
    
    reports = IncidentReport.objects.filter(is_trashed=False).order_by('-created_at').values(
        'id', 'ir_ref_no', 'report_date', 'branch_department', 'status', 'created_at'
    )
    
    return JsonResponse({
        'success': True,
        'count': len(reports),
        'reports': list(reports)
    })


@login_required
def api_incident_report_delete(request, report_id):
    """API endpoint to move an incident report to trash."""
    if request.method != 'POST':
        return JsonResponse({'error': 'Method not allowed'}, status=405)
    
    try:
        report = IncidentReport.objects.get(id=report_id)
        ir_ref = report.ir_ref_no
        if report.is_trashed:
            return JsonResponse({
                'success': False,
                'error': 'This report is already in trash.'
            }, status=400)

        if timezone.now() - report.created_at > timedelta(days=1):
            return JsonResponse({
                'success': False,
                'error': 'Reports older than 1 day cannot be moved to trash.'
            }, status=400)

        report.is_trashed = True
        report.trashed_at = timezone.now()
        report.save()
        return JsonResponse({
            'success': True,
            'message': f'Incident report {ir_ref} moved to trash successfully'
        })
    except IncidentReport.DoesNotExist:
        return JsonResponse({'error': 'Report not found'}, status=404)
    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=500)


@login_required
@require_http_methods(["POST"])
def api_schedules_swap(request):
    """
    Execute a schedule instance swap.
    Supports direct user-pair swaps plus the legacy instance-based flows.
    """
    try:
        from .models import ScheduleSwap, ActivityLog
        from userManagement.models import User
        
        data = json.loads(request.body)
        schedule_id = data.get('schedule_id')
        swap_mode = _normalize_swap_mode(data)
        reason = data.get('reason', '')
        requires_approval = data.get('requires_approval', False)
        
        schedule = get_object_or_404(Schedule, id=schedule_id)
        
        if schedule.is_edit_locked():
            return JsonResponse({
                'success': False,
                'error': 'This schedule has ended and cannot be modified.'
            }, status=400)
        
        with transaction.atomic():
            uses_new_flow = bool(data.get('swap_mode')) or any(
                data.get(key) for key in ('user_a_id', 'user_b_id', 'swap_date', 'start_date', 'end_date')
            )

            if swap_mode in {'full', 'range'} or (swap_mode == 'single' and uses_new_flow):
                preview = _resolve_swap_context(schedule, data)
                if not preview['success']:
                    return JsonResponse(preview, status=400)

                instances_a = preview['instances_a']
                instances_b = preview['instances_b']
                user_a = preview['user_a']
                user_b = preview['user_b']
                member_a = preview['member_a']
                member_b = preview['member_b']

                for instance in instances_a:
                    instance.user = user_b
                    instance.member = member_b
                    instance.save()

                for instance in instances_b:
                    instance.user = user_a
                    instance.member = member_a
                    instance.save()

                swap = ScheduleSwap.objects.create(
                    schedule=schedule,
                    instance_a=instances_a[0],
                    instance_b=instances_b[0],
                    user_a=user_a,
                    user_b=user_b,
                    reason=reason,
                    status=ScheduleSwap.STATUS_COMPLETED,
                    initiated_by=request.user,
                )

                action_title = {
                    'full': 'Full Swap Executed',
                    'single': 'Single Shift Swap Executed',
                    'range': 'Date Range Swap Executed',
                }.get(swap_mode, 'Schedule Swap Executed')

                ActivityLog.objects.create(
                    activity_type='swap_approved',
                    title=action_title,
                    description=f'{user_a.get_full_name()} ↔ {user_b.get_full_name()} ({schedule.name})',
                    schedule=schedule,
                    user=request.user,
                    metadata={
                        'user_a_id': str(user_a.id),
                        'user_b_id': str(user_b.id),
                        'instance_count_user_a': len(instances_a),
                        'instance_count_user_b': len(instances_b),
                        'swap_mode': swap_mode,
                        'window_start': preview['window_start'],
                        'window_end': preview['window_end'],
                    }
                )

                return JsonResponse({
                    'success': True,
                    'message': 'Swap executed successfully.',
                    'swap_id': str(swap.id),
                })

            if swap_mode == 'single':
                # Single instance swap
                instance_a_id = data.get('instance_a_id')
                instance_b_id = data.get('instance_b_id')
                
                if not instance_a_id or not instance_b_id:
                    return JsonResponse({'success': False, 'error': 'Both instances required.'}, status=400)
                
                instance_a = get_object_or_404(ScheduleInstance, id=instance_a_id, schedule=schedule)
                instance_b = get_object_or_404(ScheduleInstance, id=instance_b_id, schedule=schedule)
                
                # Create swap record
                swap = ScheduleSwap.objects.create(
                    schedule=schedule,
                    instance_a=instance_a,
                    instance_b=instance_b,
                    user_a=instance_a.user,
                    user_b=instance_b.user,
                    reason=reason,
                    status=ScheduleSwap.STATUS_PENDING if requires_approval else ScheduleSwap.STATUS_COMPLETED,
                    initiated_by=request.user,
                )
                
                if not requires_approval:
                    swap.execute_swap()
                    ActivityLog.objects.create(
                        activity_type='swap_approved',
                        title='Single Instance Swap Executed',
                        description=f'{instance_a.user.get_full_name()} ↔ {instance_b.user.get_full_name()} ({instance_a.start_date} – {instance_a.end_date})',
                        schedule=schedule,
                        user=request.user,
                        metadata={
                            'instance_a_id': str(instance_a.id),
                            'instance_b_id': str(instance_b.id),
                            'swap_type': 'single',
                        }
                    )
                    message = 'Single instance swap executed successfully.'
                else:
                    message = 'Single instance swap pending approval.'
                
            elif swap_mode == 'multiple':
                # Multiple instances swap (rotate through selected instances)
                instance_ids = data.get('instance_ids', [])
                
                if len(instance_ids) < 2:
                    return JsonResponse({'success': False, 'error': 'At least 2 instances required.'}, status=400)
                
                instances = list(ScheduleInstance.objects.filter(
                    id__in=instance_ids,
                    schedule=schedule
                ).order_by('id'))
                
                if len(instances) != len(instance_ids):
                    return JsonResponse({'success': False, 'error': 'One or more instances not found.'}, status=400)
                
                # Rotate users: instance[0].user → instance[1], instance[1].user → instance[2], ..., last.user → instance[0]
                users = [inst.user for inst in instances]
                members = [inst.member for inst in instances]
                
                for i, inst in enumerate(instances):
                    next_user = users[(i + 1) % len(users)]
                    next_member = members[(i + 1) % len(members)]
                    inst.user = next_user
                    inst.member = next_member
                    inst.save()
                
                # Create swap records for audit
                swap = ScheduleSwap.objects.create(
                    schedule=schedule,
                    reason=reason,
                    status=ScheduleSwap.STATUS_COMPLETED,
                    initiated_by=request.user,
                )
                
                ActivityLog.objects.create(
                    activity_type='swap_approved',
                    title='Multiple Instance Swap Executed',
                    description=f'Rotated {len(instances)} instances',
                    schedule=schedule,
                    user=request.user,
                    metadata={
                        'instance_count': len(instances),
                        'swap_type': 'multiple',
                    }
                )
                message = f'Multiple instance swap executed for {len(instances)} instances.'
                
            elif swap_mode == 'partial':
                # Partial period swap (swap specific date range)
                user_a_id = data.get('user_a_id')
                user_b_id = data.get('user_b_id')
                start_date_raw = data.get('start_date')
                end_date_raw = data.get('end_date')
                
                if not all([user_a_id, user_b_id, start_date_raw, end_date_raw]):
                    return JsonResponse({'success': False, 'error': 'All partial swap fields required.'}, status=400)
                
                try:
                    start_date = datetime.fromisoformat(start_date_raw).date()
                    end_date = datetime.fromisoformat(end_date_raw).date()
                    
                    user_a = get_object_or_404(User, id=user_a_id)
                    user_b = get_object_or_404(User, id=user_b_id)
                except (ValueError, User.DoesNotExist):
                    return JsonResponse({'success': False, 'error': 'Invalid users or dates.'}, status=400)
                
                if end_date < start_date:
                    return JsonResponse({'success': False, 'error': 'End date must be after start date.'}, status=400)
                
                # Find instances for both users within the date range
                instances_a = ScheduleInstance.objects.filter(
                    schedule=schedule,
                    user=user_a,
                    start_date__lte=end_date,
                    end_date__gte=start_date,
                ).order_by('start_date')
                
                instances_b = ScheduleInstance.objects.filter(
                    schedule=schedule,
                    user=user_b,
                    start_date__lte=end_date,
                    end_date__gte=start_date,
                ).order_by('start_date')
                
                if not instances_a or not instances_b:
                    return JsonResponse({'success': False, 'error': 'One or both users have no instances in date range.'}, status=400)
                
                # Swap the users and members for the date range
                for inst_a in instances_a:
                    seg_start = max(inst_a.start_date, start_date)
                    seg_end = min(inst_a.end_date, end_date)
                    
                    # Find corresponding instance_b
                    inst_b = instances_b.filter(
                        start_date__lte=seg_end,
                        end_date__gte=seg_start
                    ).first()
                    
                    if inst_b:
                        # Swap users and members
                        inst_a.user, inst_b.user = inst_b.user, inst_a.user
                        inst_a.member, inst_b.member = inst_b.member, inst_a.member
                        inst_a.save()
                        inst_b.save()
                
                swap = ScheduleSwap.objects.create(
                    schedule=schedule,
                    user_a=user_a,
                    user_b=user_b,
                    reason=reason,
                    status=ScheduleSwap.STATUS_COMPLETED,
                    initiated_by=request.user,
                )
                
                ActivityLog.objects.create(
                    activity_type='swap_approved',
                    title='Partial Period Swap Executed',
                    description=f'{user_a.get_full_name()} ↔ {user_b.get_full_name()} ({start_date} – {end_date})',
                    schedule=schedule,
                    user=request.user,
                    metadata={
                        'user_a': str(user_a.id),
                        'user_b': str(user_b.id),
                        'start_date': start_date.isoformat(),
                        'end_date': end_date.isoformat(),
                        'swap_type': 'partial',
                    }
                )
                message = 'Partial period swap executed successfully.'
            else:
                return JsonResponse({'success': False, 'error': f'Unknown swap type: {swap_type}'}, status=400)
            
            return JsonResponse({
                'success': True,
                'message': message,
                'swap_id': str(swap.id) if swap else None,
            })
    
    except json.JSONDecodeError:
        return JsonResponse({'success': False, 'error': 'Invalid JSON'}, status=400)
    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=500)



