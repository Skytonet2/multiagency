"""
MultiAgency Task-Routing Bot — every bot-facing message.

All copy lives here so the voice stays consistent and easy to tune:
warm, clear, professional, community-first. Short sentences. No hype.

Messages are HTML-formatted (parse_mode=HTML); anything user-supplied is
escaped with esc() before it lands in a template.
"""

from html import escape as esc

import config


def role_label(key: str) -> str:
    return config.ROLES.get(key, key)


def tier_name(tier: int) -> str:
    if 0 <= tier < len(config.TIERS):
        return config.TIERS[tier][0]
    return f"tier {tier}"


def _field(task, key: str) -> str | None:
    """Read an optional column that may not exist on very old rows."""
    try:
        return task[key]
    except (KeyError, IndexError):
        return None


def task_brief(task) -> str:
    """
    The full standard for a task — description, deadline, references, specs,
    assets, and definition of done. Shared by the broadcast offer, the claim
    confirmation, and the admin preview, so everyone reads the same spec.
    """
    lines = [f"<b>{esc(task['title'])}</b>", "", esc(task["details"])]
    if _field(task, "deadline"):
        lines += ["", f"⏰ <b>Deadline:</b> {esc(task['deadline'])}"]
    lines += [f"💰 <b>Reward:</b> {esc(task['reward'])}"]
    if _field(task, "refs"):
        lines += ["", f"🔗 <b>References / inspiration:</b>\n{esc(task['refs'])}"]
    if _field(task, "specs"):
        lines += ["", f"📐 <b>Specs:</b>\n{esc(task['specs'])}"]
    if _field(task, "assets"):
        lines += ["", f"📦 <b>Assets provided:</b>\n{esc(task['assets'])}"]
    if _field(task, "dod"):
        lines += ["", f"✅ <b>Definition of done</b> — accepted work must meet all of this:\n{esc(task['dod'])}"]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Onboarding
# ---------------------------------------------------------------------------

def welcome(first_name: str) -> str:
    return (
        f"Hey {esc(first_name)} 👋\n\n"
        "Welcome to <b>MultiAgency</b> — we build content and growth ops for the "
        "NEAR ecosystem, in the open, with contributors like you.\n\n"
        "This bot is our live task board. Here's how it works:\n"
        "1️⃣ Tell us what you do (pick your roles below)\n"
        "2️⃣ When a matching task goes live, you'll get it here first\n"
        "3️⃣ Claim it, do the work, submit it back — all in this chat\n\n"
        "So — what do you do? Pick one or more, then hit <b>Done</b>."
    )


def roles_updated(roles: list[str]) -> str:
    picked = ", ".join(role_label(r) for r in roles)
    return (
        f"You're set ✅\n\n"
        f"<b>Your roles:</b> {picked}\n\n"
        "You'll get a message the moment a matching task goes live. "
        "First to claim gets the slot, so keep notifications on.\n\n"
        "Useful commands:\n"
        "• /mytasks — your claimed tasks\n"
        "• /submit — send in finished work\n"
        "• /roles — change what you do\n\n"
        "Glad to have you on board 🤝"
    )


NO_ROLES_PICKED = "Pick at least one role first — tap the buttons, then <b>Done</b>."

EDIT_ROLES = "What do you do these days? Update your picks, then hit <b>Done</b>."

NOT_ONBOARDED = (
    "Looks like we haven't met yet — send /start and pick your roles, "
    "and you're in. Takes ten seconds."
)

# Posted into a group chat by /onboard to pull people into the bot's DM.
GROUP_ONBOARD = (
    "👋 <b>Contribute with MultiAgency</b>\n\n"
    "We route paid creative tasks — video edits, threads, design, "
    "amplification, research — straight to contributors who do that work.\n\n"
    "Tap below, pick what you do, and you'll get matching tasks the moment "
    "they go live. First to claim gets the slot."
)

GROUP_ONBOARD_BUTTON = "🚀 Get registered"

# Reply when someone uses a DM-only command inside a group.
GROUP_DM_HINT = "That one works in my DM — tap below and I'll take it from there 👇"
GROUP_DM_HINT_BUTTON = "💬 Open DM"


# ---------------------------------------------------------------------------
# Task offers & claiming
# ---------------------------------------------------------------------------

def task_offer(task, slots_left: int, tiers_on: bool = False) -> str:
    header = f"🔔 <b>New task for {role_label(task['role'])}</b>"
    min_tier = _field(task, "min_tier") or 0
    if tiers_on and min_tier > 0:
        header += f" · {tier_name(min_tier)} and up"
    return (
        f"{header}\n\n"
        f"{task_brief(task)}\n\n"
        f"🪑 <b>Slots left:</b> {slots_left} of {task['slots']}\n\n"
        "Read the definition of done before claiming — that's the standard "
        "your work will be reviewed against. First come, first served."
    )


def task_offer_closed(task) -> str:
    return (
        f"🔔 <b>Task for {role_label(task['role'])}</b>\n\n"
        f"<b>{esc(task['title'])}</b>\n"
        f"{esc(task['details'])}\n\n"
        f"💰 <b>Reward:</b> {esc(task['reward'])}\n\n"
        "🔒 All slots are taken. Thanks for the interest — "
        "the next one might have your name on it."
    )


def claim_confirmed(task) -> str:
    return (
        f"It's yours ✅ Here's your full brief — keep it handy:\n\n"
        f"{task_brief(task)}\n\n"
        "Your work will be reviewed against the definition of done above. "
        "When you're ready, send /submit and pick this task — a link or a file "
        "both work.\nQuestions along the way? Ping the team. Good luck 🚀"
    )


CLAIM_FULL = "Ah, just missed it — all slots are taken. The next one won't be far off."
CLAIM_ALREADY = "You've already got a slot on this one — it's yours. /submit when ready."
CLAIM_CLOSED = "This task has closed in the meantime. Thanks for jumping on it — more coming."
CLAIM_WRONG_ROLE = (
    "This one's for a different role than the ones on your profile. "
    "If you also do this kind of work, add it via /roles and you'll get the next one."
)

def claim_tier_locked(min_tier: int, accepted: int, needed: int) -> str:
    to_go = max(needed - accepted, 0)
    return (
        f"This task is reserved for <b>{tier_name(min_tier)}</b> contributors — "
        f"it unlocks at {needed} accepted task{'s' if needed != 1 else ''}, and "
        f"you're at {accepted}. "
        f"{to_go} more accepted piece{'s' if to_go != 1 else ''} of work and "
        "tasks like this are yours to claim. Check /profile to track it."
    )


# ---------------------------------------------------------------------------
# Submitting work
# ---------------------------------------------------------------------------

NOTHING_TO_SUBMIT = (
    "You don't have an open claim right now. "
    "When you claim a task, this is where you'll hand the work in."
)

PICK_TASK_TO_SUBMIT = "Which task is this for?"

def ask_for_work(task_title: str) -> str:
    return (
        f"Submitting for: <b>{esc(task_title)}</b>\n\n"
        "Send your work as one message — a link, or a file "
        "(document, photo, or video). I'll pass it straight to the team.\n"
        "Changed your mind? /cancel"
    )


SUBMISSION_RECEIVED = (
    "Got it — nice work getting it in 🙌\n\n"
    "The team will review it and you'll hear back here, either an accept "
    "or a quick note on what to tweak."
)

SUBMISSION_NOT_USABLE = (
    "I couldn't read that as a submission — send a link as text, "
    "or attach a document, photo, or video. Or /cancel to stop."
)


# ---------------------------------------------------------------------------
# Review outcomes (to the contributor)
# ---------------------------------------------------------------------------

def work_accepted(task_title: str, reward: str) -> str:
    return (
        f"✅ <b>Accepted:</b> {esc(task_title)}\n\n"
        f"The team signed off on your work — solid job. "
        f"Reward: <b>{esc(reward)}</b>. The team will sort payout with you.\n\n"
        "Thanks for building with us 💪"
    )


def changes_requested(task_title: str, feedback: str) -> str:
    return (
        f"📝 <b>Quick revision needed:</b> {esc(task_title)}\n\n"
        f"Feedback from the team:\n<i>{esc(feedback)}</i>\n\n"
        "No stress — tweak it and send it again with /submit. "
        "Your slot is still yours."
    )


# ---------------------------------------------------------------------------
# Admin-side messages
# ---------------------------------------------------------------------------

ADMIN_ONLY = "That's an admin command — if you think you should have access, talk to the team."

NEW_TASK_TITLE = (
    "New task 📋 Every task goes out with a full spec, so I'll walk you "
    "through it step by step (about a minute).\n\n"
    "<b>1/10 · Title</b> — short and clear, it's the first thing contributors see."
)
NEW_TASK_ROLE = "<b>2/10 · Role</b> — who is this for?"
NEW_TASK_REWARD = "<b>3/10 · Reward</b> — e.g. <code>20 USDC</code>, <code>50 NEAR</code>"
NEW_TASK_SLOTS = "<b>4/10 · Claim slots</b> — e.g. <code>3</code> = first three contributors get it"
NEW_TASK_SLOTS_INVALID = "Slots needs to be a whole number, 1 or more. Try again — or /cancel."
NEW_TASK_DEADLINE = (
    "<b>5/10 · Deadline</b> — when does this need to be in? "
    "(e.g. <code>Friday 18:00 UTC</code>, <code>July 10</code>)"
)
NEW_TASK_DETAILS = "<b>6/10 · Description</b> — what exactly needs doing?"
NEW_TASK_REFS = (
    "<b>7/10 · References / inspiration</b> — links to examples of the look "
    "and feel you're after. <i>Optional — send links, or tap Skip.</i>"
)
NEW_TASK_SPECS = (
    "<b>8/10 · Specs</b> — format, dimensions, length, fonts, tone, brand "
    "elements… whatever applies to this role. <i>Optional — tap Skip if the "
    "description covers it.</i>"
)
NEW_TASK_ASSETS = (
    "<b>9/10 · Assets provided</b> — links to raw materials, logos, footage, "
    "brand kit. <i>Optional — tap Skip if there are none.</i>"
)
NEW_TASK_DOD = (
    "<b>10/10 · Definition of done</b> — the checklist an accepted submission "
    "must meet. Be concrete; this is the standard reviews are held to.\n"
    "e.g.\n<code>- 60–90s vertical cut, 1080x1920\n- subtitles burned in\n"
    "- MultiAgency outro logo\n- delivered as MP4 link</code>"
)
NEW_TASK_TIER = (
    "<b>Extra · Who can claim?</b> Tiers are on, so you can reserve this for "
    "proven contributors — or leave it open to everyone."
)
SKIP_BUTTON = "⏭ Skip"

def new_task_preview(nt: dict, tiers_on: bool) -> str:
    fake_task = {
        "title": nt["title"], "details": nt["details"], "role": nt["role"],
        "reward": nt["reward"], "slots": nt["slots"], "deadline": nt["deadline"],
        "refs": nt.get("refs"), "specs": nt.get("specs"),
        "assets": nt.get("assets"), "dod": nt["dod"],
    }
    text = (
        "Here's the task as contributors will see it:\n\n"
        f"{task_brief(fake_task)}\n\n"
        f"👥 <b>Role:</b> {role_label(nt['role'])}\n"
        f"🪑 <b>Slots:</b> {nt['slots']}\n"
    )
    if tiers_on:
        text += f"🎖 <b>Open to:</b> {tier_name(nt.get('min_tier', 0))} and up\n"
    return text + "\nPost it?"


def task_posted(task_id: int, sent: int) -> str:
    if sent == 0:
        return (
            f"Task #{task_id} is saved and open — but no contributors have this "
            "role yet, so nobody was notified. It'll still be claimable once "
            "matching contributors join."
        )
    return f"Task #{task_id} is live — sent to {sent} contributor{'s' if sent != 1 else ''} 📣"


TASK_CANCELLED = "Cancelled — nothing was posted."
FLOW_CANCELLED = "Cancelled. Nothing was sent."

def submission_notice(sub_id: int, task, contributor, content_type: str,
                      content: str, file_name: str | None) -> str:
    who = f"@{contributor['username']}" if contributor["username"] else contributor["first_name"]
    body = (
        f"📬 <b>New submission</b> (#{sub_id})\n\n"
        f"<b>Task #{task['id']}:</b> {esc(task['title'])}\n"
        f"<b>From:</b> {esc(who or 'unknown')} (<code>{contributor['user_id']}</code>)\n"
    )
    if content_type == "link":
        body += f"<b>Work:</b> {esc(content)}\n"
    else:
        name = f" — {esc(file_name)}" if file_name else ""
        body += f"<b>Work:</b> {content_type} attached below{name}\n"
    return body


ASK_FEEDBACK = (
    "What should they change? Write it as you'd say it to a teammate — "
    "I'll send it to them word for word. (/cancel to stop)"
)

def feedback_sent(task_title: str) -> str:
    return f"Sent — they've been asked to revise <b>{esc(task_title)}</b> and can resubmit."


def accepted_admin_note(sub_id: int) -> str:
    return f"✅ Submission #{sub_id} accepted — the contributor's been told."


AMPLIFY_REWARD = "Routing for amplification 📣 What's the reward per post-maker?"
AMPLIFY_SLOTS = "How many post-makers should pick this up? (a whole number)"
AMPLIFY_DEADLINE = "By when should the posts be up? (e.g. <code>within 48h</code>)"

# Standard definition of done for auto-generated amplification tasks.
AMPLIFY_DOD = (
    "- Post is live on your channel/account\n"
    "- Links back to or features the original piece\n"
    "- Submit the link to your post through /submit"
)

def amplify_details(orig_task, content_type: str, content: str) -> str:
    """The details text of an auto-generated amplification task."""
    base = (
        f"Amplify this accepted piece from \"{orig_task['title']}\".\n"
        "Share it, repost it, build posts around it — then submit links "
        "to your posts here."
    )
    if content_type == "link":
        base += f"\n\nThe piece: {content}"
    else:
        base += "\n\nThe piece is attached below this message."
    return base


# ---------------------------------------------------------------------------
# Status views
# ---------------------------------------------------------------------------

NO_TASKS_YET = "No tasks yet. /newtask to post the first one."

NO_MY_TASKS = (
    "Nothing claimed right now. When a task matching your roles goes live, "
    "you'll get it here — first to claim wins the slot."
)

MYTASKS_HEADER = "<b>Your tasks</b>\n"

def mytasks_line(t) -> str:
    glyph = {"active": "🔨 in progress", "submitted": "⏳ under review",
             "accepted": "✅ accepted"}.get(t["claim_status"], t["claim_status"])
    return (f"\n<b>#{t['id']} — {esc(t['title'])}</b>\n"
            f"   {glyph} · 💰 {esc(t['reward'])}")


TASKS_HEADER = "<b>Task board</b> (latest 30)\n"

def tasks_line(t) -> str:
    if t["status"] == "done":
        state = "✅ done"
    elif t["status"] == "closed":
        state = "🔒 closed"
    elif t["claim_count"] >= t["slots"]:
        state = "🧑‍💻 fully claimed"
    else:
        state = "🟢 open"
    return (
        f"\n<b>#{t['id']} — {esc(t['title'])}</b>\n"
        f"   {state} · {role_label(t['role'])} · "
        f"claims {t['claim_count']}/{t['slots']} · "
        f"awaiting review {t['pending_subs']} · accepted {t['accepted_subs']}"
    )


def task_closed_admin(task_id: int) -> str:
    return f"Task #{task_id} is closed — no new claims. Existing claimers can still submit."


# ---------------------------------------------------------------------------
# Track record & tiers
# ---------------------------------------------------------------------------

def profile(contributor, stats: dict, tier: int, tiers_on: bool) -> str:
    roles = ", ".join(role_label(r) for r in (contributor["roles"] or "").split(",") if r)
    rate = f"{stats['rate']}%" if stats["rate"] is not None else "no reviews yet"
    text = (
        "<b>Your MultiAgency record</b>\n\n"
        f"👥 <b>Roles:</b> {roles or '—'}\n"
        f"✅ <b>Accepted tasks:</b> {stats['accepted']}\n"
        f"📝 <b>Change requests:</b> {stats['changes']}\n"
        f"📈 <b>Acceptance rate:</b> {rate}\n"
    )
    if tiers_on:
        text += f"🎖 <b>Tier:</b> {tier_name(tier)}\n"
        if tier + 1 < len(config.TIERS):
            nxt_name, nxt_at = config.TIERS[tier + 1]
            to_go = max(nxt_at - stats["accepted"], 0)
            text += (
                f"\n{to_go} more accepted task{'s' if to_go != 1 else ''} "
                f"to reach <b>{nxt_name}</b> — higher tiers unlock "
                "higher-value work."
            )
        else:
            text += "\nYou're at the top tier — every task is open to you. 🙌"
    return text


def contributors_header(tiers_on: bool) -> str:
    state = "on" if tiers_on else "off"
    return f"<b>Contributors</b> (tiers {state})\n"


def contributor_line(c, stats: dict, tier: int, tiers_on: bool) -> str:
    who = f"@{c['username']}" if c["username"] else (c["first_name"] or c["user_id"])
    rate = f"{stats['rate']}%" if stats["rate"] is not None else "—"
    tier_part = f" · {tier_name(tier)}" if tiers_on else ""
    roles = ",".join((c["roles"] or "").split(",")[:3])
    return (
        f"\n<b>{esc(str(who))}</b>{tier_part}\n"
        f"   ✅ {stats['accepted']} accepted · 📝 {stats['changes']} changes · "
        f"📈 {rate} · {esc(roles) or 'no roles'}"
    )


def tiers_toggled(enabled: bool) -> str:
    if enabled:
        levels = " → ".join(f"{name} ({needed}+)" for name, needed in config.TIERS)
        return (
            f"Tiers are <b>on</b> ✅\n\nLadder: {levels} accepted tasks.\n"
            "New tasks can now be reserved for higher tiers — you'll get the "
            "option in /newtask. Turn off any time with /tiers off."
        )
    return (
        "Tiers are <b>off</b> — every task is open to all contributors with "
        "the matching role. Turn back on with /tiers on."
    )


TIERS_USAGE = "Usage: <code>/tiers on</code> or <code>/tiers off</code>."


CLOSE_USAGE = "Usage: <code>/close 12</code> (the task number from /tasks)."
TASK_NOT_FOUND = "Can't find that task — check the number against /tasks."


# ---------------------------------------------------------------------------
# Help
# ---------------------------------------------------------------------------

def help_text(is_admin: bool) -> str:
    text = (
        "<b>MultiAgency task board</b>\n\n"
        "For contributors:\n"
        "• /start — join and pick your roles\n"
        "• /roles — change your roles\n"
        "• /mytasks — what you've claimed\n"
        "• /submit — hand in finished work\n"
        "• /profile — your track record and tier\n"
        "• /cancel — back out of any flow\n"
        "\nWork counts as complete only once the team accepts it against "
        "the task's definition of done.\n"
    )
    if is_admin:
        text += (
            "\nFor admins:\n"
            "• /newtask — post a task (guided, full spec)\n"
            "• /draft &lt;idea&gt; — have the AI agent draft a task for you\n"
            "• /tasks — task board with statuses\n"
            "• /contributors — roster with track records\n"
            "• /tiers on|off — toggle tier-gated claiming\n"
            "• /close &lt;id&gt; — stop new claims on a task\n"
            "\nRole-aware routing (in the group):\n"
            "• /task &lt;lane&gt; &lt;description&gt; — post a task and @-tag its lane\n"
            "• /claims &lt;id&gt; — review who claimed a task and their proof\n"
            "• /assign &lt;id&gt; @user — direct the task to one claimant\n"
            "• /setrole @user &lt;lane&gt; — register someone to a lane\n"
            "• /lanes — the current who-does-what map\n"
            "Contributors take routed tasks with /claim &lt;id&gt; &lt;proof&gt; — "
            "claiming flags interest; you make every assignment.\n"
            "\nReview happens on the submission messages you receive: "
            "accept, request changes, or route for amplification.\n"
            "\nThe AI agent watches the coordination group and proposes tasks "
            "when it spots work worth doing — you approve, edit, or discard. "
            "Nothing reaches contributors without your sign-off."
        )
    text += "\nQuestions? The team is around. 🤝"
    return text


GENERIC_ERROR = (
    "Something went sideways on our end — sorry about that. "
    "Try again in a moment; if it keeps happening, tell the team."
)


# ---------------------------------------------------------------------------
# Agentic layer — the AI teammate that drafts and proposes tasks
# ---------------------------------------------------------------------------

# Header lines that frame where a proposal came from.
_PROPOSAL_HEADERS = {
    "observe": "🤖 <b>I think this is worth a task.</b>",
    "brief": "🤖 <b>Here's the brief you asked for.</b>",
    "amplify": "🤖 <b>This looks worth amplifying.</b>",
}


def _draft_as_task(draft: dict) -> dict:
    """Adapt a proposal draft into the shape task_brief() expects."""
    return {
        "title": draft.get("title", ""),
        "details": draft.get("details", ""),
        "role": draft.get("role", ""),
        "reward": draft.get("reward", ""),
        "slots": draft.get("slots", 1),
        "deadline": draft.get("deadline"),
        "refs": draft.get("refs"),
        "specs": draft.get("specs"),
        "assets": draft.get("assets"),
        "dod": draft.get("dod"),
    }


def proposal_card(kind: str, draft: dict, rationale: str) -> str:
    """The proposal an admin sees, with the full drafted brief inline."""
    header = _PROPOSAL_HEADERS.get(kind, _PROPOSAL_HEADERS["observe"])
    why = f"\n<i>{esc(rationale)}</i>\n" if rationale else "\n"
    return (
        f"{header}{why}\n"
        f"{task_brief(_draft_as_task(draft))}\n\n"
        f"👥 <b>Role:</b> {role_label(draft.get('role', ''))}\n"
        f"🪑 <b>Slots:</b> {draft.get('slots', 1)}\n\n"
        "It's a draft — nothing goes to contributors until you say so. "
        "<b>Approve</b> to route it, <b>Edit</b> to tell me what to change, or "
        "<b>Discard</b>."
    )


PROPOSAL_APPROVE_BTN = "✅ Approve & route"
PROPOSAL_EDIT_BTN = "✏️ Edit"
PROPOSAL_DISCARD_BTN = "🗑 Discard"


def proposal_approved(task_id: int, sent: int) -> str:
    if sent == 0:
        return (
            f"Approved — task #{task_id} is open, but no contributors hold that "
            "role yet, so nobody was notified. It'll route once they join."
        )
    return (
        f"Approved ✅ Task #{task_id} is live — routed to {sent} "
        f"contributor{'s' if sent != 1 else ''} 📣"
    )


PROPOSAL_DISCARDED = "Discarded 🗑 — no worries, I'll keep watching for the next one."

PROPOSAL_GONE = "That draft's already been handled."

PROPOSAL_ASK_EDIT = (
    "What should I change? Tell me like you'd tell a teammate — "
    "e.g. <i>“make it 2 slots, raise the reward to 40 USDC, tighten the "
    "deadline to 24h.”</i> (/cancel to leave it as is.)"
)

AGENT_THINKING = "On it — drafting that now… 🤖"

AGENT_NO_DRAFT = (
    "I couldn't reach the reasoning model just now — give it another go in a "
    "moment. If it keeps happening, check the NEAR AI Cloud key."
)

AGENT_REVISE_FAILED = (
    "I couldn't apply that edit just now. Try rephrasing it, or Approve the "
    "current draft as-is."
)

DRAFT_USAGE = (
    "Tell me what to draft, like:\n"
    "<code>/draft a 60s recap video of the Korea meetup</code>\n"
    "<code>/draft a launch-day thread for the new vault</code>"
)

AGENT_DISABLED = (
    "The AI agent isn't switched on — set <code>NEAR_AI_API_KEY</code> in the "
    "environment to enable drafting. Everything else works without it."
)


# ---------------------------------------------------------------------------
# Role-aware routing flow (announce in group → claim w/ proof → assign)
# ---------------------------------------------------------------------------

def mention(contributor) -> str:
    """A group-pingable reference: @username, else a tg:// name-link."""
    uid = contributor["user_id"]
    if contributor["username"]:
        return f"@{contributor['username']}"
    name = esc(contributor["first_name"] or "contributor")
    return f'<a href="tg://user?id={uid}">{name}</a>'


def _handle(c) -> str:
    """A plain display handle for a contributor row."""
    return f"@{c['username']}" if c["username"] else esc(c["first_name"] or str(c["user_id"]))


def routed_task_usage() -> str:
    lanes = ", ".join(f"<code>{k}</code>" for k in config.ROLES)
    return (
        "Usage: <code>/task &lt;lane&gt; &lt;description&gt;</code>\n"
        f"Lanes: {lanes}\n"
        "e.g. <code>/task video 30s vertical recap of the Seoul meetup</code>"
    )


def unknown_lane(bad: str) -> str:
    lanes = ", ".join(f"<code>{k}</code>" for k in config.ROLES)
    return f"“{esc(bad)}” isn't a lane. Lanes: {lanes}"


def routed_task_announcement(task_id, lane, description, mentions) -> str:
    if mentions:
        who = f"\n\n👥 <b>{role_label(lane)}:</b> {' '.join(mentions)}"
    else:
        who = (f"\n\n👥 No one's registered for {role_label(lane)} yet — "
               "add people with /setrole.")
    return (
        f"📋 <b>Task #{task_id}</b> · {role_label(lane)}\n\n"
        f"{esc(description)}{who}\n\n"
        f"To take it, claim with proof of relevant work:\n"
        f"<code>/claim {task_id} &lt;link or short note&gt;</code>\n"
        "Claiming flags interest — an admin picks who it goes to."
    )


ROUTED_CLAIM_USAGE = (
    "Usage: <code>/claim &lt;task_id&gt; &lt;proof link or note&gt;</code>\n"
    "e.g. <code>/claim 5 https://youtu.be/… — my last edit for X</code>"
)

ROUTED_CLAIM_NEEDS_PROOF = (
    "A claim needs proof of work — a link or a short note on relevant work "
    "you've done. No proof, no claim.\n" + ROUTED_CLAIM_USAGE
)

ROUTED_TASK_NOT_FOUND = "No task with that number — check the announcement."

ROUTED_TASK_CLOSED_FOR_CLAIMS = (
    "That task is already assigned or wrapped up — it's not taking new claims."
)


def routed_claim_recorded(task_id) -> str:
    return (
        f"Claim in for task #{task_id} ✅ — pending admin review. "
        "If you're picked, I'll tag you here. Thanks for the proof of work."
    )


def routed_task_dm(task_id, lane, description) -> str:
    """The 1:1 copy of a routed task, delivered to each lane member's DM."""
    return (
        f"📋 <b>New {role_label(lane)} task · #{task_id}</b>\n\n"
        f"{esc(description)}\n\n"
        "Want it? Tap <b>Apply</b> below and send your proof of work — or use "
        f"<code>/claim {task_id} &lt;link or note&gt;</code>.\n"
        "Claiming flags your interest; an admin picks who it goes to."
    )


ROUTED_APPLY_BTN = "🙋 Apply with proof of work"

ROUTED_ASK_PROOF = (
    "Send a link or a short note about relevant work you've done — that's your "
    "proof of work, and it's what the admin reviews. (/cancel to stop.)"
)

ROUTED_APPLY_CLOSED = "That task isn't taking new claims anymore."


def routed_task_sent(count: int) -> str:
    if count == 0:
        return ("Posted ✅ — but nobody's registered for that lane yet, so no DMs "
                "went out. Add people with /setrole and they'll get the next one.")
    return (f"Posted ✅ — and DM'd it to {count} "
            f"{'person' if count == 1 else 'people'} in the lane.")


ROUTED_CLAIMS_USAGE = "Usage: <code>/claims &lt;task_id&gt;</code> — review who claimed a task."


def routed_claims_list(task, claims) -> str:
    if not claims:
        return (f"No claims yet on task #{task['id']} — {role_label(task['lane'])}.\n"
                f"<i>{esc(task['description'][:120])}</i>")
    lines = [
        f"<b>Claims on task #{task['id']}</b> · {role_label(task['lane'])}\n"
        f"<i>{esc(task['description'][:120])}</i>"
    ]
    for c in claims:
        flag = {"chosen": " ✅ chosen", "passed": " · passed"}.get(c["status"], "")
        lines.append(
            f"\n<b>{_handle(c)}</b>{flag} (<code>{c['user_id']}</code>)\n"
            f"   ↳ {esc(c['proof'])}"
        )
    lines.append(f"\n\nDirect it with <code>/assign {task['id']} @user</code>.")
    return "\n".join(lines)


ROUTED_ASSIGN_USAGE = (
    "Usage: <code>/assign &lt;task_id&gt; @user</code> (or reply to their message "
    "with <code>/assign &lt;task_id&gt;</code>). They must have claimed first."
)

ROUTED_ASSIGN_NOT_CLAIMANT = (
    "That person hasn't claimed this task — no proof of work on record. "
    "Pick someone from <code>/claims &lt;task_id&gt;</code>."
)

ROUTED_ASSIGN_ALREADY = "That task is already assigned."


def routed_assigned_group(task_id, assignee_mention, lane) -> str:
    return (
        f"✅ <b>Task #{task_id} assigned</b> · {role_label(lane)}\n\n"
        f"{assignee_mention}, it's yours — the team picked your claim. Go build. 🚀"
    )


def routed_assigned_admin(task_id, contributor) -> str:
    return (f"Task #{task_id} → {_handle(contributor)}. Their claim is chosen; "
            "the rest are passed.")


def setrole_usage() -> str:
    lanes = ", ".join(f"<code>{k}</code>" for k in config.ROLES)
    return (
        "Usage: <code>/setrole @user &lt;lane&gt;</code>, or reply to their message "
        f"with <code>/setrole &lt;lane&gt;</code>.\nLanes: {lanes}"
    )


SETROLE_UNKNOWN_USER = (
    "I don't know that user yet — they need to /start me once so I can tag them. "
    "Then try again (or reply to one of their messages)."
)


def setrole_done(contributor, lane) -> str:
    return (f"{_handle(contributor)} is now in the {role_label(lane)} lane — "
            "they'll be tagged on those tasks.")


def lane_map(rows_by_lane) -> str:
    out = ["<b>Who does what</b>\n"]
    for lane, people in rows_by_lane:
        handles = ", ".join(_handle(p) for p in people) or "—"
        out.append(f"\n<b>{role_label(lane)}</b>\n   {handles}")
    return "\n".join(out)
