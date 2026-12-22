"""Shared audience policy and optional category-specific learning structure."""

from copy import deepcopy

LEARNER_INSTRUCTIONS = """
READER AND TOPIC RULES (override requests for exhaustive or advanced detail):
Teach ONE interesting fact or useful new idea to a reader with no subject expertise.
Choose an easy or medium topic. Prefer beginner; use intermediate only when needed.
Set difficulty_level to beginner or intermediate. Never return advanced or expert.
Do not choose a specialist or graduate-level topic. If it needs extensive background,
choose a simpler topic instead. A surprising fact does not need an obscure technical topic.
Start with a familiar situation, then explain what happens and why it matters.
Assume no prior subject knowledge. Explain necessary background in one or two short sentences.
Use common everyday words and short sentences, preferably under 20 words.
Do not add quizzes, prediction prompts, answer reveals or review questions.
Use short paragraphs with one main idea. Explain an unfamiliar term immediately when it first appears.
Keep terminology consistent. Avoid jargon when a common word conveys the same meaning.
Use one concrete example and a few connected steps to explain the main idea.
Avoid specialist research debates, detailed biochemical pathways, calculus and formal proofs.
Optional depth clarifies the SAME idea; it must not become an advanced lesson.
Math, when genuinely needed, stays at basic arithmetic or a simple relation with all symbols explained.
Leave optional equations, derivations and technical sections empty when they add little learning value.
Keep evidence and important limits, but explain them simply. Do not weaken accuracy to simplify wording.
Do not repeat paragraphs or add filler to populate every field. Keep required fields concise and useful.
Aim for a focused 3-6 minute read, not an encyclopedia chapter or exam syllabus.
Before returning, check that a newcomer can explain the central fact in one sentence.
"""


def normalize_learning_level(fact):
    """Reject unsupported difficulty labels; this does not measure prose readability."""
    level = fact.get('difficulty_level')
    if not isinstance(level, str) or level.strip().lower() not in ('beginner', 'intermediate'):
        return False
    fact['difficulty_level'] = level.strip().lower()
    return True


# Add the pilot at request time. Several other categories derive their schemas
# from Physics or share the myth schema.
PILOT_GUIDANCE = {
    'physics': 'Change one variable. Explain a measurable effect and state what stays fixed.',
    'economics': 'Trace a change through a household or market. State assumptions and who is affected.',
    'history': 'Connect a cause, a decision and a consequence. Distinguish records from interpretation.',
    'digital_myths': 'Investigate a digital claim. Explain the evidence, exceptions and a practical decision.',
}

LESSON_FIELDS = ('objective', 'main_idea')
_TEXT = {'type': 'STRING'}


def _record(fields):
    return {'type': 'OBJECT', 'properties': fields, 'required': list(fields)}


def learning_schema(base, category):
    schema = deepcopy(base)
    fields = dict.fromkeys(LESSON_FIELDS, _TEXT)
    fields['connections'] = {
        'type': 'ARRAY', 'items': _record({'topic': _TEXT, 'category': _TEXT, 'reason': _TEXT}),
    }
    schema['properties']['learning'] = _record(fields)
    schema['required'].append('learning')
    return schema


def learning_prompt(category, categories):
    return f"""
SHARED LEARNING STRUCTURE
{PILOT_GUIDANCE[category]}
Write one full article. Set learning.objective to a concise statement of what the reader will learn.
Set learning.main_idea to the central explanation in one or two sentences with essential qualifications.
Write 1-3 connections with a short searchable topic, a category ID from {', '.join(categories)}
and a reason to explore it. Include a related subject where relevant.
Include 2-3 concise takeaways (3 for History) in the existing article fields.
"""


def _text(value, limit=1200):
    return isinstance(value, str) and bool(value.strip()) and len(value) <= limit


def learning_error(fact, category, categories):
    block = fact.get('learning')
    if not isinstance(block, dict):
        return 'learning block missing'
    for field in LESSON_FIELDS:
        if not _text(block.get(field), 400):
            return f'learning.{field} must be concise nonempty text'
    links = block.get('connections')
    if not isinstance(links, list) or not 1 <= len(links) <= 3:
        return 'learning.connections requires 1-3 topics'
    for link in links:
        if (not isinstance(link, dict) or link.get('category') not in categories
                or not _text(link.get('topic'), 100) or not _text(link.get('reason'), 400)):
            return 'invalid learning connection topic, category or reason'

    lesson = block if category == 'digital_myths' else fact.get(category + '_lesson')
    if not isinstance(lesson, dict):
        return 'missing category lesson'
    takeaways = fact.get('learning_takeaways') if category == 'digital_myths' else lesson.get('takeaways')
    if not isinstance(takeaways, list) or not takeaways or not all(_text(item) for item in takeaways):
        return 'expected concise nonempty takeaways'
    return None
