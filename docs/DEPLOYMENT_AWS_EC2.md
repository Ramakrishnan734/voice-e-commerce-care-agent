# AWS EC2 Deployment Runbook — Voice E-commerce Customer Care Agent

---

## 1. Instance Sizing & Prerequisites

- **Recommended EC2 Instance:** `t3.small` (2 vCPU, 2 GB RAM) or `t3.medium` (4 GB RAM)
  - Because Speech-to-Text uses **Groq Whisper API (`whisper-large-v3-turbo`)** instead of a local PyTorch model, the backend container stays lightweight and avoids RAM OOM on small instances.
- **OS:** Ubuntu `24.04 LTS` (64-bit x86 or ARM64)
- **Storage:** `20 GB` gp3 EBS volume
- **API Keys Ready:** `GROQ_API_KEY` and `ELEVENLABS_API_KEY`

---

## 2. EC2 Security Group Rules

| Type | Port | Source | Purpose |
|---|---|---|---|
| SSH | `22` | Your IP (`/32`) | Server administration |
| HTTP | `80` | `0.0.0.0/0` | Nginx frontend + `/api` reverse proxy (or ACME challenge) |
| HTTPS | `443` | `0.0.0.0/0` | TLS termination for browser microphone access |

> [!IMPORTANT]
> Never expose PostgreSQL (`5432`) or Redis (`6379`) in the EC2 Security Group. In `docker-compose.yml`, both services communicate exclusively over the internal Docker bridge network.

---

## 3. Install Docker Engine & Docker Compose on Ubuntu

```bash
sudo apt-get update
sudo apt-get install -y ca-certificates curl gnupg git
sudo install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/ubuntu/gpg | sudo gpg --dearmor -o /etc/apt/keyrings/docker.gpg
sudo chmod a+r /etc/apt/keyrings/docker.gpg

echo \
  "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.gpg] https://download.docker.com/linux/ubuntu \
  $(. /etc/os-release && echo "$VERSION_CODENAME") stable" | \
  sudo tee /etc/apt/sources.list.d/docker.list > /dev/null

sudo apt-get update
sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
sudo usermod -aG docker $USER
newgrp docker
```

---

## 4. Clone, Configure `.env` & Harden Permissions

```bash
git clone https://github.com/Ramakrishnan734/voice-e-commerce-care-agent.git
cd voice-e-commerce-care-agent
cp .env.example .env
chmod 600 .env
```

Edit `.env` (`nano .env`) and set production values:
- `APP_ENV=production`
- `POSTGRES_PASSWORD=<strong-random-password>`
- `GROQ_API_KEY=<your-real-groq-key>`
- `ELEVENLABS_API_KEY=<your-real-elevenlabs-key>`
- `CORS_ORIGINS=https://your-domain.com` (or `http://<EC2_PUBLIC_IP>`)

---

## 5. Build & Start the Stack

```bash
docker compose up -d --build
docker compose ps
```

The `backend` container automatically runs `python -m app.db.seed` (idempotent schema + 3 customers, 6 orders, 1 complaint, 2 refunds) before starting `uvicorn`.

### Smoke Test

```bash
curl -s http://127.0.0.1/health
# Expected: {"status":"ok","postgres":"ok","redis":"ok"}

curl -s -X POST http://127.0.0.1/api/v1/sessions
# Expected: {"session_id":"...","status":"active",...}
```

---

## 6. HTTPS for Browser Microphone Access

Modern browsers block `navigator.mediaDevices.getUserMedia` on plain `http://<public-ip>` origins (only `https://` and `http://localhost` are treated as secure contexts). For live mic testing on EC2, terminate TLS in front of Nginx using Caddy on the host (pointing `FRONTEND_PORT=8080` in `.env`):

```caddyfile
your-domain.com {
    reverse_proxy 127.0.0.1:8080
}
```

---

## 7. Operations & Upgrades

```bash
# View structured JSON logs from backend
docker compose logs -f backend

# Pull latest code and redeploy
git pull origin main
docker compose up -d --build

# Stop stack (keep Postgres data volume)
docker compose down
```
