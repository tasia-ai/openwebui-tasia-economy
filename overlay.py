"""Build-time overlay. Abort on missing upstream integration points."""
import ast
from pathlib import Path


def inject(file, functions, allow_pipe=False):
    path = Path("open_webui", file)
    lines = path.read_text().splitlines(keepends=True)
    nodes = [n for n in ast.parse("".join(lines)).body
             if isinstance(n, ast.AsyncFunctionDef) and n.name in functions]
    if len(nodes) != len(functions):
        raise RuntimeError(f"Check Open WebUI handlers in {file}")
    for node in reversed(nodes):
        args = {a.arg for a in node.args.args}
        if "user" not in args or (allow_pipe and "form_data" not in args):
            raise RuntimeError(node.name)
        model = ", form_data.get('model')" if allow_pipe else ""
        lines.insert(node.body[0].lineno - 1,
                     f"    from tasia_guard import guard\n    await guard(user{model})\n")
    text = "".join(lines)
    compile(text, file, "exec")
    path.write_text(text)


inject("main.py", {"chat_completion"}, True)
inject("utils/chat.py", {"dispatch_chat_completion"}, True)
inject("routers/openai.py", {"generate_chat_completion", "responses", "proxy"})
inject("routers/ollama.py", {"generate_completion", "generate_chat_completion",
    "generate_openai_completion", "generate_openai_chat_completion",
    "generate_anthropic_messages", "generate_responses"})


def replace_once(name, before, after):
    path = Path("open_webui",name)
    text = path.read_text()
    if text.count(before)!=1:
        raise RuntimeError(f"Check media hook in {name}")
    text = text.replace(before,after)
    compile(text,name,"exec")
    path.write_text(text)


marker = "    if model.get('pipe'):\n"
replace_once("utils/chat.py",marker,
             "    from tasia_media import native_admin_image\n"
             "    image_reply = await native_admin_image(request, user, form_data, metadata)\n"
             "    if image_reply is not None:\n"
             "        return image_reply\n"+marker)
for handler in ("image_generations","image_edits"):
    marker = f"async def {handler}("
    replace_once("routers/images.py",marker,"from tasia_media import image_outputs\n@image_outputs\n"+marker)
replace_once("functions.py","    pipe = function_module.pipe\n",
             "    from tasia_media import media_pipe\n    pipe = media_pipe(function_module, pipe_id, user, metadata, request)\n")
marker = "                tool_function = getattr(module, function_name)"
replace_once("utils/tools.py",marker,
             marker+"\n                if tool_id == 'comfyui_ace_step_music_gen' and function_name == 'generate_song':\n"
             "                    from tasia_media import song_tool\n"
             "                    tool_function = song_tool(tool_function, user, extra_params.get('__metadata__'))")
marker = "                        function_name, tool_server_data, tool_server_connection, server_id, metadata\n                    )"
replace_once("utils/tools.py",marker,marker+
             "\n                    from tasia_media import proxy_tool\n"
             "                    tool_function = proxy_tool(tool_function, user, request, metadata, server_id,\n"
             "                                               function_name, tool_server_data, tool_server_connection)")
replace_once("utils/middleware.py","            result = await function(**params)\n",
             "            from tasia_media import tool_call as media_call\n"
             "            media_token = media_call.set(str(tool_call.get('call_id') or ''))\n"
             "            try:\n                result = await function(**params)\n"
             "            finally:\n                media_call.reset(media_token)\n")
main = Path("open_webui/main.py")
marker = "app.include_router(functions.router,"
text = main.read_text()
if text.count(marker) != 1:
    raise RuntimeError("Review router ordering")
startup = "    app.state.startup_complete = True"
shutdown = "    await app_connections.close()"
if text.count(startup) != 1 or text.count(shutdown) != 1:
    raise RuntimeError("Review startup hooks")
text = text.replace(startup, "    tasia_job = asyncio.create_task(tasia_admin.maintenance(request))\n"+startup)
text = text.replace(shutdown, "    tasia_job.cancel()\n    await asyncio.gather(tasia_job,return_exceptions=True)\n"+shutdown)
main.write_text(text.replace(marker, "import tasia_admin\napp.include_router(tasia_admin.router)\napp.include_router(tasia_admin.resident)\n" + marker))
