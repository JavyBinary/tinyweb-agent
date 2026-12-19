"""Демо TODO-сервис на tinyweb.

Запуск из корня проекта:
    python3 examples/todo.py
"""

import html
import sys
from pathlib import Path

# При запуске `python3 examples/todo.py` корень проекта не попадает в sys.path,
# поэтому добавляем его вручную.
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tinyweb import App, Field, Model, Response

DB_PATH = ROOT / "todo.sqlite3"

app = App()


class Task(Model):
    title = Field(str)
    done = Field(bool, default=False)


Model.connect(str(DB_PATH))
Task.create_table()


STYLE = """
  <style>
    body { margin: 0; background: #f4f6fb; color: #202938; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; }
    main { max-width: 760px; margin: 48px auto; padding: 0 24px; }
    h1 { margin: 0 0 6px; }
    .hint { color: #627086; }
    ul { list-style: none; padding: 0; }
    li { display: flex; align-items: center; gap: 12px; margin-bottom: 10px; padding: 16px 18px; background: #fff; border: 1px solid #dce3ee; border-radius: 12px; }
    li.empty { color: #627086; }
    .id { color: #7a8699; font-family: monospace; }
    .title { flex: 1; }
    .title.done { color: #7a8699; text-decoration: line-through; }
    .status { padding: 4px 9px; border-radius: 999px; font-size: 12px; background: #fff0d9; color: #9a5700; }
    .status.done { background: #e4f6eb; color: #157347; }
    a { color: #3b6fd8; }
  </style>
"""


def json_error(message, status):
    return Response.json({"error": message}, status=status)


@app.get("/")
def index(request):
    items = []
    for task in Task.all():
        title = html.escape(task.title)
        if task.done:
            items.append(
                f'<li><span class="id">#{task.id}</span>'
                f'<span class="title done">{title}</span>'
                f'<span class="status done">выполнено</span></li>'
            )
        else:
            items.append(
                f'<li><span class="id">#{task.id}</span>'
                f'<span class="title">{title}</span>'
                f'<span class="status">в работе</span></li>'
            )
    if not items:
        items.append(
            '<li class="empty">Задач пока нет. '
            "Создайте их через POST /api/tasks.</li>"
        )

    page = (
        '<!doctype html><html lang="ru"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        "<title>tinyweb — TODO</title>"
        + STYLE
        + "</head><body><main><h1>Список задач</h1>"
        '<p class="hint">Демо tinyweb: HTML собирается в Python, '
        "данные лежат в SQLite.</p>"
        "<ul>"
        + "".join(items)
        + '</ul><p class="hint">API: <a href="/api/tasks">/api/tasks</a>'
        ' · <a href="/api/tasks?done=true">выполненные</a></p>'
        "</main></body></html>"
    )
    return Response.html(page)


@app.get("/api/tasks")
def list_tasks(request):
    done = request.query.get("done")
    if done is None:
        tasks = Task.all()
    elif done == "true":
        tasks = Task.filter(done=True)
    elif done == "false":
        tasks = Task.filter(done=False)
    else:
        return json_error("done must be true or false", 400)
    return [task.to_dict() for task in tasks]


@app.get("/api/tasks/{id:int}")
def get_task(request, id):
    task = Task.get(id)
    if task is None:
        return json_error("not found", 404)
    return task.to_dict()


@app.post("/api/tasks")
def create_task(request):
    data = request.json
    if not isinstance(data, dict):
        return json_error("JSON object expected", 400)
    if "title" not in data:
        return json_error("title is required", 400)
    title = data["title"]
    if not isinstance(title, str) or not title.strip():
        return json_error("title must be a non-empty string", 400)

    task = Task.create(title=title)
    return Response.json(task.to_dict(), status=201)


@app.put("/api/tasks/{id:int}")
def update_task(request, id):
    task = Task.get(id)
    if task is None:
        return json_error("not found", 404)

    data = request.json
    if not isinstance(data, dict):
        return json_error("JSON object expected", 400)
    if "title" not in data and "done" not in data:
        return json_error("title or done is required", 400)
    if "title" in data:
        title = data["title"]
        if not isinstance(title, str) or not title.strip():
            return json_error("title must be a non-empty string", 400)
    if "done" in data and not isinstance(data["done"], bool):
        return json_error("done must be true or false", 400)

    if "title" in data:
        task.title = data["title"]
    if "done" in data:
        task.done = data["done"]
    task.save()
    return task.to_dict()


@app.delete("/api/tasks/{id:int}")
def delete_task(request, id):
    task = Task.get(id)
    if task is None:
        return json_error("not found", 404)
    task.delete()
    return {"deleted": True}


if __name__ == "__main__":
    print("TODO-сервис: http://127.0.0.1:8000")
    app.run(host="127.0.0.1", port=8000)
