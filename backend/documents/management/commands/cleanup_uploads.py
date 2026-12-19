from django.core.management.base import BaseCommand, CommandError

from documents.models import UploadSession
from documents.services import cleanup_upload_staging, expire_upload
from django.conf import settings
from django.utils import timezone
from django.db.models import Q
from datetime import timedelta


class Command(BaseCommand):
    help = '重试已结束上传的临时文件清理；仅输出数量，不输出原文或路径。'

    def add_arguments(self, parser):
        parser.add_argument('--limit', type=int, default=100)

    def handle(self, *args, **options):
        limit = options['limit']
        if not 1 <= limit <= 10000:
            raise CommandError('limit must be between 1 and 10000')
        cutoff = timezone.now() - timedelta(seconds=settings.MCP_RAG_UPLOAD_IDLE_TIMEOUT_SECONDS)
        expired = list(UploadSession.objects.filter(
            Q(status='uploading', updated_at__lte=cutoff)
            | Q(intake_mode='automatic', status='received', received_at__lte=cutoff))
                       .order_by('updated_at', 'pk').values_list('pk', flat=True)[:limit])
        for session_id in expired:
            expire_upload(session_id)
        pending = list(UploadSession.objects.filter(staging_cleanup_pending=True)
                       .exclude(status='uploading').order_by('updated_at', 'pk')
                       .values_list('pk', flat=True)[:limit])
        cleaned = sum(cleanup_upload_staging(session_id) for session_id in pending)
        self.stdout.write(f'Checked {len(pending)}; cleaned {cleaned}; pending {len(pending) - cleaned}')
