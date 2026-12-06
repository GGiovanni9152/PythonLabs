# Отчёт по ЛР 3
Траектория: AI и MLOps

## Этап А

### Требования
| Требование | Как реализовано |
|------------|-----------------|
| AnalysisJob: job_id, submission_id, submission_hash, analyzer_id, config_hash, status, attempt_no, timestamps | `jobs/models.py` |
|Общий контракт статусов| `JobStatus`: pending / running / succeeded / failed / cancelled / timeout |
| Разделение постановки и выполнения | `submit()`ставит задание и создаёт задачу, `_run()` начинает работу после захвата семафора |
| Медленный адаптер: задержка / ошибка / зависание | `jobs/adapters.py: SlowAdapter(delay, fail, hang)` |
| `concurrency_limit` | `asyncio.Semaphore` в `JobExecutor` |
| `queue_limit` | проверка числа PENDING до постановки |
| Переполнение привеодит к явному отказу, сдача сохраняется | `QueueFullError` до создания job, запись сдачи не затрагивается |
| Тайм-аут на каждый job | `asyncio.wait_for(self._work(running), timeout)` |
| Отмена до старта и во время выполнения | `task.cancel()`, ожидание семафора тоже отменяемо |
| `CancelledError` | отдельынй `except asyncio.CancelledError: … raise` |
| Синхронный analyze ЛР 1 через executor, CPU не блокирует loop | `SyncAnalyzerAdapter`, `loop.run_in_executor` |
| Ограничение конкурентных обращений к модели | `GuardedModelAdapter` - отдельный семафор |
| Фиксация размера пакета для batch | `BatchConfig(batch_size)` + config_hash, `BatchModelProcessor` режет вход на пакеты |
| Разные коды для тайм-аута, недоступности, невалидного ответа | `ModelErrorCode`: `model_timeout`, `model_unavailable`, `model_invalid_response` |
| Замена stub на реальный адаптер не меняет управление заданием | `ModelAdapter`, `JobExecutor` знает только `ModelError` |

### Приёмка этапа А

| Сценарий | Тест |
| ---------- | ------ |
| Тестовый адаптер подтверждает лимит | `test_jobs_deterministic.py::test_20_jobs_limit_3 (барьер, max_active == 3), test_jobs_acceptance.py::test_executor_concurrency_tracking` |
| Тайм-аут + корректный статус | `test_jobs_deterministic.py::test_timeout` |
| Отмена до старта и во время работы | `test_jobs_deterministic.py::test_cancel_pending_and_running` |
| Ошибка адаптера | `test_jobs_deterministic.py::test_adapter_error` |
| Очередь переполняется предсказуемо | `test_jobs_deterministic.py::test_queue_overflow`, `test_jobs.py::test_queue_full_submission_preserved` |
| После остановки нет неуправляемых задач | `test_jobs_acceptance.py::test_shutdown_no_orphan_tasks` |
| Один провал не теряет остальные | `test_jobs_acceptance.py::test_collect_errors_one_failure_keeps_others` |
| CPU не блокирует event loop | `test_jobs_sync.py::test_event_loop_not_blocked` |

### Проверки

```bash
pip install -e ".[dev]"
pytest tests/test_jobs.py tests/test_jobs_sync.py tests/test_jobs_acceptance.py tests/test_jobs_deterministic.py -q
```

## Этап Б

### Выполненные требования

| Требование | Как реализовано |
|------------|-----------------|
| Сохранение Submission, AnalysisJob, AnalysisReport | таблицы `submissions`, `jobs`, `reports` |
| Атомарность «succeeded + отчёт» | `complete_job()`: INSERT отчёта и UPDATE статуса в одной транзакции |
| История видна после перезапуска | открытие `SqliteStore` читает те же таблицы |
| Однозначная обработка незавершённых попыток | `_recover()`: PENDING/RUNNING - `failed` с `error_code="interrupted"` |
| Оригинальная сдача не меняется | `save_submission`: insert-if-absent, другой хеш `SubmissionConflictError`; UPDATE отсутствует |
| `idempotency_key`: тот же ключ + та же нагрузка - тот же job | `LaunchService.launch` сверяет `payload_fingerprint` |
| Тот же ключ + другая нагрузка - conflic | `IdempotencyConflictError` |
| Повтор после failed - новый ключ, новая попытка, история сохраняется | `next_attempt()` = MAX(attempt_no) + 1 по (submission_id, analyzer_id, config_hash) |

| Локальный baseline + заменяемая модель/stub | `llm/baseline.py`, `llm/clients.py` |
| ≥ 20 контрольных случаев | `scripts/llm_evaluation.py: build_cases`, `tests/test_llm_rubric.py` |
| Доля структурно валидных, покрытие критериев, корректность ссылок, ручная оценка | `llm/metrics.py: compute_llm_metrics` |
| Конфигурация и результаты в MLflow | `llm/mlflow_logger.py` |

### Приёмка этапа Б

| Сценарий | Тест |
|----------|------|
| Сохранение и перезапуск: статус и отчёт читаются после закрытия/открытия SqliteStore | `test_storage.py::test_persistence_and_restart` |
| Атомарность: succeeded без отчёта невозможен | `test_storage.py::test_no_succeeded_without_report` |
| Rollback: падение INSERT откатывает статус вместе с отчётом | `test_storage.py::test_rollback_no_succeeded_without_report` |
| Восстановление после падения: PENDING/RUNNING - failed/interrupted | `test_storage.py::test_recovery_interrupted` |
| Неизменяемость сдачи: insert-if-absent, другой хеш - конфликт | `test_storage.py::test_submission_immutable` |
| Идемпотентность: тот же ключ + та же нагрузка - тот же job | `test_storage.py::test_idempotency_same_key_same_payload` |
| Идемпотентность: тот же ключ + другая нагрузка - `IdempotencyConflictError` | `test_storage.py::test_idempotency_same_key_different_payload` |
| Повтор после failed: новый ключ, attempt_no + 1, история обеих попыток сохраняется | `test_storage.py::test_retry_after_failed_new_key_new_attempt` |
| HTTP: сохранённый отчёт читается после перезапуска приложения | `test_restart_api.py::test_report_survives_restart` |

### Проверки

```bash
pytest tests/test_storage.py tests/test_restart_api.py -v
python scripts/cancel_and_reopen.py
```

### HTTP API

| Метод | Маршрут | Успех | Конфликт | Недоступно |
|----------|------| ----- | -------- | ---------- |
| POST |`/submissions`| 201 | 409 |  |
| POST |`/submissions/{id}/analysis`| 202 | 409 | 404 |
| GET |`/jobs/{id}`| 200 |  | 404 |
| GET |`/submissions/{id}/reports`| 200 |  | 404 |
| POST |`/jobs/{id}/cancel`| 200 |  | 404 |


### Особенности

1. Контроль доступа - чужой или несуществующий объект возвращается как 404
2. Метаданные и секреты - хранятся и возвращаются model_version, config_hash, mlflow_run_id. Ответы проходят api/sanitize.py. api_key, token, secret, password, authorization, base_url заменяются на [REDACTED]
3. Единый контракт запуска - `api/work.py: make_api_work` - baseline и model-adapter вызываются через один work(job)

### Измерения

200 заданий на прогон, 3 прогона, медиана и среднее. Один и тот же набор для обоих режимов.

| Нагрузка | Режим | wall median, s | wall mean, s | throughput, задач/s | Ошибки | max_active |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| I/O | последовательный (limit=1) | 2.107 | 2.115 | 94.9 | 0 | 1 |
| I/O | конкурентный (limit=4) | 0.653 | 0.629 | 306.4 | 0 | 4 |
| CPU | последовательный (limit=1) | 2.632 | 2.650 | 76.0 | 0 | 1 |
| CPU | конкурентный (limit=4) | 2.620 | 2.628 | 76.3 | 0 | 4 |

### Ограничения

1. Отмена CPU в потоке не убивает поток: результат отбрасывается, поток дорабатывает. Полное прекращение даёт процессный пул
2. Учёт очереди через list_by_status(PENDING) - O(n) на постановку
3. SQLite-вызовы синхронны внутри async-методов
4. Аутентификация упрощена
5. Внешняя модель - stub