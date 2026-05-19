from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone
from datetime import timedelta

from vfmDigitalSystem.models import COBProcessDraft


class Command(BaseCommand):
    help = 'List and optionally purge suspicious/dummy COBProcessDraft rows from the database.'

    def add_arguments(self, parser):
        parser.add_argument('--days', type=int, default=30, help='Only consider drafts older than this number of days')
        parser.add_argument('--delete', action='store_true', help='Delete matched drafts (requires confirmation)')
        parser.add_argument('--yes', action='store_true', help='Assume yes for deletion prompt')

    def handle(self, *args, **options):
        days = options.get('days') or 30
        do_delete = options.get('delete')
        assume_yes = options.get('yes')

        cutoff = timezone.now() - timedelta(days=days)

        qs = COBProcessDraft.objects.filter(updated_at__lt=cutoff)

        suspicious = []
        for d in qs.select_related('user'):
            # Heuristics for suspicious/dummy drafts
            uname = (d.user.username if d.user else '')
            form = d.form_data or {}
            form_str = str(form).lower()

            matches = False
            if uname and any(token in uname.lower() for token in ('dummy', 'test', 'sample', 'placeholder')):
                matches = True
            if form_str and any(token in form_str for token in ('dummy', 'sample', 'placeholder')):
                matches = True
            # empty form_data
            if (not form) or (isinstance(form, dict) and len(form) == 0):
                matches = True

            if matches:
                suspicious.append(d)

        if not suspicious:
            self.stdout.write(self.style.SUCCESS('No suspicious drafts found.'))
            return

        self.stdout.write(self.style.WARNING(f'Found {len(suspicious)} suspicious draft(s) (older than {days} days):'))
        for d in suspicious:
            user_label = d.user.get_full_name() if d.user else 'Unknown'
            self.stdout.write(f'- {d.id} | user={user_label} ({d.user.username if d.user else "n/a"}) | for_date={d.for_date} | updated_at={d.updated_at.isoformat()}')

        if do_delete:
            if not assume_yes:
                ans = input('Permanently delete these drafts? Type YES to confirm: ')
                if ans.strip() != 'YES':
                    self.stdout.write(self.style.ERROR('Aborted by user. No drafts were deleted.'))
                    return

            ids = [d.id for d in suspicious]
            deleted_count, _ = COBProcessDraft.objects.filter(id__in=ids).delete()
            self.stdout.write(self.style.SUCCESS(f'Deleted {deleted_count} object(s) (including related objects if any).'))
        else:
            self.stdout.write(self.style.NOTICE('Run with --delete to remove these drafts.'))
