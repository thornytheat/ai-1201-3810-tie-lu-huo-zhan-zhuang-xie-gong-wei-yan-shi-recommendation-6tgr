import json
import os
from pathlib import Path
import subprocess
import sys

from fastapi.testclient import TestClient

from yarddelay.api import create_app


DATA = Path(__file__).resolve().parents[1] / 'sample_data'


def test_docs_discover_named_domain_command(desk):
    with TestClient(create_app(desk.editions.path)) as client:
        assert client.get('/docs').status_code == 200
        schema = client.get('/openapi.json').json()
        assert f'/bay/find-unload' in schema['paths']
        assert client.get('/health').json()['generation'] == 1


def test_http_operator_publishes_and_account_groups_are_not_caller_supplied(desk, opening, payload, monkeypatch):
    monkeypatch.setenv('APP_OPERATOR_TOKEN', 'local-process-check')
    monkeypatch.setenv('APP_OPERATOR_GROUPS', 'bay-desk')
    with TestClient(create_app(desk.editions.path)) as client:
        blocked = client.post('/bay/publications', json=opening)
        assert blocked.status_code == 403
        rejected = client.post('/bay/find-unload', json=payload)
        assert rejected.status_code == 403
        auth = {'Authorization':'Bearer local-process-check'}
        current = client.post('/bay/find-unload', json=payload, headers=auth)
        assert current.status_code == 200, current.text
        assert current.json()['action'] == 'suggest-unload-window'
        assert current.json()['unload_windows'][0]['id'] == 'bay-001'


def test_stale_http_switch_returns_actual_cursor(desk, monkeypatch):
    monkeypatch.setenv('APP_OPERATOR_TOKEN', 'operator-testing')
    with TestClient(create_app(desk.editions.path)) as client:
        mismatch = client.post('/bay/edition-switch', headers={'Authorization':'Bearer operator-testing'},
                               json={'generation':1,'expected_cursor':0})
    assert mismatch.status_code == 409
    assert mismatch.json() == {'reason':'stale_cursor','cursor':1}


def test_cli_demonstrates_normal_change_and_switch_from_real_files(tmp_path):
    user_db = tmp_path / 'active.sqlite'
    run = subprocess.run([sys.executable, '-m', 'yarddelay.cli', '--db', str(user_db), '--data', str(DATA), 'demo'],
                         text=True, capture_output=True, check=True, timeout=10, env=os.environ | {'PYTHONPATH':str(DATA.parent/'src')})
    response = json.loads(run.stdout)
    assert response['normal']['action'] == 'suggest-unload-window'
    assert response['incident']['quarantined'][0]['reason'] == 'missing_label'
    assert response['degraded']['generation'] == 2
    assert response['after_switch']['generation'] == 1
    assert response['after_switch']['cursor'] == 3
    assert not user_db.exists()
    assert response['degraded']['unload_windows'][0]['source'] == 'stable-appointment'


def test_bad_cli_submission_returns_json_and_distinct_exit_status(tmp_path):
    db = tmp_path / 'empty.sqlite'
    args = [sys.executable, '-m', 'yarddelay.cli', '--db', str(db), 'find-unload', '--from', '-']
    finished = subprocess.run(args, input='{"subject":"operator"}', text=True, capture_output=True, timeout=8, env=os.environ | {'PYTHONPATH':str(DATA.parent/'src')})
    assert finished.returncode == 2
    assert json.loads(finished.stderr) == {'reason':'invalid_identifier','field':'terminal'}
    assert finished.stdout == ''


def test_http_followup_open_and_read_require_authenticated_subject(desk, payload, monkeypatch):
    monkeypatch.setenv('APP_OPERATOR_TOKEN', 'followup-check')
    monkeypatch.setenv('APP_OPERATOR_GROUPS', 'bay-desk')
    with TestClient(create_app(desk.editions.path)) as client:
        auth = {'Authorization':'Bearer followup-check'}
        query = {field: value for field, value in payload.items() if field != 'subject'}
        decided = client.post('/bay/find-unload', json=query, headers=auth).json()
        body = {'receipt':decided['receipt'], 'terminal':payload['terminal'], 'consist':'shunt-9'}
        anonymous = client.post('/bay/followups', json=body)
        assert anonymous.status_code == 422
        assert anonymous.json()['reason'] == 'authenticated_handover_required'
        opened = client.post('/bay/followups', json=body, headers=auth)
        assert opened.status_code == 201, opened.text
        order = opened.json()
        assert order['action'] == 'follow-up-order'
        assert order['primary']['choice'] == 'bay-001'
        assert order['requeue_exposed'] is True
        replay = client.post('/bay/followups', json=body, headers=auth)
        assert replay.json()['ticket'] == order['ticket']
        reread = client.get(f"/bay/followups/{order['ticket']}", params={'scope':payload['terminal']}, headers=auth)
        assert reread.status_code == 200
        assert reread.json()['state'] == 'open'
        outsider = client.get(f"/bay/followups/{order['ticket']}", params={'scope':payload['terminal']})
        assert outsider.status_code == 404
