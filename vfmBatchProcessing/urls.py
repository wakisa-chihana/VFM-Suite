from django.urls import path
from . import views

app_name = 'vfmBatchProcessing'

urlpatterns = [
    path('', views.dashboard, name='dashboard'),
    path('transactions/batch/', views.batch_transactions, name='batch_transactions'),
    path('transactions/batch/create/', views.create_batch_transaction, name='create_batch_transaction'),
    path('transactions/batch/<int:batch_id>/details/', views.batch_transaction_details, name='batch_transaction_details'),
    path('transactions/batch/<int:batch_id>/details/logs/', views.batch_transaction_details_logs, name='batch_logs'),
    #path('transactions/batch/<int:batch_id>/details/logs/download/', views.download_batch_logs, name='download_batch_logs'),


    #authoriser urls
    path('authoriser/dashboard/', views.dashboardAuthorisers, name='authoriser_dashboard'),
    path('authoriser/transactions/batch/', views.authoriseBatchTransaction, name='authoriser_batch_transactions'),

]