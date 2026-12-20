from copy import deepcopy


def with_learning(fact, category):
    block = fact['learning'] = {
        'objective': 'Explain the change.',
        'main_idea': 'One central idea.',
        'foundation': 'A starting point.',
        'mechanism': 'How the change happens.',
        'example': 'A familiar example.',
        'misconception': 'A correction.',
        'prediction': {'question': 'What will change?', 'answer': 'The result.', 'explanation': 'The cause.'},
        'connections': [{'topic': 'Energy', 'category': 'physics', 'reason': 'A related concept.'}],
    }
    lesson = block if category == 'digital_myths' else fact[category + '_lesson']
    if category == 'digital_myths':
        fact['learning_takeaways'] = ['A practical conclusion.']
    else:
        lesson.setdefault('takeaways', ['A practical conclusion.'])
    checks = lesson.setdefault('knowledge_checks', [])
    template = checks[0] if checks else {}
    checks[:] = [
        dict(deepcopy(template), id=f'check{i}', kind=kind, question=f'Question {i}?',
             answer='Correct', explanation='Reason', distractors=['Alternative one', 'Alternative two'])
        for i, kind in enumerate(('recall', 'understanding', 'application'))
    ]
    return fact
