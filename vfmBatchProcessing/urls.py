from django.urls import path
from . import views

app_name = 'vfmBatchProcessing'

urlpatterns = [
    path('', views.dashboard, name='dashboard'),
    path('transactions/batch/', views.batch_transactions, name='batch_transactions'),
    path('transactions/batch/create/', views.create_batch_transaction, name='create_batch_transaction'),
]