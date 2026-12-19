import json

from django.core.management.base import BaseCommand, CommandError

from reviews.services import scan_daily_reviews


class Command(BaseCommand):
    help = 'Queue one bounded local daily review scan.'

    def add_arguments(self, parser):
        parser.add_argument('--model', dest='model_name', required=True)
        parser.add_argument('--prompt', dest='prompt_version', required=True)
        parser.add_argument('--limit', type=int, default=100)
        parser.add_argument('--knowledge-base', dest='knowledge_base_ids', action='append', type=int)

    def handle(self, *args, **options):
        try:
            tasks = scan_daily_reviews(
                model_name=options['model_name'],
                prompt_version=options['prompt_version'],
                limit=options['limit'],
                knowledge_base_ids=options.get('knowledge_base_ids'))
        except (TypeError, ValueError) as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(json.dumps({
            'queued': len(tasks),
            'task_ids': [task.pk for task in tasks],
            'external_calls': 0,
        }, ensure_ascii=False, sort_keys=True))
