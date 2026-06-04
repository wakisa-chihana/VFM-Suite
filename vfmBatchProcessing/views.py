from django.shortcuts import render
from django.contrib.auth.decorators import login_required
from userManagement.decorators import app_view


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

#========================================================================================================
#TRANSATCIONS
#========================================================================================================
def batch_transactions(request):
    return render(request, 'vfmBatchProcessing/normalUser/transactions/batchTransactions.html')
def create_batch_transaction(request):
    return render(request, 'vfmBatchProcessing/normalUser/transactions/components/createBatchTransaction.html')