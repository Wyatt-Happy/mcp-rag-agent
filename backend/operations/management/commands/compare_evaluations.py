"""Local score JSON -> current managed dataset -> statistical JSON report."""
import json
from pathlib import Path

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from operations.evaluation import MetricThreshold
from operations.evaluation_reports import build_dataset_comparison
from operations.evaluation_statistics import ComparisonPlan
from reviews.models import TrainingDataset
from reviews.services import ReviewConflict


def _reject_constant(value):
    raise ValueError('Non-finite JSON values are not allowed')


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate JSON fields are not allowed')
        result[key] = value
    return result


def _read_json(path, limit):
    with Path(path).open('r', encoding='utf-8-sig') as source:
        value = source.read(limit + 1)
    if len(value) > limit:
        raise ValueError('Evaluation input exceeds its size budget')
    return json.loads(value, parse_constant=_reject_constant, object_pairs_hook=_unique_object)


class Command(BaseCommand):
    help = 'Compare paired outcomes using current managed dataset authorization; never publish a model.'

    def add_arguments(self, parser):
        parser.add_argument('--dataset', type=int, required=True)
        parser.add_argument('--actor', type=int, required=True)
        parser.add_argument('--baseline', required=True)
        parser.add_argument('--candidate', required=True)
        parser.add_argument('--plan', required=True)

    def handle(self, *args, **options):
        try:
            actor = get_user_model().objects.filter(pk=options['actor'], is_active=True).first()
            if actor is None:
                raise ValueError('Evaluation operator is unavailable')
            plan_data = _read_json(options['plan'], 16384)
            if not isinstance(plan_data, dict) or not isinstance(plan_data.get('requirements'), list):
                raise ValueError('Evaluation plan requires explicit subset thresholds')
            plan_data['requirements'] = tuple(MetricThreshold(**item) for item in plan_data['requirements'])
            plan = ComparisonPlan(**plan_data)
            baseline, candidate = _read_json(options['baseline'], 2_000_000), _read_json(options['candidate'], 2_000_000)
            report = build_dataset_comparison(actor, options['dataset'], baseline, candidate, plan)
        except (OSError, TypeError, ValueError, PermissionError, ReviewConflict, TrainingDataset.DoesNotExist) as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(json.dumps(report, ensure_ascii=False, sort_keys=True, allow_nan=False))
