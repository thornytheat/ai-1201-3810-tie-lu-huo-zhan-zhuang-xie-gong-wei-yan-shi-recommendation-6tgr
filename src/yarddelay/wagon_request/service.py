import re
from datetime import datetime, timezone
from dataclasses import replace
from .contracts import InputProblem, Request, checked_facts, instant, key, tokenize


def parse(payload, fields, *, clock=None):
    if not isinstance(payload, dict):
        raise InputProblem('expected_object', 'request')
    allowed = {'text', 'subject', 'terminal', 'at', 'facts', 'limit', 'conversation', 'request_id'}
    if extra := sorted(payload.keys() - allowed):
        raise InputProblem('unknown_request_field', extra[0])
    text = payload.get('text', '')
    if not isinstance(text, str) or len(text) > 1000:
        raise InputProblem('invalid_query_length', 'text')
    scope = key(payload.get('terminal'), 'terminal')
    subject = key(payload.get('subject'), 'subject')
    at = instant(payload['at']) if 'at' in payload else (clock or datetime.now(timezone.utc))
    limit = payload.get('limit', 5)
    if type(limit) is not int or not 1 <= limit <= 30:
        raise InputProblem('limit_out_of_range', 'limit')
    conversation = payload.get('conversation')
    request_id = payload.get('request_id')
    if conversation is not None:
        key(conversation, 'conversation')
    if request_id is not None:
        key(request_id, 'request_id')
    facts = checked_facts(payload.get('facts', {}), fields)
    apply_operational_fact_limits(facts, at)
    return Request(
        text, subject, scope, at, tokenize(text),
        facts,
        limit, conversation, request_id,
    )


def with_context(current, earlier_text):
    inherited = tuple(term for term in tokenize(earlier_text) if not term.excluded)
    return replace(current, terms=(*inherited, *current.terms))


def eligible_terms(request):
    forbidden = {term.value for term in request.terms if term.excluded}
    included = tuple(dict.fromkeys(term.value for term in request.terms if not term.excluded))
    return tuple(part for part in included if part not in forbidden), forbidden


def apply_operational_fact_limits(facts, moment):
    height_cm = facts.get('height_cm')
    if height_cm is not None and not 100 <= height_cm <= 1000:
        raise InputProblem('outside_height_cm_range', 'height_cm')
    length_m = facts.get('length_m')
    if length_m is not None and not 1 <= length_m <= 3000:
        raise InputProblem('outside_length_m_range', 'length_m')
    latest_wait_minutes = facts.get('latest_wait_minutes')
    if latest_wait_minutes is not None and not 0 <= latest_wait_minutes <= 480:
        raise InputProblem('outside_latest_wait_minutes_range', 'latest_wait_minutes')
    kind = facts.get('cargo_type')
    if kind and kind not in ('pallet', 'timber', 'protected-casing', 'steel-coil'):
        raise InputProblem('cargo_permit_category_unknown', 'cargo_type')
    zone = facts.get('track_group')
    if zone and not re.fullmatch(r'[a-z]+-\d+', zone):
        raise InputProblem('track_group_is_section_number', 'track_group')


def classified_intent(request):
    return 'track-specific' if 'track_group' in request.facts else 'yard-wide'
