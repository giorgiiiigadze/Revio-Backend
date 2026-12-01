from django.db import migrations


FORWARD = """
CREATE FUNCTION revio_check_concept_source_owner() RETURNS trigger AS $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM knowledge_concept c
        JOIN knowledge_topic t ON t.id = c.topic_id
        JOIN knowledge_subject s ON s.id = t.subject_id
        JOIN sources_sourcematerial m ON m.id = NEW.sourcematerial_id
        WHERE c.id = NEW.concept_id AND s.user_id = m.user_id
    ) THEN
        RAISE EXCEPTION 'Concept and source must belong to the same user'
            USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER concept_source_owner_guard
BEFORE INSERT OR UPDATE ON knowledge_concept_source_materials
FOR EACH ROW EXECUTE FUNCTION revio_check_concept_source_owner();

-- Ownership and hierarchy are immutable; this also prevents later updates
-- (including bulk ORM updates) from invalidating existing source links.
CREATE FUNCTION revio_guard_parent_change() RETURNS trigger AS $$
BEGIN
    IF (to_jsonb(NEW) -> TG_ARGV[0]) IS DISTINCT FROM (to_jsonb(OLD) -> TG_ARGV[0]) THEN
        RAISE EXCEPTION 'Learning content ownership and parent cannot be changed'
            USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER source_owner_immutable BEFORE UPDATE ON sources_sourcematerial
FOR EACH ROW EXECUTE FUNCTION revio_guard_parent_change('user_id');
CREATE TRIGGER subject_owner_immutable BEFORE UPDATE ON knowledge_subject
FOR EACH ROW EXECUTE FUNCTION revio_guard_parent_change('user_id');
CREATE TRIGGER topic_parent_immutable BEFORE UPDATE ON knowledge_topic
FOR EACH ROW EXECUTE FUNCTION revio_guard_parent_change('subject_id');
CREATE TRIGGER concept_parent_immutable BEFORE UPDATE ON knowledge_concept
FOR EACH ROW EXECUTE FUNCTION revio_guard_parent_change('topic_id');
"""

REVERSE = """
DROP TRIGGER concept_parent_immutable ON knowledge_concept;
DROP TRIGGER topic_parent_immutable ON knowledge_topic;
DROP TRIGGER subject_owner_immutable ON knowledge_subject;
DROP TRIGGER source_owner_immutable ON sources_sourcematerial;
DROP FUNCTION revio_guard_parent_change();
DROP TRIGGER concept_source_owner_guard ON knowledge_concept_source_materials;
DROP FUNCTION revio_check_concept_source_owner();
"""


class Migration(migrations.Migration):
    dependencies = [("knowledge", "0001_initial")]
    operations = [migrations.RunSQL(FORWARD, REVERSE)]
