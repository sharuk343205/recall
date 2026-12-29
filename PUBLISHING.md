# Publishing ReCall for yourself

The web page runs on Vercel, the backend on Render and the database on Neon, all on their
free plans. OpenAI and Deepgram still charge for what you use.

## Before you start

1. Turn on two-step login for GitHub, Vercel, Render, Neon, OpenAI and Deepgram.
   Whoever gets into one of these accounts gets around ReCall's password.
2. Make **new** OpenAI and Deepgram keys for the online version, so that you can cancel
   them without touching your own computer.
3. Set a monthly spending limit at OpenAI. Check that Deepgram does not top up automatically.

Enter keys only on the pages named below. Never put them in the code, a chat or an email.

## 1. Database (Neon)

1. Create a project in the region **AWS Asia Pacific (Singapore)**. If you prefer another
   region, change `region` in `render.yaml` to match before step 2. Neither can be changed later.
2. Press **Connect** and copy the connection string.

To take your existing notes along, do this now, before the backend first starts. Paste the
connection string when asked; it stays invisible.

```bash
read -s NEON
pg_dump --no-owner --no-acl recall_mvp | psql -v ON_ERROR_STOP=1 "$NEON"
unset NEON
```

## 2. Backend (Render)

1. **New → Blueprint**, and choose this repository. Render reads `render.yaml`.
2. Fill in what it asks for:

| Name | Value |
|---|---|
| `DATABASE_URL` | the connection string from Neon |
| `OPENAI_API_KEY`, `DEEPGRAM_API_KEY` | the new keys |
| `ALLOWED_ORIGINS` | `https://example.com` for now; corrected in step 4 |
| `TIMEZONE` | where you live, e.g. `Europe/London` |

3. When it is live, note its address (`https://….onrender.com`). Adding `/healthz` to it shows `ok`.
4. Under **Environment**, reveal `API_KEY`. This is your password. Save it in a password manager.

## 3. Web page (Vercel)

1. **Add New → Project**, and choose this repository.
2. Set **Root Directory** to `frontend`.
3. Add the environment variable `NEXT_PUBLIC_API_URL` with the Render address, without a `/` at the end.
4. Add `CRON_SECRET` with a random value (`openssl rand -base64 32`). It lets only Vercel's timer wake the backend.
5. Deploy, and note the address (`https://….vercel.app`).

## 4. Connect the two

On Render, change `ALLOWED_ORIGINS` to the Vercel address and save. When Render has restarted,
open the Vercel address and enter the password. Each browser asks for it once.

## What protects it

- Nothing except `/healthz` answers without the password, and the backend refuses to start online without a long one.
- After 10 wrong passwords, a visitor is blocked for 15 minutes.
- Daily limits: 5 million AI tokens, 50,000 characters read aloud and 60 minutes of voice.
  `MAX_AI_TOKENS_PER_DAY` and `MAX_SPOKEN_CHARS_PER_DAY` on Render change the first two.
- The keys stay on Render. The web page never contains them.

**If the password or a key may have leaked:** change `API_KEY` on Render to a new random one
(`openssl rand -base64 32`), or cancel the key at OpenAI or Deepgram and enter a new one.

## What the free plans mean

- After 15 minutes without use the backend sleeps. The next visit takes about a minute.
- Only an awake backend can send reminders, retry notes and tidy up. Vercel wakes it four times a day:
  within the hour after 04:00, 09:00, 14:00 and 21:00 UTC (`frontend/vercel.json`). A reminder therefore
  arrives at the first of these times after the one you chose in Settings.
- Back up now and then: **Settings → Export**, or `pg_dump` with the Neon connection string.
