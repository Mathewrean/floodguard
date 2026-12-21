import json
from channels.generic.websocket import AsyncWebsocketConsumer
from channels.db import database_sync_to_async

class AlertConsumer(AsyncWebsocketConsumer):
    async def connect(self):
        self.room_group_name = 'alert_updates'
        await self.channel_layer.group_add(self.room_group_name, self.channel_name)
        await self.accept()
        await self.send(text_data=json.dumps({
            'type': 'connected',
            'message': 'Alert WebSocket connected'
        }))

    async def disconnect(self, close_code):
        await self.channel_layer.group_discard(self.room_group_name, self.channel_name)

    async def receive(self, text_data):
        pass

    async def alert_message(self, event):
        await self.send(text_data=json.dumps(event))


class IncidentReportConsumer(AsyncWebsocketConsumer):
    room_group_name = None

    async def connect(self):
        from core.permissions import is_authority_user

        if not await database_sync_to_async(is_authority_user)(self.scope.get('user')):
            await self.close(code=4403)
            return
        self.room_group_name = 'incident_reports'
        await self.channel_layer.group_add(self.room_group_name, self.channel_name)
        await self.accept()
        await self.send(text_data=json.dumps({
            'type': 'connected',
            'message': 'Incident report WebSocket connected'
        }))

    async def disconnect(self, close_code):
        if self.room_group_name:
            await self.channel_layer.group_discard(self.room_group_name, self.channel_name)

    async def receive(self, text_data):
        pass

    async def incident_report_created(self, event):
        await self.send(text_data=json.dumps(event))


class FloodMapConsumer(AsyncWebsocketConsumer):
    async def connect(self):
        self.room_group_name = 'flood_map_updates'
        await self.channel_layer.group_add(self.room_group_name, self.channel_name)
        await self.accept()
        await self.send(text_data=json.dumps({
            'type': 'connected',
            'message': 'Flood map WebSocket connected'
        }))

    async def disconnect(self, close_code):
        await self.channel_layer.group_discard(self.room_group_name, self.channel_name)

    async def receive(self, text_data):
        pass

    async def flood_update(self, event):
        await self.send(text_data=json.dumps(event))
