import json

from django.core.management.base import BaseCommand, CommandError

from operations.benchmark import BenchmarkConfig, build_synthetic_cases, run_benchmark


class Command(BaseCommand):
    help = 'Run a bounded synthetic benchmark contract check.'

    def add_arguments(self, parser):
        parser.add_argument('--operation', default='hybrid_search')
        parser.add_argument('--samples', type=int, default=20)
        parser.add_argument('--concurrency', type=int, default=1)
        parser.add_argument('--cache', dest='cache_mode', choices=('cold', 'warm'), default='cold')
        parser.add_argument('--seed', type=int, default=42)
        parser.add_argument('--dataset', dest='dataset_kind', choices=('synthetic', 'approved'), default='synthetic')
        parser.add_argument('--model-version', default='synthetic-model-v1')
        parser.add_argument('--index-backend', default='synthetic')
        parser.add_argument('--index-version', default='synthetic-v1')

    def handle(self, *args, **options):
        if options['dataset_kind'] != 'synthetic':
            raise CommandError(
                'approved datasets require an explicit real index adapter; '
                'the management command only runs synthetic contract checks')
        try:
            config = BenchmarkConfig(
                operation=options['operation'],
                concurrency=options['concurrency'],
                samples=options['samples'],
                cache_mode=options['cache_mode'],
                model_version=options['model_version'],
                model_quantization='synthetic',
                prompt_version='synthetic-prompt-v1',
                dataset_version=f'synthetic-{options["seed"]}',
                code_revision='working-tree',
                hardware_profile='synthetic-only',
                network_profile='loopback',
                parser_version='synthetic-parser-v1',
                tokenizer_version='synthetic-tokenizer-v1',
                chunking_version='synthetic-chunks-v1',
                embedding_version='synthetic-embedding-v1',
                reranker_version='synthetic-reranker-v1',
                index_config_version='synthetic-index-config-v1',
                dictionary_version='synthetic-dictionary-v1',
                ontology_version='synthetic-ontology-v1',
                policy_version=1,
                context_tokens=128,
                output_tokens=32,
                filter_ratio=0,
                seed=options['seed'],
                dataset_kind='synthetic',
                index_backend=options['index_backend'],
                index_version=options['index_version'],
                evidence_level='synthetic',
            )
            result = run_benchmark(config, build_synthetic_cases(config.samples, config.seed))
        except (TypeError, ValueError) as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(json.dumps(result.to_dict(), ensure_ascii=False, sort_keys=True))
