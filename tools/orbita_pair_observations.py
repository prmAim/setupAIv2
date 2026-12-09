"""Interpret raw simulator/DB measurements, never a producer's PASS flag.

The operator supplies these records outside the candidate filesystem. Field and
scenario contracts are documented in docs/plans/orbita-evidence-reports.md.
"""
from decimal import Decimal, DecimalException, ROUND_CEILING, ROUND_FLOOR, localcontext
import re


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
    return False
