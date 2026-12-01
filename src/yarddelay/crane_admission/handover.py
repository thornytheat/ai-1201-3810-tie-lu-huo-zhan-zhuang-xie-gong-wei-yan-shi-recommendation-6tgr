from dataclasses import replace
from .contracts import clean_time


def handover_facts(finding, request):
    catalog = finding.candidate.row['attributes']

    required = request.facts['height_cm']
    space = catalog['clearance_cm'] - required
    remaining_track = catalog['track_length_m'] - request.facts['length_m']
    budget = request.facts.get('latest_wait_minutes', 60)
    follow_on = 'signal-fit-check' if space < 20 or remaining_track < 10 else 'request-marshalling-lane'
    return dict(finding.facts, crane_clearance_margin_cm=space, unused_track_metres=remaining_track,
                confirmed_wait_budget_minutes=budget, unloading_instruction=follow_on)



def attach_handover(finding, request):
    if not finding.eligible:
        return finding
    facts = handover_facts(finding, request)
    return replace(finding, facts=facts)


def explain_limits(findings):
    descriptions = []
    for inspected in findings:
        if not inspected.eligible:
            descriptions.append(inspected.reason)
    return tuple(sorted(set(descriptions)))


from datetime import timedelta


def proof_end(row, request):
    anchor = request.at
    expires = anchor + timedelta(minutes=12)
    event = 'desk-recheck-period'
    that = row.get('attributes', {})
    stops = [('valid_until', row.get('valid_until'), 'published-effective-window')]
    stops.append(('dispatcher_shift_ends', that.get('dispatcher_shift_ends'), 'yard-dispatch-rollover'))
    for field, raw, explanation in stops:
        if raw is None:
            continue
        time = clean_time(raw, field)
        if time is None:
            return None, 'invalid_proof_expiry'
        if time < expires:
            expires, event = time, explanation
    if expires <= anchor:
        return None, event
    return expires, event


def validity_evidence(finding, request):
    if not finding.eligible:
        return finding
    closes, explanation = proof_end(finding.candidate.row, request)
    if closes is None:
        return replace(finding, eligible=False, reason=explanation, facts=None)
    payload = dict(finding.facts or {}, proof_expires=closes.isoformat(), proof_boundary=explanation)
    return replace(finding, facts=payload)
