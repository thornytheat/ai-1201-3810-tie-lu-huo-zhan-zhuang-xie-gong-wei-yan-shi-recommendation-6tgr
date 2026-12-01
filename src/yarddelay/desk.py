import json
from datetime import datetime, timezone
from pathlib import Path
from .settings import REQUEST_FIELDS
from .wagon_request.contracts import InputProblem, key
from .wagon_request.service import classified_intent, parse
from .yard_signal_editions.service import Editions
from .bay_delay_features.service import recall_channel_receipt, retrieve
from .crane_admission.service import duty_review, evaluate
from .unload_window.contracts import Principal
from .unload_window.service import approval_deadline, choose, decision_envelope, review_offer, verify_handover
from .wagon_triage import service as journal
from .followup_order import service as followup


def setup_catalog(con):
    journal.setup(con)
    followup.setup(con)


class Desk:
    def __init__(self, db):
        self.editions = Editions(db, setup_catalog)

    def publish(self, payload):
        if not isinstance(payload, dict):
            raise InputProblem('expected_object', 'publication')
        if set(payload) - {'publication', 'expected_cursor', 'changes'}:
            raise InputProblem('unexpected_publication_field', 'publication')
        return self.editions.publish(payload)

    def status(self):
        with self.editions.connection() as con:
            return self.editions.status(con)

    def history(self):
        with self.editions.connection() as con:
            return self.editions.history(con)

    def rollback(self, generation, cursor):
        return self.editions.rollback(generation, cursor)

    def query(self, payload, principal):
        request = parse(payload, REQUEST_FIELDS)
        if request.subject != principal.subject:
            raise InputProblem('subject_mismatch', 'subject')
        if 'at' in payload and not principal.operator:
            raise InputProblem('clock_override_requires_operator', 'at')
        with self.editions.connection(write=True) as con:
            view = self.editions.view(con, request.at, request.scope)
            identity, prior = journal.check_replay(con, request, principal, view, payload)
            if prior is not None:
                return prior

            candidates, metadata = retrieve(request=request, view=view, groups=principal.groups)

            metadata['intent'] = classified_intent(request)
            metadata['source_tally'] = recall_channel_receipt(candidates, view)
            findings = evaluate(candidates, view, request, principal.groups)
            metadata['intake_review'] = duty_review(findings, request)
            chosen = choose(findings, request, metadata, {})
            decision = decision_envelope(chosen, request, view, metadata)
            decision['handover'] = review_offer(chosen, request)
            decision['handover_check'] = verify_handover(decision)
            decision['decision_window'] = approval_deadline(decision)

            return journal.file_receipt(con, decision, request, principal, view, payload, identity)

    def receipt(self, ticket, scope, principal, *, clock=None):
        key(scope, 'terminal')
        key(ticket, 'receipt')
        with self.editions.connection() as con:
            moment = clock or datetime.now(timezone.utc)
            view = self.editions.view(con, moment, scope)
            saved = journal.open_receipt(con, ticket, principal, view)
            if saved is None or saved['terminal'] != scope or journal.potential_expiry(saved, moment):
                raise InputProblem('unknown_or_invalidated_receipt', 'receipt')
            return saved

    def activity(self, scope, principal):
        key(scope, 'terminal')
        with self.editions.connection() as con:
            view = self.editions.view(con, datetime.now(timezone.utc), scope)
            return journal.summarize(con, principal, scope, view)

    def seed(self, data_dir):
        source = Path(data_dir) / 'bay-opening.json'
        with source.open(encoding='utf-8') as stream:
            return self.publish(json.load(stream))

    def handover(self, ticket, scope, payload, principal, *, clock=None):
        key(scope, 'terminal')
        key(ticket, 'receipt')
        if not principal.operator and principal.subject == 'public':
            raise InputProblem('authenticated_handover_required', 'subject')
        if not isinstance(payload, dict) or set(payload) != {'choice'}:
            raise InputProblem('expected_handover_choice', 'choice')
        moment = clock or datetime.now(timezone.utc)
        with self.editions.connection(write=True) as con:
            view = self.editions.view(con, moment, scope)
            return journal.register_handover(con, ticket, payload['choice'], scope, view, principal, moment)

    def open_followup(self, payload, principal, *, clock=None):
        if not isinstance(payload, dict):
            raise InputProblem('expected_object', 'followup')
        extra = sorted(set(payload) - {'receipt', 'terminal', 'consist', 'backups'})
        if extra:
            raise InputProblem('unexpected_followup_field', extra[0])
        scope = key(payload.get('terminal'), 'terminal')
        origin = key(payload.get('receipt'), 'receipt')
        consist = key(payload.get('consist'), 'consist')
        backups = payload.get('backups', 2)
        if type(backups) is not int or not 0 <= backups <= 5:
            raise InputProblem('backups_out_of_range', 'backups')
        if not principal.operator and principal.subject == 'public':
            raise InputProblem('authenticated_handover_required', 'subject')
        moment = clock or datetime.now(timezone.utc)
        with self.editions.connection(write=True) as con:
            view = self.editions.view(con, moment, scope)
            source = journal.open_receipt(con, origin, principal, view)
            if source is None or source['terminal'] != scope or journal.potential_expiry(source, moment):
                raise InputProblem('unknown_or_invalidated_receipt', 'receipt')
            return followup.open_order(con, source, origin, consist, backups, view, principal, moment)

    def followup(self, ticket, scope, principal, *, clock=None):
        key(scope, 'terminal')
        key(ticket, 'followup')
        with self.editions.connection() as con:
            view = self.editions.view(con, clock or datetime.now(timezone.utc), scope)
            return followup.read(con, ticket, scope, principal, view)

    @staticmethod
    def _settlement(payload):
        if not isinstance(payload, dict) or set(payload) != {'choice', 'expected_revision'}:
            raise InputProblem('expected_followup_settlement', 'choice')
        revision = payload['expected_revision']
        if type(revision) is not int or revision < 0:
            raise InputProblem('nonnegative_revision_required', 'expected_revision')
        return key(payload['choice'], 'choice'), revision

    def sign_followup(self, ticket, scope, payload, principal, *, clock=None):
        key(scope, 'terminal')
        key(ticket, 'followup')
        choice, revision = self._settlement(payload)
        moment = clock or datetime.now(timezone.utc)
        with self.editions.connection(write=True) as con:
            view = self.editions.view(con, moment, scope)
            return followup.sign(con, ticket, scope, choice, revision, view, principal, moment)

    def rebook_followup(self, ticket, scope, payload, principal, *, clock=None):
        key(scope, 'terminal')
        key(ticket, 'followup')
        choice, revision = self._settlement(payload)
        moment = clock or datetime.now(timezone.utc)
        with self.editions.connection(write=True) as con:
            view = self.editions.view(con, moment, scope)
            return followup.rebook(con, ticket, scope, choice, revision, view, principal, moment)



def demonstration(data_dir, db):
    root = Path(data_dir)
    desk = Desk(db)
    def file(name):
        return json.loads((root / name).read_text(encoding='utf-8'))
    published = desk.seed(root)
    request = file('first-bay-request.json')
    identity = Principal(request['subject'], frozenset(('bay-desk',)), True)
    baseline = desk.query(request, identity)
    incident = desk.publish(file('bay-change-notice.json'))
    later = desk.query(request, identity)
    outcome = desk.rollback(published['generation'], incident['cursor'])
    restored = desk.query(request, identity)
    return {'opening': published, 'normal': baseline, 'incident': incident,'degraded': later,
            'switch': outcome, 'after_switch': restored}
