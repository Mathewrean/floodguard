from core.data_sources.aggregator import build_risk_feature_vector, fetch_all_sources, get_source_status
from core.data_sources.openweather import OpenWeatherSource


class StubSource:
    def __init__(self, name, payload, configured=True):
        self.name = name
        self.payload = payload
        self.configured = configured

    def is_configured(self):
        return self.configured

    def safe_fetch(self, lat, lon):
        return {
            'source': self.name,
            'available': self.configured,
            **self.payload,
        }


def test_fetch_all_sources_merges_parallel_results(monkeypatch):
    monkeypatch.setattr(
        'core.data_sources.aggregator.ALL_SOURCES',
        [
            StubSource('open_meteo', {'river_discharge_today': 12}),
            StubSource('openweather', {'rainfall_1h_mm': 5}),
        ],
    )

    data = fetch_all_sources(-1.29, 36.82)

    assert data['open_meteo']['river_discharge_today'] == 12
    assert data['openweather']['rainfall_1h_mm'] == 5


def test_build_risk_feature_vector_contains_merged_fields(monkeypatch):
    monkeypatch.setattr(
        'core.data_sources.aggregator.fetch_all_sources',
        lambda lat, lon: {
            'open_meteo': {
                'source': 'open_meteo',
                'available': True,
                'river_discharge_today': 10,
                'river_discharge_24h': 11,
                'river_discharge_7d_max': 20,
            },
            'openweather': {
                'source': 'openweather',
                'available': True,
                'rainfall_1h_mm': 4,
                'humidity_pct': 80,
                'pressure_hpa': 1008,
                'wind_speed_ms': 3,
            },
            'nasa_gpm': {
                'source': 'nasa_gpm',
                'available': False,
                'nasa_precip_mmhr': 0,
            },
        },
    )

    features = build_risk_feature_vector(-1.29, 36.82, 'Nairobi')

    assert features['river_discharge'] == 10
    assert features['rainfall_1h_mm'] == 4
    assert features['humidity'] == 80
    assert features['sources_available'] == 2
    assert features['data_confidence'] == 'medium'
    assert features['zone_name'] == 'Nairobi'


def test_get_source_status_reports_configuration(monkeypatch):
    monkeypatch.setattr(
        'core.data_sources.aggregator.ALL_SOURCES',
        [
            StubSource('open_meteo', {}, configured=True),
            StubSource('tomorrow_io', {}, configured=False),
        ],
    )

    statuses = get_source_status()

    assert statuses == [
        {'name': 'open_meteo', 'configured': True, 'status': 'ok'},
        {'name': 'tomorrow_io', 'configured': False, 'status': 'no_key'},
    ]


def test_data_sources_read_keys_from_django_settings(monkeypatch, settings):
    monkeypatch.delenv('OPENWEATHER_API_KEY', raising=False)
    settings.OPENWEATHER_API_KEY = 'settings-loaded-key'

    assert OpenWeatherSource().is_configured() is True


def _stub_open_meteo(monkeypatch, *, omit_hour=False):
    from datetime import UTC, datetime, timedelta
    from core.data_sources import forecast, open_meteo

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 20, 23, 30, tzinfo=UTC).astimezone(tz)

    class Response:
        def __init__(self, data):
            self.data = data

        def raise_for_status(self):
            pass

        def json(self):
            return self.data

    midnight = datetime(2026, 12, 20)
    hours = [(midnight + timedelta(hours=i)).isoformat(timespec='minutes') for i in range(72)]
    dates = [(midnight.date() + timedelta(days=i)).isoformat() for i in range(-1, 7)]
    calls = []
    weather_values = list(range(72))
    if omit_hour:
        weather_values[31] = None

    def get(url, *, params, timeout):
        calls.append((url, params))
        if url == forecast.FLOOD_URL:
            return Response({'daily': {'time': dates, 'river_discharge': [999, *range(7)]}})
        assert url == forecast.WEATHER_URL
        return Response({'hourly': {'time': hours, 'precipitation': weather_values, 'rain': list(range(72))}})

    monkeypatch.setattr(open_meteo, 'datetime', Clock)
    monkeypatch.setattr(forecast.requests, 'get', get)
    return open_meteo.OpenMeteoSource(), calls


def test_open_meteo_selects_future_values_by_utc_timestamp(monkeypatch):
    source, calls = _stub_open_meteo(monkeypatch)
    result = source.fetch(-1.29, 36.82)

    assert result['river_discharge_today'] == 0
    assert result['river_discharge_24h'] == 1
    assert result['river_discharge_48h'] == 2
    assert result['river_discharge_7d_max'] == 6
    assert result['precipitation_forecast_24h'] == list(range(24, 48))
    assert result['rain_forecast_24h'] == list(range(24, 48))
    assert result['weather_forecast_first_hour_utc'] == '2026-12-21T00:00:00+00:00'
    assert calls[0][1]['daily'] == 'river_discharge' and 'hourly' not in calls[0][1]
    assert calls[1][1]['hourly'] == 'precipitation,rain' and 'daily' not in calls[1][1]
    assert all(params['timezone'] == 'GMT' for _, params in calls)


def test_open_meteo_marks_missing_hour_unavailable_not_zero(monkeypatch):
    source, _ = _stub_open_meteo(monkeypatch, omit_hour=True)
    result = source.safe_fetch(-1.29, 36.82)

    assert not result['available']
    assert 'Incomplete Open-Meteo forecast' in result['error']
    assert 'precipitation_forecast_24h' not in result
