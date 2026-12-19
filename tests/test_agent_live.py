import argparse
import json
import os
import sys


def make_todo_app(App, Response):
    """In-memory TODO-приложение для ручной проверки агента."""
    app = App()
    store = {
        "tasks": [
            {"id": 1, "title": "Купить молоко", "done": False},
            {"id": 2, "title": "Сдать отчёт", "done": False},
            {"id": 3, "title": "Позвонить маме", "done": True},
        ],
        "next_id": 4,
    }

    def find_task(task_id):
        for task in store["tasks"]:
            if task["id"] == task_id:
                return task
        return None

    @app.get("/api/tasks")
    def list_tasks(request):
        """List tasks. Optional query: done=true|false."""
        done = request.query.get("done")
        tasks = store["tasks"]
        if done in ("true", "false"):
            flag = done == "true"
            tasks = [t for t in tasks if t["done"] is flag]
        return tasks

    @app.get("/api/tasks/{id:int}")
    def get_task(request, id):
        """Get one task by id."""
        task = find_task(id)
        if task is None:
            return Response.json({"error": "not found"}, status=404)
        return task

    @app.post("/api/tasks", body_schema={"title": "string, required", "done": "boolean, optional"})
    def create_task(request):
        """Create a new task."""
        data = request.json
        if not isinstance(data, dict) or not data.get("title"):
            return Response.json({"error": "title is required"}, status=400)
        task = {
            "id": store["next_id"],
            "title": data["title"],
            "done": bool(data.get("done", False)),
        }
        store["next_id"] += 1
        store["tasks"].append(task)
        return Response.json(task, status=201)

    @app.put("/api/tasks/{id:int}", body_schema={"title": "string, optional", "done": "boolean, optional"})
    def update_task(request, id):
        """Update a task."""
        task = find_task(id)
        if task is None:
            return Response.json({"error": "not found"}, status=404)
        data = request.json
        if isinstance(data, dict):
            if "title" in data:
                task["title"] = data["title"]
            if "done" in data:
                task["done"] = bool(data["done"])
        return task

    @app.delete("/api/tasks/{id:int}")
    def delete_task(request, id):
        """Delete one task by id."""
        task = find_task(id)
        if task is None:
            return Response.json({"error": "not found"}, status=404)
        store["tasks"].remove(task)
        return {"deleted": id}

    @app.delete("/api/tasks", allow_agent=False)
    def delete_all_tasks(request):
        """Delete ALL tasks."""
        store["tasks"].clear()
        return {"deleted": "all"}

    return app, store


def main():
    tests_dir = os.path.dirname(os.path.abspath(__file__))
    root = os.path.dirname(tests_dir)
    for p in (root, tests_dir):
        if p not in sys.path:
            sys.path.insert(0, p)

    import _http_stub
    _http_stub.ensure_tinyweb_http()
    from tinyweb.http import Request, Response
    from tinyweb.app import App

    parser = argparse.ArgumentParser(
        description="Manual live check of the tinyweb built-in LLM agent."
    )
    parser.add_argument(
        "--url",
        default="http://localhost:11434/api/chat",
        help="full LLM endpoint URL",
    )
    parser.add_argument("--model", default="qwen2.5:7b", help="model name")
    parser.add_argument(
        "--format",
        choices=("ollama", "openai"),
        default="ollama",
        help="LLM API format",
    )
    parser.add_argument("--max-steps", type=int, default=5, help="max route calls")
    parser.add_argument(
        "--prompt",
        default=(
            "Посмотри невыполненные задачи, закрой первую и добавь новую "
            "задачу «Купить хлеб»"
        ),
        help="prompt for the agent",
    )
    parser.add_argument(
        "--serve",
        action="store_true",
        help="start the HTTP server instead of one-shot call",
    )
    parser.add_argument("--port", type=int, default=8000, help="server port")
    args = parser.parse_args()

    app, store = make_todo_app(App, Response)
    app.enable_agent(
        llm_url=args.url,
        model=args.model,
        api_format=args.format,
        max_steps=args.max_steps,
    )

    if args.serve:
        print(
            "Example: curl -s -X POST "
            f"http://127.0.0.1:{args.port}/agent "
            "-H 'Content-Type: application/json' "
            "-d '{\"prompt\": \"...\"}'"
        )
        try:
            app.run(port=args.port)
        except ModuleNotFoundError:
            print(
                "Server is unavailable: tinyweb.server is not present yet "
                "(merge with the server module first)."
            )
            return 1
        return 0

    body = json.dumps({"prompt": args.prompt}).encode("utf-8")
    resp = app.handle(
        Request(
            "POST",
            "/agent",
            {},
            {"Content-Type": "application/json"},
            body,
        )
    )
    print(f"HTTP {resp.status}")
    try:
        parsed = json.loads(resp.body.decode("utf-8"))
        print(json.dumps(parsed, ensure_ascii=False, indent=2))
    except ValueError:
        print(resp.body.decode("utf-8", errors="replace"))
    print("Tasks:")
    print(json.dumps(store["tasks"], ensure_ascii=False, indent=2))
    return 0 if resp.status == 200 else 1


if __name__ == "__main__":
    sys.exit(main())
