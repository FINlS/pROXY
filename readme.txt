Название задачи: pROXY, асинхронный HTTP/HTTPS прокси-сервер

Автор: Чернов Вова, ФТ-103-1

Требования: Python 3.11 или новее. Для запуска внешние пакеты не нужны.

Справка и запуск:
  python run.py --help
  python run.py -h
  python run.py --host 127.0.0.1 --port 666
  curl --proxy http://127.0.0.1:666 http://example.com/
  curl --proxy http://127.0.0.1:666 https://example.com/

Опциональные возможности:
  --dump traffic.jsonl
    Дамп метаданных: время UTC, хост, порт, байты в обе стороны, попадание
    в кеш и результат. Считаются байты, переданные на запись, без ответов
    самого прокси (например, 407 и рукопожатия CONNECT). Код результата
    относится к ошибке прокси, а «relayed» не означает HTTP 200 цели.
    URL-пути, заголовки, пароли и содержимое запросов/ответов не сохраняются.
  --cache
    Кеширует до 32 HTTP-ответов по 256 КиБ в памяти до истечения TTL.
    Кешируются только полные ответы 200 с Content-Length и Cache-Control:
    public, max-age=N или public, s-maxage=N. Запросы с Cookie, Authorization,
    Range и условные запросы, ответы с Set-Cookie или Vary не кешируются.
    HTTPS-трафик внутри CONNECT не расшифровывается и не кешируется.
  --auth
    Basic-аутентификация на самом прокси; учётная запись берётся из
    PROXY_CREDENTIALS в формате user:password. Без доступа возвращается 407.
    Заголовок Proxy-Authorization не передаётся целевому серверу.
  --audit auth.jsonl
    Требует --auth. В отдельный файл записываются время и имя пользователя
    при успешной проверке. Пароли и данные авторизации сайтов не собираются.
    Перед включением уведомите пользователей и ограничьте доступ к файлам.

Примеры использования:
  python run.py --cache --dump traffic.jsonl
  # Bash/Zsh: введите user:password, не записывая его в историю команд.
  read -rs PROXY_CREDENTIALS
  export PROXY_CREDENTIALS
  python run.py --auth --audit auth.jsonl --dump traffic.jsonl
  # В другом терминале curl запросит пароль для указанного имени.
  curl --proxy http://127.0.0.1:666 --proxy-user user http://example.com/

Пакетный режим (без запуска сервера и без сети):
  python run.py --batch traffic.jsonl
  python run.py --batch traffic.jsonl previous.jsonl
  python run.py --batch - < traffic.jsonl
  Вывод: один JSON-объект со счётчиками записей, байтов, попаданий в кеш
  и результатов. При ошибке программа завершится с ненулевым кодом.

Ограничения:
  По умолчанию прокси доступен только на 127.0.0.1. Basic не шифрует
  учётные данные между клиентом и прокси: используйте локально или через
  защищённый канал. Не выставляйте учебный прокси в открытый Интернет.
  Для HTTP поддерживается один запрос на соединение и тело с Content-Length.
  Chunked-запросы, Expect и Upgrade не поддерживаются. Неверные данные
  дают понятное сообщение CLI или HTTP-ответ. Traceback только с --debug.
  Журналы добавляются в обычные файлы с закрытыми правами (0600).

Структура: docs/architecture.md.

Тесты (unittest, Mock/AsyncMock) и проверка порога покрытия строк:
  python -m pip install -r requirements.txt
  python -m coverage run --source=proxy,run -m unittest discover -s tests
  python -m coverage report -m --fail-under=80
