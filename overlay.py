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
main = Path("open_webui/main.py")
marker = "app.include_router(functions.router,"
text = main.read_text()
if text.count(marker) != 1:
    raise RuntimeError("Review router ordering")
startup = "    app.state.startup_complete = True"
shutdown = "    await app_connections.close()"
if text.count(startup) != 1 or text.count(shutdown) != 1:
    raise RuntimeError("Review startup hooks")
text = text.replace(startup, "    tasia_job = asyncio.create_task(tasia_admin.maintenance())\n"+startup)
text = text.replace(shutdown, "    tasia_job.cancel()\n    await asyncio.gather(tasia_job,return_exceptions=True)\n"+shutdown)
main.write_text(text.replace(marker, "import tasia_admin\napp.include_router(tasia_admin.router)\napp.include_router(tasia_admin.resident)\n" + marker))
