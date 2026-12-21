"""Native ASGI contracts: origins, public map events and operator-only incident events."""
from channels.layers import get_channel_layer
from channels.testing import WebsocketCommunicator
from django.test import SimpleTestCase, override_settings

from floodguard.asgi import application
from core.consumers import IncidentReportConsumer


@override_settings(
    ALLOWED_HOSTS=['testserver'],
    CHANNEL_LAYERS={'default': {'BACKEND': 'channels.layers.InMemoryChannelLayer'}},
)
class NativeRealtimeTests(SimpleTestCase):
    async def test_public_map_receives_update_without_an_external_alert(self):
        socket = WebsocketCommunicator(application, '/ws/flood-map/', headers=[(b'origin', b'http://testserver')])
        connected, _ = await socket.connect()
        self.assertTrue(connected)
        try:
            self.assertEqual((await socket.receive_json_from())['type'], 'connected')
            await get_channel_layer().group_send('flood_map_updates', {'type': 'flood.update', 'event': 'test'})
            self.assertEqual((await socket.receive_json_from())['event'], 'test')
        finally:
            await socket.disconnect()

    async def test_origin_and_anonymous_incident_connections_are_denied(self):
        socket = WebsocketCommunicator(application, '/ws/flood-map/', headers=[(b'origin', b'https://outside.example')])
        connected, _ = await socket.connect()
        self.assertFalse(connected)
        await socket.disconnect()
        socket = WebsocketCommunicator(application, '/ws/incident-reports/', headers=[(b'origin', b'http://testserver')])
        connected, code = await socket.connect()
        self.assertFalse(connected)
        self.assertEqual(code, 4403)
        await socket.disconnect()

    async def test_responder_consumer_receives_authorized_feed(self):
        from unittest.mock import patch

        with patch('core.permissions.is_authority_user', return_value=True):
            socket = WebsocketCommunicator(IncidentReportConsumer.as_asgi(), '/ws/incident-reports/')
            connected, _ = await socket.connect()
        self.assertTrue(connected)
        try:
            self.assertEqual((await socket.receive_json_from())['type'], 'connected')
            await get_channel_layer().group_send('incident_reports', {'type': 'incident.report.created', 'report_id': 21})
            self.assertEqual((await socket.receive_json_from())['report_id'], 21)
        finally:
            await socket.disconnect()
