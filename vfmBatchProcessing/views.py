from django.shortcuts import render, get_object_or_404
from django.http import HttpResponse, JsonResponse
from django.contrib.auth.decorators import login_required
from userManagement.decorators import app_view
import csv


@login_required
@app_view(
    app_slug='batch-processing',
    app_name='Batch Processing',
    app_description='Batch operations and payment workflows',
    icon='fas fa-layer-group',
    url_name='vfmBatchProcessing:dashboard',
    color_from='from-purple-500',
    color_to='to-purple-600',
    order=1,
)
def dashboard(request):
    context = {
        'levy_notice': True,
        'stats': {
            'transactions': 17,
            'invoices': 0,
            'payment_links': 0,
            'products': 0,
        },
        'demo_transactions': [
            {'email': 'wakisachihana422@gmail.com', 'date': 'Jun 04, 2026 - 09:01 AM', 'amount': 'MK0.00'},
            {'email': 'wakisachihana422@gmail.com', 'date': 'Jun 03, 2026 - 02:15 PM', 'amount': 'MK0.00'},
            {'email': 'wakisachihana422@gmail.com', 'date': 'Jun 02, 2026 - 11:30 AM', 'amount': 'MK0.00'},
            {'email': 'wakisachihana422@gmail.com', 'date': 'Jun 01, 2026 - 04:45 PM', 'amount': 'MK0.00'},
            {'email': 'wakisachihana422@gmail.com', 'date': 'May 31, 2026 - 08:20 AM', 'amount': 'MK0.00'},
        ],
        'business_name': 'My-investment',
    }
    return render(request, 'vfmBatchProcessing/normalUser/dashboard.html', context)
def dashboardAuthorisers(request):
    context = {
        'levy_notice': True,
        'stats': {
            'transactions': 17,
            'invoices': 0,
            'payment_links': 0,
            'products': 0,
        },
        'demo_transactions': [
            {'email': 'wakisachihana422@gmail.com', 'date': 'Jun 04, 2026 - 09:01 AM', 'amount': 'MK0.00'},
            {'email': 'wakisachihana422@gmail.com', 'date': 'Jun 03, 2026 - 02:15 PM', 'amount': 'MK0.00'},
            {'email': 'wakisachihana422@gmail.com', 'date': 'Jun 02, 2026 - 11:30 AM', 'amount': 'MK0.00'},
            {'email': 'wakisachihana422@gmail.com', 'date': 'Jun 01, 2026 - 04:45 PM', 'amount': 'MK0.00'},
            {'email': 'wakisachihana422@gmail.com', 'date': 'May 31, 2026 - 08:20 AM', 'amount': 'MK0.00'},
        ],
        'business_name': 'My-investment',
    }
    return render(request, 'vfmBatchProcessing/Authorisers/dashboard.html', context)

def authoriseBatchTransaction(request):
    return render(request, 'vfmBatchProcessing/Authorisers/transactions/authoriseBatchTransactions.html')

#========================================================================================================
# TRANSACTIONS
#========================================================================================================

def batch_transactions(request):
    return render(request, 'vfmBatchProcessing/normalUser/transactions/batchTransactions.html')


def create_batch_transaction(request):
    return render(request, 'vfmBatchProcessing/normalUser/transactions/components/createBatchTransaction.html')


@login_required
def batch_transaction_details(request, batch_id):
    """
    View batch transaction details - FRONTEND DEVELOPMENT ONLY
    """
    context = {
        'batch': {
            'id': batch_id,
            'name': 'Monthly Payroll',
            'reference_number': 'BT-0001',
            'payment_type': 'Salary & Wages',
            'total_amount': 4850000,
            'description': 'Monthly salary payments for all employees across departments. Includes regular wages, overtime, and transport allowances for February 2024 payroll cycle.',
            'status': 'completed',
            'created_by': 'Wakisa Chihana',
            'created_at': 'Feb 28, 2024',
            'completed_at': 'Mar 1, 2024',
            'transactions_count': 47,
        },
        'approval_groups': [
            {
                'name': 'Finance Team',
                'required': 2,
                'approved': 2,
                'status': 'approved',
                'members': [
                    {'initials': 'JM', 'name': 'John Manda', 'role': 'Finance Manager', 'status': 'approved', 'date': 'Feb 28, 14:30'},
                    {'initials': 'SK', 'name': 'Sarah Khumbo', 'role': 'Senior Accountant', 'status': 'approved', 'date': 'Mar 1, 09:15'},
                ]
            },
            {
                'name': 'Management Team',
                'required': 1,
                'approved': 1,
                'status': 'approved',
                'members': [
                    {'initials': 'WC', 'name': 'Wakisa Chihana', 'role': 'CEO', 'status': 'approved', 'date': 'Mar 1, 10:15'},
                ]
            },
        ],
        'documents': [
            {'name': 'February_Payroll_Report.pdf', 'label': 'Payroll Report', 'size': '2.4 MB', 'type': 'pdf'},
            {'name': 'Employee_List_Feb2024.xlsx', 'label': 'Employee List', 'size': '1.1 MB', 'type': 'xlsx'},
            {'name': 'Approval_Signatures.png', 'label': 'Signed Authorization', 'size': '845 KB', 'type': 'png'},
        ],
        'transactions_count': 47,
    }
    
    return render(request, 'vfmBatchProcessing/normalUser/transactions/components/batchTransactionsDetails.html', context)


@login_required
def batch_transaction_details_logs(request, batch_id):
    """
    Batch Logs Page - FRONTEND DEVELOPMENT ONLY
    """
    context = {
        'batch': {
            'id': batch_id,
            'name': 'Monthly Payroll',
            'reference_no': 'BT-0001',
            'payment_type': 'Salary & Wages',
            'total_amount': 'MWK 4,850,000.00',
            'description': 'Monthly salary payments for all employees across departments. Includes regular wages, overtime, and transport allowances for February 2024 payroll cycle.',
            'status': 'COMPLETED',
            'initiated_by': 'Wakisa Chihana',
            'initiated_date': '28 Feb 2024',
            'last_modified': '01 Mar 2024, 14:30',
            'modified_by': 'John Manda',
            'completed_date': '01 Mar 2024, 14:30',
            'transactions_count': 47,
        },
        'transactions': [
            {'recipient': 'John Manda', 'account': '1002-4567-8901', 'amount': 'MWK 350,000.00', 'reference': 'REF-0001', 'narration': 'February Salary', 'status': 'Complete', 'date': '01 Mar 2024'},
            {'recipient': 'Sarah Khumbo', 'account': '1003-5678-9012', 'amount': 'MWK 280,000.00', 'reference': 'REF-0002', 'narration': 'February Salary', 'status': 'Complete', 'date': '01 Mar 2024'},
            {'recipient': 'Wakisa Chihana', 'account': '1004-6789-0123', 'amount': 'MWK 500,000.00', 'reference': 'REF-0003', 'narration': 'February Salary + OT', 'status': 'Complete', 'date': '01 Mar 2024'},
            {'recipient': 'Thoko Kamanga', 'account': '1005-7890-1234', 'amount': 'MWK 220,000.00', 'reference': 'REF-0004', 'narration': 'February Salary', 'status': 'Complete', 'date': '01 Mar 2024'},
            {'recipient': 'Alice Banda', 'account': '1006-8901-2345', 'amount': 'MWK 180,000.00', 'reference': 'REF-0005', 'narration': 'February Salary', 'status': 'Processing', 'date': '01 Mar 2024'},
        ],
        'documents': [
            {'name': 'February_Payroll_Report.pdf', 'label': 'Payroll Report', 'size': '2.4 MB', 'type': 'PDF', 'uploaded_by': 'Wakisa Chihana', 'date': '28 Feb 2024'},
            {'name': 'Employee_List_Feb2024.xlsx', 'label': 'Employee List', 'size': '1.1 MB', 'type': 'XLSX', 'uploaded_by': 'Wakisa Chihana', 'date': '28 Feb 2024'},
            {'name': 'Approval_Signatures.png', 'label': 'Signed Authorization', 'size': '845 KB', 'type': 'PNG', 'uploaded_by': 'John Manda', 'date': '01 Mar 2024'},
        ],
        'activity_logs': [
            {'action': 'COMPLETED', 'date': '01 Mar 2024, 14:30', 'performed_by': 'System', 'details': 'All 47 transactions processed successfully. Batch closed.'},
            {'action': 'APPROVED', 'date': '01 Mar 2024, 10:15', 'performed_by': 'Wakisa Chihana', 'details': 'Management Team authorization granted — CEO approval'},
            {'action': 'APPROVED', 'date': '01 Mar 2024, 09:15', 'performed_by': 'Sarah Khumbo', 'details': 'Finance Team authorization — Senior Accountant review'},
            {'action': 'APPROVED', 'date': '28 Feb 2024, 14:30', 'performed_by': 'John Manda', 'details': 'Finance Team authorization — Finance Manager verification'},
            {'action': 'SUBMITTED', 'date': '28 Feb 2024, 14:00', 'performed_by': 'Wakisa Chihana', 'details': 'Batch submitted for authorization — CSV file uploaded with 47 records'},
            {'action': 'CREATED', 'date': '28 Feb 2024, 09:00', 'performed_by': 'Wakisa Chihana', 'details': 'New batch record created — Monthly Payroll for February 2024'},
        ],
        'authorizations': {
            'finance_team': {
                'name': 'Finance Team',
                'required': 2,
                'approved_count': 2,
                'members': [
                    {'initials': 'JM', 'name': 'John Manda', 'role': 'Finance Manager', 'status': 'approved', 'date': '28 Feb 2024, 14:30'},
                    {'initials': 'SK', 'name': 'Sarah Khumbo', 'role': 'Senior Accountant', 'status': 'approved', 'date': '01 Mar 2024, 09:15'},
                ]
            },
            'management_team': {
                'name': 'Management Team',
                'required': 1,
                'approved_count': 1,
                'members': [
                    {'initials': 'WC', 'name': 'Wakisa Chihana', 'role': 'CEO', 'status': 'approved', 'date': '01 Mar 2024, 10:15'},
                ]
            },
        },
    }
    
    return render(request, 'vfmBatchProcessing/normalUser/transactions/components/batchTransactionsDetailsLogs.html', context)


#========================================================================================================
# BATCH LOGS (T24 OUTPUT)
#========================================================================================================

@login_required
def download_batch_logs(request, batch_id):
    """
    Download batch logs as CSV or raw text - FRONTEND DEVELOPMENT ONLY
    """
    format_type = request.GET.get('format', 'csv')
    parsed_records = _get_dummy_parsed_records()
    batch_output = _get_dummy_t24_raw_output()
    
    if format_type == 'csv':
        response = HttpResponse(content_type='text/csv')
        response['Content-Disposition'] = f'attachment; filename="batch_BT-0001_logs.csv"'
        
        writer = csv.writer(response)
        writer.writerow(['FT Reference', 'Status', 'Beneficiary', 'Account No', 
                        'Customer ID', 'Amount (MWK)', 'Error Type', 'Error Detail'])
        
        for record in parsed_records:
            writer.writerow([
                record.get('ft_reference', ''),
                record.get('status', ''),
                record.get('beneficiary_name', ''),
                record.get('credit_account', ''),
                record.get('customer_id', ''),
                record.get('debit_amount', ''),
                record.get('error_type', ''),
                record.get('error_detail', ''),
            ])
        
        return response
    
    elif format_type == 'raw':
        response = HttpResponse(batch_output, content_type='text/plain')
        response['Content-Disposition'] = f'attachment; filename="batch_BT-0001_raw_output.txt"'
        return response
    
    elif format_type == 'json':
        return JsonResponse({
            'batch_reference': 'BT-0001',
            'records': parsed_records,
            'summary': {
                'total': len(parsed_records),
                'successful': sum(1 for r in parsed_records if r['status'] == 'SUCCESS'),
                'failed': sum(1 for r in parsed_records if r['status'] == 'FAILED'),
            }
        })
    
    return HttpResponse(status=400)


#========================================================================================================
# DUMMY DATA FUNCTIONS
#========================================================================================================

def _get_dummy_t24_raw_output():
    """Dummy T24 batch output for frontend development"""
    return """FT26153YJ12T//-1/NO,CREDIT.ACCT.NO:1:1=ACCOUNT RECORD MISSING 2573666
FT26153BD3C1//1,TRANSACTION.TYPE:1:1=AC,DEBIT.ACCT.NO:1:1=10049,DEBIT.AMOUNT:1:1=500000.00,CREDIT.ACCT.NO:1:1=8726817,CR.FULL.NAME:1:1=MITAWA KANJEZA FAST-KINGSLEY,CREDIT.CUSTOMER:1:1=321299,AUTH.DATE:1:1=20260602
FT26153JRWDZ//1,TRANSACTION.TYPE:1:1=AC,DEBIT.ACCT.NO:1:1=10049,DEBIT.AMOUNT:1:1=500000.00,CREDIT.ACCT.NO:1:1=8726825,CR.FULL.NAME:1:1=TAKUMANA MPHENZI --KINGSLEY,CREDIT.CUSTOMER:1:1=321300,AUTH.DATE:1:1=20260602
FT261533DPSW//1,TRANSACTION.TYPE:1:1=AC,DEBIT.ACCT.NO:1:1=10049,DEBIT.AMOUNT:1:1=1100000.00,CREDIT.ACCT.NO:1:1=8232105,CR.FULL.NAME:1:1=NTHEMBE KWALE FAST,CREDIT.CUSTOMER:1:1=298452,AUTH.DATE:1:1=20260602
FT2615362MR6//1,TRANSACTION.TYPE:1:1=AC,DEBIT.ACCT.NO:1:1=10049,DEBIT.AMOUNT:1:1=1000000.00,CREDIT.ACCT.NO:1:1=8726833,CR.FULL.NAME:1:1=LIVERSIDE KALUMBU FAST-KINGSLEY,CREDIT.CUSTOMER:1:1=321301,AUTH.DATE:1:1=20260602
FT26153ZRTMG//1,TRANSACTION.TYPE:1:1=AC,DEBIT.ACCT.NO:1:1=10049,DEBIT.AMOUNT:1:1=500000.00,CREDIT.ACCT.NO:1:1=8401721,CR.FULL.NAME:1:1=BWENKHADZE FAST KING,CREDIT.CUSTOMER:1:1=305222,AUTH.DATE:1:1=20260602
FT26153SJP2X//1,TRANSACTION.TYPE:1:1=AC,DEBIT.ACCT.NO:1:1=10049,DEBIT.AMOUNT:1:1=700000.00,CREDIT.ACCT.NO:1:1=8232377,CR.FULL.NAME:1:1=CHAKULAMUKAMWA FAST,CREDIT.CUSTOMER:1:1=298505,AUTH.DATE:1:1=20260602
FT261532C4QQ//-1/NO,CREDIT.ACCT.NO:1:1=ACCOUNT RECORD MISSING 8442151
FT261530R5RZ//-1/NO,CREDIT.ACCT.NO:1:1=ACCOUNT RECORD MISSING 8359173
FT26153D1CS3//1,TRANSACTION.TYPE:1:1=AC,DEBIT.ACCT.NO:1:1=10049,DEBIT.AMOUNT:1:1=15000000.00,CREDIT.ACCT.NO:1:1=8442185,CR.FULL.NAME:1:1=BEZA,Mr. RAMZY,CREDIT.CUSTOMER:1:1=306054,AUTH.DATE:1:1=20260602
FT26153G1N3Y//1,TRANSACTION.TYPE:1:1=AC,DEBIT.ACCT.NO:1:1=10049,DEBIT.AMOUNT:1:1=7500000.00,CREDIT.ACCT.NO:1:1=8443025,CR.FULL.NAME:1:1=BEZA,Mr. ALEX,CREDIT.CUSTOMER:1:1=306053,AUTH.DATE:1:1=20260602"""


def _get_dummy_parsed_records():
    """Dummy parsed records for frontend development"""
    return [
        {
            'ft_reference': 'FT26153YJ12T',
            'status': 'FAILED',
            'error_type': 'ACCOUNT_NOT_FOUND',
            'error_detail': 'Account Record Missing',
            'missing_account': '2573666',
            'beneficiary_name': None,
            'credit_account': None,
            'customer_id': None,
            'debit_amount': None,
            'currency': None,
            'auth_date': None,
            'processing_date': '20260602',
            'date_time': '2606021424',
            'raw_line': 'FT26153YJ12T//-1/NO,CREDIT.ACCT.NO:1:1=ACCOUNT RECORD MISSING 2573666',
        },
        {
            'ft_reference': 'FT26153BD3C1',
            'status': 'SUCCESS',
            'error_type': None,
            'error_detail': None,
            'missing_account': None,
            'beneficiary_name': 'MITAWA KANJEZA FAST-KINGSLEY',
            'credit_account': '8726817',
            'customer_id': '321299',
            'debit_amount': '500000.00',
            'currency': 'MWK',
            'auth_date': '20260602',
            'processing_date': '20260602',
            'date_time': '2606021424',
            'raw_line': 'FT26153BD3C1//1,TRANSACTION.TYPE:1:1=AC...',
        },
        {
            'ft_reference': 'FT26153JRWDZ',
            'status': 'SUCCESS',
            'error_type': None,
            'error_detail': None,
            'missing_account': None,
            'beneficiary_name': 'TAKUMANA MPHENZI --KINGSLEY',
            'credit_account': '8726825',
            'customer_id': '321300',
            'debit_amount': '500000.00',
            'currency': 'MWK',
            'auth_date': '20260602',
            'processing_date': '20260602',
            'date_time': '2606021424',
            'raw_line': 'FT26153JRWDZ//1,TRANSACTION.TYPE:1:1=AC...',
        },
        {
            'ft_reference': 'FT261533DPSW',
            'status': 'SUCCESS',
            'error_type': None,
            'error_detail': None,
            'missing_account': None,
            'beneficiary_name': 'NTHEMBE KWALE FAST',
            'credit_account': '8232105',
            'customer_id': '298452',
            'debit_amount': '1100000.00',
            'currency': 'MWK',
            'auth_date': '20260602',
            'processing_date': '20260602',
            'date_time': '2606021424',
            'raw_line': 'FT261533DPSW//1,TRANSACTION.TYPE:1:1=AC...',
        },
        {
            'ft_reference': 'FT2615362MR6',
            'status': 'SUCCESS',
            'error_type': None,
            'error_detail': None,
            'missing_account': None,
            'beneficiary_name': 'LIVERSIDE KALUMBU FAST-KINGSLEY',
            'credit_account': '8726833',
            'customer_id': '321301',
            'debit_amount': '1000000.00',
            'currency': 'MWK',
            'auth_date': '20260602',
            'processing_date': '20260602',
            'date_time': '2606021424',
            'raw_line': 'FT2615362MR6//1,TRANSACTION.TYPE:1:1=AC...',
        },
        {
            'ft_reference': 'FT26153ZRTMG',
            'status': 'SUCCESS',
            'error_type': None,
            'error_detail': None,
            'missing_account': None,
            'beneficiary_name': 'BWENKHADZE FAST KING',
            'credit_account': '8401721',
            'customer_id': '305222',
            'debit_amount': '500000.00',
            'currency': 'MWK',
            'auth_date': '20260602',
            'processing_date': '20260602',
            'date_time': '2606021424',
            'raw_line': 'FT26153ZRTMG//1,TRANSACTION.TYPE:1:1=AC...',
        },
        {
            'ft_reference': 'FT26153SJP2X',
            'status': 'SUCCESS',
            'error_type': None,
            'error_detail': None,
            'missing_account': None,
            'beneficiary_name': 'CHAKULAMUKAMWA FAST',
            'credit_account': '8232377',
            'customer_id': '298505',
            'debit_amount': '700000.00',
            'currency': 'MWK',
            'auth_date': '20260602',
            'processing_date': '20260602',
            'date_time': '2606021424',
            'raw_line': 'FT26153SJP2X//1,TRANSACTION.TYPE:1:1=AC...',
        },
        {
            'ft_reference': 'FT261532C4QQ',
            'status': 'FAILED',
            'error_type': 'ACCOUNT_NOT_FOUND',
            'error_detail': 'Account Record Missing',
            'missing_account': '8442151',
            'beneficiary_name': None,
            'credit_account': None,
            'customer_id': None,
            'debit_amount': None,
            'currency': None,
            'auth_date': None,
            'processing_date': '20260602',
            'date_time': '2606021424',
            'raw_line': 'FT261532C4QQ//-1/NO,CREDIT.ACCT.NO:1:1=ACCOUNT RECORD MISSING 8442151',
        },
        {
            'ft_reference': 'FT261530R5RZ',
            'status': 'FAILED',
            'error_type': 'ACCOUNT_NOT_FOUND',
            'error_detail': 'Account Record Missing',
            'missing_account': '8359173',
            'beneficiary_name': None,
            'credit_account': None,
            'customer_id': None,
            'debit_amount': None,
            'currency': None,
            'auth_date': None,
            'processing_date': '20260602',
            'date_time': '2606021424',
            'raw_line': 'FT261530R5RZ//-1/NO,CREDIT.ACCT.NO:1:1=ACCOUNT RECORD MISSING 8359173',
        },
        {
            'ft_reference': 'FT26153D1CS3',
            'status': 'SUCCESS',
            'error_type': None,
            'error_detail': None,
            'missing_account': None,
            'beneficiary_name': 'BEZA, Mr. RAMZY',
            'credit_account': '8442185',
            'customer_id': '306054',
            'debit_amount': '15000000.00',
            'currency': 'MWK',
            'auth_date': '20260602',
            'processing_date': '20260602',
            'date_time': '2606021424',
            'raw_line': 'FT26153D1CS3//1,TRANSACTION.TYPE:1:1=AC...',
        },
        {
            'ft_reference': 'FT26153G1N3Y',
            'status': 'SUCCESS',
            'error_type': None,
            'error_detail': None,
            'missing_account': None,
            'beneficiary_name': 'BEZA, Mr. ALEX',
            'credit_account': '8443025',
            'customer_id': '306053',
            'debit_amount': '7500000.00',
            'currency': 'MWK',
            'auth_date': '20260602',
            'processing_date': '20260602',
            'date_time': '2606021424',
            'raw_line': 'FT26153G1N3Y//1,TRANSACTION.TYPE:1:1=AC...',
        },
    ]