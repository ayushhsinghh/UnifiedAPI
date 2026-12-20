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
    'physics': 'Change one variable. Predict a measurable effect and state what stays fixed.',
    'economics': 'Trace a change through a household or market. State assumptions and who is affected.',
    'history': 'Connect a cause, a decision and a consequence. Distinguish records from interpretation.',
    'digital_myths': 'Investigate a digital claim. Explain the evidence, exceptions and a practical decision.',
}

CHECK_KINDS = ('recall', 'understanding', 'application')
LESSON_FIELDS = ('objective', 'main_idea', 'foundation', 'mechanism', 'example', 'misconception')
_TEXT = {'type': 'STRING'}


def _record(fields):
    return {'type': 'OBJECT', 'properties': fields, 'required': list(fields)}


def learning_schema(base, category):
    schema = deepcopy(base)
    fields = dict.fromkeys(LESSON_FIELDS, _TEXT)
    fields['prediction'] = _record({'question': _TEXT, 'answer': _TEXT, 'explanation': _TEXT})
    fields['connections'] = {
        'type': 'ARRAY', 'items': _record({'topic': _TEXT, 'category': _TEXT, 'reason': _TEXT}),
    }
    if category == 'digital_myths':
        fields['knowledge_checks'] = {'type': 'ARRAY', 'items': _record({
            'question': _TEXT, 'answer': _TEXT, 'explanation': _TEXT,
        })}
        checks = fields['knowledge_checks']
    else:
        checks = schema['properties'][category + '_lesson']['properties']['knowledge_checks']
    schema['properties']['learning'] = _record(fields)
    schema['required'].append('learning')
    checks.update(minItems=3, maxItems=3)
    item = checks['items']
    item['properties'].update({
        'kind': {'type': 'STRING', 'enum': list(CHECK_KINDS)},
        'distractors': {'type': 'ARRAY', 'minItems': 2, 'maxItems': 2, 'items': _TEXT},
    })
    item['required'].extend(['kind', 'distractors'])
    return schema


def learning_prompt(category, categories):
    location = 'learning' if category == 'digital_myths' else category + '_lesson'
    return f"""
SHARED LEARNING STRUCTURE
{PILOT_GUIDANCE[category]}
Create a plain-text learning block grounded in this same article. Keep the title and cover hook
curious and neutral. Do not reveal the prediction answer in the title, hook or objective.
objective: one thing the reader will be able to explain. prediction: pose a familiar situation
and a question before teaching, then give its answer and reasoning for the reveal.
main_idea: a standalone quick fact, 1-2 sentences, including any essential qualification.
foundation: define the minimum background. mechanism: explain why in connected steps.
example: illustrate with a concrete case. misconception: correct one tempting mistake and explain why.
Together these four paragraphs form a self-contained short lesson. Use about 35-70 words each.
Use the existing overview visual to support the central idea. Keep important limits in every depth.
Write 1-3 connections with a short searchable topic, a category ID from {', '.join(categories)}
and a reason to explore it. Include a related subject where relevant.
In {location}.knowledge_checks supply EXACTLY three checks in order: recall, understanding,
application. The application check uses a new scenario. Each must be answerable from the short lesson.
For each give a distinct question, one concise correct answer, two plausible but incorrect distractors
and an explanation that addresses the likely mistake. No letter labels or positional references.
Preserve all category-specific check fields. Include 2-3 concise takeaways (3 for History) in the existing article fields.
"""


def _text(value, limit=1200):
    return isinstance(value, str) and bool(value.strip()) and len(value) <= limit


def learning_error(fact, category, categories):
    block = fact.get('learning')
    if not isinstance(block, dict):
        return 'learning block missing'
    for field in LESSON_FIELDS:
        if not _text(block.get(field), 400 if field in ('objective', 'main_idea') else 1200):
            return f'learning.{field} must be concise nonempty text'
    prediction = block.get('prediction')
    if not isinstance(prediction, dict) or not all(
        _text(prediction.get(key)) for key in ('question', 'answer', 'explanation')
    ):
        return 'learning.prediction requires question, answer and explanation'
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
    checks = lesson.get('knowledge_checks')
    if not isinstance(checks, list) or len(checks) != 3:
        return 'expected exactly three knowledge checks'
    questions = {prediction['question'].strip().casefold()}
    for kind, check in zip(CHECK_KINDS, checks):
        if not isinstance(check, dict) or check.get('kind') != kind:
            return 'expected recall, understanding and application in order'
        if not all(_text(check.get(key)) for key in ('question', 'answer', 'explanation')):
            return f'{kind} requires question, answer and explanation'
        question = check['question'].strip().casefold()
        if question in questions:
            return 'prediction and check questions must be distinct'
        questions.add(question)
        wrong = check.get('distractors')
        if not isinstance(wrong, list) or len(wrong) != 2 or not all(_text(option) for option in wrong):
            return f'{kind} requires two distractors'
        if len({option.strip().casefold() for option in [check['answer'], *wrong]}) != 3:
            return f'{kind} requires three distinct choices'
    return None
