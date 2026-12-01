from copy import deepcopy


def test_explicit_cutover_uses_new_schema_only_at_join_clock(desk, payload, principal, opening):
    from yarddelay.wagon_request.contracts import instant
    feed = deepcopy(next(change for change in opening['changes'] if change['id']=='bay-future'))
    cut = '2030-06-05T14:01:00Z'
    feed['body']['attributes']['available_at'] = cut
    desk.publish({'publication':'retime-modern-observation','expected_cursor':1,'changes':[feed]})
    early = desk.query(payload, principal)['unload_windows'][0]
    active = desk.query(dict(payload,at=cut,request_id='feature-bridge-active'),principal)['unload_windows'][0]
    assert early['source'] == 'dispatch-bridge-v1'
    assert early['evidence']['signal'] == 'bay-legacy'
    assert active['source'] != early['source']
    assert active['source'] != 'stable-appointment'
    assert active['evidence']['signal'] == feed['id']
    assert 'not_visible_at_request' not in active['evidence']['degraded']
    assert instant(active['evidence']['proof_expires']) > instant(cut)
