from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [('recalls', '0001_initial')]
    operations = [migrations.RunSQL(
        sql="""
        CREATE FUNCTION recalls_preserve_review() RETURNS trigger AS $$
        BEGIN
            -- Content deletion may detach the current state, preserving history.
            IF OLD.recall_state_id IS NOT NULL AND NEW.recall_state_id IS NULL
               AND (to_jsonb(NEW) - 'recall_state_id') = (to_jsonb(OLD) - 'recall_state_id') THEN
                RETURN NEW;
            END IF;
            RAISE EXCEPTION 'Recall review history is immutable' USING ERRCODE = '23514';
        END;
        $$ LANGUAGE plpgsql;
        CREATE TRIGGER recalls_review_immutable BEFORE UPDATE ON recalls_recallreview
        FOR EACH ROW EXECUTE FUNCTION recalls_preserve_review();
        """,
        reverse_sql="""
        DROP TRIGGER recalls_review_immutable ON recalls_recallreview;
        DROP FUNCTION recalls_preserve_review();
        """,
    )]
