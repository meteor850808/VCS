"""WebSocket 实时进度推送。"""

import asyncio
import json
import logging
from datetime import datetime, timezone

from fastapi import APIRouter, Query, WebSocket, WebSocketDisconnect, status

from app.config import settings
from app.core.security import verify_api_key
from app.models.api_key import ApiKey

logger = logging.getLogger(__name__)

router = APIRouter()


def _get_redis_pubsub():
    try:
        import redis.asyncio as aioredis
        return aioredis.from_url(settings.redis_url, socket_timeout=3)
    except Exception:
        return None


@router.websocket("/ws/progress")
async def websocket_progress(websocket: WebSocket, api_key: str = Query(...)):
    """
    实时任务进度 WebSocket。

    连接: ws://localhost:8000/api/v1/ws/progress?api_key=YOUR_KEY&job_id=xxx
    """
    await websocket.accept()

    # 鉴权
    try:
        from app.db.session import AsyncSessionLocal
        from sqlalchemy import select
        async with AsyncSessionLocal() as session:
            result = await session.execute(
                select(ApiKey).where(ApiKey.is_active == True)
            )
            valid = False
            for key in result.scalars().all():
                if verify_api_key(api_key, key.key_hash):
                    valid = True
                    break
            if not valid:
                await websocket.send_json({"type": "error", "message": "无效的 API Key"})
                await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
                return
    except Exception as e:
        await websocket.send_json({"type": "error", "message": f"鉴权失败: {e}"})
        await websocket.close(code=status.WS_1011_INTERNAL_ERROR)
        return

    # 接收过滤参数
    try:
        data = await websocket.receive_json()
        job_id = data.get("job_id")
        batch_job_id = data.get("batch_job_id")
    except Exception:
        job_id = None
        batch_job_id = None

    # 连接 Redis Pub/Sub
    r = _get_redis_pubsub()
    if not r:
        await websocket.send_json({
            "type": "warning",
            "message": "Redis 不可用，实时进度已禁用",
            "timestamp": datetime.now(timezone.utc).isoformat(),
        })
        try:
            while True:
                await asyncio.sleep(600)
        except Exception:
            pass
        return

    channels = []
    if job_id:
        channels.append(f"progress:job:{job_id}")
    if batch_job_id:
        channels.append(f"progress:batch:{batch_job_id}")

    if not channels:
        await websocket.send_json({
            "type": "error",
            "message": "请提供 job_id 或 batch_job_id",
        })
        await websocket.close()
        return

    pubsub = r.pubsub()
    try:
        await pubsub.subscribe(*channels)
        await websocket.send_json({
            "type": "connected",
            "channels": channels,
            "message": "已连接进度频道",
            "timestamp": datetime.now(timezone.utc).isoformat(),
        })

        async def heartbeat():
            while True:
                await asyncio.sleep(settings.ws_heartbeat_interval)
                try:
                    await websocket.send_json({"type": "heartbeat"})
                except Exception:
                    break

        heartbeat_task = asyncio.create_task(heartbeat())

        async for message in pubsub.listen():
            if message['type'] == 'message':
                try:
                    payload = json.loads(message['data'])
                    await websocket.send_json(payload)
                except Exception:
                    pass
            if message['type'] == 'subscribe':
                continue

    except WebSocketDisconnect:
        logger.info("WebSocket 客户端断开")
    except Exception as e:
        logger.error(f"WebSocket 错误: {e}")
    finally:
        if heartbeat_task:
            heartbeat_task.cancel()
        await pubsub.unsubscribe(*channels)
        await r.aclose()
