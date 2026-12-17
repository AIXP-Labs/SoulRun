"""Host entry metadata is distinct from gate resolution or execution authority."""

NO_INPUT_RECEIPT = ("This input has no delivery receipt. The host must first display the current menu "
                    "and record that delivery.")
NO_INPUT_HINT = "HUMAN_REPLY_BINDING_INVALID: " + NO_INPUT_RECEIPT


def valid_wait(answer: dict) -> bool:
    return (answer.get('status') == 'WAITING_USER' and answer.get('answer_valid') is True
            and answer.get('conditions_satisfied') is False)


def entry_mode(answer: dict) -> str:
    if valid_wait(answer):
        return 'resume_waiting_conditions'
    return {'ANSWERED': 'resume', 'ROUTED': 'resume', 'WAITING_USER': 'resume_invalid_answer',
            'TERMINATED': 'terminal', 'REJECTED_BY_USER': 'terminal',
            'CONFIRM_TIMEOUT': 'terminal'}.get(answer.get('status'), 'resume')


def context(answer: dict, question_id: str) -> dict:
    result = dict(question_id=question_id, status=answer.get('status'))
    for key in ('answer_valid', 'conditions_satisfied', 'answer_disposition', 'answer_hint'):
        if key in answer:
            result[key] = answer[key]
    # Report this turn only. Never forward arbitrary error details or look up a later lifecycle.
    if (result['status'] == 'REJECTED' and answer.get('run_state') == 'WAITING_USER'
            and answer.get('question_id') == question_id and 'answer_hint' not in result):
        errors = answer.get('errors') or []
        if (len(errors) == 1 and errors[0].get('code') == 'HUMAN_REPLY_BINDING_INVALID'
                and errors[0].get('field') == 'gate' and errors[0].get('message') == NO_INPUT_RECEIPT):
            result['answer_hint'] = NO_INPUT_HINT
    gate = answer.get('gate') or {}
    if gate.get('question_id') == question_id and gate.get('public_prompt_ref'):
        result['public_prompt_ref'] = gate['public_prompt_ref']
    return result
