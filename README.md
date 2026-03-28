# Institutional Memory Agent for OpenClaw

GitHub repositories accumulate years of decision reasoning buried in closed issues and PR threads. This project mines that history, compacts it into structured documents, and stores it in a vector database so an OpenClaw agent can automatically triage new issues using relevant historical context.

This repository has two parts that work together:

1. `institutional_data_collector/` — scrapes closed issues and PRs, filters noise, prepares retrieval documents, and indexes them into ChromaDB.
2. `openclaw_triage/` — watches for new GitHub activity and uses that historical memory to help triage fresh issues via OpenClaw.

## Requirements

- Python 3.10+
- A GitHub personal access token
- An OpenAI API key (for embeddings)
- [OpenClaw](https://github.com/openclaw/openclaw) installed and authenticated (for the live triage agent)

## High-Level Setup

1. Install dependencies.

```bash
pip install -r requirements.txt
```

2. Populate ChromaDB with existing closed issues and PRs.

```bash
python institutional_data_collector/scripts/run_pipeline.py \
  --scrape-reset \
  --index-reset
```

3. Install OpenClaw.

Install and authenticate OpenClaw in the environment where you want the live triage agent to run.

4. Install the OpenClaw triage tooling from this repo.

```bash
python openclaw_triage/scripts/setup_openclaw_triage.py \
  --install-systemd
```

5. Run the polling sync process, or install the systemd timer/service.

You can either run the sync script directly for testing, or use the provided setup flow to install the recommended user-level systemd timer so syncing happens automatically. (--install-systemd flag on the previous step)

## What Happens After Setup

Once the historical collector has populated ChromaDB and the live triage tooling is installed:

- New repository activity is polled automatically.
- New open issues are added to the triage queue.
- Newly closed issues and PRs are automatically embedded into ChromaDB so institutional memory stays current.
- The OpenClaw agent attempts to triage queued issues using retrieved historical context from prior issues and PRs.
- If the historical context is weak, the workflow can skip commenting instead of forcing a low-confidence triage response.

In short: historical issues and PRs seed the memory base first, then the sync service keeps that memory fresh while OpenClaw uses it to help with future issue triage.

## Documentation

- Collector docs: [institutional_data_collector/README.md](institutional_data_collector/README.md)
- Triage docs: [openclaw_triage/README.md](openclaw_triage/README.md)
- Collector env example: [institutional_data_collector/.env.example](institutional_data_collector/.env.example)
- Triage env example: [openclaw_triage/.env.example](openclaw_triage/.env.example)

By default, live triage reads historical embeddings from:

`institutional_data_collector/data/04_embedded/chroma`

## Live Examples

Example comments posted by this bot can be found at https://github.com/AndriiKlymchuk/openclaw/issues. The project was forked and some issues were copied over for testing. The agent occasionally cross-referenced issues it found in the upstream repository, but the comments themselves are often quite useful.
