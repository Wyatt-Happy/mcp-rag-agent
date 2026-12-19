"""Serve the compiled workspace and the Django API from one HTTPS origin."""
import re

from starlette.exceptions import HTTPException
from starlette.responses import PlainTextResponse
from starlette.staticfiles import StaticFiles

from config.asgi import application as django

static = StaticFiles(directory='/app/static')
# Direct navigation and refresh use the same paths as useWorkspaceRouter.ts.
workspace_route = re.compile(
    r'/(?:startup|chat(?:/[1-9][0-9]*)?|files|graph|groups|notifications|settings|manage(?:/[a-z-]+)?)?/*'
)


async def application(scope, receive, send):
    path = scope['path']
    if path == '/api' or path.startswith('/api/'):
        return await django(scope, receive, send)
    if workspace_route.fullmatch(path):
        scope = {**scope, 'path': '/index.html'}
    try:
        return await static(scope, receive, send)
    except HTTPException as error:
        return await PlainTextResponse('Unavailable', status_code=error.status_code)(scope, receive, send)
