# LOCAL_BOT

A local AI agent that works on your Mac, with a JARVIS-style voice and GUI. You give it a goal in plain English; it
plans, runs tools on your machine, and reports what actually happened.

Designed around three rules:
1. **The core needs no pip installs.** Only `pyyaml`. Everything heavy is optional.
2. **Every tool call is logged before it runs.** `logs/audit.jsonl` is append-only.
3. **Irreversible actions queue for you.** Sending email, force-pushing, deleting —
   the agent asks. You flip any rule to automatic in `config/policy.yaml`.

---

## Status

| Milestone | What it gives you | State |
|---|---|---|
| **M1 core** | brain router (cloud + offline fallback), tool registry, policy engine, audit log, SQLite memory, approval queue, CLI | **done** |
| **M2 machine** | open apps/URLs, notifications, speech, clipboard, screenshot, AppleScript (approval-gated), system info | **done** (`tools/mac.py`) |
| **M3 web** | web search (Brave key) + fetch page as text | **done** (`tools/web.py`). Gmail/GitHub: not started |
| **M5 autonomy** | scheduled tasks ("in 10 min", "every 30 min", "daily at 08:00"), run by the always-on daemon | **done** |
| **M6 interface** | JARVIS: GUI, wake word, spoken replies, always-on LaunchAgent | **done** — see below |
| M4 builder | description -> scaffold -> code -> tests -> git -> GitHub | not started |

## JARVIS: one command

```bash
local_bot start        # or:  jarvis
```
That installs a macOS LaunchAgent, starts the daemon, and opens the HUD window.
It then **stays on**: it restarts itself within ~10 s if it crashes, and starts again
every time you log in. It stays on until you run:
```bash
local_bot stop         # off, and it will not come back at login
local_bot status       # is it running? which brain? what is pending?
```

**It is its own Mac app.** `jarvis` builds (first run only) and opens **JARVIS.app**
(`~/Applications/JARVIS.app`): its own window, Dock icon and menu-bar item, no browser. Closing
the window hides it; JARVIS keeps listening from the menu bar until you choose *Quit JARVIS*.
The app does the always-on listening itself with macOS speech recognition (on-device when
available), and asks for Microphone and Speech Recognition permission the first time.
Needs Xcode Command Line Tools (`xcode-select --install`) to build; `local_bot app` rebuilds it.

**Talking to it**
- Say *"Jarvis, what's the weather in Austin?"*. After it answers you have 25 s of
  follow-ups without repeating the wake word. *"Stop"* cuts it off; *"that will be all"* puts it on standby.
- Typed: the input box, or `local_bot ask "organize my Downloads"` from any terminal.
- **Instant answers (no model, under a second):** time, date, timers/alarms/reminders
  ("set a timer for 10 minutes", "remind me at 6 pm to call mom", "wake me up at 7"), weather
  (Open-Meteo, no key), news headlines, maths ("what is 15% of 240"), volume, music
  (Apple Music/Spotify), jokes, "open Safari" / "go to example.com", web search, battery,
  screenshots, "remember my city is Austin", approvals ("approve 3").
- **Everything else goes to the agent**, which uses tools (files, shell, calendar, reminders,
  scheduling...) and says "On it." first, then reports what it actually did.
- **Voice quality.** Replies use the best English voice installed (`voice: auto`). The stock
  voices are robotic. For a far more natural, Siri-like voice: System Settings > Accessibility >
  Spoken Content > System Voice > Manage Voices, download an English *Premium* or *Enhanced*
  voice (e.g. Ava, Zoe). JARVIS picks it up automatically on the next restart (`local_bot restart`).
  Apple's own Siri voices are not available to other apps.

**What it cannot do (yet)**: smart-home devices, phone calls/texts, music search by song name,
Gmail/GitHub, multiple user voices. It is not a cloud product like Alexa: it runs on your Mac.

**Automating your work**: describe it once, in a sentence.
*"Jarvis, every day at 8 summarise the PDFs in my Downloads"* becomes a scheduled task the
daemon runs by itself. Scheduled runs go through the same policy as live ones; anything
risky is queued, you get a notification, and you approve it in the HUD or by voice.

**What "always on" can and cannot mean**
- It survives crashes, closing the window, and logging out and back in.
- It keeps the Mac from *idle*-sleeping (`caffeinate -i`). It cannot stop a closed lid or a
  manual sleep from suspending the Mac, and **nothing running on a Mac can run while the Mac is
  powered off**. For a bot that works with your laptop off, it has to run on another always-on
  machine (a server, a Mac mini, a cloud VM). The code is portable apart from the launchd/`say` parts.
- Voice input needs JARVIS.app running (it is started at login). Text, scheduled tasks and `ask`
  work without it. If you open the HUD in a browser instead, voice uses the browser's recogniser.
- Security: the daemon listens on `127.0.0.1` only, every request needs a random token
  (`~/.local_bot/ui_token`, mode 600), and other websites cannot drive it (Host/Origin checks).

## Install

### 1. Bootstrap
```bash
cd ~/LOCAL_BOT
bash bin/bootstrap.sh
```
This creates `.venv`, installs `pyyaml`, writes `~/.local_bot/.env` (chmod 600),
and installs a `local_bot` launcher into `~/.local/bin`. It is idempotent.

If the launcher is not on your PATH, add this to `~/.zshrc` and restart your shell:
```bash
export PATH="$HOME/.local/bin:$PATH"
```

### 2. Add a brain
Open `~/.local_bot/.env` and fill in whichever you have:
```
ANTHROPIC_API_KEY=sk-ant-...
OPENAI_API_KEY=sk-...
```
Keys never go in this repo and are redacted from the audit log.

### 3. Add the offline fallback
```bash
brew install ollama
ollama serve &            # or launch the Ollama app
ollama pull qwen2.5:7b    # 7b for 8GB RAM, 14b if you have 16GB+
```
Then set the model in `config/settings.yaml` under `brain.ollama.model`.

On a MacBook Air the local model is the backup, not the main engine: it handles
file wrangling and short tasks, and will struggle with long multi-step builds.
The router uses cloud first and falls back automatically when you are offline.

### 4. Check everything
```bash
local_bot doctor
```
Every line should read `ready` or name exactly what is missing. Then the real test:
```bash
local_bot "list the 5 largest files in my Downloads folder"
```

### 5. Run the test suite
```bash
cd ~/LOCAL_BOT && python3 -m unittest discover -s tests
```
Expect `OK` with 144 tests.

---

## Your own model

`local_bot model jarvis` builds a custom Ollama model from `models/Modelfile.jarvis`;
`local_bot eval --model A --model B` scores any models on 10 real bot tasks (real tools, real files).
Measured on this Mac: qwen2.5 7B 10/10 in 94 s, qwen2.5 14B 8/10 in 660 s, custom `jarvis` 9/10.
A Modelfile only sets identity and sampling; it does not make a model smarter. To go further:
pull a stronger base (`ollama pull <name>`, ~14B max on 16 GB) and run `local_bot eval` on it, or
fine-tune with LoRA on your own logged runs.

---

## Using it

```bash
local_bot "organize my Downloads by file type"   # a goal, in plain English
local_bot --offline "summarise notes.md"         # force the local model
local_bot --provider ollama "..."                # pick one brain
local_bot --yes "..."                            # auto-approve (hard denies still apply)

local_bot approvals        # what is waiting for you
local_bot approve 3        # run queued action #3
local_bot deny 3

local_bot doctor           # environment check
local_bot tools            # what the agent can do
local_bot history          # recent runs
local_bot audit            # tail the audit log
local_bot remember editor "VS Code"   # durable facts it recalls later
local_bot recall
```

---

## How it decides what it is allowed to do

`config/policy.yaml` assigns each tool `allow`, `approve` or `deny`, and lists the
`write_roots` the agent may modify freely. On top of that sit guards that cannot be
configured away:

- `sudo`, disk formatting, `curl … | bash`, fork bombs, recursive `chmod 777` → **always denied**
- `rm -rf`, `git push --force`, `git reset --hard`, `launchctl`, `defaults write`,
  `brew/pip/npm install`, `killall`, `shutdown` → **always queued for approval**
- `~/.ssh`, `~/.aws`, `~/.gnupg`, Keychains, `/etc`, `/System`, any `.env`,
  `credentials.json`, `token.json` → **never read or written**
- a write outside `write_roots` → **queued**, even if the tool is set to `allow`

When several guards match one command, the **strictest** wins.

Three modes: `tiered` (default), `auto` (allow everything not hard-denied),
`paranoid` (queue everything).

---

## Layout

```
local_bot/
  __main__.py     CLI
  engine.py       always-on engine: sessions, wake word, scheduler, event bus
  server.py       loopback HTTP + SSE server for the GUI
  service.py      LaunchAgent install/remove, GUI launcher
  jarvis.py       wake word, instant intents, persona
  voice.py        macOS `say` wrapper
  scheduler.py    schedule maths for tasks
  gui/index.html  the HUD
  app.py          wiring: settings → router + registry + policy + memory → Agent
  loop.py         the agent loop and the approval path
  registry.py     @tool decorator, JSON schemas, argument validation
  policy.py       risk tiers, shell guards, protected paths
  memory.py       SQLite: runs, steps, approvals, facts
  audit.py        append-only JSONL with secret redaction
  config.py       settings.yaml + ~/.local_bot/.env
  brain/
    router.py     chain with automatic fallback
    anthropic.py  native tool calling
    openai.py     native tool calling
    ollama.py     native tool calling AND a <tool_call> text fallback
  tools/
    system.py     shell, read/write/list/find/move, python_exec
config/
  settings.yaml   models, paths, step limits
  policy.yaml     what runs freely, what waits for you
logs/audit.jsonl  every tool call, before it ran
data/             SQLite state (starts empty)
tests/            144 tests, no network, no API keys needed
```

### If the database will not open
`data/` must live on a filesystem that supports locking. If `~/LOCAL_BOT` is ever
inside iCloud Drive or Dropbox, move the state out:
```bash
export LOCAL_BOT_DB="$HOME/.local_bot/local_bot.db"
export LOCAL_BOT_AUDIT="$HOME/.local_bot/audit.jsonl"
```

---

## Salvaged from Personal_Agent

`~/Personal_Agent` already contains working, tested code that becomes a domain
module in M3/M4 rather than being rewritten:

- the GitHub safety scanner (secret patterns, dataset/weight blocking, private-by-default)
- the draft → verify → approve → capped-send email pipeline
- the eligibility filter that flags unverifiable fields instead of guessing
- the verbatim-quote extraction check
- your profile, your wife's profile, and the 9 PhD programs in `config/`
