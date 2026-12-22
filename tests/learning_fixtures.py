def with_learning(fact, category):
    fact['learning'] = {
        'objective': 'Explain the change.',
        'main_idea': 'One central idea.',
        'connections': [{'topic': 'Energy', 'category': 'physics', 'reason': 'A related concept.'}],
    }
    if category == 'digital_myths':
        fact['learning_takeaways'] = ['A practical conclusion.']
    else:
        fact[category + '_lesson'].pop('knowledge_checks', None)
        fact[category + '_lesson'].setdefault('takeaways', ['A practical conclusion.'])
    return fact
