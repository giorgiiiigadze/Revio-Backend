import hashlib
import json
import unicodedata
from django.db import migrations, models

def exercise_key(kind, question, content):
    def normalize(value):
        return ' '.join(unicodedata.normalize('NFKC', value).split()).casefold()
    identity = [kind, normalize(question)]
    if kind == 'fill_in_blank':
        identity.append(normalize(content.get('sentence', '')))
    elif kind == 'multiple_choice':
        # IDs and option ordering do not change the task.
        identity.append(sorted(normalize(o['text']) for o in content.get('options', [])))
    return hashlib.sha256(json.dumps(identity, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()

def rehash(apps, schema_editor, reverse=False):
    Exercise = apps.get_model('exercises', 'Exercise')
    seen = set()
    updates = []
    for row in Exercise.objects.using(schema_editor.connection.alias).all().iterator():
        key = hashlib.sha256(' '.join(unicodedata.normalize('NFKC', row.question).split()).casefold().encode()).hexdigest() if reverse else exercise_key(row.exercise_type, row.question, row.content)
        pair = (row.concept_id, key)
        if pair in seen:
            raise RuntimeError('Exercise identity conflict; migration aborted without deleting data.')
        seen.add(pair)
        updates.append((row.pk, key))
    for pk, key in updates:
        Exercise.objects.using(schema_editor.connection.alias).filter(pk=pk).update(question_hash=key)

def reverse(apps, schema_editor):
    rehash(apps, schema_editor, reverse=True)

class Migration(migrations.Migration):
    dependencies = [('exercises', '0001_initial')]
    operations = [
        migrations.RemoveConstraint(model_name='exercise', name='exercise_unique_question'),
        migrations.RunPython(rehash, reverse),
        migrations.AddConstraint(model_name='exercise', constraint=models.UniqueConstraint(fields=['concept', 'question_hash'], name='exercise_unique_question')),
    ]
