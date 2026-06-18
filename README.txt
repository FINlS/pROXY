Название проекта: HTTP/HTTPS Proxy Server

Автор: Чернов Вова, ФТ-103-1

Описание:
Асинхронный HTTP/HTTPS прокси-сервер на Python 3.12.

Возможности:
- HTTP proxy
- HTTPS CONNECT
- Логирование
- Аргументы командной строки
- Обработка ошибок
- Модульные тесты с моками

Запуск:
python run.py
python run.py --host 127.0.0.1 --port 666

Справка:
python run.py --help

Тестирование:
python -m unittest discover tests

Покрытие:
coverage run -m unittest discover tests
coverage report
