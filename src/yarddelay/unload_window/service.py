from .contracts import Selection, eligible, list_rejections


def selected_item(finding, *, citation=False):
    value = finding.candidate
    row = value.row
    output = {'id': value.identity, 'label': row['label'], 'channels': list(value.channels),
              'value': finding.operational, 'source': finding.source, 'evidence': finding.facts or {},
              'matched_terms': sorted(value.terms)}
    if citation:
        output['quote'] = row.get('text', '')
        output['span'] = row.get('attributes', {}).get('span')
    return output


def choose(findings, request, metadata, runtime):
    rejections = list_rejections(findings)
    approved = eligible(findings)
    ordered, measures = rank(approved, request, metadata, runtime)
    unique = []
    keys = set()
    for item in ordered:
        if item.candidate.identity in keys:
            continue
        keys.add(item.candidate.identity)
        unique.append(item)
        if len(unique) == request.limit:
            break
    evidence = dict(measures, eligible_count=len(approved), unique_selected=len(unique))
    return Selection(tuple(unique), rejections, evidence)


def decision_envelope(selection, request, view, retrieval):
    listed = [selected_item(finding, citation=False) for finding in selection.ordered]
    result = {
        'action': 'suggest-unload-window' if listed else 'defer-to-yard-control',
        'terminal': request.scope,
        'as_of': request.at.isoformat(),
        'generation': view.generation,
        'cursor': view.cursor,
        'safety_epoch': view.safety_epoch,
        'snapshot': view.digest,
        'unload_windows': listed,
        'reasons': selection.reasons,
        'selection': selection.evidence,
        'retrieval': retrieval,
    }
    return result


def rank(bays, request, metadata, runtime):
    ranked = sorted(bays, key=lambda item: (item.operational, -item.candidate.strength, item.candidate.identity))
    recommended = ranked[:request.limit]
    lead = recommended[0] if recommended else None
    summary = {'next_recommended_wait': lead.operational if lead else None,
               'line_source': lead.source if lead else 'dispatcher',
               'confirmed_windows': sum(slot.source == 'stable-appointment' for slot in bays)}
    return recommended, summary


def review_offer(selection, request):
    offers = selection.ordered
    if not offers:
        return {'offered': 0, 'handover_ready': False, 'requires_review': sorted(selection.reasons)}
    inspected = set()
    duplicate_ids = set()
    state = []
    for selected in offers:
        evidence = selected.facts or {}
        bank = selected.candidate.identity
        if bank in inspected:
            duplicate_ids.add(bank)
        inspected.add(bank)
        operational_data = {}
        if 'crane_clearance_margin_cm' in evidence:
            operational_data['train_clearance'] = evidence['crane_clearance_margin_cm']
        if 'unused_track_metres' in evidence:
            operational_data['free_track_metres'] = evidence['unused_track_metres']
        if 'unloading_instruction' in evidence:
            operational_data['yard_instruction'] = evidence['unloading_instruction']
        state.append({'choice':bank, 'availability_basis':selected.source, 'handover':operational_data})
    return {'offered':len(inspected), 'handover_ready':not duplicate_ids and all(item['handover'] for item in state),
            'first_action': state[0]['handover'].get('yard_instruction'), 'offer_notes':state}



def verify_handover(decision):
    audit = decision['handover']
    choices = decision['unload_windows']
    if len(choices) != audit['offered']:
        raise OperationalResultError('receipt_choice_tally_conflict')
    records = audit.get('offer_notes', [])
    if [offer['choice'] for offer in records] != [choice['id'] for choice in choices]:
        raise OperationalResultError('confirmation_order_differs')
    if not choices:
        return {'can_confirm':False, 'policy': 'manual_review'}
    first = records[0]['handover']
    if 'train_clearance' not in first or 'free_track_metres' not in first:
        raise OperationalResultError('missing_train_clearance_or_free_track_metres')
    if not audit['handover_ready']:
        raise OperationalResultError('invalid_yard_instruction_handover')
    return {'can_confirm':True, 'policy':'find-unload', 'receipt_field':'train_clearance',
            'primary':choices[0]['id'], 'yard_instruction':first.get('yard_instruction')}


class OperationalResultError(RuntimeError):
    """A choice and its acceptance evidence must agree before a receipt can be filed."""



def approval_deadline(decision):
    choices = decision['unload_windows']
    offer_limits = {}
    for item in choices:
        evidence = item.get('evidence', {})
        close = evidence.get('proof_expires')
        if not isinstance(close, str) or close <= decision['as_of']:
            raise OperationalResultError('bay_proof_has_no_live_window')
        offer_limits[item['id']] = close
    return {'earliest_recheck_at':min(offer_limits.values(), default=None), 'valid_by_choice':offer_limits}
