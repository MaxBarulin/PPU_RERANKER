# Проверка подключения ППУ к SQL Server

На сервере `srv-ai` скопируй весь блок в терминал и нажми Enter. Пришли вывод от «Начало проверки» до «Конец проверки». Файл `.env` и пароль присылать не нужно.

Команды используют настройки приложения, проверяют TCP и выполняют один вход через драйвер проекта. При успешном входе проверяют доступ к колонкам без чтения строк реестра. Перезапуск веб-сервиса не требуется.

```bash
(
cd ~/PPU_RERANKER || exit 1
echo '--- Начало проверки ---'
date -Is
venv/bin/python - <<'PY'
import socket
from datetime import datetime
from ppu import config, db
import pymssql

s = db.settings()
print("Цель:", db.describe(s))
print("pymssql:", pymssql.__version__)
print("FreeTDS:", getattr(pymssql, "get_dbversion", lambda: "версия недоступна")())
for key in ("user", "password"):
    print("DB_" + key.upper(), "задан" if s[key] else "пуст")

def show_error(exc):
    original = exc.__cause__ or exc
    print("Ошибка:", type(original).__name__)
    args = list(original.args)
    while args:
        arg = args.pop(0)
        if isinstance(arg, (tuple, list)):
            args[:0] = arg
            continue
        text = arg.decode("utf-8", "replace") if isinstance(arg, bytes) else str(arg)
        for key in ("password", "user"):
            if s[key]:
                text = text.replace(s[key], "***")
        print(text)

if not db.configured():
    raise SystemExit("Проверь DB_SERVER, DB_NAME и DB_TABLE в .env")

host = s["server"]
port = int(s["port"] or 1433)
try:
    with socket.create_connection((host, port), timeout=5) as sock:
        print("TCP OK:", sock.getsockname(), "->", sock.getpeername())
except OSError as exc:
    print("TCP:", exc)

print("Время входа в SQL Server:", datetime.now().astimezone().isoformat(timespec="seconds"))
try:
    driver, conn = db._connect(s)
except db.DBError as exc:
    show_error(exc)
else:
    print("Вход в SQL Server успешен")
    try:
        if s["query_file"]:
            print("Задан DB_QUERY_FILE, пользовательский запрос пропущен")
        else:
            columns, _ = db._run(driver, conn, db.query(s))
            print("Доступ к колонкам есть:", ", ".join(columns))
    except Exception as exc:
        show_error(exc)
    finally:
        conn.close()
PY
echo '--- Конец проверки ---'
)
```

Если снова появится `TDS server connection failed`, передай администратору время входа из вывода. Попроси проверить журнал SQL Server для подключения с `srv-ai` к базе `URPS` и сообщить номер ошибки, причину и значение `State`, если оно есть.
