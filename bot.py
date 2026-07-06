"""
MultiAgency Contributor Task-Routing Bot.

A live task board for MultiAgency contributors on Telegram:
  admins post tasks → the bot routes them to contributors by role →
  contributors claim (first-come-first-served), work, and submit →
  admins review → accepted work can be routed onward for amplification.

Run with:  python bot.py   (after setting BOT_TOKEN and ADMIN_IDS — see README)
"""

import logging
from datetime import datetime, timedelta, timezone
from warnings import filterwarnings

from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Update,
    BotCommand,
)
from telegram.error import TelegramError
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    ConversationHandler,
    MessageHandler,
    PicklePersistence,
    filters,
)
from telegram.warnings import PTBUserWarning

import agent
import config
import db
import messages as msg

logging.basicConfig(
    format="%(asctime)s %(name)s %(levelname)s: %(message)s", level=logging.INFO
)
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("multiagency")

# ConversationHandlers here mix message and callback states on purpose;
# silence PTB's advisory warning about per_message tracking.
filterwarnings(action="ignore", message=r".*CallbackQueryHandler", category=PTBUserWarning)

# Conversation states
(NT_TITLE, NT_ROLE, NT_REWARD, NT_SLOTS, NT_DEADLINE, NT_DETAILS, NT_REFS,
 NT_SPECS, NT_ASSETS, NT_DOD, NT_TIER, NT_CONFIRM) = range(12)
SUB_PICK, SUB_WORK = range(12, 14)
FB_TEXT = 14
AMP_REWARD, AMP_SLOTS, AMP_DEADLINE = range(15, 18)
PROP_EDIT = 18  # admin refining an agent-drafted proposal
RCLAIM_PROOF = 19  # contributor sending proof of work via the DM Apply button


def is_admin(user_id: int) -> bool:
    return user_id in config.ADMIN_IDS


def tiers_enabled() -> bool:
    """Runtime switch, flipped by admins with /tiers on|off."""
    default = "on" if config.TIERS_DEFAULT_ON else "off"
    return db.get_setting("tiers_enabled", default) == "on"


def user_tier(user_id: int) -> int:
    return config.tier_for(db.accepted_count(user_id))


def _parse_iso(value: str) -> datetime | None:
    try:
        return datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None


# ===========================================================================
# Contributor onboarding — /start and /roles
# ===========================================================================

def roles_keyboard(selected: list[str]) -> InlineKeyboardMarkup:
    """One toggle button per role, with a check mark on selected ones."""
    rows = []
    for key, label in config.ROLES.items():
        mark = "✅ " if key in selected else ""
        rows.append([InlineKeyboardButton(f"{mark}{label}", callback_data=f"role:{key}")])
    rows.append([InlineKeyboardButton("Done ✔️", callback_data="roles_done")])
    return InlineKeyboardMarkup(rows)


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    db.upsert_contributor(user.id, user.username, user.first_name)
    context.user_data["role_sel"] = db.get_roles(user.id)
    await update.message.reply_html(
        msg.welcome(user.first_name or "there"),
        reply_markup=roles_keyboard(context.user_data["role_sel"]),
    )


async def cmd_roles(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if not db.get_contributor(user.id):
        await update.message.reply_html(msg.NOT_ONBOARDED)
        return
    context.user_data["role_sel"] = db.get_roles(user.id)
    await update.message.reply_html(
        msg.EDIT_ROLES, reply_markup=roles_keyboard(context.user_data["role_sel"])
    )


async def cb_role_toggle(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    key = query.data.split(":", 1)[1]
    sel = context.user_data.setdefault("role_sel", db.get_roles(query.from_user.id))
    if key in sel:
        sel.remove(key)
    else:
        sel.append(key)
    await query.answer()
    try:
        await query.edit_message_reply_markup(reply_markup=roles_keyboard(sel))
    except TelegramError:
        pass  # message unchanged or too old to edit — nothing to do


async def cb_roles_done(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    user = query.from_user
    sel = context.user_data.get("role_sel", db.get_roles(user.id))
    if not sel:
        await query.answer("Pick at least one role first 🙂", show_alert=True)
        return
    db.upsert_contributor(user.id, user.username, user.first_name)
    db.set_roles(user.id, sel)
    await query.answer()
    await query.edit_message_text(
        msg.roles_updated(sel), parse_mode="HTML", reply_markup=None
    )


async def cmd_onboard(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    /onboard — posted in a group, drops a pitch with a deep-link button that
    opens a DM with the bot so people can register. Admin-only so random
    members can't spam it.
    """
    if not is_admin(update.effective_user.id):
        return  # stay silent in groups rather than scolding publicly
    button = InlineKeyboardMarkup([[
        InlineKeyboardButton(
            msg.GROUP_ONBOARD_BUTTON,
            url=f"https://t.me/{context.bot.username}?start=group",
        )
    ]])
    await update.effective_chat.send_message(
        msg.GROUP_ONBOARD, parse_mode="HTML", reply_markup=button
    )


async def cmd_dm_hint(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """DM-only command used in a group — point the person at the DM."""
    button = InlineKeyboardMarkup([[
        InlineKeyboardButton(
            msg.GROUP_DM_HINT_BUTTON,
            url=f"https://t.me/{context.bot.username}?start=group",
        )
    ]])
    await update.message.reply_text(msg.GROUP_DM_HINT, reply_markup=button)


# ===========================================================================
# Broadcasting task offers & keeping slot counters live
# ===========================================================================

def claim_keyboard(task_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton("🙋 Claim this task", callback_data=f"claim:{task_id}")]]
    )


async def send_asset(bot, chat_id: int, content_type: str, content: str) -> None:
    """Re-send a submitted file (by Telegram file_id) into a chat."""
    if content_type == "document":
        await bot.send_document(chat_id, content)
    elif content_type == "photo":
        await bot.send_photo(chat_id, content)
    elif content_type == "video":
        await bot.send_video(chat_id, content)


async def broadcast_task(bot, task) -> int:
    """
    Send a task offer (with the complete spec) to every contributor with the
    matching role — and, when tiers are on, a high enough tier. Amplification
    tasks carrying a file asset get the file attached after the offer.
    Returns how many contributors were reached.
    """
    slots_left = task["slots"] - db.claim_count(task["id"])
    tiers_on = tiers_enabled()
    text = msg.task_offer(task, slots_left, tiers_on)

    # For amplification tasks built from a file submission, fetch the asset.
    asset = None
    if task["source_submission_id"]:
        sub = db.get_submission(task["source_submission_id"])
        if sub and sub["content_type"] != "link":
            asset = (sub["content_type"], sub["content"])

    recipients = db.contributors_with_role(task["role"])
    if tiers_on and task["min_tier"] > 0:
        recipients = [p for p in recipients
                      if user_tier(p["user_id"]) >= task["min_tier"]]

    sent = 0
    for person in recipients:
        try:
            m = await bot.send_message(
                person["user_id"], text, parse_mode="HTML",
                reply_markup=claim_keyboard(task["id"]),
                disable_web_page_preview=True,
            )
            db.add_broadcast(task["id"], person["user_id"], m.message_id)
            if asset:
                await send_asset(bot, person["user_id"], *asset)
            sent += 1
        except TelegramError as e:
            # Contributor blocked the bot or deleted their account — skip them.
            log.info("Could not reach %s: %s", person["user_id"], e)
    return sent


async def refresh_broadcasts(bot, task_id: int) -> None:
    """Edit every broadcast copy of a task so slot counts stay honest."""
    task = db.get_task(task_id)
    if not task:
        return
    slots_left = task["slots"] - db.claim_count(task_id)
    open_for_claims = task["status"] == "open" and slots_left > 0
    if open_for_claims:
        text, markup = msg.task_offer(task, slots_left, tiers_enabled()), claim_keyboard(task_id)
    else:
        text, markup = msg.task_offer_closed(task), None
    for b in db.get_broadcasts(task_id):
        try:
            await bot.edit_message_text(
                text, chat_id=b["chat_id"], message_id=b["message_id"],
                parse_mode="HTML", reply_markup=markup,
                disable_web_page_preview=True,
            )
        except TelegramError:
            pass  # already edited to this text, or message was deleted


# ===========================================================================
# Claiming
# ===========================================================================

async def cb_claim(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    user = query.from_user
    task_id = int(query.data.split(":", 1)[1])
    task = db.get_task(task_id)

    if not task:
        await query.answer("This task no longer exists.", show_alert=True)
        return
    if not db.get_contributor(user.id):
        await query.answer("Send /start first so I know who you are 🙂", show_alert=True)
        return
    if task["role"] not in db.get_roles(user.id):
        await query.answer()
        await context.bot.send_message(user.id, msg.CLAIM_WRONG_ROLE, parse_mode="HTML")
        return
    if tiers_enabled() and task["min_tier"] > 0:
        accepted = db.accepted_count(user.id)
        if config.tier_for(accepted) < task["min_tier"]:
            needed = config.TIERS[task["min_tier"]][1]
            await query.answer()
            await context.bot.send_message(
                user.id,
                msg.claim_tier_locked(task["min_tier"], accepted, needed),
                parse_mode="HTML",
            )
            return

    result = db.try_claim(task_id, user.id)
    await query.answer()
    if result == "ok":
        db.upsert_contributor(user.id, user.username, user.first_name)
        await context.bot.send_message(
            user.id, msg.claim_confirmed(task), parse_mode="HTML"
        )
        await refresh_broadcasts(context.bot, task_id)
    elif result == "full":
        await context.bot.send_message(user.id, msg.CLAIM_FULL)
        await refresh_broadcasts(context.bot, task_id)  # fix a stale counter
    elif result == "already":
        await context.bot.send_message(user.id, msg.CLAIM_ALREADY)
    else:  # closed
        await context.bot.send_message(user.id, msg.CLAIM_CLOSED)


# ===========================================================================
# Agentic layer — observe the group, draft tasks, propose to an admin
# ===========================================================================
# The agent never routes a task itself. It drafts and posts a proposal with
# Approve / Edit / Discard buttons; only an admin's Approve creates a real task
# and broadcasts it through the existing flow.

def proposal_keyboard(prop_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(msg.PROPOSAL_APPROVE_BTN, callback_data=f"propok:{prop_id}")],
        [InlineKeyboardButton(msg.PROPOSAL_EDIT_BTN, callback_data=f"propedit:{prop_id}"),
         InlineKeyboardButton(msg.PROPOSAL_DISCARD_BTN, callback_data=f"propno:{prop_id}")],
    ])


async def post_proposal(bot, chat_id: int, prop_id: int, kind: str,
                        draft: dict, rationale: str):
    """Send a drafted brief to a chat with the approve/edit/discard controls."""
    return await bot.send_message(
        chat_id, msg.proposal_card(kind, draft, rationale),
        parse_mode="HTML", reply_markup=proposal_keyboard(prop_id),
        disable_web_page_preview=True,
    )


async def observe_group(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    Watch the coordination group. Buffer messages; once enough have accrued and
    the rate-limit window has passed, ask Claude whether the recent chatter
    warrants a task, and if so propose a draft to the group for admin approval.
    """
    if not config.agent_enabled() or config.COORD_GROUP_ID is None:
        return
    if update.effective_chat.id != config.COORD_GROUP_ID:
        return
    text = (update.message.text or "").strip()
    if not text:
        return

    who = update.effective_user.first_name or "someone"
    buf = context.bot_data.setdefault("agent_buffer", [])
    buf.append(f"{who}: {text}")
    del buf[:-60]  # keep memory bounded

    if len(buf) < config.AGENT_OBSERVE_EVERY:
        return

    # Rate limit: don't even call the model if we proposed too recently.
    last = _parse_iso(db.get_setting("agent_last_propose", ""))
    if last is not None:
        window = timedelta(minutes=config.AGENT_MIN_INTERVAL_MIN)
        if datetime.now(timezone.utc) - last < window:
            del buf[:-config.AGENT_OBSERVE_EVERY]  # trim, wait for the window
            return

    transcript = "\n".join(buf)
    context.bot_data["agent_buffer"] = []  # this window has been considered
    result = await agent.assess_and_draft(transcript)
    if not result:
        return
    prop_id = db.create_proposal("observe", result["draft"], result["rationale"])
    db.set_setting("agent_last_propose", datetime.now(timezone.utc).isoformat())
    try:
        await post_proposal(context.bot, config.COORD_GROUP_ID, prop_id,
                            "observe", result["draft"], result["rationale"])
    except TelegramError as e:
        log.warning("Could not post proposal to group: %s", e)


async def cmd_draft(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/draft <what you want> — admin asks the agent for a ready-to-post brief."""
    if not is_admin(update.effective_user.id):
        await update.message.reply_text(msg.ADMIN_ONLY)
        return
    if not config.agent_enabled():
        await update.message.reply_html(msg.AGENT_DISABLED)
        return
    instruction = " ".join(context.args).strip()
    if not instruction:
        await update.message.reply_html(msg.DRAFT_USAGE)
        return
    thinking = await update.message.reply_text(msg.AGENT_THINKING)
    result = await agent.draft_from_brief(instruction)
    if not result:
        await thinking.edit_text(msg.AGENT_NO_DRAFT)
        return
    prop_id = db.create_proposal(
        "brief", result["draft"], result["rationale"],
        created_by=update.effective_user.id,
    )
    try:
        await thinking.delete()
    except TelegramError:
        pass
    await post_proposal(context.bot, update.effective_chat.id,
                        prop_id, "brief", result["draft"], result["rationale"])


async def _route_proposal(bot, prop) -> tuple[int, int]:
    """Turn an approved proposal into a live task and broadcast it."""
    draft = db.proposal_draft(prop["id"])
    task_id = db.create_task(
        draft["title"], draft["details"], draft["role"], draft["reward"],
        int(draft["slots"]), prop["created_by"] or next(iter(config.ADMIN_IDS)),
        source_submission_id=prop["source_submission_id"],
        deadline=draft.get("deadline"), refs=draft.get("refs"),
        specs=draft.get("specs"), assets=draft.get("assets"),
        dod=draft.get("dod"), min_tier=0,
    )
    db.resolve_proposal(prop["id"], "approved", task_id=task_id)
    sent = await broadcast_task(bot, db.get_task(task_id))
    return task_id, sent


async def cb_prop_approve(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not is_admin(query.from_user.id):
        await query.answer(msg.ADMIN_ONLY, show_alert=True)
        return
    prop = db.get_proposal(int(query.data.split(":", 1)[1]))
    if not prop or prop["status"] != "pending":
        await query.answer(msg.PROPOSAL_GONE, show_alert=True)
        return
    await query.answer("Routing it…")
    task_id, sent = await _route_proposal(context.bot, prop)
    try:
        await query.edit_message_reply_markup(reply_markup=None)
    except TelegramError:
        pass
    await context.bot.send_message(
        query.message.chat_id, msg.proposal_approved(task_id, sent)
    )


async def cb_prop_discard(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not is_admin(query.from_user.id):
        await query.answer(msg.ADMIN_ONLY, show_alert=True)
        return
    prop = db.get_proposal(int(query.data.split(":", 1)[1]))
    if not prop or prop["status"] != "pending":
        await query.answer(msg.PROPOSAL_GONE, show_alert=True)
        return
    db.resolve_proposal(prop["id"], "discarded")
    await query.answer("Discarded")
    try:
        await query.edit_message_reply_markup(reply_markup=None)
    except TelegramError:
        pass
    await context.bot.send_message(query.message.chat_id, msg.PROPOSAL_DISCARDED)


async def cb_prop_edit(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    if not is_admin(query.from_user.id):
        await query.answer(msg.ADMIN_ONLY, show_alert=True)
        return ConversationHandler.END
    prop = db.get_proposal(int(query.data.split(":", 1)[1]))
    if not prop or prop["status"] != "pending":
        await query.answer(msg.PROPOSAL_GONE, show_alert=True)
        return ConversationHandler.END
    # Remember which card to update once the revision comes back.
    context.user_data["edit_prop_id"] = prop["id"]
    context.user_data["edit_card"] = (query.message.chat_id, query.message.message_id)
    await query.answer()
    # Ask (and expect the reply) in the same chat as the card, so the
    # ConversationHandler — which keys by chat + user — matches the answer.
    await query.message.reply_text(msg.PROPOSAL_ASK_EDIT, parse_mode="HTML")
    return PROP_EDIT


async def prop_edit_apply(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    prop_id = context.user_data.get("edit_prop_id")
    card = context.user_data.get("edit_card")
    prop = db.get_proposal(prop_id) if prop_id else None
    if not prop or prop["status"] != "pending" or not card:
        await update.message.reply_text(msg.PROPOSAL_GONE)
        context.user_data.pop("edit_prop_id", None)
        context.user_data.pop("edit_card", None)
        return ConversationHandler.END

    thinking = await update.message.reply_text(msg.AGENT_THINKING)
    current = db.proposal_draft(prop_id)
    result = await agent.revise_draft(current, update.message.text.strip())
    if not result:
        await thinking.edit_text(msg.AGENT_REVISE_FAILED)
        return PROP_EDIT  # let them try rephrasing

    db.update_proposal_draft(prop_id, result["draft"], result["rationale"])
    chat_id, message_id = card
    try:
        await context.bot.edit_message_text(
            msg.proposal_card(prop["kind"], result["draft"], result["rationale"]),
            chat_id=chat_id, message_id=message_id, parse_mode="HTML",
            reply_markup=proposal_keyboard(prop_id), disable_web_page_preview=True,
        )
    except TelegramError:
        # The original card couldn't be edited (deleted/too old) — repost it.
        await post_proposal(context.bot, chat_id, prop_id, prop["kind"],
                            result["draft"], result["rationale"])
    await thinking.edit_text("Updated the draft ✅ — take another look above.")
    context.user_data.pop("edit_prop_id", None)
    context.user_data.pop("edit_card", None)
    return ConversationHandler.END


async def suggest_amplification(context, task, sub) -> None:
    """After an accept, let the agent quietly suggest amplifying — for approval."""
    if not config.agent_enabled():
        return
    if task["source_submission_id"]:
        return  # don't amplify an amplification (no loops)
    if sub["content_type"] == "link":
        summary = f"a link: {sub['content']}"
    else:
        name = f" titled {sub['file_name']}" if sub["file_name"] else ""
        summary = f"a {sub['content_type']} file{name}"
    try:
        result = await agent.assess_amplification(task["title"], summary)
    except Exception as e:  # never let a suggestion break the accept flow
        log.warning("Amplification assessment failed: %s", e)
        return
    if not result:
        return
    prop_id = db.create_proposal(
        "amplify", result["draft"], result["rationale"],
        source_submission_id=sub["id"],
    )
    target = config.COORD_GROUP_ID
    try:
        if target is not None:
            await post_proposal(context.bot, target, prop_id, "amplify",
                                result["draft"], result["rationale"])
        else:
            for admin_id in config.ADMIN_IDS:
                await post_proposal(context.bot, admin_id, prop_id, "amplify",
                                    result["draft"], result["rationale"])
    except TelegramError as e:
        log.warning("Could not post amplification proposal: %s", e)


# ===========================================================================
# /newtask — guided task creation (admins)
# ===========================================================================

def skip_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton(msg.SKIP_BUTTON, callback_data="ntskip")]]
    )


async def cmd_newtask(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not is_admin(update.effective_user.id):
        await update.message.reply_text(msg.ADMIN_ONLY)
        return ConversationHandler.END
    context.user_data["nt"] = {}
    await update.message.reply_html(msg.NEW_TASK_TITLE)
    return NT_TITLE


async def nt_title(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data["nt"]["title"] = update.message.text.strip()
    rows = [
        [InlineKeyboardButton(label, callback_data=f"ntrole:{key}")]
        for key, label in config.ROLES.items()
    ]
    await update.message.reply_html(
        msg.NEW_TASK_ROLE, reply_markup=InlineKeyboardMarkup(rows)
    )
    return NT_ROLE


async def nt_role(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    context.user_data["nt"]["role"] = query.data.split(":", 1)[1]
    await query.answer()
    await query.edit_message_text(msg.NEW_TASK_REWARD, parse_mode="HTML")
    return NT_REWARD


async def nt_reward(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data["nt"]["reward"] = update.message.text.strip()
    await update.message.reply_html(msg.NEW_TASK_SLOTS)
    return NT_SLOTS


async def nt_slots(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    try:
        slots = int(update.message.text.strip())
        if slots < 1:
            raise ValueError
    except ValueError:
        await update.message.reply_html(msg.NEW_TASK_SLOTS_INVALID)
        return NT_SLOTS
    context.user_data["nt"]["slots"] = slots
    await update.message.reply_html(msg.NEW_TASK_DEADLINE)
    return NT_DEADLINE


async def nt_deadline(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data["nt"]["deadline"] = update.message.text.strip()
    await update.message.reply_html(msg.NEW_TASK_DETAILS)
    return NT_DETAILS


async def nt_details(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data["nt"]["details"] = update.message.text.strip()
    await update.message.reply_html(msg.NEW_TASK_REFS, reply_markup=skip_keyboard())
    return NT_REFS


# The three optional fields share a pattern: a text answer stores the value,
# the Skip button stores None; either way we move to the next step.

async def _nt_optional(update: Update, context: ContextTypes.DEFAULT_TYPE,
                       field: str, next_prompt: str, next_state: int,
                       next_has_skip: bool) -> int:
    if update.callback_query:
        await update.callback_query.answer()
        context.user_data["nt"][field] = None
        send = update.callback_query.message.reply_html
    else:
        context.user_data["nt"][field] = update.message.text.strip()
        send = update.message.reply_html
    await send(next_prompt, reply_markup=skip_keyboard() if next_has_skip else None)
    return next_state


async def nt_refs(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    return await _nt_optional(update, context, "refs",
                              msg.NEW_TASK_SPECS, NT_SPECS, True)


async def nt_specs(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    return await _nt_optional(update, context, "specs",
                              msg.NEW_TASK_ASSETS, NT_ASSETS, True)


async def nt_assets(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    return await _nt_optional(update, context, "assets",
                              msg.NEW_TASK_DOD, NT_DOD, False)


def tier_keyboard() -> InlineKeyboardMarkup:
    rows = []
    for i, (name, needed) in enumerate(config.TIERS):
        label = "Open to all" if i == 0 else f"{name} and up ({needed}+ accepted)"
        rows.append([InlineKeyboardButton(label, callback_data=f"nttier:{i}")])
    return InlineKeyboardMarkup(rows)


async def _nt_preview(context, send) -> int:
    nt = context.user_data["nt"]
    keyboard = InlineKeyboardMarkup([[
        InlineKeyboardButton("🚀 Post it", callback_data="ntpost"),
        InlineKeyboardButton("Cancel", callback_data="ntcancel"),
    ]])
    await send(msg.new_task_preview(nt, tiers_enabled()), reply_markup=keyboard)
    return NT_CONFIRM


async def nt_dod(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data["nt"]["dod"] = update.message.text.strip()
    if tiers_enabled():
        await update.message.reply_html(msg.NEW_TASK_TIER, reply_markup=tier_keyboard())
        return NT_TIER
    context.user_data["nt"]["min_tier"] = 0
    return await _nt_preview(context, update.message.reply_html)


async def nt_tier(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    context.user_data["nt"]["min_tier"] = int(query.data.split(":", 1)[1])
    await query.answer()
    return await _nt_preview(context, query.message.reply_html)


async def nt_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    if query.data == "ntcancel":
        await query.edit_message_text(msg.TASK_CANCELLED)
        context.user_data.pop("nt", None)
        return ConversationHandler.END
    nt = context.user_data.pop("nt")
    task_id = db.create_task(
        nt["title"], nt["details"], nt["role"], nt["reward"], nt["slots"],
        query.from_user.id, deadline=nt["deadline"], refs=nt.get("refs"),
        specs=nt.get("specs"), assets=nt.get("assets"), dod=nt["dod"],
        min_tier=nt.get("min_tier", 0),
    )
    sent = await broadcast_task(context.bot, db.get_task(task_id))
    await query.edit_message_text(msg.task_posted(task_id, sent))
    return ConversationHandler.END


# ===========================================================================
# /submit — contributors hand in work
# ===========================================================================

async def cmd_submit(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    user = update.effective_user
    if not db.get_contributor(user.id):
        await update.message.reply_html(msg.NOT_ONBOARDED)
        return ConversationHandler.END
    claims = db.user_submittable_claims(user.id)
    if not claims:
        await update.message.reply_text(msg.NOTHING_TO_SUBMIT)
        return ConversationHandler.END
    rows = [
        [InlineKeyboardButton(f"#{t['id']} — {t['title']}", callback_data=f"sp:{t['id']}")]
        for t in claims
    ]
    await update.message.reply_text(
        msg.PICK_TASK_TO_SUBMIT, reply_markup=InlineKeyboardMarkup(rows)
    )
    return SUB_PICK


async def sub_pick(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    task_id = int(query.data.split(":", 1)[1])
    task = db.get_task(task_id)
    claim = db.get_claim(task_id, query.from_user.id)
    if not task or not claim or claim["status"] != "active":
        # Guards against stale buttons and tasks the user never claimed.
        await query.answer("That task isn't open for your submission.", show_alert=True)
        return ConversationHandler.END
    context.user_data["submit_task_id"] = task_id
    await query.answer()
    await query.edit_message_text(msg.ask_for_work(task["title"]), parse_mode="HTML")
    return SUB_WORK


async def sub_work(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    m = update.message
    user = update.effective_user
    task_id = context.user_data.get("submit_task_id")
    task = db.get_task(task_id) if task_id else None
    claim = db.get_claim(task_id, user.id) if task else None
    if not task or not claim or claim["status"] != "active":
        await m.reply_text(msg.NOTHING_TO_SUBMIT)
        return ConversationHandler.END

    # Work out what they sent: a link/text, or a file of some kind.
    if m.document:
        ctype, content, fname = "document", m.document.file_id, m.document.file_name
    elif m.photo:
        ctype, content, fname = "photo", m.photo[-1].file_id, None
    elif m.video:
        ctype, content, fname = "video", m.video.file_id, m.video.file_name
    elif m.text:
        ctype, content, fname = "link", m.text.strip(), None
    else:
        await m.reply_html(msg.SUBMISSION_NOT_USABLE)
        return SUB_WORK

    sub_id = db.create_submission(task_id, user.id, ctype, content, fname)
    db.set_claim_status(task_id, user.id, "submitted")
    context.user_data.pop("submit_task_id", None)
    await m.reply_text(msg.SUBMISSION_RECEIVED)

    # Notify every admin, with review buttons on the notice.
    contributor = db.get_contributor(user.id)
    notice = msg.submission_notice(sub_id, task, contributor, ctype, content, fname)
    keyboard = InlineKeyboardMarkup([[
        InlineKeyboardButton("✅ Accept", callback_data=f"accept:{sub_id}"),
        InlineKeyboardButton("📝 Request changes", callback_data=f"changes:{sub_id}"),
    ]])
    for admin_id in config.ADMIN_IDS:
        try:
            await context.bot.send_message(
                admin_id, notice, parse_mode="HTML", reply_markup=keyboard,
                disable_web_page_preview=False,
            )
            if ctype != "link":
                await send_asset(context.bot, admin_id, ctype, content)
        except TelegramError as e:
            log.warning("Could not notify admin %s: %s", admin_id, e)
    return ConversationHandler.END


# ===========================================================================
# Review — accept / request changes (admins, via submission-notice buttons)
# ===========================================================================

async def cb_accept(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not is_admin(query.from_user.id):
        await query.answer(msg.ADMIN_ONLY, show_alert=True)
        return
    sub_id = int(query.data.split(":", 1)[1])
    sub = db.get_submission(sub_id)
    if not sub or sub["status"] != "pending":
        await query.answer("Already handled by the team.", show_alert=True)
        return
    task = db.get_task(sub["task_id"])
    db.set_submission_status(sub_id, "accepted")
    db.set_claim_status(sub["task_id"], sub["user_id"], "accepted")

    # When every slot has an accepted submission, the task is done.
    if db.accepted_submission_count(task["id"]) >= task["slots"]:
        db.set_task_status(task["id"], "done")
        await refresh_broadcasts(context.bot, task["id"])

    try:
        await context.bot.send_message(
            sub["user_id"], msg.work_accepted(task["title"], task["reward"]),
            parse_mode="HTML",
        )
    except TelegramError as e:
        log.warning("Could not notify contributor %s: %s", sub["user_id"], e)

    await query.answer("Accepted ✅")
    # Swap the review buttons for the amplification hand-off.
    amp = InlineKeyboardMarkup([[
        InlineKeyboardButton("📣 Route for amplification", callback_data=f"amp:{sub_id}")
    ]])
    try:
        await query.edit_message_reply_markup(reply_markup=amp)
    except TelegramError:
        pass
    await context.bot.send_message(
        query.from_user.id, msg.accepted_admin_note(sub_id), parse_mode="HTML"
    )
    # The agent may spot this as worth amplifying and draft it for approval.
    await suggest_amplification(context, task, sub)


async def cb_changes(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    if not is_admin(query.from_user.id):
        await query.answer(msg.ADMIN_ONLY, show_alert=True)
        return ConversationHandler.END
    sub_id = int(query.data.split(":", 1)[1])
    sub = db.get_submission(sub_id)
    if not sub or sub["status"] != "pending":
        await query.answer("Already handled by the team.", show_alert=True)
        return ConversationHandler.END
    context.user_data["feedback_sub_id"] = sub_id
    await query.answer()
    await context.bot.send_message(query.from_user.id, msg.ASK_FEEDBACK)
    return FB_TEXT


async def fb_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    sub_id = context.user_data.pop("feedback_sub_id", None)
    sub = db.get_submission(sub_id) if sub_id else None
    if not sub or sub["status"] != "pending":
        await update.message.reply_text("That submission was already handled.")
        return ConversationHandler.END
    task = db.get_task(sub["task_id"])
    db.set_submission_status(sub_id, "changes_requested")
    # Reopen the claim so the contributor can revise and resubmit.
    db.set_claim_status(sub["task_id"], sub["user_id"], "active")
    try:
        await context.bot.send_message(
            sub["user_id"],
            msg.changes_requested(task["title"], update.message.text.strip()),
            parse_mode="HTML",
        )
    except TelegramError as e:
        log.warning("Could not notify contributor %s: %s", sub["user_id"], e)
    await update.message.reply_html(msg.feedback_sent(task["title"]))
    return ConversationHandler.END


# ===========================================================================
# Amplification hand-off (admins, from an accepted submission)
# ===========================================================================

async def cb_amplify(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    if not is_admin(query.from_user.id):
        await query.answer(msg.ADMIN_ONLY, show_alert=True)
        return ConversationHandler.END
    sub_id = int(query.data.split(":", 1)[1])
    sub = db.get_submission(sub_id)
    if not sub or sub["status"] != "accepted":
        await query.answer("Only accepted work can be routed for amplification.",
                           show_alert=True)
        return ConversationHandler.END
    context.user_data["amp_sub_id"] = sub_id
    await query.answer()
    await context.bot.send_message(query.from_user.id, msg.AMPLIFY_REWARD)
    return AMP_REWARD


async def amp_reward(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data["amp_reward"] = update.message.text.strip()
    await update.message.reply_html(msg.AMPLIFY_SLOTS)
    return AMP_SLOTS


async def amp_slots(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    try:
        slots = int(update.message.text.strip())
        if slots < 1:
            raise ValueError
    except ValueError:
        await update.message.reply_html(msg.NEW_TASK_SLOTS_INVALID)
        return AMP_SLOTS
    context.user_data["amp_slots"] = slots
    await update.message.reply_html(msg.AMPLIFY_DEADLINE)
    return AMP_DEADLINE


async def amp_deadline(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    sub_id = context.user_data.pop("amp_sub_id", None)
    reward = context.user_data.pop("amp_reward", "")
    slots = context.user_data.pop("amp_slots", 1)
    sub = db.get_submission(sub_id) if sub_id else None
    if not sub:
        await update.message.reply_text(msg.GENERIC_ERROR)
        return ConversationHandler.END
    orig_task = db.get_task(sub["task_id"])

    task_id = db.create_task(
        title=f"Amplify: {orig_task['title']}",
        details=msg.amplify_details(orig_task, sub["content_type"], sub["content"]),
        role=config.AMPLIFY_ROLE,
        reward=reward,
        slots=slots,
        created_by=update.effective_user.id,
        source_submission_id=sub_id,
        deadline=update.message.text.strip(),
        dod=msg.AMPLIFY_DOD,
    )
    sent = await broadcast_task(context.bot, db.get_task(task_id))
    await update.message.reply_text(msg.task_posted(task_id, sent))
    return ConversationHandler.END


# ===========================================================================
# Role-aware routing flow — /task, /claim, /claims, /assign, /setrole, /lanes
# ===========================================================================
# An admin-directed lifecycle that runs alongside the slot-based board. The bot
# announces to the group and @-tags a lane; contributors claim with proof of
# work; an admin directs the task to one chosen claimant. The bot never
# auto-assigns — that admin approval is the gate.

def _resolve_target(update: Update, context: ContextTypes.DEFAULT_TYPE,
                    arg: str | None) -> "db.sqlite3.Row | None":
    """A contributor from a reply-to (preferred) or an @username argument."""
    reply = update.message.reply_to_message
    if reply and reply.from_user:
        u = reply.from_user
        db.upsert_contributor(u.id, u.username, u.first_name)
        return db.get_contributor(u.id)
    if arg:
        return db.get_contributor_by_username(arg)
    return None


def routed_apply_keyboard(task_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton(msg.ROUTED_APPLY_BTN, callback_data=f"rclaim:{task_id}")]]
    )


def _task_id_arg(args) -> int | None:
    """The task number from the first arg, tolerant of '#2', 'task_2', or '2'."""
    if not args:
        return None
    digits = "".join(ch for ch in args[0] if ch.isdigit())
    return int(digits) if digits else None


async def cmd_task(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update.effective_user.id):
        await update.message.reply_text(msg.ADMIN_ONLY)
        return
    # Split off the command and lane, but keep the description verbatim — its
    # line breaks and links matter — so maxsplit=2 leaves the rest untouched.
    parts = (update.message.text or "").split(None, 2)
    if len(parts) < 3:
        await update.message.reply_html(msg.routed_task_usage())
        return
    lane = parts[1].lower().lstrip("#")
    if lane not in config.ROLES:
        await update.message.reply_html(msg.unknown_lane(lane))
        return
    description = parts[2].strip()
    task_id = db.create_routed_task(
        description, lane, update.effective_user.id,
        chat_id=update.effective_chat.id,
    )
    people = db.contributors_with_role(lane)
    # Announce in the group, @-tagging the lane…
    announce = await update.effective_chat.send_message(
        msg.routed_task_announcement(task_id, lane, description,
                                     [msg.mention(p) for p in people]),
        parse_mode="HTML", disable_web_page_preview=True,
    )
    db.set_routed_task_announcement(task_id, update.effective_chat.id, announce.message_id)
    # …and DM it to each lane member with a one-tap Apply button.
    dm_text = msg.routed_task_dm(task_id, lane, description)
    dm_keyboard = routed_apply_keyboard(task_id)
    dmed = 0
    for person in people:
        try:
            await context.bot.send_message(
                person["user_id"], dm_text, parse_mode="HTML",
                reply_markup=dm_keyboard, disable_web_page_preview=True,
            )
            dmed += 1
        except TelegramError as e:
            # Blocked the bot or never opened a DM — the group post still reaches them.
            log.info("Could not DM routed task to %s: %s", person["user_id"], e)
    await update.message.reply_html(msg.routed_task_sent(dmed))


async def cmd_claim_task(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    task_id = _task_id_arg(context.args)
    if task_id is None:
        await update.message.reply_html(msg.ROUTED_CLAIM_USAGE)
        return
    proof = " ".join(context.args[1:]).strip()
    if not proof:
        await update.message.reply_html(msg.ROUTED_CLAIM_NEEDS_PROOF)
        return
    task = db.get_routed_task(task_id)
    if not task:
        await update.message.reply_html(msg.ROUTED_TASK_NOT_FOUND)
        return
    if task["status"] not in ("open", "claimed"):
        await update.message.reply_html(msg.ROUTED_TASK_CLOSED_FOR_CLAIMS)
        return
    db.upsert_contributor(user.id, user.username, user.first_name)
    db.upsert_routed_claim(task_id, user.id, proof)
    if task["status"] == "open":
        db.set_routed_task_status(task_id, "claimed")
    await update.message.reply_html(msg.routed_claim_recorded(task_id))


async def cmd_claims(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update.effective_user.id):
        await update.message.reply_text(msg.ADMIN_ONLY)
        return
    task_id = _task_id_arg(context.args)
    if task_id is None:
        await update.message.reply_html(msg.ROUTED_CLAIMS_USAGE)
        return
    task = db.get_routed_task(task_id)
    if not task:
        await update.message.reply_html(msg.ROUTED_TASK_NOT_FOUND)
        return
    await update.message.reply_html(
        msg.routed_claims_list(task, db.routed_claims_for(task["id"])),
        disable_web_page_preview=True,
    )


async def cmd_assign(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update.effective_user.id):
        await update.message.reply_text(msg.ADMIN_ONLY)
        return
    task_id = _task_id_arg(context.args)
    if task_id is None:
        await update.message.reply_html(msg.ROUTED_ASSIGN_USAGE)
        return
    task = db.get_routed_task(task_id)
    if not task:
        await update.message.reply_html(msg.ROUTED_TASK_NOT_FOUND)
        return
    if task["status"] in ("assigned", "submitted", "done"):
        await update.message.reply_html(msg.ROUTED_ASSIGN_ALREADY)
        return
    target = _resolve_target(
        update, context, context.args[1] if len(context.args) > 1 else None
    )
    if not target:
        await update.message.reply_html(msg.ROUTED_ASSIGN_USAGE)
        return
    if not db.get_routed_claim(task["id"], target["user_id"]):
        await update.message.reply_html(msg.ROUTED_ASSIGN_NOT_CLAIMANT)
        return
    db.assign_routed_task(task["id"], target["user_id"])
    chat_id = task["chat_id"] or update.effective_chat.id
    try:
        await context.bot.send_message(
            chat_id,
            msg.routed_assigned_group(task["id"], msg.mention(target), task["lane"]),
            parse_mode="HTML",
        )
    except TelegramError as e:
        log.warning("Could not announce assignment: %s", e)
    await update.message.reply_html(msg.routed_assigned_admin(task["id"], target))


async def cmd_setrole(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update.effective_user.id):
        await update.message.reply_text(msg.ADMIN_ONLY)
        return
    args = context.args
    if update.message.reply_to_message and args:      # reply form: /setrole <lane>
        lane = args[0].lower().lstrip("#")
        target = _resolve_target(update, context, None)
    elif len(args) >= 2:                              # @user form: /setrole @user <lane>
        lane = args[1].lower().lstrip("#")
        target = db.get_contributor_by_username(args[0])
    else:
        await update.message.reply_html(msg.setrole_usage())
        return
    if lane not in config.ROLES:
        await update.message.reply_html(msg.unknown_lane(lane))
        return
    if not target:
        await update.message.reply_html(msg.SETROLE_UNKNOWN_USER)
        return
    db.add_lane(target["user_id"], lane)
    await update.message.reply_html(msg.setrole_done(target, lane))


async def cmd_lanes(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update.effective_user.id):
        await update.message.reply_text(msg.ADMIN_ONLY)
        return
    rows = [(lane, db.contributors_with_role(lane)) for lane in config.ROLES]
    await update.message.reply_html(msg.lane_map(rows))


async def cb_routed_apply(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """DM Apply button → ask the contributor for their proof of work."""
    query = update.callback_query
    task_id = int(query.data.split(":", 1)[1])
    task = db.get_routed_task(task_id)
    if not task:
        await query.answer(msg.ROUTED_TASK_NOT_FOUND, show_alert=True)
        return ConversationHandler.END
    if task["status"] not in ("open", "claimed"):
        await query.answer(msg.ROUTED_APPLY_CLOSED, show_alert=True)
        return ConversationHandler.END
    context.user_data["rclaim_task_id"] = task_id
    await query.answer()
    # The button lives in the contributor's DM, so this prompt and their reply
    # both land in that DM — the conversation keys cleanly to (DM, user).
    await query.message.reply_text(msg.ROUTED_ASK_PROOF)
    return RCLAIM_PROOF


async def routed_proof(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    task_id = context.user_data.get("rclaim_task_id")
    task = db.get_routed_task(task_id) if task_id else None
    if not task:
        await update.message.reply_html(msg.ROUTED_TASK_NOT_FOUND)
        return ConversationHandler.END
    proof = (update.message.text or "").strip()
    if not proof:
        await update.message.reply_html(msg.ROUTED_CLAIM_NEEDS_PROOF)
        return RCLAIM_PROOF
    if task["status"] not in ("open", "claimed"):
        await update.message.reply_html(msg.ROUTED_TASK_CLOSED_FOR_CLAIMS)
        context.user_data.pop("rclaim_task_id", None)
        return ConversationHandler.END
    user = update.effective_user
    db.upsert_contributor(user.id, user.username, user.first_name)
    db.upsert_routed_claim(task_id, user.id, proof)
    if task["status"] == "open":
        db.set_routed_task_status(task_id, "claimed")
    context.user_data.pop("rclaim_task_id", None)
    await update.message.reply_html(msg.routed_claim_recorded(task_id))
    return ConversationHandler.END


# ===========================================================================
# Status views, close, help, cancel
# ===========================================================================

async def cmd_mytasks(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    claims = db.user_claims(update.effective_user.id)
    if not claims:
        await update.message.reply_text(msg.NO_MY_TASKS)
        return
    text = msg.MYTASKS_HEADER + "".join(msg.mytasks_line(t) for t in claims)
    await update.message.reply_html(text)


async def cmd_tasks(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update.effective_user.id):
        await update.message.reply_text(msg.ADMIN_ONLY)
        return
    tasks = db.list_tasks_with_counts()
    if not tasks:
        await update.message.reply_text(msg.NO_TASKS_YET)
        return
    text = msg.TASKS_HEADER + "".join(msg.tasks_line(t) for t in tasks)
    await update.message.reply_html(text)


async def cmd_close(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update.effective_user.id):
        await update.message.reply_text(msg.ADMIN_ONLY)
        return
    if not context.args or not context.args[0].isdigit():
        await update.message.reply_html(msg.CLOSE_USAGE)
        return
    task_id = int(context.args[0])
    if not db.get_task(task_id):
        await update.message.reply_text(msg.TASK_NOT_FOUND)
        return
    db.set_task_status(task_id, "closed")
    await refresh_broadcasts(context.bot, task_id)
    await update.message.reply_text(msg.task_closed_admin(task_id))


async def cmd_profile(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """A contributor's own track record: accepted work, changes, rate, tier."""
    user = update.effective_user
    contributor = db.get_contributor(user.id)
    if not contributor:
        await update.message.reply_html(msg.NOT_ONBOARDED)
        return
    stats = db.contributor_stats(user.id)
    tier = config.tier_for(stats["accepted"])
    await update.message.reply_html(
        msg.profile(contributor, stats, tier, tiers_enabled())
    )


async def cmd_contributors(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Admin roster: every contributor with their track record and tier."""
    if not is_admin(update.effective_user.id):
        await update.message.reply_text(msg.ADMIN_ONLY)
        return
    people = db.all_contributors()
    if not people:
        await update.message.reply_text("No contributors yet — share /onboard in your groups.")
        return
    tiers_on = tiers_enabled()
    text = msg.contributors_header(tiers_on)
    for c in people:
        stats = db.contributor_stats(c["user_id"])
        text += msg.contributor_line(c, stats, config.tier_for(stats["accepted"]), tiers_on)
    await update.message.reply_html(text)


async def cmd_tiers(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/tiers on|off — admin switch for tier-gated claiming."""
    if not is_admin(update.effective_user.id):
        await update.message.reply_text(msg.ADMIN_ONLY)
        return
    arg = (context.args[0].lower() if context.args else "")
    if arg not in ("on", "off"):
        state = "on" if tiers_enabled() else "off"
        await update.message.reply_html(
            f"Tiers are currently <b>{state}</b>.\n{msg.TIERS_USAGE}"
        )
        return
    db.set_setting("tiers_enabled", arg)
    await update.message.reply_html(msg.tiers_toggled(arg == "on"))


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_html(msg.help_text(is_admin(update.effective_user.id)))


async def cmd_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    for key in ("nt", "submit_task_id", "feedback_sub_id", "amp_sub_id",
                "amp_reward", "amp_slots", "edit_prop_id", "edit_card",
                "rclaim_task_id"):
        context.user_data.pop(key, None)
    await update.message.reply_text(msg.FLOW_CANCELLED)
    return ConversationHandler.END


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    log.error("Update caused an error", exc_info=context.error)
    if isinstance(update, Update) and update.effective_chat:
        try:
            await context.bot.send_message(update.effective_chat.id, msg.GENERIC_ERROR)
        except TelegramError:
            pass


async def post_init(app: Application) -> None:
    """Register the command menu Telegram shows in the chat UI."""
    await app.bot.set_my_commands([
        BotCommand("start", "Join and pick your roles"),
        BotCommand("mytasks", "See your claimed tasks"),
        BotCommand("submit", "Hand in finished work"),
        BotCommand("profile", "Your track record and tier"),
        BotCommand("roles", "Change your roles"),
        BotCommand("help", "How this bot works"),
        BotCommand("cancel", "Back out of the current flow"),
    ])
    log.info("Bot is up. Admins: %s", sorted(config.ADMIN_IDS))
    if config.agent_enabled():
        where = (f"group {config.COORD_GROUP_ID}" if config.COORD_GROUP_ID
                 else "on-demand only (no COORD_GROUP_ID set)")
        log.info("Agent enabled (model=%s) — watching %s",
                 config.NEAR_AI_MODEL, where)
    else:
        log.info("Agent disabled (no NEAR_AI_API_KEY) — running without it.")


# ===========================================================================
# Wiring
# ===========================================================================

def main() -> None:
    config.validate()
    db.init()

    # Persist conversation state and drafts to disk, so an in-progress
    # /newtask (or any other flow) survives bot restarts and redeploys.
    persistence = PicklePersistence(filepath=config.STATE_PATH)
    app = (
        ApplicationBuilder()
        .token(config.BOT_TOKEN)
        .persistence(persistence)
        .post_init(post_init)
        .build()
    )
    cancel = CommandHandler("cancel", cmd_cancel)
    text_only = filters.TEXT & ~filters.COMMAND
    # Interactive flows live in the bot's DM; groups only get /onboard.
    private = filters.ChatType.PRIVATE

    # Guided task creation (admins)
    app.add_handler(ConversationHandler(
        entry_points=[CommandHandler("newtask", cmd_newtask, filters=private)],
        states={
            NT_TITLE: [MessageHandler(text_only, nt_title)],
            NT_ROLE: [CallbackQueryHandler(nt_role, pattern=r"^ntrole:")],
            NT_REWARD: [MessageHandler(text_only, nt_reward)],
            NT_SLOTS: [MessageHandler(text_only, nt_slots)],
            NT_DEADLINE: [MessageHandler(text_only, nt_deadline)],
            NT_DETAILS: [MessageHandler(text_only, nt_details)],
            NT_REFS: [MessageHandler(text_only, nt_refs),
                      CallbackQueryHandler(nt_refs, pattern=r"^ntskip$")],
            NT_SPECS: [MessageHandler(text_only, nt_specs),
                       CallbackQueryHandler(nt_specs, pattern=r"^ntskip$")],
            NT_ASSETS: [MessageHandler(text_only, nt_assets),
                        CallbackQueryHandler(nt_assets, pattern=r"^ntskip$")],
            NT_DOD: [MessageHandler(text_only, nt_dod)],
            NT_TIER: [CallbackQueryHandler(nt_tier, pattern=r"^nttier:")],
            NT_CONFIRM: [CallbackQueryHandler(nt_confirm, pattern=r"^nt(post|cancel)$")],
        },
        fallbacks=[cancel],
        name="newtask", persistent=True,
    ))

    # Work submission (contributors)
    app.add_handler(ConversationHandler(
        entry_points=[CommandHandler("submit", cmd_submit, filters=private)],
        states={
            SUB_PICK: [CallbackQueryHandler(sub_pick, pattern=r"^sp:")],
            SUB_WORK: [MessageHandler(
                (text_only | filters.Document.ALL | filters.PHOTO | filters.VIDEO),
                sub_work,
            )],
        },
        fallbacks=[cancel],
        name="submit", persistent=True,
    ))

    # Request-changes feedback (admins)
    app.add_handler(ConversationHandler(
        entry_points=[CallbackQueryHandler(cb_changes, pattern=r"^changes:")],
        states={FB_TEXT: [MessageHandler(text_only, fb_text)]},
        fallbacks=[cancel],
        name="feedback", persistent=True,
    ))

    # Amplification hand-off (admins)
    app.add_handler(ConversationHandler(
        entry_points=[CallbackQueryHandler(cb_amplify, pattern=r"^amp:")],
        states={
            AMP_REWARD: [MessageHandler(text_only, amp_reward)],
            AMP_SLOTS: [MessageHandler(text_only, amp_slots)],
            AMP_DEADLINE: [MessageHandler(text_only, amp_deadline)],
        },
        fallbacks=[cancel],
        name="amplify", persistent=True,
    ))

    # Editing an agent-drafted proposal (admins)
    app.add_handler(ConversationHandler(
        entry_points=[CallbackQueryHandler(cb_prop_edit, pattern=r"^propedit:")],
        states={PROP_EDIT: [MessageHandler(text_only, prop_edit_apply)]},
        fallbacks=[cancel],
        name="proposal_edit", persistent=True,
    ))

    # Applying to a routed task via the DM Apply button (contributors)
    app.add_handler(ConversationHandler(
        entry_points=[CallbackQueryHandler(cb_routed_apply, pattern=r"^rclaim:")],
        states={RCLAIM_PROOF: [MessageHandler(text_only, routed_proof)]},
        fallbacks=[cancel],
        name="routed_apply", persistent=True,
    ))

    # Simple commands and standalone buttons
    app.add_handler(CommandHandler("start", cmd_start, filters=private))
    app.add_handler(CommandHandler("roles", cmd_roles, filters=private))
    app.add_handler(CommandHandler("mytasks", cmd_mytasks, filters=private))
    app.add_handler(CommandHandler("tasks", cmd_tasks, filters=private))
    app.add_handler(CommandHandler("close", cmd_close, filters=private))
    app.add_handler(CommandHandler("profile", cmd_profile, filters=private))
    app.add_handler(CommandHandler("contributors", cmd_contributors, filters=private))
    app.add_handler(CommandHandler("tiers", cmd_tiers, filters=private))
    app.add_handler(CommandHandler("help", cmd_help))
    # /draft works in the group or a DM (admin-only inside the handler).
    app.add_handler(CommandHandler("draft", cmd_draft))
    # Role-aware routing flow. No private filter — these run in the group
    # (announce + @-tag there); admin-only ones are guarded inside the handler.
    app.add_handler(CommandHandler("task", cmd_task))
    app.add_handler(CommandHandler("claim", cmd_claim_task))
    app.add_handler(CommandHandler("claims", cmd_claims))
    app.add_handler(CommandHandler("assign", cmd_assign))
    app.add_handler(CommandHandler("setrole", cmd_setrole))
    app.add_handler(CommandHandler("lanes", cmd_lanes))
    # /onboard works anywhere (it's meant for groups); "onbaord" alias
    # included so the common typo still lands.
    app.add_handler(CommandHandler(["onboard", "onbaord"], cmd_onboard))
    # DM-only commands used in a group get a pointer instead of silence.
    app.add_handler(CommandHandler(
        ["start", "roles", "mytasks", "submit", "newtask", "tasks", "close",
         "profile", "contributors", "tiers"],
        cmd_dm_hint, filters=~filters.ChatType.PRIVATE,
    ))
    app.add_handler(cancel)
    app.add_handler(CallbackQueryHandler(cb_role_toggle, pattern=r"^role:"))
    app.add_handler(CallbackQueryHandler(cb_roles_done, pattern=r"^roles_done$"))
    app.add_handler(CallbackQueryHandler(cb_claim, pattern=r"^claim:"))
    app.add_handler(CallbackQueryHandler(cb_accept, pattern=r"^accept:"))
    # Agent proposal controls (approve / discard; edit is a conversation above)
    app.add_handler(CallbackQueryHandler(cb_prop_approve, pattern=r"^propok:"))
    app.add_handler(CallbackQueryHandler(cb_prop_discard, pattern=r"^propno:"))

    # The agent's ears in the coordination group. Group 1 so it observes
    # without consuming updates other handlers need.
    if config.COORD_GROUP_ID is not None:
        app.add_handler(
            MessageHandler(
                filters.Chat(config.COORD_GROUP_ID) & text_only,
                observe_group,
            ),
            group=1,
        )

    app.add_error_handler(on_error)

    log.info("Starting polling…")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
