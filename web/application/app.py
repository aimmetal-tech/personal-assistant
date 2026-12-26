from fastapi import Depends, FastAPI
from fastapi.responses import JSONResponse

from web.accounts.account import AccountRequests
from web.application.dependencies import prepare_request
from web.application.exceptions import ErrorDTO, register_handlers
from web.application.lifespan import lifespan
from web.auth import dao, portal
from web.chat import routes as chat_routes
from web.chat.events import Events
from web.chat.runtime import ChatRuntime
from web.conversations import routes as conversation_routes
from web.conversations.titles import Titles
from web.documents import routes as documents
from web.inspection import routes as inspection
from web.memory import routes as memory
from web.memory.scheduler import IndexTasks
from web.onboarding import routes as onboarding
from web.reset import reset
from web.settings import routes as settings_routes
from web.subscriptions import routes as subscriptions
from web.subscriptions.scheduler import Digests


def create_app(host=None, *, root=None, origin=None, transport=None):
    production = root is not None
    app = FastAPI(
        title="私人助理",
        responses={
            400: {"model": ErrorDTO},
            401: {"model": ErrorDTO},
            403: {"model": ErrorDTO},
            409: {"model": ErrorDTO},
            "4XX": {"model": ErrorDTO},
        },
        lifespan=lifespan,
        openapi_url=None if production else "/openapi.json",
        redoc_url=None,
        redirect_slashes=False,
    )
    register_handlers(app)
    events = Events()
    chat = ChatRuntime()
    app.state.root = root
    app.state.short_term = None
    app.state.chat = chat
    app.state.events = events
    app.state.titles = Titles(events.publish)
    app.state.indexes = IndexTasks(root, events.publish)
    app.state.digests = Digests(root, chat, events.publish)
    app.state.requests = AccountRequests()

    @app.get("/healthz", response_model=dict[str, bool])
    async def health():
        return {"ok": True}

    @app.get("/readyz", response_model=dict[str, bool])
    async def ready():
        if production:
            await dao.ready()
        return {"ok": True}

    if production:
        portal.install(app, origin, transport=transport)
    else:
        allowed = {host} if host else {"127.0.0.1:3000", "127.0.0.1:5173", "127.0.0.1:8000"}

        @app.middleware("http")
        async def local_only(request, call_next):
            target = request.headers.get("host")
            source = request.headers.get("origin")
            if target not in allowed or (source and source != f"http://{target}"):
                return JSONResponse({"error": "不允许跨站访问"}, status_code=403)
            if (
                request.url.path.startswith("/api/")
                and request.url.path != "/api/auth/me"
                and request.headers.get("x-assistant") != "web"
            ):
                return JSONResponse({"error": "请从本机页面访问"}, status_code=403)
            response = await call_next(request)
            response.headers["Cache-Control"] = "no-store"
            return response

    app.include_router(portal.identity_router)

    for feature in (
        inspection,
        settings_routes,
        onboarding,
        reset,
        memory,
        conversation_routes,
        subscriptions,
        documents,
        chat_routes,
    ):
        app.include_router(
            feature.router, dependencies=[Depends(prepare_request, scope="function")]
        )
    return app
