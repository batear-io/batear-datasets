# Upload and review

People share recordings on a web page, without an account or Git. A person listens before anything is published.

```
web/index.html  ->  server.py  ->  private bucket  ->  review.py (your computer)  ->  Hugging Face
```

- `web/`: the upload page (English, Traditional Chinese, Ukrainian). Set the address of the service in `<meta name="batear-api">`.
- `server.py`: hands out upload links and keeps the queue. Recordings go straight to storage.
- `review.py`: a page only on the reviewer's own computer. Accepted recordings become FLAC without the metadata phones add, such as the GPS position.

## Limits

- 200 MB per file, 20 files and 1 GB per submission
- 2 GB and 20 submissions per address and day; addresses are only kept in memory
- 10 GB waiting for review (`MAX_WAITING_MB`); the page then asks people to come back later
- uploads not finished within 3 hours are removed

## Try it

```bash
python -m venv venv && venv/bin/pip install -r requirements.txt -r requirements-review.txt pytest
STORE_DIR=store venv/bin/flask --app server run -p 8765                               # upload page
STORE_DIR=store HF_DATASET=you/your-test-dataset venv/bin/python review.py             # http://localhost:8770, needs ffmpeg
venv/bin/python -m pytest
```

## Install the service

[deploy/](deploy/) has the files for a small Debian server with nginx. The service needs a service account that can
only reach the bucket, with its key in `/etc/batear-upload/key.json` (owner root, mode 600), and the settings from
`env.example` in `/etc/batear-upload/env`. Never commit either of them.

To review what came in, use your own Google login: `BUCKET=name HF_DATASET=batear-io/drone-audio venv/bin/python review.py`.
