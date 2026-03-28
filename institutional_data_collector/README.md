# Institutional Data Collector

This is the offline pipeline that
collects closed issues and pull requests, filters noise, prepares retrieval
documents, and writes embeddings into ChromaDB for downstream triage.

The supported pipeline flow is:

1. `scrape.py`
2. `filter_noise.py`
3. `prepare_embeddings.py`
4. `embed.py index`

## Layout

- `data/01_scraped`: raw closed issues and PRs plus scrape progress
- `data/02_filtered`: noise-filtered records
- `data/03_prepared_embeddings`: deterministic embedding-ready JSONL
- `data/04_embedded/chroma`: Chroma persistence used by the collector and triage
- `scripts/run_pipeline.py`: one command for the full pipeline
- `scripts/review_server.py`: optional review UI for scraped/filtered/prepared data
- `state/pipeline_progress.json`: step-level pipeline status for the last run
- `state/pipeline_logs/*.log`: per-step logs written by `run_pipeline.py`

## Configuration

The collector reads environment variables from either:

1. `institutional_data_collector/.env`
2. repo-root `.env`
3. the live shell environment

Supported variables:

- `INSTITUTIONAL_DATA_COLLECTOR_REPO`
- `INSTITUTIONAL_DATA_COLLECTOR_GITHUB_TOKEN`
- `INSTITUTIONAL_DATA_COLLECTOR_OPENAI_API_KEY`
- `INSTITUTIONAL_DATA_COLLECTOR_CHROMA_DIR`
- `INSTITUTIONAL_DATA_COLLECTOR_CHROMA_COLLECTION`

Fallbacks are intentionally friendly:

- `GITHUB_TOKEN` is accepted if the collector-specific GitHub token is unset.
- `OPENAI_API_KEY` is accepted if the collector-specific OpenAI key is unset.

Copy the example file if you want a collector-local config:

```bash
cp institutional_data_collector/.env.example institutional_data_collector/.env
```

## Full Pipeline

Fresh run with clean scrape outputs and a fresh Chroma collection:

```bash
python institutional_data_collector/scripts/run_pipeline.py \
  --scrape-reset \
  --index-reset
```

Resume a previously interrupted run:

```bash
python institutional_data_collector/scripts/run_pipeline.py --resume
```

Useful options:

- `--steps scrape,filter,prepare,index` to run only a subset
- `--sample`, `--numbers`, `--issue-numbers`, `--pr-numbers`, `--max-items` for smaller test runs
- `--state-file` to relocate step-tracking state
- `--log-dir` to relocate pipeline logs

## Individual Commands

Scrape raw GitHub data:

```bash
python institutional_data_collector/scripts/scrape.py --repo openclaw/openclaw
```

Filter thread noise:

```bash
python institutional_data_collector/scripts/filter_noise.py
```

Prepare deterministic embedding records:

```bash
python institutional_data_collector/scripts/prepare_embeddings.py
```

Index prepared records into ChromaDB:

```bash
python institutional_data_collector/scripts/embed.py index --reset
```

Test retrieval:

```bash
python institutional_data_collector/scripts/embed.py query --text "Matrix bot cannot verify itself in E2EE rooms"
```

## Review UI

To inspect scraped, filtered, and prepared records side by side:

```bash
python institutional_data_collector/scripts/review_server.py
```

Then open `http://localhost:8080`.
