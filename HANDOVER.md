# MultiAgency Bot — Handover Guide

A Telegram bot for coordinating MultiAgency contributors: admins post creative
tasks, the bot routes them to contributors by role, contributors claim and
submit work, and admins review. An optional AI agent (Claude via NEAR AI Cloud)
watches the coordination group and drafts task proposals for admin approval.

This document is everything a new maintainer needs to run, deploy, and extend it.

---

## 1. Quick start (local)

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate    |    Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env      # then fill in your values (see §3)
python bot.py
```

> ⚠️ **Only one process may poll a bot token at a time.** Never run `python bot.py`
> locally while a server copy is polling the same token — both get Conflict errors
> and drop updates. Use a **separate test bot** for local development.

---

## 2. Getting your own credentials

This is a fresh-start handover — you supply your own secrets; none are in the repo.

1. **Create a bot** — message [@BotFather](https://t.me/BotFather) → `/newbot` →
   copy the token into `BOT_TOKEN`. (Telegram bots can't be transferred between
   accounts, so a new bot is the clean path.)
2. **Your admin ID** — message [@userinfobot](https://t.me/userinfobot), put your
   numeric id in `ADMIN_IDS`.
3. **NEAR AI key** (optional, enables the AI agent) — get one at
   https://cloud.near.ai and set `NEAR_AI_API_KEY`. Leave blank to run without the
   agent; everything else works unchanged.
4. **Coordination group** — create/choose a Telegram group, add your bot, and:
   - For the AI observer to read group messages, turn **privacy mode OFF**
     (`@BotFather` → `/setprivacy` → your bot → *Disable*) **or** make the bot a
     group admin. (Slash-commands like `/task` reach the bot regardless.)
   - Send any message in the group, then read the negative chat id from the logs
     and set `COORD_GROUP_ID`.

---

## 3. Environment variables

| Variable | Required | Purpose |
|---|---|---|
| `BOT_TOKEN` | ✅ | Telegram bot token from @BotFather |
| `ADMIN_IDS` | ✅ | Comma-separated Telegram user IDs of admins |
| `NEAR_AI_API_KEY` | — | Enables the AI agent; blank = agent off |
| `COORD_GROUP_ID` | — | Group the agent observes / routing tasks post to |
| `NEAR_AI_BASE_URL` | — | Default `https://cloud-api.near.ai/v1` |
| `NEAR_AI_MODEL` | — | Default `anthropic/claude-sonnet-4-5` (note the `anthropic/` prefix — ids without it 400) |
| `AGENT_OBSERVE_EVERY` | — | Group messages before the agent considers proposing (default 12) |
| `AGENT_MIN_INTERVAL_MIN` | — | Min minutes between agent proposals (default 45) |
| `DB_PATH` | — | SQLite file path (default `multiagency.db`) |
| `STATE_PATH` | — | Conversation-state pickle (default `bot_state.pickle`) |
| `AMPLIFY_ROLE` | — | Role that receives amplification hand-offs (default `amplify`) |
| `TIERS_DEFAULT_ON`, `TIER_PROVEN_AT`, `TIER_CORE_AT` | — | Contributor-tier tuning |

`config.validate()` fails fast on startup if a required var is missing.

---

## 4. Architecture

| File | Responsibility |
|---|---|
| `bot.py` | All Telegram handlers, ConversationHandlers, and wiring (`main()`) |
| `config.py` | Env config, `ROLES` (the lanes), `TIERS`, `validate()` |
| `db.py` | SQLite schema + every query (one module owns all SQL) |
| `messages.py` | Every user-facing string (HTML, `parse_mode=HTML`) — voice lives here |
| `agent.py` | AI reasoning via NEAR AI Cloud (drafts/proposals; returns strict JSON) |
| `deploy.ps1` | Windows → Linux VPS deploy (copies files, restarts systemd) |
| `deploy/setup-vps.sh`, `deploy/multiagency-bot.service` | Server provisioning + systemd unit |

**Roles/lanes** are defined once in `config.ROLES`; add or remove freely (existing
profiles keep working). Contributors self-select roles via `/start`; admins can
attach a lane to someone with `/setrole`.

### Two task lifecycles (they coexist; keep them separate)

**A. Slot-based board** — first-come-first-served.
`/newtask` (guided) → broadcast to matching contributors' DMs with a Claim button →
first N claimants get slots → `/submit` → admin **Accept** / **Request changes** →
accepted work can be **Routed for amplification**.
Tables: `tasks`, `claims`, `submissions`, `broadcasts`.

**B. Role-aware routing** — admin-directed, proof-of-work gated.
`/task <lane> <desc>` announces in the group (@-tags the lane) **and** DMs each lane
member an "Apply with proof of work" button → contributors `/claim <id> <proof>`
(or tap Apply) → `/claims <id>` lets the admin review proof → `/assign <id> @user`
directs it to one chosen claimant (marks the rest passed). The bot **never**
auto-assigns — admin approval is the gate.
Tables: `routed_tasks`, `routed_claims`. Status flow: `open → claimed → assigned →
submitted → done` (`submitted`/`done` are defined with a `set_routed_task_status`
hook but no commands wired yet — a good next task).

### AI agent (optional)
`agent.py` calls Claude (hosted on NEAR AI Cloud) to draft structured task briefs.
It watches `COORD_GROUP_ID`, and on `/draft <idea>` on demand. It only ever
**proposes** — an admin must Approve/Edit/Discard before anything reaches
contributors. The full MultiAgency voice + strategy is folded into the prompt
constants (`_VOICE`, `_ABOUT`, `_HARD_RULES`, `_STRATEGY`, `_CONTENT_FRAMEWORK`,
`_CREATIVE`, `_VISUAL_LIBRARY`, `_PHASE`). Hard rule: never imply MultiAgency
funds rewards.

---

## 5. Command reference

**Contributors (DM):** `/start` (join, pick roles), `/roles`, `/mytasks`,
`/submit`, `/profile`, `/claim <id> <proof>` (apply to a routed task), `/cancel`.

**Admins:** `/newtask`, `/draft <idea>`, `/tasks`, `/contributors`, `/tiers on|off`,
`/close <id>`, `/onboard` (group pitch), and the routing set: `/task <lane> <desc>`,
`/claims <id>`, `/assign <id> @user`, `/setrole @user <lane>`, `/lanes`.
Task-id args tolerate `2`, `#2`, or `task_2`.

---

## 6. Deploying to a server

`deploy.ps1` is Windows/PowerShell → Linux VPS (Contabo/Ubuntu/Debian) over SSH.
It **copies your local files** to the server and restarts the systemd service — it
does **not** pull from GitHub. So the deploy flow is: merge/pull to local, then:

```powershell
.\deploy.ps1 -VpsHost <your.server.ip>
```

Set up SSH key auth first (`ssh-keygen`, `ssh-copy-id root@<ip>`). The script:
- stops any local `bot.py` (one-poller rule),
- `scp`s `bot.py db.py config.py messages.py agent.py requirements.txt .env` and the
  `deploy/` files,
- **never overwrites an existing server database** (your data is safe on redeploy),
- runs `deploy/setup-vps.sh` (venv + deps + installs/enables the systemd service).

New tables/columns migrate automatically on startup (`db.init()` runs the schema +
additive `ALTER`s), so schema changes ship safely with a normal redeploy.

Not on Windows? The moving parts are simple — clone the repo to the server, create
`.env`, `pip install -r requirements.txt`, and run under the provided systemd unit
(`deploy/multiagency-bot.service`) or any process manager.

**Logs:** `journalctl -u multiagency-bot -f`
**Redeploy:** re-run `deploy.ps1` (safe to repeat).

---

## 7. Suggested first tasks
- Wire up the `submitted` / `done` statuses for routed tasks (a `/deliver` +
  admin `/done` flow, reusing `set_routed_task_status`).
- Notify admins in-channel when a new `/claim` lands (currently they pull with
  `/claims`).
- Persist `agent_buffer` if you want observer context to survive restarts.
- Integrations mentioned by the team: `@NearBuildersBot`, nearbuilders.org,
  multiagency.ai.
