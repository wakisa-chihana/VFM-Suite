import csv
import io
import re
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
    FIELD_LABELS = {
        'source_account': 'Debit Account',
        'credited_account': 'Credit Account',
        'credited_account_name': 'Credit Account Name',
        'amount': 'Transaction Amount',
        'reference': 'Transaction Reference',
    }
    REQUIRED_HEADERS = list(FIELD_LABELS.keys())
    DISPLAY_HEADERS = [
        'Debit Account',
        'Credit Account',
        'Credit Account Name',
        'Transaction Amount',
        'Transaction Reference',
    ]
    INVALID_TEMPLATE_MESSAGE = 'Invalid batch template detected. Please download and use the latest VFM Batch Transactions template.'
    MAX_ACCOUNT_LENGTH = 50
    MAX_ACCOUNT_NAME_LENGTH = 200
    MAX_REFERENCE_LENGTH = 16
    MAX_TRANSACTIONS = 10000
    ACCOUNT_PATTERN = re.compile(r"^[A-Za-z0-9]+$")
    ACCOUNT_NAME_PATTERN = re.compile(r"^[A-Za-z][A-Za-z .'-]*$")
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
    def display_headers(cls) -> List[str]:
        return list(cls.DISPLAY_HEADERS)

    @classmethod
    def display_header_text(cls) -> str:
        return ', '.join(cls.DISPLAY_HEADERS)

    @classmethod
    def label_for(cls, field: str) -> str:
        return cls.FIELD_LABELS.get(field, field)

    @classmethod
    def validate_official_headers(cls, headers: List[str], *, row_number: int = 1) -> None:
        cleaned = [cls.clean_text(header) for header in headers[:5]]
        expected = cls.DISPLAY_HEADERS
        if len(cleaned) < 5 or [value.lower() for value in cleaned] != [value.lower() for value in expected]:
            columns = ['A', 'B', 'C', 'D', 'E']
            details = []
            for index, expected_header in enumerate(expected):
                actual = cleaned[index] if index < len(cleaned) else ''
                if actual.lower() != expected_header.lower():
                    details.append(f'{columns[index]}{row_number}: expected "{expected_header}" but found "{actual or "blank"}"')
            raise ValueError(f'{cls.INVALID_TEMPLATE_MESSAGE} ' + ' '.join(details))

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
    def validate_format(
        cls,
        csv_file: Union[str, Path, io.IOBase],
        *,
        allow_duplicate_references: bool = False,
    ) -> Tuple[bool, str, List[List[str]]]:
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
            
            cls.validate_official_headers(headers, row_number=1)
            
            # Validate every data row before anything is persisted.  This catches
            # malformed CSV rows and duplicate references even if they appear
            # after the preview window.
            preview_data = []
            seen_references = {}
            data_rows = 0
            for idx, row in enumerate(reader, start=2):
                cleaned_row = [cls.clean_text(cell) for cell in row]
                if not any(cleaned_row):
                    continue

                data_rows += 1
                row_data = {
                    field: cleaned_row[index] if index < len(cleaned_row) else ''
                    for index, field in enumerate(cls.REQUIRED_HEADERS)
                }

                if len(preview_data) < cls.PREVIEW_ROWS:
                    preview_data.append([row_data.get(field, '') for field in cls.REQUIRED_HEADERS])
                missing_fields = [field for field in cls.REQUIRED_HEADERS if not row_data.get(field)]
                if missing_fields:
                    return False, (
                        f"Row {idx} is missing required field(s): "
                        f"{', '.join(cls.label_for(field) for field in missing_fields)}"
                    ), preview_data

                if not allow_duplicate_references:
                    reference = row_data['reference']
                    first_seen_row = seen_references.get(reference)
                    if first_seen_row:
                        return False, (
                            f"Duplicate reference '{reference}' found on row {idx}; "
                            f"reference must be unique and was first used on row {first_seen_row}."
                        ), preview_data
                    seen_references[reference] = idx

            if data_rows == 0:
                return False, "CSV file has headers but no transaction rows", []
                
            return True, "", preview_data
            
        except StopIteration:
            return False, cls.INVALID_TEMPLATE_MESSAGE, []
        except Exception as e:
            return False, f"Batch template validation failed: {str(e)}", []

    @classmethod
    def parse_csv(
        cls,
        csv_file: Union[str, Path, io.IOBase],
        *,
        allow_duplicate_references: bool = False,
    ) -> List[Dict[str, Any]]:
        """
        Parse CSV file into structured transaction records.
        
        Args:
            csv_file: CSV file path or file-like object
            
        Returns:
            List of transaction dictionaries with validation status
        """
        text_content = cls._read_csv_content(csv_file)
        reader = csv.reader(io.StringIO(text_content))
        headers = [cls.clean_text(h) for h in next(reader, [])]
        cls.validate_official_headers(headers, row_number=1)
        transactions = []
        
        seen_references = {}

        for idx, row in enumerate(reader, start=2):  # start=2 because row 1 is headers
            errors = []
            
            # Extract and clean fields using display headers while preserving backend field names.
            row_data = {
                field: cls.clean_text(row[index]) if index < len(row) else ''
                for index, field in enumerate(cls.REQUIRED_HEADERS)
            }
            src = row_data.get('source_account', '')
            dest = row_data.get('credited_account', '')
            credited_name = row_data.get('credited_account_name', '')
            amt_str = row_data.get('amount', '0')
            ref = row_data.get('reference', '')
            
            # Preserve the user's amount text for the T24 file, except for
            # thousands separators/spaces which are formatting artifacts. Do
            # not quantize or round it; T24 must receive the amount as entered.
            amt_str = amt_str.replace(',', '').strip()
            raw_amount_for_t24 = amt_str
            
            # Validate required fields
            if not src:
                errors.append("Debit Account is required")
            elif len(src) > cls.MAX_ACCOUNT_LENGTH:
                errors.append(f"Debit Account must not exceed {cls.MAX_ACCOUNT_LENGTH} characters")
            elif not cls.ACCOUNT_PATTERN.fullmatch(src):
                errors.append("Debit Account may contain letters and numbers only")
            if not dest:
                errors.append("Credit Account is required")
            elif len(dest) > cls.MAX_ACCOUNT_LENGTH:
                errors.append(f"Credit Account must not exceed {cls.MAX_ACCOUNT_LENGTH} characters")
            elif not cls.ACCOUNT_PATTERN.fullmatch(dest):
                errors.append("Credit Account may contain letters and numbers only")
            if src and dest and src == dest:
                errors.append("Debit Account and Credit Account cannot be the same")
            if not credited_name:
                errors.append("Credit Account Name is required")
            elif len(credited_name) > cls.MAX_ACCOUNT_NAME_LENGTH:
                errors.append(f"Credit Account Name must not exceed {cls.MAX_ACCOUNT_NAME_LENGTH} characters")
            elif not cls.ACCOUNT_NAME_PATTERN.fullmatch(credited_name):
                errors.append("Credit Account Name must contain letters only; spaces, apostrophes, hyphens, and full stops are allowed")
            if not ref:
                errors.append("Transaction Reference is required")
            elif len(ref) > cls.MAX_REFERENCE_LENGTH:
                errors.append(f"Transaction Reference must not exceed {cls.MAX_REFERENCE_LENGTH} characters (got {len(ref)})")
            elif not allow_duplicate_references:
                first_seen_row = seen_references.get(ref)
                if first_seen_row:
                    errors.append(f"Duplicate Transaction Reference detected; Transaction Reference must be unique and was first used on row {first_seen_row}")
                else:
                    seen_references[ref] = idx
            
            # Validate and parse amount
            try:
                amount = Decimal(amt_str)
                if amount <= 0:
                    errors.append(f"Transaction Amount must be positive (got: {amount})")
            except (InvalidOperation, ValueError):
                amount = Decimal('0.00')
                errors.append(f"Invalid Transaction Amount format: '{row_data.get('amount', '')}'")

            transactions.append({
                'row_number': idx,
                'source_account': src,
                'credited_account': dest,
                'credited_account_name': credited_name,
                'beneficiary_name': credited_name,
                'amount': str(amount),
                't24_amount': raw_amount_for_t24,
                'reference': ref,
                'is_valid': len(errors) == 0,
                'validation_errors': errors
            })
        
        if len(transactions) > cls.MAX_TRANSACTIONS:
            raise ValueError(f"CSV contains {len(transactions)} transactions; maximum allowed is {cls.MAX_TRANSACTIONS}")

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