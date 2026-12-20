# Deployment Guide (AWS EC2)

This guide deploys AgriVibe (`frontend`, `backend`, `fieldsat` on live Copernicus + Open-Meteo data, and `postgres`) on a single Ubuntu 24.04 EC2 instance using `compose.yaml` + `compose.prod.yaml`.

---

## 1. EC2 Instance & Security Group

- **AMI:** Ubuntu Server 24.04 LTS (64-bit x86)
- **Instance type:** `t3.small` (2 vCPU, 2 GB RAM) minimum; `t3.medium` (4 GB RAM) recommended for building all three images comfortably
- **Storage:** 25–30 GB `gp3` root volume (for Docker images, build cache, and the `postgres_data` volume)
- **Security Group (Inbound Rules):**
  - `TCP 7860` (Gradio frontend): `0.0.0.0/0` *(or restrict to your/lecturer IPs to prevent unauthenticated OpenAI cost abuse)*
  - `TCP 22` (SSH): `<YOUR_PUBLIC_IP>/32` **only**
  - **Do NOT open** `8000` (backend), `8001` (FieldSat), or `5432` (PostgreSQL).

---

## 2. Install Docker & Compose v2.24+

`compose.prod.yaml` uses `!reset []` to strip the host port mapping from `postgres`, which requires **Docker Compose v2.24+**.

```bash
ssh -i <PATH_TO_KEY.pem> ubuntu@<EC2_PUBLIC_IP>

sudo apt-get update
sudo apt-get install -y ca-certificates curl
sudo install -m 0755 -d /etc/apt/keyrings
sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
sudo chmod a+r /etc/apt/keyrings/docker.asc

echo \
  "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu \
  $(. /etc/os-release && echo "$VERSION_CODENAME") stable" | \
  sudo tee /etc/apt/sources.list.d/docker.list > /dev/null

sudo apt-get update
sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
sudo usermod -aG docker ubuntu
newgrp docker

docker compose version  # Confirm v2.24.0 or newer
```

---

## 3. Clone & Create `.env` on the Server

Secrets live **only** in `.env` on the server (never committed to git and never baked into images).

```bash
git clone <YOUR_REPO_URL> agrivibe
cd agrivibe/agrivibes
git checkout <YOUR_DEPLOY_BRANCH>

cp .env.example .env
nano .env   # Fill in real OPENAI_API_KEY, PINECONE_API_KEY, COPERNICUS_CLIENT_ID,
            # COPERNICUS_CLIENT_SECRET, POSTGRES_PASSWORD, DATABASE_URL,
            # ADMIN_API_KEY, LANGFUSE_PUBLIC_KEY, LANGFUSE_SECRET_KEY
chmod 600 .env
```

Verify the merged production config before starting (`ADMIN_API_KEY` must be non-empty, and `postgres` must show no `ports:`):

```bash
docker compose -f compose.yaml -f compose.prod.yaml config --quiet
```

---

## 4. Start the Production Stack

```bash
docker compose -f compose.yaml -f compose.prod.yaml up -d --build
docker compose -f compose.yaml -f compose.prod.yaml ps
```

Wait until `fieldsat`, `postgres`, `backend`, and `frontend` all report `healthy`.

### Note on Shared Demo User (`lesson2` Mode) & Internal Admin Checks
In `compose.yaml`, `frontend` runs with `AGRIVIBE_BACKEND_MODE=lesson2` and a fixed `AGRIVIBE_LESSON2_USER_ID` (default `farmer-001`), so all visitors using the public Gradio UI share one farmer profile. Because `backend` is not exposed publicly, run per-farmer isolation checks (`farmer-101` vs. `farmer-102`) and `DELETE /memory/{user_id}` from inside the server via `docker compose exec`:

```bash
# Isolation test (farmer-101 vs farmer-102)
docker compose exec backend python -c '
import httpx
r = httpx.post("http://127.0.0.1:8000/chat", json={"message": "My field is SL-PADDY-MINNERIYA, variety Bg 300.", "user_id": "farmer-101"}, timeout=180)
print("farmer-101:", r.status_code, r.json()["answer"])
r2 = httpx.post("http://127.0.0.1:8000/chat", json={"message": "What do you remember about me?", "user_id": "farmer-102"}, timeout=180)
print("farmer-102:", r2.status_code, r2.json()["answer"])
'

# Admin delete (using ADMIN_API_KEY from .env)
docker compose exec backend python -c '
import os, httpx
r = httpx.delete("http://127.0.0.1:8000/memory/farmer-101", headers={"X-API-Key": os.environ["ADMIN_API_KEY"]}, timeout=30)
print("DELETE status:", r.status_code)
'
```

---

## 5. Verify Port Exposure & Langfuse Traces

Run these checks **from your laptop**:

```bash
# Frontend MUST be reachable:
nc -zv -w 5 <EC2_PUBLIC_IP> 7860

# Internal services MUST NOT be reachable (should time out / refuse):
nc -zv -w 3 <EC2_PUBLIC_IP> 8000
nc -zv -w 3 <EC2_PUBLIC_IP> 8001
nc -zv -w 3 <EC2_PUBLIC_IP> 5432
```

Open `http://<EC2_PUBLIC_IP>:7860` in your browser, ask a question, click 👍/👎, and confirm in **Langfuse** (`https://cloud.langfuse.com`) that traces appear under environment `production` with `user_feedback` scores.

---

## 6. Optional: Reverse Proxy (Nginx / Caddy)

Using `http://<EC2_PUBLIC_IP>:7860` directly is sufficient for assessment. If you place **Nginx** in front on port `80` (with Security Group updated to allow `80` instead of `7860`), Gradio requires WebSocket/SSE headers and a timeout `>= 180s`:

```nginx
server {
    listen 80;
    server_name <EC2_PUBLIC_IP_OR_DOMAIN>;

    location / {
        proxy_pass http://127.0.0.1:7860;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_set_header Host $host;
        proxy_buffering off;
        proxy_read_timeout 200s;
        proxy_send_timeout 200s;
    }
}
```

*Stretch:* For HTTPS with a domain name, **Caddy** (`reverse_proxy 127.0.0.1:7860`) handles TLS certificates and WebSockets automatically.

---

## 7. Cost Controls

1. **OpenAI spending limit:** Set a hard monthly budget cap (e.g. `$10–$20`) in the OpenAI Billing dashboard.
   - The OpenAI spending limit is managed by the course mentor on the organization and cannot be verified from the student key. App-level limits (`MAX_MODEL_CALLS=12`, `MAX_TOOL_CALLS=10` per turn) and stopping the instance outside the demo window are the additional controls.
2. **AWS Budget alert:** Create a Zero-Spend or low-threshold (e.g. `$5`) monthly budget alert in AWS Billing & Cost Management.
3. **Public frontend abuse:** Because Gradio has no login in `lesson2` mode, anyone who discovers `http://<EC2_PUBLIC_IP>:7860` can trigger OpenAI calls. Mitigate by restricting Security Group port `7860` to your/lecturer IPs or adding HTTP Basic Auth in Nginx.

---

## 8. Teardown After Assessment

1. On the EC2 instance, stop containers and remove volumes (including `postgres_data` and `.env`):
   ```bash
   cd ~/agrivibe/agrivibes
   docker compose -f compose.yaml -f compose.prod.yaml down -v
   ```
2. In the **AWS EC2 Console**: terminate the EC2 instance and verify no orphaned EBS volumes or Elastic IPs remain.
3. Delete the EC2 key pair in **AWS EC2 → Key Pairs** (and remove the local `.pem` file).
4. Revoke/delete the server's OpenAI project key, Pinecone key, dedicated Copernicus OAuth client, and Langfuse API keys, and rotate `ADMIN_API_KEY`.
5. In **AWS Billing & Cost Management**: confirm no active compute/storage charges continue accruing.

---

## 9. Known Limitations

- **Public HTTP only (no HTTPS):** Direct access on `http://<EC2_PUBLIC_IP>:7860` is unencrypted HTTP unless placed behind a TLS reverse proxy (such as Caddy or Nginx with a certificate).
- **Fixed user ID (`farmer-001`):** In `lesson2` mode, all visitors to the Gradio frontend share `AGRIVIBE_LESSON2_USER_ID=farmer-001`.
- **Mentor-managed OpenAI spending limit:** The organization-level OpenAI spending limit is managed by the course mentor and cannot be verified directly from the student key.

---

## 10. Troubleshooting

### Problem 1: FieldSat Container Is Unhealthy

1. Inspect container status and logs:
   ```bash
   docker compose -f compose.yaml -f compose.prod.yaml ps
   docker compose -f compose.yaml -f compose.prod.yaml logs fieldsat
   docker compose -f compose.yaml -f compose.prod.yaml logs --tail=100 fieldsat
   ```
2. Check that the required Copernicus variables are present (names only, without printing secret values):
   ```bash
   grep -E '^(COPERNICUS_CLIENT_ID|COPERNICUS_CLIENT_SECRET)=' .env | cut -d= -f1
   ```
3. `fieldsat/Dockerfile` checks TCP port `8001` (`socket.create_connection(('127.0.0.1', 8001), 2)`). Missing or invalid `COPERNICUS_CLIENT_ID` / `COPERNICUS_CLIENT_SECRET` will prevent `create_live_server()` from starting or cause live satellite-data calls to fail; other startup errors (port conflict, network error) will appear in `docker compose logs fieldsat`.
4. After correcting `.env`, recreate `fieldsat` and re-check `docker compose ps` until `STATUS` shows `(healthy)`.

### Problem 2: Backend Waiting for PostgreSQL

1. Inspect `postgres` and `backend` container status and logs:
   ```bash
   docker compose -f compose.yaml -f compose.prod.yaml ps
   docker compose -f compose.yaml -f compose.prod.yaml logs postgres
   docker compose -f compose.yaml -f compose.prod.yaml logs backend
   ```
2. In `compose.yaml`, `backend` uses `depends_on: postgres: condition: service_healthy`. A running `postgres` container is not immediately ready for queries until `pg_isready -U ${POSTGRES_USER:-agrivibe} -d ${POSTGRES_DB:-agrivibe}` succeeds.
3. If `postgres` stays unhealthy or `backend` logs connection/authentication failures, verify that `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`, and `DATABASE_URL` in `.env` match each other (without printing values), and allow `postgres` time to finish initialization before restarting `backend`.

### Problem 3: Request Timeout After 180 Seconds

1. Multi-step decision questions can invoke several specialists (FieldSat, weather, Pinecone RAG, and Advisory) and exceed typical HTTP defaults.
2. Verify the configured 180-second timeouts in `compose.yaml` (`AGRIVIBE_TIMEOUT: "180"`) and `frontend/api/client.py` (`TIMEOUT_SECONDS = 180.0`), and ensure any optional reverse proxy or load balancer in front of `:7860` sets `proxy_read_timeout` / `proxy_send_timeout` to `>= 180s` (e.g., `200s` in Section 6).
3. Inspect both logs to distinguish a frontend client timeout from a backend error:
   ```bash
   docker compose -f compose.yaml -f compose.prod.yaml logs --tail=100 frontend
   docker compose -f compose.yaml -f compose.prod.yaml logs --tail=100 backend
   ```
   - If `frontend` logs a timeout (`"AgriVibe took too long to answer"`) while `backend` is still processing or later finishes, increase any proxy timeout above `180s`.
   - If `backend` logs an unhandled exception or upstream provider error, resolve the backend/provider issue directly.
