from django.db import migrations, models
from django.db.models import F, Max, OuterRef, Subquery
from django.db.models.functions import Greatest


def backfill_last_activity(apps, schema_editor):
    sessions = apps.get_model('exercises', 'ReviewSession')
    assignments = apps.get_model('exercises', 'ReviewSessionExercise')
    database = schema_editor.connection.alias
    assignment_activity = (
        assignments.objects.using(database)
        .filter(session_id=OuterRef('pk'))
        .order_by()
        .values('session_id')
        .annotate(latest=Greatest(
            Max('revealed_at'), Max('skipped_at'),
            Max('attempt__created_at'), Max('attempt__evaluated_at'),
        ))
        .values('latest')
    )
    # PostgreSQL's Greatest ignores NULL timestamps.
    sessions.objects.using(database).update(last_activity_at=Greatest(
        F('started_at'), F('completed_at'), Subquery(assignment_activity),
    ))


class Migration(migrations.Migration):
    dependencies = [('exercises', '0004_remove_reviewsession_review_valid_scope_and_more')]

    operations = [
        migrations.AddField(
            model_name='reviewsession',
            name='last_activity_at',
            field=models.DateTimeField(null=True),
        ),
        migrations.RunPython(backfill_last_activity, migrations.RunPython.noop),
        migrations.AlterField(
            model_name='reviewsession',
            name='last_activity_at',
            field=models.DateTimeField(auto_now_add=True),
        ),
    ]
