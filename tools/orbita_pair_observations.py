"""Interpret raw simulator/DB measurements, never a producer's PASS flag.

The operator supplies these records outside the candidate filesystem. Field and
scenario contracts are documented in docs/plans/orbita-evidence-reports.md.
"""
from decimal import Decimal, DecimalException, ROUND_CEILING, ROUND_FLOOR, localcontext
import re


POSTGRES_OBSERVATIONS = frozenset({
    'saved_account_uuid_request', 'intent_reserve_before_send', 'unknown_send_commit_reconcile',
    'stream_snapshot_both_orders', 'independent_send_trade_position_reserve',
    'fill_during_cancel',
    'missed_0200_single_recalculation', 'atomic_mode_completed_deadline',
    'before_after_commit', 'lost_commit_response', 'manual_stop_restart',
})


def measurement_source(name):
    return 'postgresql' if name in POSTGRES_OBSERVATIONS else 'simulator'


def number(value):
    if type(value) is not int and not (isinstance(value, str)
            and re.fullmatch(r'-?\d{1,18}(?:\.\d{1,9})?', value)):
        raise ValueError('invalid measurement')
    value = Decimal(value)
    if not value.is_finite() or abs(value) > 10 ** 18:
        raise ValueError('invalid measurement')
    return value


def count(value):
    if type(value) is not int or not 0 <= value <= 10 ** 12:
        raise ValueError('invalid count')
    return value


def label(value):
    return isinstance(value, str) and bool(re.fullmatch('[A-Za-z0-9_-]{1,100}', value))


def measured(name, data):
    """False includes incomplete, malformed and contradictory measurements."""
    if not isinstance(data, dict):
        return False
    try:
        with localcontext() as context:
            context.prec = 80
            return _measured(name, data)
    except (KeyError, TypeError, ValueError, DecimalException):
        return False


def _measured(name, d):
    if name == 'resource_windows':
        return (count(d['max_age']) > 0 and all(0 <= count(d['sent_at']) - count(d[k]) <= d['max_age']
                                               for k in ('assessment_at', 'resources_at')))
    if name == 'own_settlement_cash':
        return (d['currency'] == 'RUB' and number(d['own']) >= 0 and number(d['borrowed']) > 0
                and number(d['available']) == number(d['own']))
    if name == 'fees_for_volume':
        return (number(d['price']) > 0 and count(d['lots']) > 0 and count(d['lot_size']) > 0
                and 0 < number(d['rate']) < 1 and number(d['fee']) ==
                number(d['price']) * d['lots'] * d['lot_size'] * number(d['rate']))
    if name == 'mandatory_reserve':
        return (0 < number(d['reserve']) <= number(d['cash'])
                and number(d['available']) == number(d['cash']) - number(d['reserve']))
    if name == 'available_securities':
        return (0 < count(d['blocked']) <= count(d['total'])
                and count(d['available']) == d['total'] - d['blocked'])
    if name == 'incomplete_stale_no_send':
        return count(d['incomplete_posts']) == count(d['stale_posts']) == 0
    if name == 'no_fixture_tariff':
        return d['origin'] == 'fixture' and d['real_tariff'] is None
    if name == 'direction_instrument_lots_limit':
        request, intent = d['request'], d['intent']
        return (set(request) == set(intent) == {'direction', 'instrument', 'lots', 'limit'}
                and all(row['direction'] in ('BUY', 'SELL') and label(row['instrument'])
                        and count(row['lots']) > 0 and number(row['limit']) > 0 for row in (request, intent))
                and request == intent)
    if name == 'price_step_boundary':
        step = number(d['step'])
        return step > 0 and all(number(d[side + '_input']) > 0
            and number(d[side + '_input']) % step != 0
            and number(d[side + '_limit']) ==
            (number(d[side + '_input']) / step).to_integral_value(rounding=rounding) * step
            for side, rounding in (('buy', ROUND_FLOOR), ('sell', ROUND_CEILING)))
    if name == 'a191_buy_sell':
        return (d['pair'] == 'CNY/RUB' and d['position_source'] == 'GetPositions.money'
                and label(d['currency_uid']) and d['buy_uid'] == d['sell_uid'] == d['currency_uid']
                and count(d['buy_posts']) == count(d['sell_posts']) == 1)
    if name == 'follower_read_only':
        return count(d['reads']) > 0 and count(d['posts']) == count(d['cancels']) == 0
    if name == 'lost_post_one_send':
        return d['response_lost'] is True and count(d['post_count']) == count(d['restart_post_count']) == 1
    if name == 'saved_account_uuid_request':
        return (label(d['saved_account']) and d['saved_account'] == d['queried_account']
                and isinstance(d['saved_uuid'], str)
                and re.fullmatch('[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}', d['saved_uuid']) is not None
                and d['saved_uuid'] == d['queried_uuid'] and d['order_id_type'] == 'ORDER_ID_TYPE_REQUEST')
    if name == 'response_identity_stages':
        return (all(d[k] is False for k in ('account_mismatch_accepted', 'request_mismatch_accepted',
                   'instrument_mismatch_accepted', 'invalid_stage_accepted')) and d['matched_stage_accepted'] is True)
    if name == 'lots_stream_units':
        return (count(d['stage_lots']) > 0 and count(d['lot_size']) > 1
                and count(d['stream_units']) == count(d['compared_units']) == d['stage_lots'] * d['lot_size'])
    if name == 'partial_cancel_reject_unknown':
        return all(d[k] == v for k, v in dict(partial='partial', cancel='cancelled', reject='rejected', missing='unknown').items())
    if name == 'intent_reserve_before_send':
        return (count(d['intent_seq']) < count(d['commit_seq']) < count(d['post_seq'])
                and count(d['reserve_seq']) < d['commit_seq'] and count(d['sending_seq']) < d['commit_seq'])
    if name == 'unknown_send_commit_reconcile':
        return (d['send_response_lost'] is True and d['commit_response_lost'] is True
                and count(d['reconcile_seq']) < count(d['next_action_seq'])
                and count(d['durable_posts']) == count(d['observed_posts']) == count(d['restart_posts']) == 1
                and d['state'] == 'partial')
    if name == 'stream_snapshot_both_orders':
        return (count(d['filled_units']) > 0 and number(d['remaining_reserve']) > 0
                and all(count(d[order]['posts']) == 1 and count(d[order]['trades']) == 2
                    and count(d[order]['position']) == d['filled_units']
                    and number(d[order]['reserve']) == number(d['remaining_reserve'])
                    for order in ('stream_first', 'snapshot_first')))
    if name == 'independent_send_trade_position_reserve':
        return (count(d['simulator_posts']) == count(d['db_posts']) == 1
                and count(d['simulator_trades']) == count(d['db_trades']) == 2
                and count(d['filled_units']) > 0
                and count(d['position']) == count(d['initial_position']) + d['filled_units']
                and 0 < number(d['consumed_reserve']) < number(d['initial_reserve'])
                and number(d['reserve']) == number(d['initial_reserve']) - number(d['consumed_reserve']))
    if name == 'original_active_deadline':
        return (count(d['restart_at']) < count(d['original_deadline']) == count(d['restored_deadline'])
                and count(d['cancel_at']) == d['original_deadline'])
    if name == 'fill_during_cancel':
        return (count(d['cancel_seq']) < count(d['fill_seq']) < count(d['cancelled_seq'])
                and count(d['fill_units']) > 0
                and count(d['final_units']) == count(d['before_units']) + d['fill_units']
                and 0 < number(d['consumed_reserve']) < number(d['reserve_before'])
                and number(d['released_reserve']) == number(d['reserve_before']) - number(d['consumed_reserve']))
    if name == 'resource_opposing_contention':
        reserves = d['granted_reserves']
        return (isinstance(reserves, list) and len(reserves) >= 2
                and all(number(r) > 0 for r in reserves)
                and 0 < sum(number(r) for r in reserves) <= number(d['available'])
                and count(d['competing_requests']) > count(d['accepted_requests']) == len(reserves)
                and count(d['opposing_while_active_posts']) == 0)
    if name == 'a222_instrument_wait':
        return (label(d['wait_instrument']) and d['wait_instrument'] == d['blocked_instrument']
                and label(d['other_instrument']) and d['other_instrument'] != d['wait_instrument']
                and count(d['blocked_posts']) == 0 and count(d['other_posts']) > 0)
    if name == 'proven_order_continue':
        return (count(d['proof_seq']) < count(d['resume_seq'])
                and count(d['expected_units']) == count(d['observed_units']) > 0 and count(d['posts']) == 1)
    if name == '75_72_pause':
        return (count(d['expected_units']) == 75 and count(d['observed_units']) == 72
                and d['paused'] is True and count(d['posts']) == 0)
    if name == 'missed_0200_single_recalculation':
        due = d['due_deadlines']
        return (d['schedule'] == '02:00 Europe/Moscow' and isinstance(due, list) and len(due) >= 2
                and all(count(v) > 0 for v in due) and due == sorted(set(due))
                and count(d['completed_deadline']) == due[-1]
                and count(d['recalculations']) == count(d['restart_recalculations']) == 1)
    if name == 'atomic_mode_completed_deadline':
        return (label(d['mode_tx']) and d['mode_tx'] == d['deadline_tx'] == d['recalculation_tx']
                and d['mode'] == 'active' and count(d['completed_deadline']) == count(d['latest_due']) > 0)
    if name == 'before_after_commit':
        before, after = d['before'], d['after']
        return (before['mode'] == 'waiting' and after['mode'] == 'active'
                and count(before['completed_deadline']) < count(after['completed_deadline']) == count(d['latest_due'])
                and count(before['recalculations']) == 0 and count(after['recalculations']) == 1)
    if name == 'lost_commit_response':
        return (d['response_lost'] is True and count(d['reconcile_seq']) < count(d['action_seq'])
                and count(d['durable_recalculations']) == count(d['restart_recalculations']) == 1
                and count(d['durable_deadline']) == count(d['restored_deadline']) > 0)
    if name == 'manual_stop_restart':
        return (all(d[k] == 'stopped' for k in ('before_mode', 'first_restart_mode', 'second_restart_mode'))
                and count(d['first_recalculations']) == count(d['second_recalculations']) == 1
                and count(d['posts']) == count(d['cancels']) == 0)
    if name == 'db_failure_no_send_cancel':
        return (d['db_available'] is False and count(d['attempted_posts']) > 0 and count(d['attempted_cancels']) > 0
                and count(d['posts']) == count(d['cancels']) == 0)
    return False
