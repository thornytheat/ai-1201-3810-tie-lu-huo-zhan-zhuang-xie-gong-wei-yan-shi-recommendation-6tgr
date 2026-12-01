from .handover import attach_handover, validity_evidence
from .contracts import Finding, clean_time, number, private_groups, relevant_rows, supports
from ..bay_delay_features.contracts import reachable


def admit(candidate, view, request, groups):
    row = candidate.row
    if candidate.identity in view.masked:
        return Finding(candidate, False, 'operational_hold')
    if not reachable(row, request):
        return Finding(candidate, False, 'outside_effective_scope')
    required = private_groups(row)
    if required and required.isdisjoint(groups):
        return Finding(candidate, False, 'restricted_material')
    attributes = row.get('attributes', {})
    reason, value, evidence = check(attributes, request.facts, request.at)
    if reason:
        return Finding(candidate, False, reason)
    return attach_handover(Finding(candidate, True, 'admissible', value, 'catalog', evidence), request)


def evaluate(candidates, view, request, groups):
    return [validity_evidence(enrich(admit(candidate, view, request, groups), view, request, groups), request) for candidate in candidates]


def check(bay, wagon, at):
    clearance = number(bay, 'clearance_cm', minimum=100, maximum=1000)
    length = number(bay, 'track_length_m', minimum=1, maximum=3000)
    if clearance is None or not 0 < wagon.get('height_cm', 0) <= clearance:
        return 'wagon_clearance_unproven', None, None
    if length is None or not 0 < wagon.get('length_m', 0) <= length:
        return 'wagon_does_not_fit_track', None, None
    goods = wagon.get('cargo_type')
    if not goods or not supports(bay, goods, 'cargo_permits'):
        return 'bay_not_licensed_for_load', None, None
    stable = clean_time(bay.get('confirmed_after'), 'confirmed_after')
    if stable is None:
        return 'no_confirmed_appointment', None, None
    wait = max(0, (stable - at).total_seconds() / 60)
    return None, wait, {'confirmed_after': stable.isoformat(), 'clearance_cm': clearance}


def decode_signal(attributes):
    if type(attributes.get('schema')) is not int:
        return None, 'unknown_signal_schema'
    if attributes['schema'] == 2:
        delay = number(attributes, 'p90_minutes', maximum=480)
        return (delay, 'yard-envelope-v2') if delay is not None else (None, 'invalid_delay_envelope')
    if attributes['schema'] == 1:
        delay = number(attributes, 'delay_seconds', maximum=28800)
        return (delay / 60 + 5, 'dispatch-bridge-v1') if delay is not None else (None, 'invalid_delay_seconds')
    return None, 'unknown_signal_schema'


def allow_value(value, facts):
    return value <= facts.get('latest_wait_minutes', 60)


from dataclasses import replace


def applicable_signals(view, request, identity, groups):
    data = []
    ignored = set()
    for signal in relevant_rows(view.records, request, kind='signal', target=identity):
        if not reachable(signal, request) or signal['id'] in view.masked or (private_groups(signal) and private_groups(signal).isdisjoint(groups)):
            continue
        attributes = signal.get('attributes', {})
        seen = clean_time(attributes.get('observed_at'), 'observed_at')
        joined = clean_time(attributes.get('available_at'), 'available_at')
        if seen is None or joined is None or seen > joined:
            ignored.add('invalid_signal_clock')
        elif joined > request.at:
            ignored.add('not_visible_at_request')
        elif (request.at - seen).total_seconds() > 720:
            ignored.add('signal_expired')
        else:
            data.append((seen, joined, signal['id'], attributes))
    return sorted(data, reverse=True, key=lambda entry: entry[:3]), sorted(ignored)


def enrich(finding, view, request, groups):
    if not finding.eligible:
        return finding
    signals, ignored = applicable_signals(view, request, finding.candidate.identity, groups)
    selected = None
    rejected = set(ignored)
    source = 'stable-appointment'
    value = finding.operational
    if signals:
        # A newer incompatible producer revision is not silently hidden by an older observation.
        _, _, identity, attributes = signals[0]
        decoded, origin = decode_signal(attributes)
        if decoded is None:
            rejected.add(origin)
        else:
            selected = identity
            source = origin
            value = decoded
    evidence = dict(finding.facts or {}, signal=selected, degraded=sorted(rejected))
    eligible = allow_value(value, request.facts)
    return replace(finding, eligible=eligible, reason='admissible' if eligible else 'operational_budget_exhausted',
                   operational=value, source=source, facts=evidence)



def duty_review(findings, request):
    count = {}
    for finding in findings:
        if not finding.eligible:
            count[finding.reason] = count.get(finding.reason, 0) + 1
    result = {'observed':len(findings), 'admissible':len(findings)-sum(count.values())}
    if result['admissible']:
        return result
    missing = []
    intake = request.facts
    if 'height_cm' not in intake:
        missing.append('height_cm')
    if 'length_m' not in intake:
        missing.append('length_m')
    if 'cargo_type' not in intake:
        missing.append('cargo_type')
    highest = min(count, key=lambda reason: (-count[reason], reason), default='no_live_candidate')
    result.update(top_blocker=highest, unresolved_fields=missing, operator_action='请补核验车体高长及货物装卸许可类别')
    return result
