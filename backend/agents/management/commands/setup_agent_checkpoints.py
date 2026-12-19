"""Explicit schema setup; production requests never perform checkpoint DDL."""
from django.core.management.base import BaseCommand, CommandError
from django.db import connection

from agents.checkpoints import workflow_checkpointer


class Command(BaseCommand):
    help = 'Create the official LangGraph checkpoint tables in the configured PostgreSQL database.'

    def handle(self, *args, **options):
        if connection.vendor != 'postgresql':
            raise CommandError('Production checkpoint setup requires PostgreSQL')
        with workflow_checkpointer(0, setup=True):
            pass
        self.stdout.write(self.style.SUCCESS('Agent checkpoint schema is ready.'))
