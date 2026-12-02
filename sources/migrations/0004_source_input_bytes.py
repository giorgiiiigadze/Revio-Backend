from django.db import migrations, models

def populate(apps, schema_editor):
    Source = apps.get_model('sources', 'SourceMaterial')
    for source in Source.objects.using(schema_editor.connection.alias).all().iterator():
        size = len(source.raw_text.encode('utf-8')) + len(source.url.encode('utf-8'))
        if source.file:
            # Abort on inaccessible legacy storage rather than silently undercount.
            size += source.file.size
        Source.objects.using(schema_editor.connection.alias).filter(pk=source.pk).update(input_bytes=size)

class Migration(migrations.Migration):
    dependencies = [('sources', '0003_sourcematerial_exercise_started_at_and_more')]
    operations = [migrations.AddField(model_name='sourcematerial', name='input_bytes', field=models.PositiveBigIntegerField(default=0, editable=False)),
                  migrations.RunPython(populate, migrations.RunPython.noop)]
