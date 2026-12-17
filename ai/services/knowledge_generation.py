import logging
import re

from knowledge.models import Concept, Subject, Topic
from ai.exceptions import GenerationError
from ai.services.source_evidence import evidence_text

logger = logging.getLogger(__name__)


def normalized(value):
    return " ".join(value.split()).casefold()


# Common connective words cannot establish educational relevance.
STOP_WORDS = set("a an the and or of in on to for from with by is are was were be been being as at that this it its into through using used use can each such which when what how why does do not only rather than source concept explanation learning knowledge information data process".split())


def terms(text):
    return {word for word in re.findall(r"[^\W_]+", text.casefold())
            if len(word) > 2 and word not in STOP_WORDS}


def grounded(title, explanation, text):
    title_terms = terms(title)
    text_terms = terms(text)
    if title_terms and title_terms <= text_terms:
        return True
    return len(terms(title + ' ' + explanation) & text_terms) >= 2


def candidates_for(user, text):
    # Filter before ranking. Unrelated library entries must not be filler context.
    words = terms(text)
    def rank(row):
        return (-len(words & terms(row['title'])), str(row['id']))
    concepts = list(Concept.objects.filter(topic__subject__user=user)
                    .values('id', 'topic_id', 'title', 'explanation')[:400])
    concepts = sorted([c for c in concepts if grounded(c['title'], c['explanation'], text)], key=rank)[:80]
    topic_ids = {c['topic_id'] for c in concepts}
    topics = list(Topic.objects.filter(subject__user=user)
                  .values('id', 'subject_id', 'title', 'description')[:400])
    topics = sorted([t for t in topics if t['id'] in topic_ids or terms(t['title']) and terms(t['title']) <= words], key=rank)[:40]
    concepts = [c for c in concepts if c['topic_id'] in {t['id'] for t in topics}]
    subject_ids = {t['subject_id'] for t in topics}
    subjects = list(Subject.objects.filter(user=user).values('id', 'title', 'description', 'category')[:200])
    subjects = sorted([s for s in subjects if s['id'] in subject_ids or terms(s['title']) and terms(s['title']) <= words], key=rank)[:20]
    topics = [t for t in topics if t['subject_id'] in {s['id'] for s in subjects}]
    concepts = [c for c in concepts if c['topic_id'] in {t['id'] for t in topics}]
    return {kind: [{k: str(v) if k.endswith('id') else v[:1000] for k, v in row.items()}
                   for row in rows] for kind, rows in
            (('subjects', subjects), ('topics', topics), ('concepts', concepts))}


def validate_grounding(source, generated):
    if source.source_type != 'text':
        return
    for subject in generated.subjects:
        for topic in subject.topics:
            for concept in topic.concepts:
                evidence = evidence_text(source.raw_text, concept.source_evidence)
                reason = None
                if evidence is None:
                    reason = 'missing_or_invalid_passage'
                elif not grounded(concept.title, concept.explanation, evidence):
                    reason = 'insufficient_concept_overlap'
                if reason:
                    # No quotes, source content, titles, or provider payloads in logs.
                    logger.warning('Knowledge grounding rejected: reason=%s', reason)
                    raise GenerationError('AI returned knowledge without valid source evidence. Please retry.', 502)



def persist(user, source, generated, candidates):
    validate_grounding(source, generated)
    allowed = {kind: {r["id"] for r in rows} for kind, rows in candidates.items()}
    counts = {f"{kind}_{verb}": set() for kind in allowed for verb in ("created", "reused")}

    def resolve(model, data, kind, parent):
        queryset = model.objects.filter(**parent)
        if data.existing_id:
            if str(data.existing_id) not in allowed[kind]:
                raise GenerationError("AI suggested an invalid knowledge reference.", 502)
            obj = queryset.filter(pk=data.existing_id).first()
            if obj is None:
                raise GenerationError("AI suggested an invalid knowledge reference.", 502)
            if model is Concept and source.source_type == 'text' and not grounded(
                    obj.title, obj.explanation, evidence_text(source.raw_text, data.source_evidence) or ''):
                raise GenerationError('AI suggested a concept unrelated to its source evidence.', 502)
            created = False
        else:
            obj = None
            for row in queryset:
                if normalized(row.title) == normalized(data.title):
                    if model is not Concept or normalized(row.explanation) == normalized(data.explanation):
                        obj = row
                        break
            created = obj is None
            if created:
                fields = {"title": " ".join(data.title.split()), **parent}
                fields["explanation" if model is Concept else "description"] = (
                    data.explanation if model is Concept else data.description)
                if model is Subject:
                    fields["category"] = data.category
                obj = model.objects.create(**fields)
        key = f"{kind}_{'created' if created else 'reused'}"
        if obj.pk not in counts[f"{kind}_created"]:
            counts[key].add(obj.pk)
        return obj

    for subject in generated.subjects:
        s = resolve(Subject, subject, "subjects", {"user": user})
        for topic in subject.topics:
            t = resolve(Topic, topic, "topics", {"subject": s})
            for concept in topic.concepts:
                c = resolve(Concept, concept, "concepts", {"topic": t})
                c.source_materials.add(source)
    return {key: len(value) for key, value in counts.items()}
