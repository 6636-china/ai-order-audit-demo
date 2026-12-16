# AI Order Audit Demo

Private source repository for the AI-assisted elder-care order audit demo. It combines the current audit.v4 application, the 12 R3 service prompts, and the PR12 intake and worker fixes.

This repository is for versioning source code, prompts, schemas, and offline tests. It does not contain operational databases, orders, photos, API credentials, or live configuration.

## Offline verification

Use Python 3.12 and the packages in `requirements.txt`. Run `tests/verify_*.py` from this directory. The suite uses synthetic inputs and mock responses; it does not call a real model.

## Local application

Set `DEMO_BATCH_ROOT`, `DEMO_DB`, and `DEMO_CONFIG` to local paths outside this repository, then run `python -m uvicorn app:app --host 127.0.0.1 --port 8010`. Configure any real model channel only in the private local configuration file, which is ignored by Git.