from starlette.responses import JSONResponse

from web.memory.scheduler import index_status


async def status(request):
    directory = request.state.directory
    return JSONResponse(index_status(directory))
