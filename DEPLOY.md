# Deploying Stock Dashboard

## Step 1: Expose Ollama via Cloudflare Tunnel (on your host machine)

Install cloudflared:
```bash
# macOS
brew install cloudflared
# or download from https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/
```

Start Ollama and the tunnel:
```bash
# Start Ollama (if not running)
/Applications/Ollama.app/Contents/Resources/ollama serve &

# Start tunnel (no account needed)
cloudflared tunnel --url http://localhost:11434
```

This prints a public URL like `https://xxxx-xxxx.trycloudflare.com` — copy it.

**Note:** This URL changes each time you restart the tunnel. For a permanent URL, create a free Cloudflare account and set up a named tunnel.

## Step 2: Push code to GitHub

```bash
cd ~/Desktop/claude_code
git init
git add index.html server.py requirements.txt render.yaml
git commit -m "Stock dashboard"
git remote add origin https://github.com/YOUR_USER/stock-dashboard.git
git push -u origin main
```

## Step 3: Deploy on Render

1. Go to https://render.com and sign up (free)
2. Click **New → Web Service**
3. Connect your GitHub repo
4. Render auto-detects `render.yaml` settings
5. In **Environment Variables**, set:
   - `OLLAMA_URL` = the Cloudflare tunnel URL from Step 1 (e.g. `https://xxxx-xxxx.trycloudflare.com`)
6. Click **Deploy**

Your dashboard will be live at `https://stock-dashboard-xxxx.onrender.com`

## Updating the tunnel URL

When you restart the Cloudflare tunnel, update `OLLAMA_URL` in Render's environment variables and redeploy.

## Running locally

```bash
# Ollama starts automatically
python3 server.py
# Open http://localhost:8888
```
