# Arivazhai: Deployment Guide for the Server Administrator

**Arivazhai** is the AAACET admission assistant: a chatbot that answers parents' and students' questions from the
official website (aaaenggcoll.ac.in), with an admin panel for the admission office. This guide installs it on a
new Linux server with **Docker**, its own **Qdrant** vector database, and **HTTPS**.

Time needed: about 1 hour of work, plus 45–60 minutes of automatic indexing.

---

## 1. What will run on the server

```
                 Internet (parents' phones)
                          │  https://assistant.aaaenggcoll.ac.in
                          ▼
   ┌───────────────── Server (Ubuntu 24.04) ──────────────────┐
   │  Caddy ── HTTPS certificate (automatic renewal), port 443 │
   │    │                                                      │
   │    ▼ port 8080                                            │
   │  ┌──────────── Docker Compose ──────────────────────────┐ │
   │  │ frontend : nginx   chat page + admin panel           │ │
   │  │              │ /api                                  │ │
   │  │              ▼                                       │ │
   │  │ backend  : Python 3.12, FastAPI, Uvicorn             │ │
   │  │            FastEmbed (search model), BM25 search,    │ │
   │  │            Gemini (answers) ───────────► Google API  │ │
   │  │            Scrapy, pypdf, RapidOCR (monthly crawl) ► │ │
   │  │            smtplib (report emails) ────► Gmail SMTP  │ │
   │  │              │                                       │ │
   │  │              ▼                                       │ │
   │  │ qdrant   : Qdrant vector database (internal only)    │ │
   │  └──────────────────────────────────────────────────────┘ │
   │  Docker volumes: rag_data (all app data), qdrant_data     │
   └───────────────────────────────────────────────────────────┘
```

| Component | Technology | Purpose |
|---|---|---|
| Web page | nginx (container) | Serves the chat page and admin panel, forwards `/api` to the backend |
| Backend | Python 3.12, FastAPI, Uvicorn (container) | Chat, search, admin panel API, automatic jobs |
| Search | FastEmbed (BAAI/bge-small-en-v1.5) + BM25 | Semantic (meaning) + keyword search ("hybrid") |
| Vector database | Qdrant 1.12 (container) | Stores the search vectors; not reachable from outside |
| Answers | Google Gemini API | Writes answers only from the official website's text |
| Data collection | Scrapy, BeautifulSoup, pypdf, RapidOCR | Monthly crawl of aaaenggcoll.ac.in, PDFs, text in images |
| HTTPS | Caddy (on the server) | Free Let's Encrypt certificate, renewed automatically |

---

## 2. Server requirements

| Item | Requirement |
|---|---|
| Operating system | **Ubuntu 22.04 or 24.04 LTS**, 64-bit (a virtual machine is fine) |
| CPU / RAM | **2 cores, 4 GB RAM** minimum (8 GB recommended) |
| Disk | **30 GB** free (the app uses about 5–6 GB) |
| Access | SSH login with `sudo` rights |
| Incoming ports | **22** (SSH, staff only), **80** and **443** (web). Port 8080 must **not** be public (see section 10). |
| Outgoing internet | `github.com`, `download.docker.com`, Docker Hub, Ubuntu mirrors, `pypi.org` (build time), `huggingface.co` (search model, first start), `aaaenggcoll.ac.in` (monthly crawl), `generativelanguage.googleapis.com` (Gemini), `smtp.gmail.com:587` (emails) |
| Web address | e.g. **`assistant.aaaenggcoll.ac.in`**: a DNS **A record** to the server's public IP |

If outgoing traffic goes through a proxy, configure it for Docker and for the containers (`HTTPS_PROXY` in `.env`)
before step 5.

---

## 3. Information to receive from the project team

Keep these out of email threads and chat groups; share them in person or by phone.

| Setting | What it is |
|---|---|
| `GEMINI_API_KEY` | Google AI Studio key (https://aistudio.google.com/apikey). Best created with a **college Google account**. |
| `ADMIN_TOKEN` | Password of the admin panel: choose a long one (20+ characters). |
| `REPORT_EMAIL_TO` | Email address that receives the daily report and the monthly-update report |
| `SMTP_USER` / `SMTP_PASSWORD` | Sending Gmail account and its **app password** (Google account → Security → 2-Step Verification → App passwords) |

---

## 4. Install Docker

```bash
sudo apt update && sudo apt upgrade -y
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker $USER
exit
```

Log in again (so the group change applies), then check:

```bash
docker run --rm hello-world        # prints "Hello from Docker!"
docker compose version
```

---

## 5. Get the project

**From the ZIP file** (as delivered):

```bash
sudo apt install -y unzip
unzip Arivazhai-RAG-Sys.zip -d ~
cd ~/RAG-Sys
```

**Or from GitHub** (to receive future updates with `git pull`):

```bash
git clone https://github.com/ArunKumar071106/RAG-Sys.git ~/RAG-Sys
cd ~/RAG-Sys && git checkout claude/charming-volta-qf9r0i
```

Keep the folder name **`RAG-Sys`**: Docker names the volumes after it (`rag-sys_rag_data`, `rag-sys_qdrant_data`).

---

## 6. Settings (`.env`)

```bash
cp .env.example .env
nano .env          # save: Ctrl+O, Enter · exit: Ctrl+X
chmod 600 .env     # only the owner can read the keys
```

Set these values; leave everything else as it is:

```env
GEMINI_API_KEY=<from section 3>
GEMINI_MODEL=gemini-flash-lite-latest
EMBEDDING_PROVIDER=fastembed
ADMIN_TOKEN=<long password>
REPORT_EMAIL_TO=<admission office email>
SMTP_USER=<sending Gmail address>
SMTP_PASSWORD=<16-letter app password>
REFRESH_EVERY_DAYS=30
REFRESH_HOUR=2
REPORT_HOUR=18
LOGIN_REQUIRED=true
```

* **Leave `QDRANT_URL` and `QDRANT_API_KEY` empty.** `docker-compose.yml` connects the backend to its own Qdrant
  container automatically.
* Each setting must appear **only once**. Check with `grep -c "^GEMINI_MODEL=" .env` (prints `1`).
* The containers run on India time (`TZ=Asia/Kolkata` in `docker-compose.yml`): the website refresh runs at 2 AM,
  the daily report at 6 PM.

---

## 7. Start all services

```bash
docker compose up -d --build       # first build: 3–6 minutes
docker compose ps                  # qdrant, backend, frontend: all "Up"
```

---

## 8. Load the knowledge base (choose one)

**A. Quick start (minutes):** use the prepared knowledge base shipped in the project (`data/processed`). The full
website crawl then runs automatically at 2 AM.

```bash
docker compose run --rm -v "$PWD/data/processed:/seed:ro" backend \
  sh -c "mkdir -p /data/processed && cp /seed/*.jsonl /data/processed/ && ls -la /data/processed"
docker compose restart backend
```

**B. Full pipeline now (1–2 hours):** crawls the website, reads PDFs, downloads images and reads their text (OCR),
then indexes everything.

```bash
docker compose run --rm backend python -m rag.cli all
docker compose restart backend
```

On the first start the backend downloads the search model and builds the vector index (45–60 minutes). The chat
already answers with keyword search meanwhile. Follow it (Ctrl+C stops watching only):

```bash
docker compose logs -f --tail 20 backend
```

Ready when the log shows **`Semantic index ready; answering with hybrid search`**.

---

## 9. HTTPS (choose the case that fits)

**Case 1: this server has a public IP and the DNS name points to it.** Use Caddy (automatic certificate):

```bash
sudo apt install -y caddy
printf 'assistant.aaaenggcoll.ac.in {\n\treverse_proxy localhost:8080\n}\n' | sudo tee /etc/caddy/Caddyfile
sudo caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile
sudo systemctl restart caddy
sudo systemctl status caddy        # "active (running)"; press q to leave
```

Ports 80 and 443 must be reachable from the internet for the certificate.

**Case 2: the college already has a front web server / reverse proxy.** Skip Caddy and forward the name to this
server's port 8080 (allow 21 MB uploads for the admin panel's files):

*nginx*
```nginx
server {
    server_name assistant.aaaenggcoll.ac.in;
    # listen 443 ssl; + the college's certificate lines
    client_max_body_size 21m;
    location / {
        proxy_pass http://<arivazhai-server-ip>:8080;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 300s;
    }
}
```

*Apache* (`a2enmod proxy proxy_http ssl`)
```apache
<VirtualHost *:443>
    ServerName assistant.aaaenggcoll.ac.in
    # SSLEngine on + the college's certificate lines
    ProxyPreserveHost On
    ProxyPass        / http://<arivazhai-server-ip>:8080/
    ProxyPassReverse / http://<arivazhai-server-ip>:8080/
    LimitRequestBody 22020096
    ProxyTimeout 300
</VirtualHost>
```

**Case 3: campus network only.** Use `http://<server-ip>:8080/`. Voice questions in the browser need HTTPS, so
use an internal certificate if the microphone is wanted.

---

## 10. Security

* **Keep port 8080 private.** Docker publishes it on every interface, and Ubuntu's `ufw` does **not** filter
  Docker-published ports. Either block 8080 in the network firewall, or (with Case 1, Caddy on the same server)
  publish it on the local interface only. In `docker-compose.yml`, under `frontend`, change `"8080:80"` to
  `"127.0.0.1:8080:80"`, then run `docker compose up -d`.
* Qdrant is not published at all: only the backend reaches it, inside Docker.
* `.env` holds all keys: `chmod 600 .env`, never copy it into tickets, chats or screenshots.
* The admin panel (`/admin.html`) is protected only by `ADMIN_TOKEN`: use a long password and share it with the
  admission office only. Failed attempts are rate-limited.
* Personal data: visitors' names and mobile numbers are stored in `rag_data` → `admin/users.xlsx`, reachable only
  through the admin panel. Include the server in the college's data-protection practices.
* The sign-in form tells visitors what is saved and that questions go to Google's Gemini (the "Privacy" link).
  The college should read and approve this text before the launch; it is in `frontend/js/i18n.js`, English and Tamil.
* Apply OS updates monthly: `sudo apt update && sudo apt upgrade -y`.

---

## 11. Check every part

Run in `~/RAG-Sys`:

| Part | Command / action | Expected |
|---|---|---|
| Containers | `docker compose ps` | 3 × `Up` |
| Qdrant | `docker compose run --rm backend python -m rag.cli check-qdrant` | `[OK]` lines, text and image points counted |
| Gemini | `docker compose run --rm backend python -m rag.cli check-llm` | `gemini … answered in ~1 s` |
| Search | open `https://<address>/api/health` | `"status":"ok"`, `"search":"hybrid"` |
| Email | `docker compose run --rm backend python -m rag.cli feedback-report --test-email` | `[OK] test email sent` |
| Monthly refresh | `docker compose logs backend \| grep "Next website refresh"` | next date at 02:00 |
| Chat | open `https://<address>/` on a phone | sign-in form, then answers with sources |
| Admin panel | open `https://<address>/admin.html` | password = `ADMIN_TOKEN`; dashboard loads |

---

## 12. Where the data is, and backups

| Docker volume | Contents | Back up? |
|---|---|---|
| **`rag-sys_rag_data`** (`/data` in the backend) | `admin/users.xlsx` (**visitors' names and phones**), `admin/answers.json` (admin's answers), `admin/files/` (uploaded files), `feedback/` (question logs, ratings), plus the knowledge base, keyword index and downloaded images | **Yes: daily** |
| `rag-sys_qdrant_data` | Search vectors only (no personal data) | Optional: rebuilt automatically from `rag_data` |

Daily backup at 3 AM, keeping 14 days (`crontab -e`, add one line):

```bash
mkdir -p ~/backups
crontab -e
```
```
0 3 * * * docker run --rm -v rag-sys_rag_data:/data:ro -v $HOME/backups:/b alpine tar czf /b/rag_data-$(date +\%F).tgz -C /data . && find $HOME/backups -name 'rag_data-*' -mtime +14 -delete
```

Copy `~/backups` to another machine or storage regularly. Volume names are listed by `docker volume ls`.

**Restore** (onto a new server, after step 7):

```bash
docker compose down
docker run --rm -v rag-sys_rag_data:/data -v $HOME/backups:/b alpine sh -c "cd /data && tar xzf /b/rag_data-YYYY-MM-DD.tgz"
docker compose up -d               # the vector index is rebuilt automatically if needed
```

---

## 13. Automatic jobs (nothing to schedule)

| Job | When | What it does |
|---|---|---|
| Website refresh | Every `REFRESH_EVERY_DAYS` (30) at `REFRESH_HOUR` (2 AM) | Crawls aaaenggcoll.ac.in, indexes only changed pages, emails a summary |
| Daily report | Every day at `REPORT_HOUR` (6 PM) | Emails unanswered questions and ratings (if any) |
| Restart | After a crash or reboot | Docker `restart: unless-stopped` |
| HTTPS renewal | Before expiry | Caddy |
| Backup | 3 AM (section 12) | Archives `rag_data` |

---

## 14. Day-to-day operations

| Task | Command (in `~/RAG-Sys`) |
|---|---|
| Status | `docker compose ps` |
| Logs | `docker compose logs -f --tail 50 backend` |
| Update to a new version (GitHub install) | `git pull && docker compose up -d --build` |
| Update to a new version (ZIP install) | unzip the new ZIP over the folder (keep `.env`), then `docker compose up -d --build` |
| Refresh website data now | `docker compose run --rm backend python -m rag.cli refresh` |
| Apply `.env` changes | `docker compose up -d` (a plain `restart` does not re-read `.env`) |
| Restart / stop / start | `docker compose restart` · `docker compose down` · `docker compose up -d` |
| Disk usage | `docker system df` and `df -h /` |

Updating keeps all data (volumes) and `.env`.

---

## 15. Troubleshooting

| Symptom | Cause / fix |
|---|---|
| Chat says "couldn't find this" for common questions right after install | The vector index is still being built (section 8): wait for "Semantic index ready" |
| Answers only quote the website, no AI wording | `GEMINI_API_KEY` missing or invalid: check `check-llm`, fix `.env`, `docker compose up -d` |
| Caddy fails to start | Caddyfile on one line: use the three-line form from section 9; check `sudo journalctl -u caddy --no-pager \| tail -20` |
| Certificate not issued | DNS name not pointing to the server, or ports 80/443 blocked from the internet |
| Admin panel: "switched off" | `ADMIN_TOKEN` empty: set it, then `docker compose up -d` |
| Test email fails with `535` | `SMTP_PASSWORD` must be a Gmail **app password**, not the normal password |
| `404` for `/api/images/.../file` in the logs | Harmless: images not downloaded yet; the page loads them from the official website. Fixed by the next refresh or option B. |
| The backend restarts by itself, or a refresh stops without an email | The server ran out of memory: `sudo dmesg -T \| grep -i "killed process"` shows it. Restart the backend (`docker compose restart backend`): it finishes the search index from where it stopped. With 4 GB of RAM, run nothing else on the server |
| A screen ending in `(END)` or `:` | It is a viewer: press `q` |
| Upload of a file fails in the admin panel | A front proxy limits the size: allow 21 MB (section 9, Case 2) |

---

## Appendix A: Without a Qdrant server (lighter alternative)

The app can keep its vectors in files inside the `rag_data` volume instead of a Qdrant container (Qdrant "local
mode"): same answers, same speed at this size, about 0.5 GB less RAM. Use the plain-Python installation:

```bash
sudo apt install -y python3-venv python3-pip libgl1 libglib2.0-0 caddy
cd ~/RAG-Sys && python3 -m venv .venv && .venv/bin/pip install -r backend/requirements.txt
# .env: QDRANT_URL= and QDRANT_API_KEY= empty; DATA_DIR=./data (the knowledge base is already in data/processed)
```

Run it as a service (`/etc/systemd/system/arivazhai.service`):

```ini
[Unit]
Description=Arivazhai admission assistant
After=network-online.target

[Service]
User=<linux user>
WorkingDirectory=/home/<linux user>/RAG-Sys/backend
Environment=TZ=Asia/Kolkata
ExecStart=/home/<linux user>/RAG-Sys/.venv/bin/python -m uvicorn rag.api.app:app --host 127.0.0.1 --port 8000 --proxy-headers
Restart=always

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload && sudo systemctl enable --now arivazhai
journalctl -u arivazhai -f          # logs
```

Caddy then forwards to `localhost:8000` (the backend serves the page itself). Back up the whole `~/RAG-Sys/data`
folder. Limit: only one process may use the vectors at a time (stop the service before command-line indexing).

## Appendix B: Using Qdrant Cloud instead

Put `QDRANT_URL=https://<cluster>.cloud.qdrant.io:6333` and `QDRANT_API_KEY=<key>` in `.env`, and in
`docker-compose.yml` delete the two lines `QDRANT_URL: http://qdrant:6333` and `QDRANT_API_KEY: ""` under
`backend` (the `qdrant` service can then be removed too). Then `docker compose up -d --build`.

---

**Addresses after installation**

* Chat: `https://assistant.aaaenggcoll.ac.in/`
* Admin panel: `https://assistant.aaaenggcoll.ac.in/admin.html` (password: `ADMIN_TOKEN`)
* Health check: `https://assistant.aaaenggcoll.ac.in/api/health`

More technical detail: `README.md` in the project.
