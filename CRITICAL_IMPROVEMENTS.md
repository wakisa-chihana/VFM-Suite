### 5. **Input Validation & File Upload Security**

**Problem:**
- CSV uploads not thoroughly validated
- File size limits not enforced consistently
- No virus/malware scanning for uploads
- No MIME type validation

- Excel files stored but validation is basic
- PDF preview extracts pages without resource limits

**Impact:**
- Arbitrary code execution through malicious files
- Denial of service through large files
- Malware spread through shared files
- Memory exhaustion in PDF processing

**Solution:**
```python
# vfmBatchProcessing/validators.py (new file)
import mimetypes
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import InMemoryUploadedFile

MAX_FILE_SIZE = 5 * 1024 * 1024  # 5MB
ALLOWED_EXCEL_TYPES = {
    'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',  # .xlsx
}
ALLOWED_PDF_TYPES = {
    'application/pdf',
}
ALLOWED_CSV_TYPES = {
    'text/csv',
    'text/plain',
}

def validate_batch_csv_file(file):
    """Validate CSV file for batch upload."""
    if file.size > MAX_FILE_SIZE:
        raise ValidationError(f'File size must not exceed {MAX_FILE_SIZE / 1024 / 1024}MB')
    
    # Check MIME type
    mime_type, _ = mimetypes.guess_type(file.name)
    if mime_type not in ALLOWED_CSV_TYPES:
        raise ValidationError('File must be CSV or text format')
    
    # Scan for viruses (integrate with ClamAV)
    from .virus_scanner import scan_file
    if not scan_file(file):
        raise ValidationError('File failed virus scan')

def validate_excel_file(file):
    """Validate Excel file for batch upload."""
    if file.size > MAX_FILE_SIZE:
        raise ValidationError(f'File size must not exceed {MAX_FILE_SIZE / 1024 / 1024}MB')
    
    if not file.name.endswith('.xlsx'):
        raise ValidationError('Only .xlsx files are supported')
    
    mime_type, _ = mimetypes.guess_type(file.name)
    if mime_type not in ALLOWED_EXCEL_TYPES:
        raise ValidationError('File must be in Excel format')

# vfmBatchProcessing/views.py
class BatchUploadCSVView(View):
    def post(self, request):
        csv_file = request.FILES.get('csv_file')
        
        try:
            validate_batch_csv_file(csv_file)
        except ValidationError as e:
            return JsonResponse({'success': False, 'error': str(e)}, status=400)
        
        # ... rest of logic
```

**Actions Required:**
- [ ] Add file size validation (< 5MB recommended)
- [ ] Add MIME type validation
- [ ] Integrate with ClamAV or similar virus scanner
- [ ] Limit PDF preview to first 10 pages with memory limits
- [ ] Add malicious formula detection in Excel files (`=cmd|` patterns)
- [ ] Sanitize CSV content before parsing
- [ ] Add file upload logging with user attribution
- [ ] Implement file quarantine for suspicious files
- [ ] Add upload rate limiting per user

---

## 🟠 HIGH PRIORITY (Implement Next) 