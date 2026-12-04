import json
import logging
from typing import List, Dict, Any
from fastapi import WebSocket

logger = logging.getLogger("routex.ws")


class ConnectionManager:
    def __init__(self):
        self.active_connections: List[WebSocket] = []

    async def connect(self, websocket: WebSocket):
        await websocket.accept()
        self.active_connections.append(websocket)
        logger.info(f"WebSocket client connected. Total clients: {len(self.active_connections)}")
        try:
            await websocket.send_text(json.dumps({
                "event": "CONNECTED",
                "data": {
                    "status": "ONLINE",
                    "active_clients": len(self.active_connections),
                }
            }))
        except Exception as e:
            logger.warning(f"Error sending initial WebSocket state: {e}")
            self.disconnect(websocket)

    def disconnect(self, websocket: WebSocket):
        if websocket in self.active_connections:
            self.active_connections.remove(websocket)
            logger.info(f"WebSocket client disconnected. Total clients: {len(self.active_connections)}")

    async def broadcast(self, event_type: str, data: Dict[str, Any]):
        message = json.dumps({
            "event": event_type,
            "data": data
        })
        disconnected = []
        for connection in self.active_connections:
            try:
                await connection.send_text(message)
            except Exception as e:
                logger.warning(f"Error sending message to websocket: {e}")
                disconnected.append(connection)
        
        for conn in disconnected:
            self.disconnect(conn)


ws_manager = ConnectionManager()
