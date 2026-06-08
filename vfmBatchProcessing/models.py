# utils.py

import csv
import io
from decimal import Decimal
from django.core.files.uploadedfile import UploadedFile


class BatchFileParser:
    """Parser for batch CSV/Excel files - automatically handles both formats"""
    
    @staticmethod
    def parse_csv(content):
        """
        Parse CSV file content into transaction dictionaries
        
        Expected format:
        branch_code, account_number, amount, reference
        
        Args:
            content: CSV content as string
            
        Returns:
            List of transaction dictionaries
        """
        transactions = []
        
        csv_reader = csv.reader(io.StringIO(content))
        
        for row_num, row in enumerate(csv_reader, start=1):
            # Skip empty rows
            if not row or not any(cell and str(cell).strip() for cell in row):
                continue
            
            # Clean up the row data
            row = [str(cell).strip() if cell else '' for cell in row]
            
            # Check if we have at least 4 columns
            if len(row) >= 4:
                # Clean amount: remove commas, currency symbols, spaces
                amount_str = row[2].replace(',', '').replace('MWK', '').replace('MK', '').replace(' ', '').strip()
                
                try:
                    amount = Decimal(amount_str) if amount_str else Decimal('0')
                except:
                    amount = Decimal('0')
                
                transaction = {
                    'row_number': row_num,
                    'branch_code': row[0].strip(),
                    'account_number': row[1].strip(),
                    'amount': amount,
                    'reference': row[3].strip(),
                    'is_valid': True,
                    'validation_errors': []
                }
                
                # Validate
                if amount <= 0:
                    transaction['is_valid'] = False
                    transaction['validation_errors'].append("Amount must be greater than zero")
                
                if not transaction['branch_code']:
                    transaction['is_valid'] = False
                    transaction['validation_errors'].append("Branch code is required")
                
                if not transaction['account_number']:
                    transaction['is_valid'] = False
                    transaction['validation_errors'].append("Account number is required")
                
                if not transaction['reference']:
                    transaction['is_valid'] = False
                    transaction['validation_errors'].append("Reference is required")
                
                transactions.append(transaction)
        
        return transactions
    
    @staticmethod
    def parse_excel(excel_file):
        """
        Parse Excel file into transaction dictionaries
        
        Requires: pip install pandas openpyxl
        
        Args:
            excel_file: Uploaded Excel file object
            
        Returns:
            Tuple of (transactions list, csv_content_string)
        """
        try:
            import pandas as pd
            
            # Read Excel file
            df = pd.read_excel(excel_file, engine='openpyxl')
            
            # Convert to CSV in memory
            csv_buffer = io.StringIO()
            df.to_csv(csv_buffer, index=False)
            csv_content = csv_buffer.getvalue()
            
            # Parse the CSV content
            transactions = BatchFileParser.parse_csv(csv_content)
            
            return transactions, csv_content
            
        except ImportError:
            raise ImportError("pandas and openpyxl are required for Excel processing. Install with: pip install pandas openpyxl")
        except Exception as e:
            raise ValueError(f"Error parsing Excel file: {str(e)}")
    
    @staticmethod
    def parse_file(uploaded_file):
        """
        Parse either CSV or Excel file based on extension
        
        Args:
            uploaded_file: Django UploadedFile object
            
        Returns:
            Tuple of (transactions list, csv_content_string)
        """
        filename = uploaded_file.name.lower()
        content = uploaded_file.read()
        
        if filename.endswith(('.xlsx', '.xls')):
            # Parse Excel directly
            from django.core.files.base import ContentFile
            transactions, csv_content = BatchFileParser.parse_excel(io.BytesIO(content))
            return transactions, csv_content
        else:
            # Parse as CSV
            csv_content = content.decode('utf-8-sig')
            transactions = BatchFileParser.parse_csv(csv_content)
            return transactions, csv_content
    
    @staticmethod
    def get_file_preview(uploaded_file, preview_rows=5):
        """
        Get a preview of the file content for display
        
        Args:
            uploaded_file: Django UploadedFile object
            preview_rows: Number of rows to preview
            
        Returns:
            Dict with preview data
        """
        filename = uploaded_file.name.lower()
        
        if filename.endswith(('.xlsx', '.xls')):
            try:
                import pandas as pd
                df = pd.read_excel(uploaded_file, engine='openpyxl', nrows=preview_rows)
                return {
                    'headers': df.columns.tolist(),
                    'preview': df.head(preview_rows).to_dict('records'),
                    'total_rows': len(df) if preview_rows > len(df) else 'unknown'
                }
            except:
                return None
        else:
            content = uploaded_file.read().decode('utf-8-sig')
            csv_reader = csv.reader(io.StringIO(content))
            headers = None
            preview_rows_data = []
            row_count = 0
            
            for i, row in enumerate(csv_reader):
                if i == 0:
                    headers = row
                if i < preview_rows:
                    preview_rows_data.append(row)
                row_count += 1
            
            uploaded_file.seek(0)  # Reset file pointer
            
            return {
                'headers': headers,
                'preview': preview_rows_data,
                'total_rows': row_count
            }