import json

import pytest

from api_sources import SSW_FIELDS, NOAA_FIELDS, SCIQUALITY_FIELDS, FilterError, Source, compare, parse_filters
from test_api import client  # noqa: F401  (the API fixture, for the endpoint tests)


def ssw(id, start, cls, peak):
    return {'event_id': id, 'event_start': start, 'event_peak': peak, 'event_GOES': cls}


def noaa(id, date, begin, cls, peak=None):
    return {'event_id': id, 'date': date, 'begin': begin, 'peak': peak, 'goes_class': cls}


def sq(id, start, peak, cls, flux):
    return {'event_id': id, 'start': start, 'peak': peak, 'goes_class': cls, 'peak_flux': flux}


@pytest.fixture
def sources(tmp_path):
    data = {
        'ssw': (SSW_FIELDS, [
            ssw('l1', '2003/01/10 10:00:00', 'M1.0', '10:05:00'),
            ssw('l2', '2024/05/14 23:58:00', 'X1.0', '00:03:00'),  # peak runs past midnight
            ssw('l3', '2024/05/20 08:00:00', 'C2.0', '08:04:00'),
        ]),
        'noaa': (NOAA_FIELDS, [
            noaa('n1', '1996-08-01', '1996-08-01 01:00:00', 'B1.0'),
            noaa('n2', '2024-05-14', '2024-05-14 23:58:00', 'X1.0', '2024-05-15 00:03:00'),
            noaa('n3', '2024-05-20', None, 'C1.0'),  # no begin time: counted on its date, no point
        ]),
        'sciquality': (SCIQUALITY_FIELDS, [
            sq('s1', '2024-05-14 23:58:00', '2024-05-15 00:03:00', 'X1.4', 1.43e-4),
        ]),
    }
    built = {}
    for name, (fields, rows) in data.items():
        path = tmp_path / f'{name}.json'
        path.write_text(json.dumps(rows))
        built[name] = Source(name, str(path), fields)
    return built


def run(sources, names, **query):
    return compare(sources, names, parse_filters(**query))


def test_short_range_gives_individual_flares_at_peak_time(sources):
    out = run(sources, ['ssw', 'noaa', 'sciquality'], start_date='2024-05-01', end_date='2024-05-31')
    assert out['mode'] == 'flares'
    assert out['series']['SSW'][0] == {'id': 'l2', 'time': '2024-05-15 00:03:00', 'goes_class': 'X1.0', 'flux': pytest.approx(1e-4)}
    assert out['series']['SciQuality'][0]['flux'] == 1.43e-4  # as published, not rescaled
    assert [p['id'] for p in out['series']['NOAA']] == ['n2']  # n3 has no time to plot
    assert out['totals'] == {'SSW': 2, 'NOAA': 2, 'SciQuality': 1}


def test_31_days_is_still_flares_32_is_counts(sources):
    assert run(sources, ['ssw'], start_date='2024-05-01', end_date='2024-05-31')['mode'] == 'flares'
    out = run(sources, ['ssw'], start_date='2024-05-01', end_date='2024-06-01')
    assert (out['mode'], out['bin']) == ('counts', 'day')


def test_bins_by_range_length(sources):
    assert run(sources, ['noaa'], start_date='2024-01-01', end_date='2024-12-31')['bin'] == 'day'
    assert run(sources, ['noaa'], start_date='2016-01-01', end_date='2024-12-31')['bin'] == 'month'
    assert run(sources, ['noaa'], start_date='1996-01-01', end_date='2024-12-31')['bin'] == 'year'


def test_every_bin_present_with_zeros(sources):
    out = run(sources, ['ssw', 'noaa'], start_date='1996-01-01', end_date='2024-12-31')
    years = [b for b, _ in out['series']['SSW']]
    assert years == [str(y) for y in range(1996, 2025)]
    assert dict(out['series']['SSW'])['1996'] == 0 and dict(out['series']['SSW'])['2024'] == 2
    assert dict(out['series']['NOAA'])['2024'] == 2  # the flare without a begin time still counts
    assert out['totals'] == {name: sum(n for _, n in s) for name, s in out['series'].items()}


def test_no_range_uses_the_span_of_the_selected_sources(sources):
    out = run(sources, ['ssw'])
    assert (out['start'], out['end']) == ('2003-01-10', '2024-05-20')


def test_filters_apply_before_counting(sources):
    out = run(sources, ['ssw', 'noaa'], start_date='1996-01-01', end_date='2024-12-31', goes_class='X')
    assert out['totals'] == {'SSW': 1, 'NOAA': 1}


def test_notes_explain_coverage(sources):
    notes = ' '.join(run(sources, ['ssw', 'sciquality'], start_date='2010-01-01', end_date='2024-12-31')['notes'])
    assert '2003-01-10' in notes


def test_scaling_note_only_where_flux_or_class_matters(sources):
    note = lambda **q: '0.7' in ' '.join(run(sources, ['ssw', 'sciquality'], **q)['notes'])
    assert note(start_date='2010-05-01', end_date='2010-05-31')                     # flux on the y axis
    assert note(start_date='2010-01-01', end_date='2024-12-31', goes_class='M')     # unscaled classes move flares between classes
    assert not note(start_date='2010-01-01', end_date='2024-12-31')                 # plain counts
    assert not note(start_date='2020-05-01', end_date='2020-05-31')                 # after the change


def test_unknown_or_no_source_is_an_error(sources):
    with pytest.raises(FilterError, match='sources'):
        run(sources, [])
    with pytest.raises(FilterError, match='goes'):
        run(sources, ['ssw', 'goes'])


def test_compare_endpoint(client):  # noqa: F811
    r = client.get('/compare', params={'sources': 'ssw,noaa', 'start_date': '2024-05-14', 'end_date': '2024-05-14'})
    assert r.status_code == 200 and r.json()['mode'] == 'flares'
    assert client.get('/compare', params={'sources': ''}).status_code == 400
    r = client.get('/compare', params={'sources': 'ssw', 'goes_class': 'Z'})
    assert r.status_code == 400 and 'goes_class' in r.json()['detail']


def test_flux_from_class_has_no_float_noise():
    from api_sources import class_to_flux
    assert repr(class_to_flux('C5.8')) == '5.8e-06'
    assert repr(class_to_flux('C1.23')) == '1.23e-06'


def test_coverage_start_per_source_so_the_chart_can_leave_a_gap_before_it(sources):
    out = run(sources, ['ssw', 'noaa'], start_date='1996-01-01', end_date='2024-12-31')
    assert out['coverage'] == {'SSW': '2003-01-10', 'NOAA': '1996-08-01'}


def test_start_only_with_no_matches_is_an_empty_result_not_a_crash(sources):
    out = run(sources, ['ssw'], start_date='2030-01-01')
    assert out['totals'] == {'SSW': 0} and out['series'] == {'SSW': []}


def test_coverage_end_per_source_so_lines_stop_at_the_latest_data(sources):
    out = run(sources, ['ssw', 'noaa'], start_date='1996-01-01', end_date='2024-12-31')
    assert out['coverage_end'] == {'SSW': '2024-05-20', 'NOAA': '2024-05-20'}


def test_compare_endpoint_start_only_no_matches(client):  # noqa: F811
    r = client.get('/compare', params={'start_date': '2030-01-01'})
    assert r.status_code == 200


def test_the_old_name_lmsal_still_selects_ssw(sources):
    new = run(sources, ['ssw', 'noaa'], start_date='1996-01-01', end_date='2024-12-31')
    old = run(sources, ['lmsal', 'noaa'], start_date='1996-01-01', end_date='2024-12-31')
    assert old == new and 'SSW' in old['series'] and 'LMSAL' not in old['series']
    assert run(sources, ['lmsal', 'ssw', 'noaa'], start_date='1996-01-01', end_date='2024-12-31') == new   # named twice: counted once


def test_compare_endpoint_accepts_the_old_name(client):
    r = client.get('/compare', params={'sources': 'lmsal,noaa', 'start_date': '2024-05-14', 'end_date': '2024-05-14'})
    assert r.status_code == 200 and set(r.json()['series']) == {'SSW', 'NOAA'}
