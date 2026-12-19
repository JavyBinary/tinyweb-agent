#!/usr/bin/env bash
# Живое демо TODO-сервиса. Сервер должен быть запущен в другом терминале:
#   python3 examples/todo.py
set -euo pipefail

BASE_URL="${BASE_URL:-http://127.0.0.1:8000}"
PYTHON_BIN="${PYTHON_BIN:-python3}"

# Достаём id из JSON, чтобы демо работало и после предыдущих запусков.
# После JSON curl добавляет строку HTTP <код>, поэтому читаем только первый объект.
task_id() {
    "$PYTHON_BIN" -c 'import json, sys; data, _ = json.JSONDecoder().raw_decode(sys.stdin.read()); print(data["id"])'
}

echo "== 1. Создаём три задачи =="
first="$(curl -sS -w '\nHTTP %{http_code}\n' -X POST "$BASE_URL/api/tasks" \
    -H "Content-Type: application/json" \
    -d '{"title": "Купить молоко"}')"
printf '%s\n' "$first"
first_id="$(printf '%s' "$first" | task_id)"

second="$(curl -sS -w '\nHTTP %{http_code}\n' -X POST "$BASE_URL/api/tasks" \
    -H "Content-Type: application/json" \
    -d '{"title": "Позвонить маме"}')"
printf '%s\n' "$second"
second_id="$(printf '%s' "$second" | task_id)"

third="$(curl -sS -w '\nHTTP %{http_code}\n' -X POST "$BASE_URL/api/tasks" \
    -H "Content-Type: application/json" \
    -d '{"title": "Прочитать README"}')"
printf '%s\n' "$third"
third_id="$(printf '%s' "$third" | task_id)"

echo
echo "== 2. GET /api/tasks — список всех задач =="
curl -sS -w '\nHTTP %{http_code}\n' "$BASE_URL/api/tasks"
echo

echo
echo "== 3. PUT /api/tasks/$second_id — отмечаем задачу выполненной =="
curl -sS -w '\nHTTP %{http_code}\n' -X PUT "$BASE_URL/api/tasks/$second_id" \
    -H "Content-Type: application/json" \
    -d '{"done": true}'
echo

echo
echo "== 4. GET /api/tasks?done=true — только выполненные =="
curl -sS -w '\nHTTP %{http_code}\n' "$BASE_URL/api/tasks?done=true"
echo

echo
echo "== 5. DELETE /api/tasks/$third_id — удаляем третью задачу =="
curl -sS -w '\nHTTP %{http_code}\n' -X DELETE "$BASE_URL/api/tasks/$third_id"
echo

echo
echo "== 6. GET /api/tasks/$third_id — задачи уже нет, ожидаем 404 =="
curl -sS -i "$BASE_URL/api/tasks/$third_id"
echo

echo
echo "== 7. PATCH /api/tasks/$first_id — метод не поддерживается, ожидаем 405 =="
curl -sS -i -X PATCH "$BASE_URL/api/tasks/$first_id"
echo
