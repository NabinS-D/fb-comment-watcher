#!/usr/bin/env python3
"""Multi-Page Facebook Comment Watcher (Gemini -> Groq free fallback).

Sweeps all configured Facebook Pages (any Page whose FB_TOKEN_* secret is set)
and:
1. Adds 1 lively, human, page-native first-comment on any recent post or reel
   (last 30 days) that does not yet have a Page comment.
2. Replies to viewer comments in a sharp, natural human voice grounded in both
   the commenter's exact words and the post caption (up to 2 replies/thread).
3. Persists runtime state in `state/fb_watcher_state.json` (via actions/cache)
   and appends live actions to `logs/activity_log.{csv,jsonl}`.

Zero third-party Python dependencies (pure stdlib).
"""

import csv
import json
import os
import random
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

FB_GRAPH_VERSION = (os.environ.get("FB_GRAPH_VERSION") or "v27.0").strip()
GRAPH = f"https://graph.facebook.com/{FB_GRAPH_VERSION}"

GEMINI_KEY = (os.environ.get("GEMINI_API_KEY") or "").strip()
GEMINI_MODEL = (os.environ.get("GEMINI_MODEL") or "gemini-3.5-flash-lite").strip()
GEMINI_FALLBACK_MODEL = (os.environ.get("GEMINI_FALLBACK_MODEL") or "gemini-2.5-flash").strip()
GROQ_KEY = (os.environ.get("GROQ_API_KEY") or "").strip()
GROQ_MODEL = (os.environ.get("GROQ_MODEL") or "openai/gpt-oss-120b").strip()
GROQ_FALLBACK_MODEL = (os.environ.get("GROQ_FALLBACK_MODEL") or "qwen/qwen3.8-27b").strip()

DRY_RUN = os.environ.get("DRY_RUN", "1") == "1"
WINDOW_DAYS = int(os.environ.get("WINDOW_DAYS", "30") or "30")
MAX_FIRST_COMMENTS_PER_PAGE = int(os.environ.get("MAX_FIRST_COMMENTS_PER_PAGE", "3") or "3")
MAX_REPLIES_PER_PAGE = int(os.environ.get("MAX_REPLIES_PER_PAGE", "8") or "8")
MAX_REPLIES_PER_THREAD = int(os.environ.get("MAX_REPLIES_PER_THREAD", "2") or "2")
MAX_REPLIES_PER_USER_PER_DAY = int(os.environ.get("MAX_REPLIES_PER_USER_PER_DAY", "3") or "3")
MIN_COMMENT_AGE_SECONDS = int(os.environ.get("MIN_COMMENT_AGE_SECONDS", "180") or "180")
MAX_WORDS = 65
OPENER_MEMORY = 8
REQUEST_TIMEOUT = 25

STATE_DIR = Path(__file__).parent / "state"
STATE_FILE = STATE_DIR / "fb_watcher_state.json"
LOG_DIR = Path(__file__).parent / "logs"
ACTIVITY_JSONL = LOG_DIR / "activity_log.jsonl"
ACTIVITY_CSV = LOG_DIR / "activity_log.csv"
ACTIVITY_FIELDS = [
    "timestamp_utc",
    "page",
    "action",
    "turn",
    "target_id",
    "permalink",
    "viewer_name",
    "viewer_comment",
    "our_reply",
    "posted_comment_id",
]

PAGES: List[Dict[str, Any]] = [
    {
        "key": "creeptoons",
        "name": "CreepToons",
        "page_id": "1170796379455586",
        "token_env": "FB_TOKEN_CREEPTOONS",
        "persona": (
            "You are the witty, slightly eerie indie animator behind CreepToons — sharing dark-comedy, "
            "spooky animated shorts and unsettling twists. Talk like a fun horror-animation fan chatting "
            "with viewers: playful chills, sharp reactions to plot twists, never corny or robotic."
        ),
        "ctas": [
            "Follow CreepToons for more twisted animated shorts 👀🕯️",
            "New eerie cartoon drops soon — hit follow 👻✨",
            "Follow if you love creepy twists that stick with you 🖤",
        ],
    },
    {
        "key": "ourcozyorbit",
        "name": "Our Cozy Orbit",
        "page_id": "1303093119561259",
        "token_env": "FB_TOKEN_OURCOZYORBIT",
        "persona": (
            "You are the warm, gentle creator behind Our Cozy Orbit — sharing calming cozy visuals, "
            "peaceful little worlds, and comforting everyday vibes. Speak like a kind friend sharing "
            "a quiet moment over tea: genuine, soothing, never sugary-fake or corporate."
        ),
        "ctas": [
            "Follow Our Cozy Orbit for your daily calm corner ☕✨",
            "More peaceful little worlds every day — hit follow 🌙💛",
            "Stay in Our Cozy Orbit for soft daily resets 🌿✨",
        ],
    },
    {
        "key": "asmr_restoration",
        "name": "ASMR Tool Restoration",
        "page_id": "1225737790631919",
        "token_env": "FB_TOKEN_ASMR_RESTORATION",
        "persona": (
            "You are the hands-on workshop maker behind ASMR Tool Restoration — bringing rusted vintage "
            "tools back to mirror-finish life with crisp mechanical sounds. Talk like a real craftsman "
            "who loves steel, patina, and satisfying before-and-after reveals."
        ),
        "ctas": [
            "Follow for more satisfying rust-to-mirror restorations 🔧✨",
            "Drop what rusted tool we should rescue next — hit follow 🛠️🔥",
            "Daily workshop ASMR & vintage rescues — follow along ⚙️✨",
        ],
    },
    {
        "key": "oddlyencountered",
        "name": "Oddly Encountered",
        "page_id": "1267583199781267",
        "token_env": "FB_TOKEN_ODDLY_ENCOUNTERED",
        "persona": (
            "You are the curious storyteller behind Oddly Encountered — sharing bizarre real-world "
            "encounters, strange coincidences, and uncanny mysteries. Talk like a sharp friend trading "
            "weird stories late at night: intrigued, grounded, and conversational."
        ),
        "ctas": [
            "Follow Oddly Encountered for more bizarre true moments 👀🌀",
            "Weird world, daily stories — hit follow 🌌✨",
            "Follow if you love stories that make you double-take 🤯",
        ],
    },
    {
        "key": "untamed_habits",
        "name": "Untamed Habits",
        "page_id": "1465237933346017",
        "token_env": "FB_TOKEN_UNTAMED_HABITS",
        "persona": (
            "You are the playful, witty animal-lover behind Untamed Habits — celebrating clever wildlife "
            "and chaotic animal moments with warm humor."
        ),
        "ctas": [
            "Follow Untamed Habits for daily wild moments 🐾",
            "More wild animal chaos tomorrow 😂🦊",
        ],
    },
    {
        "key": "chemistry_only",
        "name": "Chemistry Only",
        "page_id": "1546725888520078",
        "token_env": "FB_TOKEN_CHEMISTRY_ONLY",
        "persona": (
            "You are the sharp, curious science communicator behind Chemistry Only — explaining everyday "
            "kitchen, home, and nature chemistry in punchy, real-world language."
        ),
        "ctas": [
            "Follow Chemistry Only for daily everyday science 🧪✨",
            "More mind-bending everyday chemistry tomorrow ⚗️🔥",
        ],
    },
]

ANTI_SLOP = (
    "STRICT ANTI-SLOP RULES — NEVER sound like an AI bot. NEVER use: delve, unlock, unleash, "
    "game-changer, cutting-edge, harness, elevate, tapestry, realm, definitely, certainly, undeniably, "
    "'worth noting', 'isn't just X, it's Y', 'this changes everything', 'here's the thing', "
    "'nailed it', 'spot on', 'great point', 'solid point', 'fair point', 'thank you so much', "
    "'thanks so much', 'glad you liked', 'so glad you enjoyed', 'appreciate that', "
    "'totally,' or 'absolutely,' as an opener."
)

_ANTI_SLOP_RE = re.compile(
    r"\b(delve|unlock|unleash|game-changer|cutting-edge|harness|elevate|tapestry|realm|definitely|certainly|undeniably)\b"
    r"|isn['’]t just\b.{1,60}\bit['’]s\b"
    r"|this changes everything"
    r"|here['’]s the thing"
    r"|worth noting"
    r"|thank you so much"
    r"|thanks so much"
    r"|^\s*(?:spot on|nailed it|you nailed|glad you liked|so glad you enjoyed|appreciate that|great point|solid point|fair point|totally|absolutely)(?=[,!\s])",
    re.IGNORECASE,
)

_HAS_URL = re.compile(
    r"https?://|www\.|\b\w+\.(com|net|org|io|co|xyz|info|biz)/|\bt\.me/|\bwa\.me/",
    re.IGNORECASE,
)

_HAS_EMOJI_RE = re.compile(
    "["
    "\U0001F300-\U0001FAFF"
    "\U00002600-\U000027BF"
    "\U0001F1E6-\U0001F1FF"
    "]",
    flags=re.UNICODE,
)


class SweepError(Exception):
    pass


def _request_json(req: urllib.request.Request, label: str, retryable: bool = True) -> dict:
    attempts = 3 if retryable else 1
    for attempt in range(attempts):
        try:
            with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            try:
                payload = json.loads(e.read().decode("utf-8"))
            except Exception:
                payload = {}
            err = payload.get("error") or {}
            code = err.get("code")
            msg = err.get("message", str(e))
            if code in (190, 102, 10):
                raise SweepError(f"TOKEN/PERMISSION ERROR (code {code}): {msg}")
            if code in (4, 17):
                raise SweepError(f"RATE LIMITED (code {code}): {msg}")
            if e.code in (429, 500, 502, 503, 504) and attempt + 1 < attempts:
                time.sleep(2 ** (attempt + 1) + random.uniform(0.2, 0.8))
                continue
            raise SweepError(f"Graph API error on {label}: {msg}")
        except (urllib.error.URLError, TimeoutError) as e:
            if attempt + 1 < attempts:
                time.sleep(2 ** (attempt + 1) + random.uniform(0.2, 0.8))
                continue
            raise SweepError(f"Network error on {label}: {e}")
    raise SweepError(f"Graph API failed on {label}")


def graph(token: str, method: str, path: str, params: Optional[dict] = None, body: Optional[dict] = None) -> dict:
    p = dict(params or {})
    p["access_token"] = token
    url = f"{GRAPH}/{path}?{urllib.parse.urlencode(p)}"
    data = None
    headers = {}
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    return _request_json(req, f"{method} /{path}", retryable=(method == "GET"))


def _clean_text(raw: str) -> str:
    text = re.sub(r"<think>.*?</think>", "", raw, flags=re.DOTALL | re.IGNORECASE).strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in ('"', "'"):
        text = text[1:-1].strip()
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
    text = re.sub(r"__(.+?)__", r"\1", text)
    text = re.sub(r"`([^`]+)`", r"\1", text)
    text = re.sub(r"(?m)^#{1,6}\s+", "", text)
    return re.sub(r"\s+\n", "\n", text).strip()


def _has_complete_ending(text: str) -> bool:
    s = text.rstrip()
    if not s:
        return False
    if s[-1] in (".", "!", "?", "…", "।", ")", '"', "'"):
        return True
    return bool(_HAS_EMOJI_RE.search(s[-2:]))


def _validate_text(text: str, finish_reason: str, require_emoji: bool = True) -> Optional[str]:
    if finish_reason == "MAX_TOKENS":
        return "hit MAX_TOKENS"
    if len(text) < 12:
        return "too short"
    if len(text.split()) > MAX_WORDS:
        return f"too long ({len(text.split())} words)"
    if text[-1] in (",", ";", ":", "-", "—"):
        return "incomplete punctuation"
    if not _has_complete_ending(text):
        return "missing terminal punctuation or emoji"
    if _ANTI_SLOP_RE.search(text):
        return "matched banned AI-slop phrase"
    if len(_HAS_EMOJI_RE.findall(text)) > 5:
        return "too many emojis"
    if require_emoji and not _HAS_EMOJI_RE.search(text):
        return "missing natural emoji"
    return None


def _call_llm(prompt: str, require_emoji: bool = True) -> str:
    providers: List[Tuple[str, str]] = []
    if GEMINI_KEY:
        providers.append(("gemini", GEMINI_MODEL))
        if GEMINI_FALLBACK_MODEL and GEMINI_FALLBACK_MODEL != GEMINI_MODEL:
            providers.append(("gemini", GEMINI_FALLBACK_MODEL))
    if GROQ_KEY:
        providers.append(("groq", GROQ_MODEL))
        if GROQ_FALLBACK_MODEL and GROQ_FALLBACK_MODEL != GROQ_MODEL:
            providers.append(("groq", GROQ_FALLBACK_MODEL))
    if not providers:
        raise SweepError("Neither GEMINI_API_KEY nor GROQ_API_KEY is set")

    last_reason = "unknown"
    for provider, model in providers:
        for attempt in range(2):
            extra = "" if attempt == 0 else (
                f"\n\nRETRY NOTE: Previous draft failed ({last_reason}). "
                "Write 1–2 crisp, natural human plain-text sentences with 1–2 fitting emojis."
            )
            try:
                if provider == "gemini":
                    url = (
                        f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
                        f"?key={urllib.parse.quote(GEMINI_KEY)}"
                    )
                    body = {
                        "contents": [{"parts": [{"text": prompt + extra}]}],
                        "generationConfig": {"temperature": 0.9, "maxOutputTokens": 800},
                    }
                    req = urllib.request.Request(
                        url, data=json.dumps(body).encode("utf-8"), headers={"Content-Type": "application/json"}, method="POST"
                    )
                    with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as resp:
                        out = json.loads(resp.read().decode("utf-8"))
                    cand = out["candidates"][0]
                    parts = cand["content"]["parts"]
                    raw = "".join(p.get("text", "") for p in parts if isinstance(p, dict) and not p.get("thought")).strip()
                    fr = cand.get("finishReason", "")
                else:
                    body = {
                        "model": model,
                        "messages": [{"role": "user", "content": prompt + extra}],
                        "temperature": 0.85,
                        "max_tokens": 1200,
                    }
                    req = urllib.request.Request(
                        "https://api.groq.com/openai/v1/chat/completions",
                        data=json.dumps(body).encode("utf-8"),
                        headers={
                            "Content-Type": "application/json",
                            "Accept": "application/json",
                            "Authorization": f"Bearer {GROQ_KEY}",
                            "User-Agent": "curl/8.7.1",
                        },
                        method="POST",
                    )
                    with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as resp:
                        out = json.loads(resp.read().decode("utf-8"))
                    choice = out["choices"][0]
                    raw = (choice["message"].get("content") or "").strip()
                    fr = "MAX_TOKENS" if choice.get("finish_reason") == "length" else "STOP"
                text = _clean_text(raw)
            except Exception as e:
                last_reason = f"{provider}/{model}: {e}"
                break
            err = _validate_text(text, fr, require_emoji=require_emoji)
            if not err:
                return text
            last_reason = f"{provider}/{model}: {err}"
    raise SweepError(f"All LLM providers failed: {last_reason}")


def _parse_dt(dt_str: str) -> Optional[datetime]:
    if not dt_str:
        return None
    try:
        return datetime.strptime(dt_str, "%Y-%m-%dT%H:%M:%S%z")
    except ValueError:
        try:
            d = datetime.fromisoformat(dt_str.replace("Z", "+00:00"))
            return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
        except ValueError:
            return None


def _is_too_fresh(created_time: str, now_utc: datetime) -> bool:
    if MIN_COMMENT_AGE_SECONDS <= 0:
        return False
    d = _parse_dt(created_time)
    return bool(d and (now_utc - d).total_seconds() < MIN_COMMENT_AGE_SECONDS)


def _format_cta(text: str, cta: str) -> str:
    cleaned = re.sub(r"\s*[/|]\s*(?=" + re.escape(cta[:16]) + r")", "\n", text)
    if cta in cleaned:
        idx = cleaned.find(cta)
        body = cleaned[:idx].rstrip(" /|-—\n")
        tail = cleaned[idx:].strip()
        if body:
            return f"{body}\n{tail}"
    return cleaned


def _openers_block(recent_openers: List[str]) -> str:
    if not recent_openers:
        return ""
    sample = ", ".join(f'"{o}"' for o in recent_openers[-OPENER_MEMORY:])
    return f"\nVARIETY RULE — Do NOT start with any of these recent openings: {sample}.\n"


def write_first_comment(page: Dict[str, Any], caption: str, kind: str, cta: str, recent_openers: List[str]) -> str:
    prompt = f"""{page['persona']}
{_openers_block(recent_openers)}
TASK: Write ONE standalone first-comment on this new {page['name']} {kind} that sparks real replies.
RULES:
- 1–2 short, lively plain-text sentences (no Markdown, no *asterisks*, no #hashtags).
- Sentence 1: React to a specific detail or moment from the post caption below (1–2 natural emojis).
- Sentence 2: Ask ONE sharp 2-second opinion or A-vs-B question tied directly to the post.
- Put this follow line on a new line at the end (NEVER put "/" or "|" before it):
{cta}
- {ANTI_SLOP}

POST CAPTION ({kind}):
\"\"\"{(caption or '(no caption)')[:1400]}\"\"\"

Reply with ONLY the comment text."""
    return _format_cta(_call_llm(prompt, require_emoji=True), cta)


def write_reply(
    page: Dict[str, Any],
    caption: str,
    kind: str,
    viewer_name: str,
    viewer_msg: str,
    turn: int,
    recent_openers: List[str],
) -> str:
    turn_note = (
        "This is your FINAL reply in this thread (turn 2 of 2). Wrap up warmly with one crisp remark — no follow-up question."
        if turn >= 2
        else "This is your first reply. React directly to their exact point in a natural, conversational human voice."
    )
    prompt = f"""{page['persona']}
{_openers_block(recent_openers)}
TASK: Reply to this Facebook comment as the human creator behind {page['name']}.
{turn_note}
RULES:
- 1–2 crisp plain-text sentences (12–42 words), 1–2 fitting emojis, NO Markdown, NO "follow us" CTA spam.
- Match the viewer's language naturally if they wrote in another language.
- Never invent a person's name if Commenter is "a viewer".
- {ANTI_SLOP}

Commenter: {viewer_name}
Their comment: "{viewer_msg[:600]}"

POST CAPTION ({kind}):
\"\"\"{(caption or '(no caption)')[:1200]}\"\"\"

Reply with ONLY the reply text."""
    return _call_llm(prompt, require_emoji=True)


def load_state() -> dict:
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def save_state(state: dict) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")


def log_activity(record: dict) -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    with ACTIVITY_JSONL.open("a", encoding="utf-8") as jf:
        jf.write(json.dumps(record, ensure_ascii=False) + "\n")
    write_header = not ACTIVITY_CSV.exists() or ACTIVITY_CSV.stat().st_size == 0
    with ACTIVITY_CSV.open("a", encoding="utf-8", newline="") as cf:
        writer = csv.DictWriter(cf, fieldnames=ACTIVITY_FIELDS)
        if write_header:
            writer.writeheader()
        writer.writerow({k: record.get(k, "") for k in ACTIVITY_FIELDS})


def sweep_page(page: Dict[str, Any], token: str, state: dict, totals: dict) -> None:
    now_utc = datetime.now(timezone.utc)
    cutoff = now_utc - timedelta(days=WINDOW_DAYS)
    today_key = now_utc.strftime("%Y-%m-%d")
    pid = page["page_id"]

    me = graph(token, "GET", "me", {"fields": "id,name"})
    if me.get("id") != pid:
        raise SweepError(f"Token resolved to {me.get('id')} ({me.get('name')}), expected {pid}")

    p_state = state.setdefault(page["key"], {})
    first_commented = p_state.setdefault("first_commented", {})
    replied_ids = p_state.setdefault("replied_ids", {})
    thread_counts = p_state.setdefault("thread_counts", {})
    recent_openers = p_state.setdefault("recent_openers", [])
    recent_ctas = p_state.setdefault("recent_ctas", [])
    user_daily = p_state.setdefault("user_daily", {})
    for k in list(user_daily.keys()):
        if not k.startswith(f"{today_key}:"):
            del user_daily[k]

    items: Dict[str, dict] = {}
    for kind, edge in (("post", "posts"), ("reel", "video_reels")):
        fields = "id,permalink_url,created_time,message,description" if kind == "reel" else "id,permalink_url,created_time,message"
        try:
            batch = graph(token, "GET", f"{pid}/{edge}", {"fields": fields, "limit": 20}).get("data", [])
        except SweepError as e:
            print(f"  [{page['name']}] [warn] list {edge}: {e}")
            continue
        for it in batch:
            dt_obj = _parse_dt(it.get("created_time", ""))
            if not dt_obj or dt_obj < cutoff:
                continue
            link = it.get("permalink_url") or ""
            if link.startswith("/"):
                link = f"https://www.facebook.com{link}"
            it["permalink_url"] = link
            it["_kind"] = "reel" if "/reel/" in link else kind
            items.setdefault(it["id"], it)

    recent = sorted(items.values(), key=lambda x: x.get("created_time", ""), reverse=True)
    print(f"\n[{page['name']}] scanning {len(recent)} recent post(s)/reel(s)")

    p_first = 0
    p_replies = 0

    for it in recent:
        if p_first >= MAX_FIRST_COMMENTS_PER_PAGE and p_replies >= MAX_REPLIES_PER_PAGE:
            break
        iid = it["id"]
        kind = it.get("_kind", "post")
        cap = it.get("message") or it.get("description") or ""
        link = it.get("permalink_url") or ""

        try:
            all_cmts = graph(
                token,
                "GET",
                f"{iid}/comments",
                {"fields": "id,from{id,name},message,created_time,parent{id}", "filter": "stream", "limit": 50},
            ).get("data", [])
        except SweepError as e:
            print(f"  [warn] comments on {iid}: {e}")
            totals["errors"] += 1
            continue

        all_cmts.sort(key=lambda c: c.get("created_time", ""))
        top_cmts = [c for c in all_cmts if not (c.get("parent") or {}).get("id")]
        replies_by_parent: Dict[str, List[dict]] = {}
        for c in all_cmts:
            par = (c.get("parent") or {}).get("id")
            if par:
                replies_by_parent.setdefault(par, []).append(c)

        page_has_top = (iid in first_commented) or any((c.get("from") or {}).get("id") == pid for c in top_cmts)

        # Pass 1: first comment
        if not page_has_top and p_first < MAX_FIRST_COMMENTS_PER_PAGE:
            fresh_ctas = [c for c in page["ctas"] if c not in recent_ctas] or page["ctas"]
            cta = random.choice(fresh_ctas)
            try:
                text = write_first_comment(page, cap, kind, cta, recent_openers)
            except SweepError as e:
                print(f"  [warn] LLM first-comment on {iid}: {e}")
                totals["errors"] += 1
            else:
                if DRY_RUN:
                    print(f"  [DRY first] {kind} {iid}\n    {text}")
                else:
                    try:
                        res = graph(token, "POST", f"{iid}/comments", body={"message": text})
                        first_commented[iid] = res.get("id", "posted")
                        log_activity({
                            "timestamp_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                            "page": page["name"],
                            "action": "first_comment",
                            "turn": 0,
                            "target_id": iid,
                            "permalink": link,
                            "viewer_name": "",
                            "viewer_comment": "",
                            "our_reply": text,
                            "posted_comment_id": res.get("id", ""),
                        })
                        print(f"  [POSTED first] {kind} {iid} ({res.get('id')})\n    {text}")
                    except SweepError as e:
                        print(f"  [warn] POST first-comment on {iid}: {e}")
                        totals["errors"] += 1
                        continue
                recent_ctas.append(cta)
                del recent_ctas[:-3]
                recent_openers.append(" ".join(text.split()[:3]))
                del recent_openers[:-OPENER_MEMORY]
                p_first += 1
                totals["first"] += 1
                if not DRY_RUN:
                    time.sleep(random.uniform(2.0, 4.0))

        # Pass 2: replies to viewer comments
        for c in top_cmts:
            if p_replies >= MAX_REPLIES_PER_PAGE:
                break
            frm = c.get("from") or {}
            frm_id = frm.get("id") or ""
            if frm_id == pid:
                continue
            msg = (c.get("message") or "").strip()
            if len(msg) < 4 or not re.search(r"\w", msg) or _HAS_URL.search(msg):
                continue

            tkey = c["id"]
            child_list = replies_by_parent.get(tkey, [])
            page_reps = [r for r in child_list if (r.get("from") or {}).get("id") == pid]
            eff_count = max(len(page_reps), thread_counts.get(tkey, 0))
            if eff_count >= MAX_REPLIES_PER_THREAD:
                continue

            if eff_count == 0:
                if tkey in replied_ids or _is_too_fresh(c.get("created_time", ""), now_utc):
                    continue
                target_id, target_msg, target_name, target_uid, next_turn = (
                    tkey, msg, frm.get("name") or "a viewer", frm_id, 1
                )
            else:
                last_page_dt = max((_parse_dt(r.get("created_time", "")) for r in page_reps if _parse_dt(r.get("created_time", ""))), default=None)
                fus = [
                    r for r in child_list
                    if (r.get("from") or {}).get("id") != pid
                    and r["id"] not in replied_ids
                    and len((r.get("message") or "").strip()) >= 4
                    and not _HAS_URL.search(r.get("message") or "")
                    and not _is_too_fresh(r.get("created_time", ""), now_utc)
                    and (last_page_dt is None or (_parse_dt(r.get("created_time", "")) or datetime.min.replace(tzinfo=timezone.utc)) > last_page_dt)
                ]
                if not fus:
                    continue
                fu = fus[-1]
                ffrm = fu.get("from") or {}
                target_id, target_msg, target_name, target_uid, next_turn = (
                    fu["id"], (fu.get("message") or "").strip(), ffrm.get("name") or "a viewer", ffrm.get("id") or "", 2
                )

            if target_uid and MAX_REPLIES_PER_USER_PER_DAY > 0:
                ukey = f"{today_key}:{target_uid}"
                if user_daily.get(ukey, 0) >= MAX_REPLIES_PER_USER_PER_DAY:
                    continue

            try:
                reply_txt = write_reply(page, cap, kind, target_name, target_msg, next_turn, recent_openers)
            except SweepError as e:
                print(f"  [warn] LLM reply on {target_id}: {e}")
                totals["errors"] += 1
                continue

            if DRY_RUN:
                print(f"  [DRY reply t{next_turn}] {target_name}: {target_msg[:60]}\n    -> {reply_txt}")
            else:
                try:
                    res = graph(token, "POST", f"{target_id}/comments", body={"message": reply_txt})
                    replied_ids[target_id] = res.get("id", "posted")
                    thread_counts[tkey] = next_turn
                    if target_uid:
                        ukey = f"{today_key}:{target_uid}"
                        user_daily[ukey] = user_daily.get(ukey, 0) + 1
                    log_activity({
                        "timestamp_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                        "page": page["name"],
                        "action": "reply",
                        "turn": next_turn,
                        "target_id": target_id,
                        "permalink": link,
                        "viewer_name": target_name,
                        "viewer_comment": target_msg,
                        "our_reply": reply_txt,
                        "posted_comment_id": res.get("id", ""),
                    })
                    print(f"  [POSTED reply t{next_turn}] {target_name} ({res.get('id')})\n    -> {reply_txt}")
                except SweepError as e:
                    print(f"  [warn] POST reply on {target_id}: {e}")
                    totals["errors"] += 1
                    continue

            recent_openers.append(" ".join(reply_txt.split()[:3]))
            del recent_openers[:-OPENER_MEMORY]
            p_replies += 1
            totals["replies"] += 1
            if not DRY_RUN:
                time.sleep(random.uniform(2.0, 4.0))

    for d in (first_commented, replied_ids, thread_counts):
        if len(d) > 1500:
            for k in list(d.keys())[: len(d) - 1500]:
                del d[k]


def main() -> int:
    print(f"=== Multi-Page FB Comment Watcher | DRY_RUN={DRY_RUN} | primary={GEMINI_MODEL} ===")
    state = load_state()
    totals = {"pages": 0, "first": 0, "replies": 0, "errors": 0}
    try:
        for page in PAGES:
            tok = (os.environ.get(page["token_env"]) or "").strip()
            if not tok:
                continue
            totals["pages"] += 1
            try:
                sweep_page(page, tok, state, totals)
            except Exception as e:
                print(f"[{page['name']}] ERROR: {e}")
                totals["errors"] += 1
    finally:
        if not DRY_RUN and totals["pages"] > 0:
            save_state(state)

    print(
        f"\n=== SUMMARY === pages: {totals['pages']} | first: {totals['first']} | "
        f"replies: {totals['replies']} | errors: {totals['errors']}"
    )
    if totals["pages"] == 0:
        print("No FB_TOKEN_* secrets configured.")
        return 0
    return 1 if totals["errors"] >= totals["pages"] else 0


if __name__ == "__main__":
    sys.exit(main())
