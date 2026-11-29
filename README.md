# BoloDukaan

**Your shop, managed by voice.** BoloDukaan is a working, voice-first prototype for Indian small shops. It records sales, customer udhaar, partial payments, stock changes and expenses, then shows a daily report. Its main flow is intentionally safe: a command is interpreted first and a financial or inventory write happens only after the shopkeeper presses **“Yes, save it.”**

## What a judge can test

1. Select English, Hindi, Malayalam or Kannada; press the large microphone button and speak, or use the typed fallback if the browser does not offer speech recognition.
2. Try a command such as `sell 2 rice`, `Add ₹350 udhaar to Sameer`, `Sameer paid ₹200`, `set stock oil 5`, `Record ₹500 electricity expense`, or `show report`.
3. Review the interpreted action. Confirm it and watch the SQLite-backed inventory, balance, history and report update.

Voice recognition is a browser capability and may require Chrome/Edge plus microphone permission. The app always remains usable without it: typed commands use exactly the same confirmation and database workflow. Speech output uses the browser’s text-to-speech voices; available regional voices vary by device. The deterministic parser recognizes the core English commands and common Hindi/Malayalam/Kannada business terms, while the language selector asks the browser to listen and speak in the selected language. When it cannot understand a command, it does not guess or save anything.

## Start with Docker (recommended)

```bash
docker compose up --build
```

Open [http://localhost:8787](http://localhost:8787). The Compose volume persists the SQLite database between restarts. No API key, `.env` file, cloud account or external service is required.

To reset the demo data, stop Compose and remove only this project’s named Docker volume:

```bash
docker compose down -v
```

## Local development and tests

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
python app.py
python -m unittest discover -s tests -v
```

`DATABASE_PATH` and `PORT` are optional; the checked-in [`.env.example`](.env.example) documents their defaults. Local runs write the SQLite file under `data/`, which is deliberately ignored by Git.

## Optional Gemini transaction understanding

BoloDukaan starts without any key, using its safe rule-based fallback. To enable flexible multilingual transaction drafts, create a local `.env` file beside `docker-compose.yml`:

```bash
GEMINI_API_KEY=paste-your-key-here
GEMINI_MODEL=gemini-flash-lite-latest
```

Then restart with `docker compose up --build`. The key is sent only from the server to Gemini and is never exposed to the browser or committed to Git. Gemini proposes structured drafts; the server still validates stock, prices and customer balances, and the shopkeeper must confirm every write.

With a Gemini key configured, BoloDukaan records a microphone turn, transcribes it server-side, and plays a generated WAV reply. This avoids relying on browser-specific recognition and installed system voices. The browser still needs one microphone-permission approval; typed input remains available if that permission is not granted.

## Safety and scope

- All writes need explicit UI confirmation, and the server validates amounts and quantities again.
- The app rejects negative inventory and payments larger than the outstanding credit balance.
- A record is never claimed as saved unless SQLite committed it.
- This is a hackathon prototype, not accounting or tax software. It has no authentication, multi-shop access, refunds or production audit controls.

## Dependencies and resilience

The application uses Flask and SQLite; Docker supplies Python. It does not depend on paid AI, speech APIs, or secret keys. Browser speech recognition and synthesis are progressive enhancements. If either is unavailable or network-backed browser recognition fails, the visible typed-command route still works and no transaction is silently saved.

## GitHub submission checklist

1. Create an empty **public** repository on GitHub (do not add a generated README, licence or `.gitignore`).
2. From this folder, run:

```bash
git init
git add .
git commit -m "Build BoloDukaan Round 2 prototype"
git branch -M main
git remote add origin https://github.com/YOUR-ACCOUNT/bolodukaan.git
git push -u origin main
```

3. On a fresh machine, clone the public repository and run `docker compose up --build`; confirm that port 8787 opens BoloDukaan rather than a default server page.
4. Keep the repository public through judging. Do not commit `.env`, `data/`, or any actual credentials.

## Demo path (under 3 minutes)

Open the dashboard, grant microphone permission, say or type `sell 2 rice`, review and confirm it. Then add ₹350 udhaar to Sameer, record Sameer’s ₹200 payment, set oil stock to five, record a ₹500 electricity expense, and ask for the report. Point out the updating stock, remaining ₹150 balance, activity log and summary cards.
# boloDukaan
