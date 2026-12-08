import pytest
import responses

from personio_py import Personio, PersonioApiError
from tests.mock_data import json_dict_absence_alan, json_dict_employees

AUTH_URL = 'https://api.personio.de/v1/auth'
EMPLOYEES_URL = 'https://api.personio.de/v1/company/employees'
TIME_OFFS_URL = 'https://api.personio.de/v1/company/time-offs'
AUTH_JSON = {'success': True, 'data': {'token': 'dummy_token'}}
ROTATED_TOKEN = {'Authorization': 'Bearer rotated_dummy_token'}
RATE_LIMIT_JSON = {'success': False, 'error': {'code': 429, 'message': 'Too Many Requests'}}


@pytest.fixture
def sleeps(monkeypatch):
    """record the delays instead of actually waiting"""
    delays = []
    monkeypatch.setattr('personio_py.client.time.sleep', delays.append)
    return delays


def mock_personio(**kwargs) -> Personio:
    responses.add(responses.POST, AUTH_URL, json=AUTH_JSON, status=200)
    return Personio(client_id='test', client_secret='test', **kwargs)


def add_rate_limit(method: str, url: str, times: int = 1, headers: dict = None):
    for _ in range(times):
        responses.add(method, url, json=RATE_LIMIT_JSON, status=429, adding_headers=headers or {})


@responses.activate
def test_retry_429_then_success(sleeps):
    personio = mock_personio()
    add_rate_limit(responses.GET, EMPLOYEES_URL)
    responses.add(
        responses.GET, EMPLOYEES_URL, json=json_dict_employees, status=200,
        adding_headers=ROTATED_TOKEN)
    employees = personio.get_employees()
    assert len(employees) == len(json_dict_employees['data'])
    assert sleeps == [1]
    assert personio.headers['Authorization'] == 'Bearer rotated_dummy_token'


@responses.activate
def test_retry_429_on_paginated_absences(sleeps):
    personio = mock_personio()
    add_rate_limit(responses.GET, TIME_OFFS_URL, times=2)
    responses.add(
        responses.GET, TIME_OFFS_URL, json=json_dict_absence_alan, status=200,
        adding_headers=ROTATED_TOKEN)
    absences = personio.get_absences(2116365)
    assert len(absences) == len(json_dict_absence_alan['data'])
    assert sleeps == [1, 2]


@responses.activate
def test_retry_429_exhausted_raises_api_error(sleeps):
    personio = mock_personio()
    add_rate_limit(responses.GET, EMPLOYEES_URL, times=4)
    with pytest.raises(PersonioApiError) as e:
        personio.get_employees()
    assert e.value.status_code == 429
    assert sleeps == [1, 2, 4]
    assert len([c for c in responses.calls if c.request.url == EMPLOYEES_URL]) == 4


@responses.activate
def test_retry_after_header_takes_precedence(sleeps):
    personio = mock_personio()
    add_rate_limit(responses.GET, EMPLOYEES_URL, headers={'Retry-After': '5'})
    add_rate_limit(responses.GET, EMPLOYEES_URL, headers={'Retry-After': '300'})
    http_date = 'Wed, 21 Oct 2026 07:28:00 GMT'
    add_rate_limit(responses.GET, EMPLOYEES_URL, headers={'Retry-After': http_date})
    responses.add(
        responses.GET, EMPLOYEES_URL, json=json_dict_employees, status=200,
        adding_headers=ROTATED_TOKEN)
    personio.get_employees()
    # seconds are used, capped at RETRY_AFTER_MAX; a date falls back to the exponential backoff
    assert sleeps == [5, Personio.RETRY_AFTER_MAX, 4]


@responses.activate
def test_retry_429_on_authentication(sleeps):
    add_rate_limit(responses.POST, AUTH_URL)
    responses.add(responses.POST, AUTH_URL, json=AUTH_JSON, status=200)
    personio = Personio(client_id='test', client_secret='test')
    personio.authenticate()
    assert personio.authenticated is True
    assert sleeps == [1]


@responses.activate
def test_retry_429_on_post(sleeps):
    personio = mock_personio()
    add_rate_limit(responses.POST, TIME_OFFS_URL)
    responses.add(
        responses.POST, TIME_OFFS_URL, json={'success': True}, status=200,
        adding_headers=ROTATED_TOKEN)
    response = personio.request_json('company/time-offs', method='POST', data={})
    assert response['success'] is True
    assert sleeps == [1]


@responses.activate
def test_retry_disabled(sleeps):
    personio = mock_personio(max_retries=0)
    add_rate_limit(responses.GET, EMPLOYEES_URL)
    with pytest.raises(PersonioApiError) as e:
        personio.get_employees()
    assert e.value.status_code == 429
    assert sleeps == []


@responses.activate
def test_custom_retry_backoff(sleeps):
    personio = mock_personio(max_retries=2, retry_backoff=0.5)
    add_rate_limit(responses.GET, EMPLOYEES_URL, times=3)
    with pytest.raises(PersonioApiError):
        personio.get_employees()
    assert sleeps == [0.5, 1.0]


@responses.activate
def test_error_without_auth_header_is_not_masked(sleeps):
    # error responses without a rotated token must surface the actual HTTP error
    personio = mock_personio()
    responses.add(
        responses.GET, f'{EMPLOYEES_URL}/42', status=404,
        json={'success': False, 'error': {'code': 0, 'message': 'Employee not found'}})
    with pytest.raises(PersonioApiError) as e:
        personio.get_employee(42)
    assert e.value.status_code == 404
    assert sleeps == []
