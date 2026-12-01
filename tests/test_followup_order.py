from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import replace
from datetime import datetime

import pytest

from yarddelay.unload_window.contracts import Principal
from yarddelay.yard_signal_editions.contracts import ShiftConflict
from yarddelay.wagon_request.contracts import InputProblem


OPEN_AT = datetime.fromisoformat('2030-06-05T14:01:00+00:00')
SIGN_AT = datetime.fromisoformat('2030-06-05T14:05:00+00:00')
AFTER_PROOF = datetime.fromisoformat('2030-06-05T14:12:00+00:00')


def west_bay(identity, confirmed='2030-06-05T14:25:00Z', tracks=('west-1',)):
    return {'id': identity, 'kind': 'bay', 'op': 'put', 'body': {
        'label': f'Pallet crane west receiving bay {identity}',
        'text': 'Pallet transfer with overhead lifting gear for protected wagons',
        'scope': 'silver-junction',
        'attributes': {'track_groups': list(tracks), 'clearance_cm': 460, 'track_length_m': 85,
                       'cargo_permits': ['pallet'], 'confirmed_after': confirmed},
        'terms': ['pallet']}}


def hold(identity, target, cursor):
    return {'publication': identity, 'expected_cursor': cursor, 'changes': [
        {'id': identity, 'kind': 'block', 'op': 'put',
         'body': {'target': target, 'scope': 'silver-junction'}}]}


def fresh(desk, payload, principal, label):
    raw = deepcopy(payload)
    raw['request_id'] = label
    return desk.query(raw, principal)


@pytest.fixture
def west_desk(desk):
    desk.publish({'publication': 'west-bays', 'expected_cursor': 1,
                  'changes': [west_bay('bay-west', '2030-06-05T14:25:00Z', ('west-1',)),
                              west_bay('bay-west-late', '2030-06-05T14:40:00Z', ('west-2',))]})
    return desk


@pytest.fixture
def order(west_desk, payload, principal):
    receipt = fresh(west_desk, payload, principal, 'followup-source')
    opened = west_desk.open_followup(
        {'receipt': receipt['receipt'], 'terminal': payload['terminal'], 'consist': 'shunt-4701'},
        principal, clock=OPEN_AT)
    return receipt, opened


def test_plan_keeps_fastest_primary_and_track_diverse_backups(west_desk, payload, principal):
    west_desk.publish({'publication': 'shared-track-bay', 'expected_cursor': 2,
                       'changes': [west_bay('bay-west-shared', '2030-06-05T14:30:00Z', ('west-1',))]})
    receipt = fresh(west_desk, dict(payload, limit=5), principal, 'diverse-plan')
    opened = west_desk.open_followup(
        {'receipt': receipt['receipt'], 'terminal': payload['terminal'], 'consist': 'shunt-88'},
        principal, clock=OPEN_AT)
    assert opened['action'] == 'follow-up-order'
    assert opened['primary']['choice'] == 'bay-001'
    assert opened['primary']['wait_minutes'] <= opened['backups'][0]['wait_minutes']
    chosen_tracks = [opened['primary']['tracks'], *[entry['tracks'] for entry in opened['backups']]]
    assert len({tuple(tracks) for tracks in chosen_tracks}) == len(chosen_tracks)
    assert [entry['choice'] for entry in opened['backups']] == ['bay-west', 'bay-west-late']
    assert opened['track_conflicts_skipped'] == 1
    assert opened['requeue_exposed'] is False
    assert opened['state'] == 'open' and opened['revision'] == 0


def test_plan_without_diverse_backup_marks_requeue_exposed(desk, payload, principal):
    desk.publish({'publication': 'same-track-bay', 'expected_cursor': 1,
                  'changes': [west_bay('bay-north-shared', '2030-06-05T14:35:00Z', ('north-2',))]})
    receipt = fresh(desk, payload, principal, 'exposed-plan')
    opened = desk.open_followup(
        {'receipt': receipt['receipt'], 'terminal': payload['terminal'], 'consist': 'shunt-9'},
        principal, clock=OPEN_AT)
    assert opened['primary']['choice'] == 'bay-001'
    assert opened['backups'] == []
    assert opened['requeue_exposed'] is True
    assert opened['track_conflicts_skipped'] == 1


def test_open_is_idempotent_per_receipt_and_consist(west_desk, payload, principal, order):
    receipt, opened = order
    again = west_desk.open_followup(
        {'receipt': receipt['receipt'], 'terminal': payload['terminal'], 'consist': 'shunt-4701'},
        principal, clock=OPEN_AT)
    assert again == opened
    other_consist = west_desk.open_followup(
        {'receipt': receipt['receipt'], 'terminal': payload['terminal'], 'consist': 'shunt-4702'},
        principal, clock=OPEN_AT)
    assert other_consist['ticket'] != opened['ticket']


def test_open_requires_a_live_receipt(desk, payload, principal, incident):
    receipt = fresh(desk, payload, principal, 'stale-source')
    desk.publish(incident)
    with pytest.raises(InputProblem, match='unknown_or_invalidated_receipt'):
        desk.open_followup(
            {'receipt': receipt['receipt'], 'terminal': payload['terminal'], 'consist': 'shunt-9'},
            principal, clock=OPEN_AT)


def test_open_validates_fields_and_defer_receipts(tmp_path, desk, payload, principal):
    from yarddelay.desk import Desk
    receipt = fresh(desk, payload, principal, 'field-checks')
    base = {'receipt': receipt['receipt'], 'terminal': payload['terminal'], 'consist': 'shunt-9'}
    with pytest.raises(InputProblem, match='unexpected_followup_field'):
        desk.open_followup(dict(base, note='x'), principal, clock=OPEN_AT)
    with pytest.raises(InputProblem, match='invalid_identifier'):
        desk.open_followup(dict(base, consist=''), principal, clock=OPEN_AT)
    with pytest.raises(InputProblem, match='backups_out_of_range'):
        desk.open_followup(dict(base, backups=9), principal, clock=OPEN_AT)
    with pytest.raises(InputProblem, match='unknown_or_invalidated_receipt'):
        desk.open_followup(dict(base, receipt='no-such-receipt'), principal, clock=OPEN_AT)
    empty = Desk(tmp_path / 'empty.sqlite')
    deferred = fresh(empty, payload, principal, 'defer-source')
    assert deferred['action'] == 'defer-to-yard-control'
    with pytest.raises(InputProblem, match='receipt_has_no_followup_choices'):
        empty.open_followup(
            {'receipt': deferred['receipt'], 'terminal': payload['terminal'], 'consist': 'shunt-9'},
            principal, clock=OPEN_AT)


def test_sign_primary_settles_the_order(west_desk, payload, principal, order):
    _, opened = order
    settled = west_desk.sign_followup(opened['ticket'], payload['terminal'],
                                      {'choice': 'bay-001', 'expected_revision': 0}, principal, clock=SIGN_AT)
    assert settled['action'] == 'sign-followup'
    assert settled['continued_via'] == 'primary'
    assert settled['state'] == 'signed' and settled['revision'] == 1
    with pytest.raises(ShiftConflict, match='followup_already_settled'):
        west_desk.sign_followup(opened['ticket'], payload['terminal'],
                                {'choice': 'bay-west', 'expected_revision': 1}, principal, clock=SIGN_AT)
    stored = west_desk.followup(opened['ticket'], payload['terminal'], principal, clock=SIGN_AT)
    assert stored['settlement']['choice'] == 'bay-001'


def test_disabled_primary_refuses_signing_and_backup_continues_on_same_order(west_desk, payload, principal, order):
    receipt, opened = order
    west_desk.publish(hold('hold-bay-001', 'bay-001', 2))
    with pytest.raises(ShiftConflict, match='followup_choice_on_operational_hold'):
        west_desk.sign_followup(opened['ticket'], payload['terminal'],
                                {'choice': 'bay-001', 'expected_revision': 0}, principal, clock=SIGN_AT)
    continued = west_desk.sign_followup(opened['ticket'], payload['terminal'],
                                        {'choice': 'bay-west', 'expected_revision': 0}, principal, clock=SIGN_AT)
    assert continued['ticket'] == opened['ticket']
    assert continued['origin'] == receipt['receipt']
    assert continued['continued_via'] == 'backup'
    assert continued['state'] == 'signed'
    stored = west_desk.followup(opened['ticket'], payload['terminal'], principal, clock=SIGN_AT)
    assert stored['live_holds'] == ['bay-001']
    assert stored['settlement']['continued_via'] == 'backup'


def test_masked_backup_cannot_be_signed_or_rebooked(west_desk, payload, principal, order):
    _, opened = order
    west_desk.publish(hold('hold-bay-west', 'bay-west', 2))
    with pytest.raises(ShiftConflict, match='followup_choice_on_operational_hold'):
        west_desk.sign_followup(opened['ticket'], payload['terminal'],
                                {'choice': 'bay-west', 'expected_revision': 0}, principal, clock=SIGN_AT)
    with pytest.raises(ShiftConflict, match='followup_choice_on_operational_hold'):
        west_desk.rebook_followup(opened['ticket'], payload['terminal'],
                                  {'choice': 'bay-west', 'expected_revision': 0}, principal, clock=SIGN_AT)
    assert west_desk.followup(opened['ticket'], payload['terminal'], principal, clock=SIGN_AT)['state'] == 'open'


def test_rebook_promotes_backup_and_stale_revision_is_rejected(west_desk, payload, principal, order):
    _, opened = order
    moved = west_desk.rebook_followup(opened['ticket'], payload['terminal'],
                                      {'choice': 'bay-west', 'expected_revision': 0}, principal, clock=SIGN_AT)
    assert moved['action'] == 'rebook-followup'
    assert moved['primary']['choice'] == 'bay-west'
    assert moved['backups'][0]['choice'] == 'bay-001'
    assert moved['state'] == 'open' and moved['revision'] == 1
    with pytest.raises(ShiftConflict, match='stale_followup_revision'):
        west_desk.sign_followup(opened['ticket'], payload['terminal'],
                                {'choice': 'bay-west', 'expected_revision': 0}, principal, clock=SIGN_AT)
    signed = west_desk.sign_followup(opened['ticket'], payload['terminal'],
                                     {'choice': 'bay-west', 'expected_revision': 1}, principal, clock=SIGN_AT)
    assert signed['continued_via'] == 'primary'
    with pytest.raises(ShiftConflict, match='followup_already_settled'):
        west_desk.rebook_followup(opened['ticket'], payload['terminal'],
                                  {'choice': 'bay-001', 'expected_revision': 2}, principal, clock=SIGN_AT)


def test_rebook_rejects_unknown_or_current_primary_choice(west_desk, payload, principal, order):
    _, opened = order
    with pytest.raises(InputProblem, match='already_followup_primary'):
        west_desk.rebook_followup(opened['ticket'], payload['terminal'],
                                  {'choice': 'bay-001', 'expected_revision': 0}, principal, clock=SIGN_AT)
    with pytest.raises(InputProblem, match='not_on_followup_plan'):
        west_desk.rebook_followup(opened['ticket'], payload['terminal'],
                                  {'choice': 'bay-elsewhere', 'expected_revision': 0}, principal, clock=SIGN_AT)
    with pytest.raises(InputProblem, match='not_on_followup_plan'):
        west_desk.sign_followup(opened['ticket'], payload['terminal'],
                                {'choice': 'bay-elsewhere', 'expected_revision': 0}, principal, clock=SIGN_AT)


def test_sign_outside_proof_window_is_rejected(west_desk, payload, principal, order):
    _, opened = order
    with pytest.raises(InputProblem, match='followup_outside_proof_window'):
        west_desk.sign_followup(opened['ticket'], payload['terminal'],
                                {'choice': 'bay-001', 'expected_revision': 0}, principal, clock=AFTER_PROOF)
    assert west_desk.followup(opened['ticket'], payload['terminal'], principal, clock=SIGN_AT)['state'] == 'open'


def test_order_is_bound_to_subject_and_scope(west_desk, payload, principal, order):
    _, opened = order
    outsider = replace(principal, subject='shift-visitor')
    guest = replace(principal, groups=frozenset())
    for person in (outsider, guest):
        with pytest.raises(InputProblem, match='unknown_or_invalidated_followup'):
            west_desk.followup(opened['ticket'], payload['terminal'], person, clock=SIGN_AT)
        with pytest.raises(InputProblem, match='unknown_or_invalidated_followup'):
            west_desk.sign_followup(opened['ticket'], payload['terminal'],
                                    {'choice': 'bay-001', 'expected_revision': 0}, person, clock=SIGN_AT)
    with pytest.raises(InputProblem, match='unknown_or_invalidated_followup'):
        west_desk.followup(opened['ticket'], 'other-realm', principal, clock=SIGN_AT)


def test_concurrent_sign_and_rebook_allow_exactly_one(west_desk, payload, principal, order):
    _, opened = order
    ticket = opened['ticket']
    scope = payload['terminal']

    def attempt(kind):
        try:
            if kind == 'sign':
                return west_desk.sign_followup(ticket, scope, {'choice': 'bay-001', 'expected_revision': 0},
                                               principal, clock=SIGN_AT)
            return west_desk.rebook_followup(ticket, scope, {'choice': 'bay-west', 'expected_revision': 0},
                                             principal, clock=SIGN_AT)
        except ShiftConflict as error:
            return error.code

    with ThreadPoolExecutor(max_workers=4) as pool:
        outcomes = list(pool.map(attempt, ('sign', 'rebook', 'sign', 'rebook')))
    winners = [outcome for outcome in outcomes if isinstance(outcome, dict)]
    losers = [outcome for outcome in outcomes if not isinstance(outcome, dict)]
    assert len(winners) == 1
    assert len(losers) == 3
    assert set(losers) <= {'followup_already_settled', 'stale_followup_revision',
                           'followup_settlement_conflict'}
    assert west_desk.followup(ticket, scope, principal, clock=SIGN_AT)['revision'] == 1
