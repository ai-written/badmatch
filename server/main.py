# 部署链路测试：验证 改码 → tag → CI → 宿主机自动 pull/up（可删）
import os, logging
from contextlib import asynccontextmanager
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import select
from app.api.auth import router as auth_router
from app.api.tournaments import router as tournament_router
from app.api.matches import router as match_router
from app.api.rankings import router as ranking_router
from app.api.referee import router as referee_router
from app.api.engine_api import router as engine_router
from app.api.settlement import router as settlement_router
from app.api.notifications import router as notification_router
from app.api.poster import router as poster_router
from app.core.config import get_settings
from app.core.database import engine, Base, async_session_factory
from app.core.security import decode_access_token
from app.core.startup_migration import run_startup_migrations
from app.core.websocket import manager
from app.core.ws_ticket import consume_ticket
from app.core.access_log import AccessLogMiddleware
from app.core.etag import ETagMiddleware
from app.core.audit import cleanup_expired_audit_logs, cleanup_expired_password_reset_tokens
from app.models import user, tournament, round, audit, password_reset  # noqa: F401
from app.models.user import User

logger = logging.getLogger(__name__)
settings = get_settings()


@asynccontextmanager
async def lifespan(app: FastAPI):
    # SECRET_KEY 不安全时拒绝启动（防 JWT 伪造）。
    # 判定不看 DEBUG：DEBUG 默认就是 True，用「not DEBUG」当开关属于 fail-open ——
    # 任何漏设 DEBUG=false 的部署（裸 uvicorn、自建 compose、环境变量拼写错误）
    # 都会带着公开的默认密钥正常启动，任何人都能离线伪造出任意用户（含超管）的 token。
    # 本地开发如确需默认密钥，显式设置 ALLOW_INSECURE_SECRET_KEY=true。
    insecure = settings.secret_key_is_default() or len(settings.SECRET_KEY.encode()) < 32
    if insecure and not settings.ALLOW_INSECURE_SECRET_KEY:
        raise RuntimeError(
            "SECRET_KEY 不安全（使用了默认值，或长度不足 32 字节），拒绝启动！\n"
            "请设置强随机密钥：openssl rand -hex 32\n"
            "本地开发若坚持使用默认密钥，请显式设置 ALLOW_INSECURE_SECRET_KEY=true。"
        )

    # FRONTEND_URL 指向本机时拒绝启动：它被用来拼「密码重置」邮件里的链接，
    # 而这个链接里带的是能改密码的凭证。若部署后仍是默认的 localhost:5173，
    # 邮件里的链接必然打不开（用户会以为链接失效），而且一份可改密的凭证
    # 被指向了非站点主机。宁可启动失败，也不要上线后才发现。
    # 与 SECRET_KEY 同一思路：不看 DEBUG（DEBUG 默认就是 True，拿它当开关属于
    # fail-open），而是用「生产部署的显式标志」判定，本地开发不受影响。
    prod_like = not settings.ALLOW_INSECURE_SECRET_KEY and not settings.DEBUG
    frontend = (settings.FRONTEND_URL or "").strip()
    if prod_like and (
        not frontend or "localhost" in frontend or "127.0.0.1" in frontend
    ):
        raise RuntimeError(
            f"FRONTEND_URL 未正确配置（当前为 {frontend!r}），拒绝启动！\n"
            "它用于拼接密码重置邮件里的链接，必须是用户实际访问的站点地址，"
            "例如 https://badminton.example.com。\n"
            "请在 .env 中设置 FRONTEND_URL；本地开发请设置 DEBUG=true。"
        )

    async with engine.begin() as conn:
        await run_startup_migrations(conn)
        await conn.run_sync(Base.metadata.create_all)
        # 启动时清理过期审计记录
        await cleanup_expired_audit_logs(conn)
        # 以及已过期/已用的密码重置令牌（不清理会无界增长）
        await cleanup_expired_password_reset_tokens(conn)
    yield


app = FastAPI(title=settings.APP_NAME, lifespan=lifespan)

# API 响应 ETag 中间件（最内层：GET 响应生成 ETag，命中 If-None-Match 时返回 304）
app.add_middleware(ETagMiddleware)
# 访问日志中间件（记录所有 HTTP 请求）
app.add_middleware(AccessLogMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth_router)
app.include_router(tournament_router)
app.include_router(match_router)
app.include_router(ranking_router)
app.include_router(referee_router)
app.include_router(engine_router)
app.include_router(settlement_router)
app.include_router(notification_router)
app.include_router(poster_router)

# Static files for avatars
static_dir = os.path.join(os.path.dirname(__file__), "static")
os.makedirs(os.path.join(static_dir, "uploads"), exist_ok=True)
app.mount("/static", StaticFiles(directory=static_dir), name="static")


@app.get("/api/health")
async def health():
    return {"status": "ok"}


@app.websocket("/ws/tournaments/{tournament_id}")
async def websocket_endpoint(websocket: WebSocket, tournament_id: int):
    """WebSocket 握手鉴权。

    优先用一次性票据（?ticket=xxx，由 POST /api/auth/ws-ticket 换取）。
    票据只是连接凭证，不能换 JWT，且一次性 + 60 秒过期，因此即使被 nginx
    access log 记录也无利用价值。

    过渡期仍兼容旧的 ?token=<JWT>：直接部署后端时，用户浏览器里已打开的
    页面还在用旧方式重连，若不兼容会表现为"实时更新忽然失效"。
    待所有前端都刷新过后即可删除这一段。
    """
    user_id = consume_ticket(websocket.query_params.get("ticket"))

    if user_id is not None:
        # 票据只断言「签发那一刻的身份」，这里补一次存活校验：
        # 否则签发后 60 秒内账号被删/被禁用（或票据被 revoke 遗漏）仍能建连。
        # 一次轻量 SELECT，只在握手时执行一次。
        async with async_session_factory() as session:
            alive = await session.execute(
                select(User.id).where(User.id == user_id, User.is_active == True)
            )
            if alive.scalar_one_or_none() is None:
                user_id = None

    if user_id is None:
        # ---- 兼容分支：旧的 ?token= 方式（过渡期保留）----
        token = websocket.query_params.get("token")
        payload = decode_access_token(token) if token else None
        if payload and payload.get("sub") is not None:
            try:
                uid = int(payload["sub"])
            except (TypeError, ValueError):
                uid = None
            if uid is not None:
                # 手动短会话：校验完立即释放数据库连接，
                # 避免每个长连接占用连接池导致池耗尽
                async with async_session_factory() as session:
                    result = await session.execute(select(User).where(User.id == uid))
                    u = result.scalar_one_or_none()
                    # 同时校验 token 版本号（旧 token 按 0 处理），登出/作废/被禁用后不可订阅
                    if u is not None and u.is_active and payload.get("tv", 0) == u.token_version:
                        user_id = u.id

    await websocket.accept()
    if user_id is None:
        await websocket.close(code=4401, reason="未授权")
        return
    await manager.connect(tournament_id, websocket, user_id)
    try:
        while True:
            # 客户端每 30s 发一次应用层 ping 用于保活。
            # 必须回 pong：否则这条连接对反向代理而言是「只读不写」，
            # nginx 的 proxy_read_timeout 到点就会把空闲连接掐断，
            # 表现为前端反复重连。这里回包形成双向流量，连接才能长稳。
            text = await websocket.receive_text()
            if text == "ping":
                await websocket.send_json({"type": "pong"})
    except WebSocketDisconnect:
        manager.disconnect(tournament_id, websocket)
