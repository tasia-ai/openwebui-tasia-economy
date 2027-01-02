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


def model_gate(name, handlers):
    path=Path("open_webui",name)
    lines=path.read_text().splitlines(keepends=True)
    nodes=[n for n in ast.parse("".join(lines)).body
           if isinstance(n,ast.AsyncFunctionDef) and n.name in handlers]
    if len(nodes)!=len(handlers):
        raise RuntimeError(f"Check model handlers in {name}")
    for node in reversed(nodes):
        if "user" not in {a.arg for a in node.args.args}:
            raise RuntimeError(node.name)
        lines.insert(node.body[0].lineno-1,
                     "    from tasia_guard import restricted, managed_ids\n"
                     "    if restricted(user):\n        "+handlers[node.name]+"\n")
    text="".join(lines)
    compile(text,name,"exec")
    path.write_text(text)


hidden="raise HTTPException(404, 'Model not found')"
detail="if id not in await managed_ids(user):\n            "+hidden
model_gate("routers/openai.py",{"get_models":"return {'data': []}"})
model_gate("routers/ollama.py",{"get_ollama_tags":"return {'models': []}",
    "get_openai_models":"return {'object':'list','data':[]}", "show_model_info":hidden})
model_gate("routers/models.py",{"get_model_by_id":detail,"authorized_model_history":detail,
    "get_model_profile_image":detail,"get_model_tags":"return []","get_model_owners":"return []",
    "export_models":"return []"})
marker="    result = await Models.search_models(user.id, filter=filter, skip=skip, limit=limit, db=db)"
replace_once("routers/models.py",marker,
             "    from tasia_guard import restricted, managed_ids\n"
             "    if restricted(user):\n        filter['tasia_ids'] = await managed_ids(user)\n"+marker)
marker="            stmt = stmt.filter(Model.base_model_id != None)"
replace_once("models/models.py",marker,marker+
             "\n            if filter and 'tasia_ids' in filter:\n"
             "                stmt = stmt.filter(Model.id.in_(filter['tasia_ids']))")
replace_once("functions.py","    return pipe_models\n",
             "    from tasia_admin import named_models\n    return await named_models(pipe_models)\n")
# The managed Pipe sees the complete prompt after WebUI injects model
# instructions. Avoid starting a second generation for automatic summaries.
marker="        split = await split_messages(messages, metadata, chat_system_prompt)"
replace_once("utils/middleware.py",marker,
             "        if form_data['model'].startswith('tasia_economy.') and model.get('pipe'):\n"
             "            kept, checkpoint = await apply_summary_checkpoint(messages)\n"
             "            return kept, checkpoint, []\n"+marker)
marker="    try:\n        return JSONResponse({'data': models})"
replace_once("main.py",marker,"    from tasia_guard import visible_models\n"
             "    from tasia_admin import named_models\n"
             "    models = await named_models(await visible_models(models, user))\n"+marker)
marker="    return {\n        **({'onboarding': True} if onboarding else {}),"
replace_once("main.py",marker,
             "    from tasia_guard import restricted, managed_ids\n"
             "    if user is not None and restricted(user):\n"
             "        ids = await managed_ids(user)\n"
             "        group_defaults = [m for m in (group_defaults or []) if m in ids]\n"
             "        config = dict(config)\n"
             "        for key in ('ui.default_models','ui.default_pinned_models'):\n"
             "            config[key] = ','.join(m.strip() for m in (config.get(key) or '').split(',') if m.strip() in ids)\n"+marker)
marker = "    if model.get('pipe'):\n"
replace_once("utils/chat.py",marker,
             "    from tasia_media import native_admin_image\n"
             "    image_reply = await native_admin_image(request, user, form_data, metadata)\n"
             "    if image_reply is not None:\n"
             "        return image_reply\n"+marker)
marker = "    if not request.app.state.MODELS:\n        await get_all_models(request, user=user)\n\n    model_id = form_data.get('model', None)"
replace_once("main.py",marker,
             "    from tasia_guard import guard\n"
             "    from tasia_answers import incoming, local_response\n"
             "    tasia_lookup = incoming(form_data)\n"
             "    if not tasia_lookup:\n"
             "        await guard(user, form_data.get('model'))\n"
             "    else:\n"
             "        form_data.pop('background_tasks', None)\n"+marker)
marker = "                routed = model.get('owned_by') == 'router'"
replace_once("main.py",marker,
             "                if tasia_lookup:\n"
             "                    return await local_response(tasia_lookup, request, form_data, user, metadata, model)\n"+marker)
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
