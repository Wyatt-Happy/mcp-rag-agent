import django.db.models.expressions
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('operations', '0003_quotabucket_quotareservation'),
    ]

    operations = [
        migrations.AddConstraint(
            model_name='quotabucket',
            constraint=models.CheckConstraint(condition=models.Q(('reserved__lte', django.db.models.expressions.CombinedExpression(models.F('limit'), '-', models.F('consumed')))), name='quota_bucket_total_within_limit'),
        ),
    ]
