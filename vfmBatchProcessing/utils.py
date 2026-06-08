# utils.py
# Place this in your app's utils.py file (e.g., batchProcessing/utils.py)

import csv
import io
from decimal import Decimal
from django.core.files.uploadedfile import UploadedFile


class BatchCSVParser:
    """Parser for batch CSV files"""
    
    @staticmethod
    def parse_csv(csv_file):
        """
        Parse CSV file with format:
        Column 1: source_account (organization account - where money comes FROM)
        Column 2: beneficiary_account (where money goes TO)
        Column 3: amount
        Column 4: reference (loan ID, invoice number, etc.)
        
        Example: 10049,7068581,"300,000.00",DIS-LO2614586552
        
        Args:
            csv_file: Django UploadedFile object or file-like object
            
        Returns:
            List of transaction dictionaries
        """
        transactions = []
        
        # Reset file pointer to beginning
        csv_file.seek(0)
        
        # Read and decode content
        content = csv_file.read()
        if isinstance(content, bytes):
            content = content.decode('utf-8-sig')
        
        # Parse CSV
        csv_reader = csv.reader(io.StringIO(content))
        
        for row_num, row in enumerate(csv_reader, start=1):
            # Skip empty rows
            if not row or not any(cell and str(cell).strip() for cell in row):
                continue
            
            # Clean row data
            row = [str(cell).strip() if cell else '' for cell in row]
            
            # Check if we have at least 4 columns
            if len(row) >= 4:
                # Clean amount: remove commas, currency symbols, quotes, spaces
                amount_str = row[2].replace(',', '').replace('MWK', '').replace('MK', '').replace('"', '').replace(' ', '').strip()
                
                try:
                    amount = Decimal(amount_str) if amount_str else Decimal('0')
                except:
                    amount = Decimal('0')
                
                transaction = {
                    'row_number': row_num,
                    'source_account': row[0].strip(),
                    'beneficiary_account': row[1].strip(),
                    'amount': amount,
                    'reference': row[3].strip(),
                    'is_valid': True,
                    'validation_errors': []
                }
                
                # Validate amount
                if amount <= 0:
                    transaction['is_valid'] = False
                    transaction['validation_errors'].append("Amount must be greater than zero")
                
                # Validate source account
                if not transaction['source_account']:
                    transaction['is_valid'] = False
                    transaction['validation_errors'].append("Source account is required")
                elif len(transaction['source_account']) < 3:
                    transaction['is_valid'] = False
                    transaction['validation_errors'].append("Invalid source account number")
                
                # Validate beneficiary account
                if not transaction['beneficiary_account']:
                    transaction['is_valid'] = False
                    transaction['validation_errors'].append("Beneficiary account is required")
                elif len(transaction['beneficiary_account']) < 5:
                    transaction['is_valid'] = False
                    transaction['validation_errors'].append("Beneficiary account must be at least 5 characters")
                
                # Validate reference
                if not transaction['reference']:
                    transaction['is_valid'] = False
                    transaction['validation_errors'].append("Reference is required")
                
                transactions.append(transaction)
            else:
                # Row has insufficient columns
                transactions.append({
                    'row_number': row_num,
                    'source_account': '',
                    'beneficiary_account': '',
                    'amount': Decimal('0'),
                    'reference': '',
                    'is_valid': False,
                    'validation_errors': [f"Row has {len(row)} columns, expected at least 4"]
                })
        
        return transactions
    
    @staticmethod
    def calculate_statistics(transactions):
        """
        Calculate statistics from parsed transactions
        
        Args:
            transactions: List of transaction dictionaries from parse_csv()
            
        Returns:
            Dictionary with statistics
        """
        if not transactions:
            return {
                'total_transactions': 0,
                'total_amount': Decimal('0.00'),
                'valid_transactions': 0,
                'invalid_transactions': 0
            }
        
        total_amount = sum(t['amount'] for t in transactions)
        valid_count = sum(1 for t in transactions if t['is_valid'])
        invalid_count = len(transactions) - valid_count
        
        return {
            'total_transactions': len(transactions),
            'total_amount': total_amount,
            'valid_transactions': valid_count,
            'invalid_transactions': invalid_count
        }
    
    @staticmethod
    def validate_format(csv_file):
        """
        Validate CSV format and structure
        
        Args:
            csv_file: Django UploadedFile object
            
        Returns:
            Tuple of (is_valid, error_message, preview_data)
        """
        try:
            csv_file.seek(0)
            content = csv_file.read()
            if isinstance(content, bytes):
                content = content.decode('utf-8-sig')
            
            csv_reader = csv.reader(io.StringIO(content))
            
            # Check first row
            first_row = next(csv_reader, None)
            
            if not first_row:
                return False, "CSV file is empty", None
            
            if len(first_row) < 4:
                return False, f"CSV must have at least 4 columns (source_account, beneficiary_account, amount, reference). Found {len(first_row)} columns", None
            
            # Check sample rows
            sample_rows = []
            row_count = 0
            error_rows = []
            
            for i, row in enumerate(csv_reader):
                if i >= 10:  # Check first 10 data rows
                    break
                
                if len(row) < 4:
                    error_rows.append(i + 2)  # +2 because header is row 1 and we're 0-indexed
                
                sample_rows.append({
                    'source': row[0] if len(row) > 0 else '',
                    'beneficiary': row[1] if len(row) > 1 else '',
                    'amount': row[2] if len(row) > 2 else '',
                    'reference': row[3] if len(row) > 3 else ''
                })
                row_count += 1
            
            if row_count == 0:
                return False, "CSV file has no data rows (only headers or empty)", None
            
            if error_rows:
                return False, f"Rows {', '.join(map(str, error_rows))} have less than 4 columns", {
                    'headers': ['source_account', 'beneficiary_account', 'amount', 'reference'],
                    'sample_rows': sample_rows,
                    'total_rows': row_count
                }
            
            csv_file.seek(0)
            return True, "CSV format is valid", {
                'headers': ['source_account', 'beneficiary_account', 'amount', 'reference'],
                'sample_rows': sample_rows,
                'total_rows': row_count
            }
            
        except Exception as e:
            return False, f"Error parsing CSV: {str(e)}", None
    
    @staticmethod
    def get_preview(csv_file, preview_rows=5):
        """
        Get a preview of the CSV content
        
        Args:
            csv_file: Django UploadedFile object
            preview_rows: Number of rows to preview (default: 5)
            
        Returns:
            Dictionary with preview data or None if error
        """
        try:
            csv_file.seek(0)
            content = csv_file.read()
            if isinstance(content, bytes):
                content = content.decode('utf-8-sig')
            
            csv_reader = csv.reader(io.StringIO(content))
            
            headers = None
            preview_rows_data = []
            row_count = 0
            
            for i, row in enumerate(csv_reader):
                if i == 0:
                    headers = row
                elif i <= preview_rows:
                    preview_rows_data.append(row)
                row_count += 1
            
            csv_file.seek(0)
            
            return {
                'headers': headers,
                'preview': preview_rows_data,
                'total_rows': row_count - 1  # Subtract header row
            }
        except Exception as e:
            return None
    
    @staticmethod
    def get_column_names():
        """
        Get the expected column names for the CSV file
        
        Returns:
            List of column names
        """
        return ['source_account', 'beneficiary_account', 'amount', 'reference']
    
    @staticmethod
    def get_sample_template():
        """
        Generate a sample CSV template as a string
        
        Returns:
            String containing sample CSV data
        """
        sample_data = [
            ['source_account', 'beneficiary_account', 'amount', 'reference'],
            ['10049', '7068581', '300000.00', 'DIS-LO2614586552'],
            ['10049', '6976708', '2900000.00', 'DIS-LO2614602047'],
            ['10049', '8699402', '1000000.00', 'DIS-LO2614606785'],
        ]
        
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerows(sample_data)
        
        return output.getvalue()
    
    @staticmethod
    def create_batch_transactions_from_csv(batch, csv_file, user=None):
        """
        Create BatchTransaction objects from CSV file
        
        Args:
            batch: Batch instance to associate transactions with
            csv_file: Uploaded CSV file
            user: User performing the import (for audit)
            
        Returns:
            Tuple of (created_count, invalid_count)
        """
        from .models import BatchTransaction, BatchAuditLog
        
        # Parse CSV
        transactions_data = BatchCSVParser.parse_csv(csv_file)
        
        created_count = 0
        invalid_count = 0
        
        for trans_data in transactions_data:
            # Create transaction
            transaction = BatchTransaction(
                batch=batch,
                source_account=trans_data['source_account'],
                beneficiary_account=trans_data['beneficiary_account'],
                amount=trans_data['amount'],
                reference=trans_data['reference'],
                row_number=trans_data['row_number'],
                is_valid=trans_data['is_valid'],
                validation_errors=trans_data['validation_errors']
            )
            transaction.save()
            
            if trans_data['is_valid']:
                created_count += 1
            else:
                invalid_count += 1
        
        # Update batch statistics
        batch.update_statistics()
        
        # Log the import
        if user:
            BatchAuditLog.log_action(
                batch=batch,
                action=BatchAuditLog.Action.UPDATE,
                performed_by=user,
                details={
                    'action': 'csv_import',
                    'transactions_created': created_count,
                    'invalid_transactions': invalid_count
                }
            )
        
        return created_count, invalid_count


# Helper function for quick CSV validation in views
def validate_and_preview_csv(csv_file):
    """
    Quick validation and preview of CSV file for use in views
    
    Args:
        csv_file: Uploaded CSV file
        
    Returns:
        Dictionary with validation results and preview data
    """
    is_valid, error_message, preview_data = BatchCSVParser.validate_format(csv_file)
    
    if not is_valid:
        return {
            'valid': False,
            'error': error_message,
            'preview': None
        }
    
    # Get full statistics
    transactions = BatchCSVParser.parse_csv(csv_file)
    statistics = BatchCSVParser.calculate_statistics(transactions)
    
    return {
        'valid': True,
        'message': 'CSV file is valid',
        'statistics': statistics,
        'preview': preview_data,
        'columns': BatchCSVParser.get_column_names()
    }


# Example usage in views:
"""
from .utils import BatchCSVParser, validate_and_preview_csv

def upload_csv(request):
    if request.method == 'POST':
        csv_file = request.FILES.get('csv_file')
        
        # Validate CSV
        result = validate_and_preview_csv(csv_file)
        
        if not result['valid']:
            return JsonResponse({'error': result['error']}, status=400)
        
        # Store in session for later use
        request.session['csv_preview'] = result['preview']
        request.session['csv_statistics'] = result['statistics']
        
        return JsonResponse({
            'success': True,
            'statistics': result['statistics'],
            'preview': result['preview']
        })

def create_batch(request):
    if request.method == 'POST':
        csv_file = request.FILES.get('csv_file')
        
        # Parse CSV
        transactions = BatchCSVParser.parse_csv(csv_file)
        statistics = BatchCSVParser.calculate_statistics(transactions)
        
        # Create batch
        batch = Batch.objects.create(
            name=request.POST.get('name'),
            payment_type=request.POST.get('payment_type'),
            total_amount=statistics['total_amount'],
            description=request.POST.get('description', ''),
            created_by=request.user,
            csv_file=csv_file
        )
        
        # Create transactions
        created, invalid = BatchCSVParser.create_batch_transactions_from_csv(
            batch, csv_file, request.user
        )
        
        return redirect('batch_detail', batch_id=batch.id)
"""