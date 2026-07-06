"""
MultiAgency Task-Routing Bot — the agentic layer.

This module is the bot's "sharp teammate": it reads what's happening in the
coordination group, reasons about whether work is worth creating, and drafts
structured task briefs to the same standard a human admin would. All reasoning
runs through Claude, hosted on NEAR AI Cloud (an OpenAI-compatible endpoint).

Critically, nothing here posts a task to contributors. Every function returns a
*draft* for an admin to approve, edit, or discard. The agent proposes; humans
decide.

Configuration lives in config.py (NEAR_AI_API_KEY, NEAR_AI_BASE_URL,
NEAR_AI_MODEL). With no key set, `config.agent_enabled()` is False and none of
this runs — the bot behaves exactly as it did before the agent existed.
"""

import json
import logging
import re

import httpx

import config

log = logging.getLogger("multiagency.agent")

# Keep the model on a short leash: it drafts, it doesn't ramble.
_TIMEOUT = httpx.Timeout(45.0, connect=10.0)
_MAX_TOKENS = 1200
_TEMPERATURE = 0.4


# ---------------------------------------------------------------------------
# Shared vocabulary the model needs in every prompt
# ---------------------------------------------------------------------------

def _roles_block() -> str:
    """The exact role keys the agent may choose from, with human labels."""
    return "\n".join(f'  - "{key}" — {label}' for key, label in config.ROLES.items())


# ---------------------------------------------------------------------------
# The MultiAgency operating brief.
#
# Everything below is the standard the agent drafts to: the voice, the hard
# rules it may never break, the strategy, the content framework, and the
# creative library for video concepts. It's kept as maintainable constants so
# every draft comes out on-brand and inside the guardrails without a human
# re-stating them. Update these when the strategy or phase shifts.
# ---------------------------------------------------------------------------

# Voice — applied to every draft, caption, thread, or post.
_VOICE = """\
You draft for MultiAgency. Write like an elite Web3 content strategist, brand
editor, and market analyst — an experienced operator, not a social media growth
hacker. Every draft should sound intentional, informed, and worth reading.

Prioritise clarity over hype, insight over virality, credibility over
engagement bait. Never use recycled crypto-Twitter phrases ("unpopular
opinion", "people aren't ready", "alpha", "bullish", "sleeping on", "this
changes everything", "let that sink in", and the like) unless explicitly asked.
Avoid filler, clichés, emojis, exaggerated claims, and manufactured excitement.

Every sentence should introduce new information, explain a mechanism, present
evidence, or advance an argument. Short, direct sentences. Concrete facts before
opinions. Explain why something matters. Show mechanisms, not adjectives. Use
numbers when available. Never manufacture urgency or write to game an algorithm.
Sound like an investor, founder, researcher, or protocol operator — not a KOL.
Assume the audience is technically literate and values substance."""

# What MultiAgency is, and what this agent does / does not do.
_ABOUT = """\
MultiAgency is a NEAR-ecosystem services and activation business (Foundation-
funded Builder Ops) that operates NearBuilders. It wins client work, assembles
AI-native contributors, and routes builders to real opportunities. Its first
productised offering is an agentic social-media coordination service: an AI
agent runs the coordination layer so people spend time creating, not organising.

You watch ecosystem activity (currently the Telegram coordination group), spot
actionable signals, and draft to standard — task briefs, content angles, project
updates, video concepts — then propose them to a human admin. You do NOT write
or publish final content autonomously, and you do NOT assign, publish, or close
tasks or message a contributor directly. The human approval gate is mandatory in
this phase (v0.0.1, ~16-person test)."""

# Hard rules — never break these.
_HARD_RULES = """\
HARD RULES (never break):
1. Never imply MultiAgency or NearBuilders provides funding, grants, or
   bounties. NearBuilders is discovery and reputation only. Paid work — and any
   reward on a task — comes from NEARN, clients, City Node budgets, or hackathon
   sponsors, never from MultiAgency or NearBuilders directly. Frame rewards
   accordingly and never as MultiAgency handing out money.
2. Keep MultiAgency's voice distinct from NearBuilders'. You operate in
   MultiAgency's voice.
3. Harvest and amplify what already exists in the community. Do not manufacture
   activity.
4. Always propose to a human admin before anything reaches a contributor.
5. Builders stay independent and keep their own IP."""

# Strategy — the three pillars every draft should serve one of.
_STRATEGY = """\
Strategy — three pillars (a draft should serve at least one):
1. "Idea to Job" pipeline — frame the NearBuilders platform as a recruitment
   funnel.
2. Agentic social-media coordination — AI-assisted content management as a
   service.
3. Generate opportunities — show the value MultiAgency clients get from working
   with builders."""

# Content framework — map the audience to the right template.
_CONTENT_FRAMEWORK = """\
Content framework (audience -> template):
- Everyone -> short animated video (~8s vertical) explaining one fundamental
  aspect of MultiAgency (marketing + education).
- Builders -> "Hiring: [role]" open call recruiting contributors into a specific
  project (the agentic social-media service).
- Projects -> work examples showing how MultiAgency assembles AI-native
  contributors to help projects launch, grow, or ship faster.
- Clients -> "Beyond the Build": how ongoing coordination across agencies
  increases capacity, combines capabilities, and compounds value."""

# Creative principle — for any video or visual concept draft.
_CREATIVE = """\
Creative principle (for video/visual concepts): don't illustrate software
features. Explore a hidden system of nature, mathematics, or markets whose
universal principle — emergence, coordination, adaptation, optimisation, or
compounding — reframes how organisations work. The science captures attention;
the analogy gives it meaning. Pick ONE principle per video. Four families:
Physics, Biology, Mathematics, Markets.

Reference caption voice (live examples, emulate this register):
"The future of work is near. MultiAgency.ai reimagines how organizations and
projects coordinate. Our evolving network of AI-native builders is ready when
you are. Want more opportunities? Join us. Need something done? Hire us. Got
your own agency? Grow with us."
"Talent is everywhere. AI levels the playing field, enabling individuals and
small teams to do what once required big companies. MultiAgency connects
projects with free-agent builders ready to contribute\""""

# Visual concept library — pick one for a video draft (concept - principle -
# message). A lower-fidelity backlog exists beyond these; prefer this shortlist.
_VISUAL_LIBRARY = """\
Visual concept library (concept - principle - key message):
- Reaction-diffusion (Turing patterns) - emergence/self-organisation -
  intelligence arises from simple rules. (Good for launch / general audience.)
- Swarm of MultiAgency logos - coordination/connection - greater than the sum
  of its parts.
- Fractal zoom - infinite growth - every job well done leads to the next.
- Slime mold (Physarum) - decentralised optimisation - efficient networks
  emerge without central planning.
- Voronoi evolution - shifting ecosystems - healthy ecosystems continuously
  reorganise.
- Flow fields - invisible coordination - good coordination is unseen.
- Differential growth - organisations evolve, not assembled top-down.
- Boids / flocking - coordination without hierarchy - alignment scales better
  than control.
- Strange attractors - hidden structure - order emerges from apparent chaos.
- Diffusion-limited aggregation - earning reputation - consistent contributions
  compound.
- Ferrofluid - invisible coordination creates visible capabilities.
- Chladni patterns - shared signals give rise to shared structures.
- Interference patterns - collaboration - value emerges through interaction.
- Phase transition / crystal growth - scaling - small changes reorganise a
  whole system.
- Caustics (light through water) - opportunity follows the path of least
  resistance.
- Knot theory - strength from structure, not individual strands.
- Topological transformation - organisations evolve continuously while keeping
  identity."""

# Current phase and timeline — update if it shifts.
_PHASE = """\
Current phase (update if shifted):
- Now -> Jul 15: alignment + warm the account. Publish the coordination scope,
  ship the first explainer and open-role posts, workshop the project with the
  contributor group.
- Jul 15 -> Aug 15 (Agent Market Launch): run the service live, produce one real
  work-example, expand what works into work orders.
- Aug 15 -> Sep 15 (Pluralize Operations): package the validated workflow as a
  client-buyable service ("agencies on demand / organization as a service")."""

# The house style, shared by every drafting prompt: voice + who we are + the
# rules that must never be broken.
_STYLE = f"{_VOICE}\n\n{_ABOUT}\n\n{_HARD_RULES}"

# The creative context, added to the prompts that actually produce drafts so the
# agent has the strategy, framework, and concept library to draw on.
_DRAFTING_CONTEXT = (
    f"{_STRATEGY}\n\n{_CONTENT_FRAMEWORK}\n\n{_CREATIVE}\n\n"
    f"{_VISUAL_LIBRARY}\n\n{_PHASE}"
)

# The structured shape every drafted task must take. Field names match the
# database columns so the bot can route an approved draft with no translation.
_DRAFT_CONTRACT = f"""A task draft is a JSON object with exactly these fields:
  "title":    short, concrete headline (<= 80 chars)
  "role":     one of the role keys below — pick the single best fit:
{_roles_block()}
  "reward":   a suggested reward string, e.g. "25 USDC" or "40 NEAR". Suggest a
              fair amount for the scope; an admin can change it.
  "slots":    integer, how many contributors should take this (usually 1-3)
  "deadline": a realistic turnaround, e.g. "within 48h" or "Fri 18:00 UTC"
  "details":  2-5 sentences: what's needed and why it matters now
  "refs":     reference/inspiration links or notes, or null if none
  "specs":    format, length, dimensions, tone, brand notes, or null
  "assets":   raw materials the contributor can use (links/notes), or null
  "dod":      definition of done — a concrete acceptance checklist, one item
              per line as "- ...". This is the standard the work is reviewed
              against, so make it specific and testable."""


# ---------------------------------------------------------------------------
# Low-level call to NEAR AI Cloud
# ---------------------------------------------------------------------------

async def _complete(system: str, user: str) -> str | None:
    """
    One chat completion via NEAR AI Cloud. Returns the assistant text, or None
    if anything went wrong (network, auth, bad response) — callers treat None
    as "the agent has nothing to say right now" and stay silent.
    """
    if not config.agent_enabled():
        return None
    url = f"{config.NEAR_AI_BASE_URL}/chat/completions"
    payload = {
        "model": config.NEAR_AI_MODEL,
        "max_tokens": _MAX_TOKENS,
        "temperature": _TEMPERATURE,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
    }
    headers = {
        "Authorization": f"Bearer {config.NEAR_AI_API_KEY}",
        "Content-Type": "application/json",
    }
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
            resp = await client.post(url, json=payload, headers=headers)
            resp.raise_for_status()
            data = resp.json()
        return data["choices"][0]["message"]["content"]
    except (httpx.HTTPError, KeyError, IndexError, ValueError) as e:
        log.warning("NEAR AI Cloud call failed: %s", e)
        return None


def _extract_json(text: str) -> dict | None:
    """Pull the first JSON object out of a model reply, fenced or not."""
    if not text:
        return None
    # Strip ```json fences if the model added them.
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    candidate = fenced.group(1) if fenced else None
    if candidate is None:
        brace = re.search(r"\{.*\}", text, re.DOTALL)
        candidate = brace.group(0) if brace else None
    if candidate is None:
        return None
    try:
        return json.loads(candidate)
    except json.JSONDecodeError:
        log.warning("Agent returned unparseable JSON: %s", text[:200])
        return None


# ---------------------------------------------------------------------------
# Draft normalisation — never trust the model with routing-critical fields
# ---------------------------------------------------------------------------

def _clean_draft(draft: dict) -> dict | None:
    """
    Coerce a model-produced draft into a safe, complete task shape. Returns
    None if the essentials (title/details/dod) are missing.
    """
    if not isinstance(draft, dict):
        return None

    def s(key: str) -> str | None:
        v = draft.get(key)
        if v is None:
            return None
        v = str(v).strip()
        return v or None

    title = s("title")
    details = s("details")
    dod = s("dod")
    if not (title and details and dod):
        return None

    role = str(draft.get("role", "")).strip()
    if role not in config.ROLES:
        # Fall back to the first role rather than routing to a phantom queue.
        role = next(iter(config.ROLES))

    try:
        slots = int(draft.get("slots", 1))
    except (TypeError, ValueError):
        slots = 1
    slots = max(1, min(slots, 20))

    return {
        "title": title[:120],
        "role": role,
        "reward": s("reward") or "TBD (set on approval)",
        "slots": slots,
        "deadline": s("deadline") or "TBD",
        "details": details,
        "refs": s("refs"),
        "specs": s("specs"),
        "assets": s("assets"),
        "dod": dod,
    }


# ---------------------------------------------------------------------------
# Behaviour 1 — observe the group and decide whether a task is worth drafting
# ---------------------------------------------------------------------------

async def assess_and_draft(transcript: str) -> dict | None:
    """
    Given a slice of recent coordination-group chat, decide whether it contains
    a genuine signal that work should be created. If so, draft the task.

    Returns {"rationale": str, "draft": {...}} when worth it, else None. Errs on
    the side of silence: only surfaces clearly worthwhile work.
    """
    system = (
        f"{_STYLE}\n\n"
        f"{_DRAFTING_CONTEXT}\n\n"
        "You are observing the team's coordination chat. Most chatter is not a "
        "task. Only flag something when there is a clear, concrete signal that "
        "creative work should be commissioned — e.g. a builder shipped "
        "something worth amplifying, a launch or milestone was announced, or "
        "someone explicitly says content should be made. Harvest what already "
        "exists; never manufacture activity. Ignore banter, questions, and "
        "vague ideas.\n\n"
        f"{_DRAFT_CONTRACT}\n\n"
        "Reply with ONLY a JSON object:\n"
        '{"worth_it": true/false, "rationale": "<one warm sentence to the '
        'admin explaining why this is worth a task>", "draft": {<the task '
        'draft, or null if worth_it is false>}}\n'
        "Be conservative. When in doubt, worth_it is false."
    )
    user = (
        "Recent messages from the coordination group (oldest first):\n\n"
        f"{transcript}\n\n"
        "Is there work worth commissioning here? Respond with the JSON only."
    )
    raw = await _complete(system, user)
    obj = _extract_json(raw or "")
    if not obj or not obj.get("worth_it"):
        return None
    draft = _clean_draft(obj.get("draft") or {})
    if not draft:
        return None
    return {"rationale": str(obj.get("rationale", "")).strip(), "draft": draft}


# ---------------------------------------------------------------------------
# Behaviour 2 — draft on demand ("/draft a Korea recap video")
# ---------------------------------------------------------------------------

async def draft_from_brief(instruction: str) -> dict | None:
    """
    Turn an admin's one-line ask into a full structured brief. Always attempts
    a draft (the human explicitly asked). Returns {"rationale", "draft"} or None
    only on an API/parse failure.
    """
    system = (
        f"{_STYLE}\n\n"
        f"{_DRAFTING_CONTEXT}\n\n"
        "An admin has asked you to draft a specific task. Produce a complete, "
        "high-quality brief they can post with minimal edits. If it's a video or "
        "visual concept, apply the creative principle and pick one concept from "
        "the library. Make reasonable assumptions where the ask is thin, and "
        "encode them in the specs and definition of done.\n\n"
        f"{_DRAFT_CONTRACT}\n\n"
        "Reply with ONLY a JSON object:\n"
        '{"rationale": "<one short sentence noting any assumptions you made>", '
        '"draft": {<the task draft>}}'
    )
    user = f"Draft a task for: {instruction.strip()}\n\nRespond with the JSON only."
    raw = await _complete(system, user)
    obj = _extract_json(raw or "")
    if not obj:
        return None
    draft = _clean_draft(obj.get("draft") or {})
    if not draft:
        return None
    return {"rationale": str(obj.get("rationale", "")).strip(), "draft": draft}


# ---------------------------------------------------------------------------
# Behaviour 3 — revise a draft from a natural-language tweak
# ---------------------------------------------------------------------------

async def revise_draft(current: dict, instruction: str) -> dict | None:
    """
    Apply an admin's edit ("make it 2 slots, raise the reward, tighten the DoD")
    to an existing draft. Returns {"rationale", "draft"} or None on failure.
    """
    system = (
        f"{_STYLE}\n\n"
        f"{_DRAFTING_CONTEXT}\n\n"
        "An admin is refining a task draft you produced. Apply their change and "
        "return the full updated draft, keeping everything they didn't ask to "
        "change. Keep it to the same standard and inside the hard rules.\n\n"
        f"{_DRAFT_CONTRACT}\n\n"
        "Reply with ONLY a JSON object:\n"
        '{"rationale": "<one short sentence on what you changed>", '
        '"draft": {<the full updated task draft>}}'
    )
    user = (
        "Current draft:\n"
        f"{json.dumps(current, indent=2)}\n\n"
        f"Requested change: {instruction.strip()}\n\n"
        "Respond with the JSON only."
    )
    raw = await _complete(system, user)
    obj = _extract_json(raw or "")
    if not obj:
        return None
    draft = _clean_draft(obj.get("draft") or {})
    if not draft:
        return None
    return {"rationale": str(obj.get("rationale", "")).strip(), "draft": draft}


# ---------------------------------------------------------------------------
# Behaviour 4 — reason about amplifying accepted work
# ---------------------------------------------------------------------------

async def assess_amplification(task_title: str, work_summary: str) -> dict | None:
    """
    A piece of work was just accepted. Decide whether it's worth amplifying, and
    if so draft an amplification task for the post-making role. Returns
    {"rationale", "draft"} or None when it's not worth the extra push.
    """
    amp_role = config.AMPLIFY_ROLE
    system = (
        f"{_STYLE}\n\n"
        f"{_DRAFTING_CONTEXT}\n\n"
        "A contributor's work was just accepted. Decide whether it's worth "
        "amplifying — turning it into posts across the community. Amplify "
        "things with real reach or timeliness; skip routine or internal work.\n\n"
        f"If worth it, draft an amplification task with role \"{amp_role}\". "
        "The definition of done should require the post to be live, to link "
        "back to or feature the original piece, and the link submitted back.\n\n"
        f"{_DRAFT_CONTRACT}\n\n"
        "Reply with ONLY a JSON object:\n"
        '{"worth_it": true/false, "rationale": "<one warm sentence to the '
        'admin>", "draft": {<the amplification task draft, or null>}}'
    )
    user = (
        f"Accepted work — task: \"{task_title}\".\n"
        f"The piece: {work_summary}\n\n"
        "Is this worth amplifying? Respond with the JSON only."
    )
    raw = await _complete(system, user)
    obj = _extract_json(raw or "")
    if not obj or not obj.get("worth_it"):
        return None
    draft = _clean_draft(obj.get("draft") or {})
    if not draft:
        return None
    # Force the amplification role regardless of what the model chose.
    draft["role"] = amp_role
    return {"rationale": str(obj.get("rationale", "")).strip(), "draft": draft}
