import csv
import io
from decimal import Decimal, InvalidOperation
from typing import Dict, List, Tuple, Any, Union
from pathlib import Path

class BatchCSVParser:
    """Robust CSV parser for batch loan transaction files.
    
    Handles:
        - Multiple encodings (UTF-8, UTF-8-sig, CP1252)
        - Hidden characters (non-breaking spaces, zero-width spaces)
        - Decimal parsing with comma handling
        - Validation and statistics aggregation
    """
    
    # Class constants for better maintainability
    REQUIRED_HEADERS = ['source_account', 'beneficiary_account', 'amount', 'reference']
    ALLOWED_ENCODINGS = ['utf-8-sig', 'utf-8', 'cp1252']
    PREVIEW_ROWS = 5
    
    @staticmethod
    def clean_text(text: Any) -> str:
        """
        Clean text strings by removing hidden characters and normalizing spaces.
        
        Args:
            text: Input value (string or convertible)
            
        Returns:
            Cleaned, stripped string
        """
        if not text:
            return ''
        
        text = str(text)
        # Replace common problematic characters
        replacements = {
            '\xa0': ' ',      # Non-breaking space (Excel artifact)
            '\u200b': '',     # Zero-width space
            '\u200c': '',     # Zero-width non-joiner
            '\u200d': '',     # Zero-width joiner
            '\ufeff': '',     # BOM marker
        }
        
        for old, new in replacements.items():
            text = text.replace(old, new)
        
        return text.strip()

    @classmethod
    def _decode_bytes_safely(cls, byte_content: bytes) -> str:
        """
        Attempt to decode bytes using multiple encodings.
        
        Args:
            byte_content: Raw bytes to decode
            
        Returns:
            Decoded string
            
        Raises:
            UnicodeDecodeError: If all encodings fail
        """
        for encoding in cls.ALLOWED_ENCODINGS:
            try:
                return byte_content.decode(encoding)
            except UnicodeDecodeError:
                continue
        
        # Final fallback with error replacement
        return byte_content.decode('utf-8', errors='replace')

    @classmethod
    def _read_csv_content(cls, csv_file: Union[str, Path, io.IOBase]) -> str:
        """
        Read and decode CSV content from various input types.
        
        Args:
            csv_file: File path, file-like object, or bytes buffer
            
        Returns:
            Decoded string content
        """
        if isinstance(csv_file, (str, Path)):
            with open(csv_file, 'rb') as f:
                raw_data = f.read()
        else:
            csv_file.seek(0)
            raw_data = csv_file.read()
        
        if isinstance(raw_data, bytes):
            return cls._decode_bytes_safely(raw_data)
        return raw_data

    @classmethod
    def validate_format(cls, csv_file: Union[str, Path, io.IOBase]) -> Tuple[bool, str, List[List[str]]]:
        """
        Validate CSV structure and headers.
        
        Args:
            csv_file: CSV file path or file-like object
            
        Returns:
            Tuple of (is_valid, error_message, preview_data)
        """
        try:
            text_content = cls._read_csv_content(csv_file)
            reader = csv.reader(io.StringIO(text_content))
            
            # Parse and clean headers
            headers = [cls.clean_text(h) for h in next(reader, [])]
            
            # Validate required headers exist
            missing_headers = [h for h in cls.REQUIRED_HEADERS if h not in headers]
            if missing_headers:
                return False, f"Missing required headers: {', '.join(missing_headers)}", []
            
            # Extract preview rows
            preview_data = []
            for idx, row in enumerate(reader):
                if idx >= cls.PREVIEW_ROWS:
                    break
                preview_data.append([cls.clean_text(cell) for cell in row])
                
            return True, "", preview_data
            
        except StopIteration:
            return False, "CSV file is empty or has no headers", []
        except Exception as e:
            return False, f"CSV validation failed: {str(e)}", []

    @classmethod
    def parse_csv(cls, csv_file: Union[str, Path, io.IOBase]) -> List[Dict[str, Any]]:
        """
        Parse CSV file into structured transaction records.
        
        Args:
            csv_file: CSV file path or file-like object
            
        Returns:
            List of transaction dictionaries with validation status
        """
        text_content = cls._read_csv_content(csv_file)
        reader = csv.DictReader(io.StringIO(text_content))
        transactions = []
        
        for idx, row in enumerate(reader, start=2):  # start=2 because row 1 is headers
            errors = []
            
            # Extract and clean fields
            src = cls.clean_text(row.get('source_account', ''))
            dest = cls.clean_text(row.get('beneficiary_account', ''))
            amt_str = cls.clean_text(row.get('amount', '0'))
            ref = cls.clean_text(row.get('reference', ''))
            
            # Remove any commas from amount string
            amt_str = amt_str.replace(',', '').strip()
            
            # Validate required fields
            if not src:
                errors.append("Source account is required")
            if not dest:
                errors.append("Beneficiary account is required")
            
            # Validate and parse amount
            try:
                amount = Decimal(amt_str)
                if amount <= 0:
                    errors.append(f"Amount must be positive (got: {amount})")
            except (InvalidOperation, ValueError):
                amount = Decimal('0.00')
                errors.append(f"Invalid amount format: '{row.get('amount', '')}'")
            
            transactions.append({
                'row_number': idx,
                'source_account': src,
                'beneficiary_account': dest,
                'amount': str(amount),
                'reference': ref,
                'is_valid': len(errors) == 0,
                'validation_errors': errors
            })
        
        return transactions

    @classmethod
    def calculate_statistics(cls, transactions: List[Dict[str, Any]]) -> Dict[str, Any]:
        """
        Calculate summary statistics from parsed transactions.
        
        Args:
            transactions: List of transaction dicts from parse_csv()
            
        Returns:
            Dictionary with statistical metrics
        """
        total_amount = Decimal('0.00')
        valid_count = 0
        invalid_count = 0
        
        # Group errors by type (optional enhancement)
        error_types = {}
        
        for t in transactions:
            if t['is_valid']:
                valid_count += 1
                total_amount += Decimal(t['amount'])
            else:
                invalid_count += 1
                # Track error types for reporting
                for error in t['validation_errors']:
                    error_key = error.split(':')[0] if ':' in error else error
                    error_types[error_key] = error_types.get(error_key, 0) + 1
        
        return {
            'total_transactions': len(transactions),
            'total_amount': total_amount,
            'valid_transactions': valid_count,
            'invalid_transactions': invalid_count,
            'validity_rate': round(valid_count / len(transactions) * 100, 2) if transactions else 0,
            'error_breakdown': error_types
        }

    @classmethod
    def get_valid_transactions(cls, transactions: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Return only valid transactions."""
        return [t for t in transactions if t['is_valid']]
    
    @classmethod
    def get_invalid_transactions(cls, transactions: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Return only invalid transactions."""
        return [t for t in transactions if not t['is_valid']]


# Optional: Quick test when run directly
if __name__ == "__main__":
    import sys
    
    if len(sys.argv) > 1:
        with open(sys.argv[1], 'rb') as f:
            # Validate
            valid, msg, preview = BatchCSVParser.validate_format(f)
            print(f"Validation: {'PASS' if valid else 'FAIL'}")
            if not valid:
                print(f"  Error: {msg}")
            
            # Parse
            f.seek(0)
            transactions = BatchCSVParser.parse_csv(f)
            
            # Statistics
            stats = BatchCSVParser.calculate_statistics(transactions)
            print(f"\nStatistics:")
            print(f"  Total: {stats['total_transactions']}")
            print(f"  Valid: {stats['valid_transactions']}")
            print(f"  Invalid: {stats['invalid_transactions']}")
            print(f"  Total Amount: {stats['total_amount']:,.2f}")
            print(f"  Validity Rate: {stats['validity_rate']}%")