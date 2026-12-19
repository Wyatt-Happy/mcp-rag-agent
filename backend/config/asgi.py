"""ASGI服务入口。"""
import os
from django.core.asgi import get_asgi_application

from agent_runtime.diagnostics import RequestTrace

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')
application = RequestTrace(get_asgi_application())
