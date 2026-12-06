## Установка
Требуется Python ≥ 3.11. Все зависимости объявлены в `pyproject.toml`.

**venv:**
```bash
git clone https://github.com/GGiovanni9152/PythonLabs.git
cd PythonLabs
python -m venv .venv
.venv\Scripts\activate
python -m pip install --upgrade pip
pip install -e ".[dev]"
```

## Анализаторы
| id | Что делает |
|----|------|
| length | Число непустых строк текста и кода; пояснение в rubric_feedback, score=null|
| template | Точные строки разрешённого шаблона в тексте/коде similarity + evidence (сквозная нумерация строк). Совпадение с шаблоном явно разрешено|
| model_stub | Заглушка AI-ветки: FeatureExtractor → StubModel → FeedbackBuilder. Возвращает детерминированный базовый результат с фиксированным config_hash|

## Сравнение пар и ML-сигналы
| id | Что делает |
|----|------|
| token_baseline | Jaccard на токенах 3-граммы + сквозная evidence, отдельный учёт template_overlap |
| tfidf_baseline | TF-IDF + косинусное сходство, fit на train, transform на test |
| llm_retrieval | top-k кандидатов через TF-IDF; не включает саму сдачу и сдачи других заданий |

## Исполнители
| id | Что делает |
|----|------|
| `JobExecutor` | Постановка != выполнение, семафор анализаторов, CancelledError |
| `GuardedModelAdapter` | Отдельный семафор для обращений к модели, BatchConfig, коды model_timeout/unavailable/invalid_response |
| `SqliteStore` | Персистентная история, атомарная запись succeeded + отчёт, recover при перезапуске |
| `LaunchService` | Идемпотентность по idempotency_key, attempt_no, неизменяемость исходной сдачи |
| `api/app.py` | FastAPI: 5 маршрутов, роли student/teacher, санитизация секретов |

## Проверка
```bash
pytest -q
```
## Структура

```text
src/school/
  domain/                   #понятия и контракты
    models.py               # Submission, AIDeclaration, Assignment, AnalysisReport
    errors.py               # SubmissionError с code, field, message
    contracts.py            # Protocol: Analyzer, SubmissionSource, SubmissionRepository, Model
  validation/               # Проверка внешних данных
    pydantic_models.py      # Схемы валидации
    validator.py            # parse_submission: JSON → pydantic → domain model
  repository/               # Хранение
    memory.py               # InMemorySubmissionRepository
  sources/                  # Адаптеры чтения
    jsonl_source.py         # Построчное чтение
    memory_source.py        # InMemorySource
    corpus_source.py        # итераторы entries/pairs из jsonl
  analyzers/                # Реализации analyzers
    length.py               
    template.py
    registry.py             # AnalyzerRegistry
    similarity/ 
          token_utils.py          # tokenize, ngrams, jaccard
          token_baseline.py       # TokenBaselineAnalyzer
          tfidf_baseline.py       # TfidfBaselineAnalyzer
          config.py               # SimilarityConfig + config_hash
  ai/                   
    config.py                 # ModeConfig (ml/llm, versions, config_hash)
    feature_extractor.py      # извлечение признаков
    stub_model.py             # детерминированная заглушка модели
    pair_features.py          # признаки пары для ML
    llm_retrieval.py          # top-k кандидатов
    evaluation/               # метрики, MLflow-логирование
    llm/                      # feedback по рубрике
      models.py               # Rubric, RubricCriterion, CriterionFeedback
      baseline.py             # локальный baseline по маркерам
      clients.py              # Protocol + Stub + Scripted
      validator.py            # структурная валидация + покрытие + цитаты
      service.py              # оркестрация prompt + модель + валидация
      metrics.py              # structural_valid, coverage, citations, agreement
      mlflow_logger.py        # логирование в MLflow (fallback на json)
  jobs/ 
    models.py                 # AnalysisJob, JobStatus, TERMINAL
    errors.py                 # QueueFullError, JobNotFoundError
    repository.py             # InMemoryJobRepository
    storage.py                # SqliteStore: submissions/jobs/reports
    executor.py               # JobExecutor: submit, cancel, join, shutdown
    adapters.py               # SlowAdapter, SyncAnalyzerAdapter
    model_adapter.py          # ModelError, Guarded/BatchModelAdapter, stub
    launch.py                 # LaunchService: идемпотентность, attempt_no
  services/                 # Координация
    ingestion.py            # IngestionService, load_assignments, build_manifest
    analysis.py             # сборка контекста и запуск анализатора из реестра
    similarity.py             # compare_pairs, repeat_version_pairs
  api/                        # HTTP-слой
    app.py                    # FastAPI
    work.py                   # единый контракт запуска
    sanitize.py               # замена секретов
scripts/ 
  generate_corpus.py          # корпус с family_id и derivation
  similarity_pipeline.py      # fit на train, transform на test
  run_evaluation.py           # сравнение методов + разбор ошибок
  profile_similarity.py       # wall time / peak memory
  profile_jobs.py             # последовательный / конкурентный режим
  profile_executors.py        # потоки / процессы
  probe_executor.py           # диагностика таймеров
  llm_evaluation.py           # ≥20 контрольных случаев + MLflow
  run_api.py                  # uvicorn: HTTP-сервис
  cancel_and_reopen.py        # закрытие и проверка сохранения
configs/
  similarity_v1.json          # без шаблонов
  similarity_v2.json          # с шаблоном преподавателя
```

1. Зависимости направлены строго к domain
2. Состояние в dataclass(frozen=True, slots=True): Submission, AnalysisReport, CorpusEntry, Pair, AnalysisJob, Rubric, SimilarityConfig, BatchConfig, EvaluationReport
3. Атомарность «succeeded + отчёт» в SqliteStore.complete_job — одна транзакция. Статус не становится готовым без результата
4. Идемпотентность запуска через idempotency_key + payload_fingerprint. Тот же ключ с другой нагрузкой - IdempotencyConflictError

