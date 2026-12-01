import json

from ..wagon_request.contracts import InputProblem
from ..wagon_triage.contracts import audience_signature, same_principal
from ..yard_signal_editions.contracts import ShiftConflict, fingerprint, serialize


DDL = """
CREATE TABLE IF NOT EXISTS bay_followup_orders (
    ticket TEXT PRIMARY KEY,
    origin TEXT NOT NULL REFERENCES bay_receipts(ticket),
    subject TEXT NOT NULL, audience TEXT NOT NULL, scope TEXT NOT NULL,
    consist TEXT NOT NULL,
    generation INTEGER NOT NULL, cursor INTEGER NOT NULL, safety_epoch INTEGER NOT NULL,
    state TEXT NOT NULL, revision INTEGER NOT NULL,
    plan TEXT NOT NULL, outcome TEXT,
    created TEXT NOT NULL, updated TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS bay_followup_origin ON bay_followup_orders(origin);
"""


def setup(con):
    con.executescript(DDL)


def order_ticket(scope, subject, origin, consist):
    return fingerprint((scope, subject, origin, consist))[:28]


def load(con, ticket):
    return con.execute('SELECT * FROM bay_followup_orders WHERE ticket=?', (ticket,)).fetchone()


def projection(row):
    order = json.loads(row['plan'])
    order['state'] = row['state']
    order['revision'] = row['revision']
    if row['outcome'] is not None:
        order['settlement'] = json.loads(row['outcome'])
    return order


def entries_of(order):
    return [order['primary'], *order['backups']]


def inbound_tracks(row):
    if row is None:
        return None
    tracks = row.get('attributes', {}).get('track_groups')
    if not isinstance(tracks, list) or not tracks or any(not isinstance(track, str) or not track for track in tracks):
        return None
    return frozenset(tracks)


def plan_entry(item, tracks):
    evidence = item.get('evidence') or {}
    return {'choice': item['id'], 'label': item.get('label'), 'wait_minutes': item.get('value'),
            'source': item.get('source'), 'tracks': sorted(tracks) if tracks else None,
            'proof_expires': evidence.get('proof_expires')}


def build_plan(choices, view, backup_slots):
    # 首选严格按首车时效（回执已按等待分钟升序）；备选槽过滤掉与单上
    # 已有工位共用进站股道的合格项，不为凑备选而推迟首选。
    rows = {row['id']: row for row in view.records if row['kind'] == 'bay'}
    plan = []
    used = set()
    conflicts = 0
    for item in choices:
        tracks = inbound_tracks(rows.get(item['id']))
        if not plan:
            plan.append(plan_entry(item, tracks))
            used |= tracks or set()
            continue
        if len(plan) > backup_slots:
            break
        if tracks is None or tracks & used:
            conflicts += 1
            continue
        plan.append(plan_entry(item, tracks))
        used |= tracks
    return plan, conflicts


def open_order(con, source, origin, consist, backup_slots, view, principal, moment):
    scope = source['terminal']
    ticket = order_ticket(scope, principal.subject, origin, consist)
    existing = load(con, ticket)
    if existing is not None:
        return projection(existing)
    choices = source.get('unload_windows') or []
    if source.get('action') != 'suggest-unload-window' or not choices:
        raise InputProblem('receipt_has_no_followup_choices', 'receipt')
    plan, conflicts = build_plan(choices, view, backup_slots)
    order = {
        'ticket': ticket, 'action': 'follow-up-order', 'label': '待调车编组接续单',
        'origin': origin, 'terminal': scope, 'consist': consist,
        'as_of': moment.isoformat(),
        'generation': view.generation, 'cursor': view.cursor, 'safety_epoch': view.safety_epoch,
        'primary': plan[0], 'backups': plan[1:],
        'requeue_exposed': len(plan) == 1,
        'track_conflicts_skipped': conflicts,
        'backup_policy': 'distinct-inbound-track',
    }
    stamp = moment.isoformat()
    con.execute('INSERT INTO bay_followup_orders VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (ticket, origin, principal.subject, audience_signature(principal.groups), scope, consist,
                 view.generation, view.cursor, view.safety_epoch, 'open', 0, serialize(order), None, stamp, stamp))
    return projection(load(con, ticket))


def require_order(con, ticket, scope, principal):
    row = load(con, ticket)
    if row is None or row['scope'] != scope or not same_principal(row, principal):
        raise InputProblem('unknown_or_invalidated_followup', 'followup')
    return row


def require_open(row, revision, view):
    if row['state'] != 'open':
        raise ShiftConflict('followup_already_settled', head=view.cursor)
    if row['revision'] != revision:
        raise ShiftConflict('stale_followup_revision', head=view.cursor)


def ensure_qualified(entry, order, view, moment):
    choice = entry['choice']
    if choice in view.masked:
        raise ShiftConflict('followup_choice_on_operational_hold', head=view.cursor)
    when = moment.isoformat()
    row = next((record for record in view.records if record['kind'] == 'bay' and record['id'] == choice), None)
    if row is None or not row.get('valid_from', '') <= when < row.get('valid_until', '9999'):
        raise ShiftConflict('followup_choice_invalidated', head=view.cursor)
    close = entry.get('proof_expires')
    if not isinstance(close, str) or not order['as_of'] <= when < close:
        raise InputProblem('followup_outside_proof_window', 'choice')


def settle_guard(con, row, view, stamp, **changes):
    assignments = ', '.join(f'{field}=?' for field in changes)
    updated = con.execute(
        f"UPDATE bay_followup_orders SET {assignments}, revision=revision+1, updated=? "
        "WHERE ticket=? AND state='open' AND revision=?",
        (*changes.values(), stamp, row['ticket'], row['revision']))
    if updated.rowcount != 1:
        raise ShiftConflict('followup_settlement_conflict', head=view.cursor)


def sign(con, ticket, scope, choice, revision, view, principal, moment):
    row = require_order(con, ticket, scope, principal)
    require_open(row, revision, view)
    order = json.loads(row['plan'])
    plan = entries_of(order)
    match = [index for index, entry in enumerate(plan) if entry['choice'] == choice]
    if not match:
        raise InputProblem('not_on_followup_plan', 'choice')
    index = match[0]
    ensure_qualified(plan[index], order, view, moment)
    role = 'primary' if index == 0 else 'backup'
    outcome = {'choice': choice, 'continued_via': role, 'signed_at': moment.isoformat(),
               'subject': principal.subject, 'cursor': view.cursor}
    settle_guard(con, row, view, moment.isoformat(), state='signed', outcome=serialize(outcome))
    return {'ticket': row['ticket'], 'action': 'sign-followup', 'label': '接续单签收',
            'origin': order['origin'], 'consist': order['consist'], 'terminal': scope,
            'state': 'signed', 'revision': row['revision'] + 1, **outcome}


def rebook(con, ticket, scope, choice, revision, view, principal, moment):
    row = require_order(con, ticket, scope, principal)
    require_open(row, revision, view)
    order = json.loads(row['plan'])
    if choice == order['primary']['choice']:
        raise InputProblem('already_followup_primary', 'choice')
    match = [entry for entry in order['backups'] if entry['choice'] == choice]
    if not match:
        raise InputProblem('not_on_followup_plan', 'choice')
    promoted = match[0]
    ensure_qualified(promoted, order, view, moment)
    former = order['primary']
    order['primary'] = promoted
    order['backups'] = [former, *[entry for entry in order['backups'] if entry['choice'] != choice]]
    order['requeue_exposed'] = not order['backups']
    settle_guard(con, row, view, moment.isoformat(), plan=serialize(order))
    return {'ticket': row['ticket'], 'action': 'rebook-followup', 'label': '接续单改签',
            'origin': order['origin'], 'consist': order['consist'], 'terminal': scope,
            'state': 'open', 'revision': row['revision'] + 1,
            'primary': order['primary'], 'backups': order['backups'], 'cursor': view.cursor}


def read(con, ticket, scope, principal, view):
    row = require_order(con, ticket, scope, principal)
    order = projection(row)
    order['live_holds'] = sorted(entry['choice'] for entry in entries_of(order) if entry['choice'] in view.masked)
    return order
