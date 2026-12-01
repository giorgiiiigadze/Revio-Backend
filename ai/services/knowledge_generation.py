import re

from knowledge.models import Concept, Subject, Topic
from ai.exceptions import GenerationError


def normalized(value):
    return " ".join(value.split()).casefold()


def candidates_for(user, text):
    # Bounded DB reads and bounded context. Lexical ranking is deliberately simple.
    words = set(re.findall(r"\w+", text.casefold()))
    def rank(row):
        return (-len(words & set(re.findall(r"\w+", row["title"].casefold()))), row["id"])
    subjects = list(Subject.objects.filter(user=user).values("id", "title", "description")[:200])
    subjects = sorted(subjects, key=rank)[:20]
    topics = list(Topic.objects.filter(subject_id__in=[s["id"] for s in subjects])
                  .values("id", "subject_id", "title", "description")[:400])
    topics = sorted(topics, key=rank)[:40]
    concepts = list(Concept.objects.filter(topic_id__in=[t["id"] for t in topics])
                    .values("id", "topic_id", "title", "explanation")[:400])
    concepts = sorted(concepts, key=rank)[:80]
    return {kind: [{k: str(v) if k.endswith("id") else v[:1000] for k, v in row.items()}
                   for row in rows] for kind, rows in
            (("subjects", subjects), ("topics", topics), ("concepts", concepts))}


def persist(user, source, generated, candidates):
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
