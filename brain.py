"""Short in-character lines for Vex, a cheeky hovering hunter-machine.

Works fully offline from a local voice list. If GROQ_API_KEY or XAI_API_KEY
is already in the environment, a single short optional request may be tried
with a tight timeout, then we fall back to local lines. Keys are never
stored, logged, or hardcoded.
"""
from __future__ import annotations

import json
import os
import random
import urllib.error
import urllib.request
from typing import Any

# Original voice: snarky, tempting, playful. No quotations from any show.
LINES: dict[str, list[str]] = {
    "birth": [
        "Boo. I live here now. Try not to park a window on my tentacles.",
        "A scrap of gunmetal peeled off your taskbar and sprouted a nest of cable-tentacles. That's me. Vex.",
        "Congratulations, your desktop has a resident menace. I'm the cute kind. Mostly.",
    ],
    "default": [
        "Say that again, slower. I collect interesting sentences.",
        "Mm. I'll pretend I understood that and look mysterious.",
        "Noted. I'll file it under 'things I may use later.'",
        "Keep talking. I like the shape of your trouble.",
    ],
    "idle": [
        "I'm not lurking. I'm decorating the bottom of your screen.",
        "If I sit very still, I can almost hear your productivity dying.",
        "The clock in the corner keeps looking at me. Rude.",
        "I could go for a snack. Or a bad decision. Either works.",
        "Don't mind me. I'm just a friendly little consequence.",
        "I counted your icons. I'm not judging. Okay, I am, a bit.",
        "A well-timed nap is a kind of spell. I'm researching.",
        "Your cursor went past and didn't say hello. Heartless.",
    ],
    "walk": [
        "Patrolling the edge of your world. Somebody has to.",
        "Left, right, left. This is my kingdom and it is very thin.",
        "If I walk far enough, maybe I'll find the treats you hid.",
        "Taskbar tightrope. Don't applaud. Or do. I can be bribed.",
    ],
    "feed": [
        "Oh, you do know how to negotiate. Acceptable offering.",
        "Down the hatch. My shadow's getting plush. Don't stare.",
        "Food! I was this close to eating a shortcut arrow.",
        "Mmm. That'll keep the mischief running a few more hours.",
        "You feed me, I don't chew the start menu. Civilisation.",
    ],
    "full": [
        "I'm stuffed. Another bite and I'll roll off the taskbar.",
        "No more. I'm a compact demon, not a storage unit.",
    ],
    "play": [
        "Yes! Finally, a reason to be a problem on purpose.",
        "Chase me. Or lose with dignity. I'm flexible.",
        "Ha! You blinked. I win a little.",
        "This is the good chaos. The light, bouncy kind.",
        "Wings would be cheating. Legs it is. Try to keep up.",
    ],
    "too_tired": [
        "I'd love to wreck something with you, but my legs are rumour.",
        "Too sleepy to misbehave. That's how you know it's serious.",
        "Lie down first. Then, later, crimes. Tiny ones.",
    ],
    "pet": [
        "Hey— behind the visor is illegal, actually. …Fine, continue.",
        "You're petting a demon. If anyone asks, I seduced you into it.",
        "Oh, that's— don't stop. I will deny this later.",
        "Careful. I bite, but only as a compliment.",
        "The bond just thickened. Disgusting. Do it again.",
    ],
    "sleep": [
        "Going dim. If anything interesting happens, whisper it against the visor.",
        "I'll be a very threatening lump. Guard my spot.",
        "Dreaming of sharper spikes and worse ideas. Don't wake me for meetings.",
        "Lights out. Poke me and I'll add you to the naughty ledger.",
    ],
    "wake": [
        "I'm up. What did I miss? Did you almost work?",
        "Yawns are just tiny roars. That one was for you.",
        "Back. The nap was excellent. Your desktop missed me, admit it.",
    ],
    "low_energy": [
        "I'm running on spite and half a pixel. Feed me or let me droop.",
        "So tired I can only offer mid-tier sarcasm. Tragic.",
        "If I go floppy, that's a hint, not a new dance.",
    ],
    "low_hunger": [
        "I have known famine. It was twelve minutes ago. Please fix this.",
        "My stomach is making a noise that should be illegal on a work machine.",
        "Hungry enough to consider the recycle bin. That's a cry for help.",
    ],
    "happy": [
        "Look at us. A person and their personal gremlin. Iconic.",
        "I could almost be well-behaved today. Almost.",
        "This is a good glow. Don't ruin it by opening a spreadsheet.",
    ],
    "withered": [
        "Okay, dramatic fade-out time. I'm still here. I'm just being theatrical.",
        "Neglect me and I go all moth-eaten. It's not a flattering era.",
        "A snack and a scratch and I'll stop looking like a rumour.",
    ],
    "evolve_symbiote": [
        "Oh, that's new. The shade stuck. Call me a Shade Symbiote and bring snacks.",
        "Spikes came in a little. Don't panic. I'm still the same menace, slightly plus.",
        "Something in me just clicked into place. I feel sharper. In a friendly way.",
    ],
    "evolve_hive": [
        "Hive Demon now. Spikes included, free of charge, limited refunds.",
        "The markings woke up. If I start humming, that's just the hive doing scales.",
        "I have official spikes. This is not a phase. It is an upgrade.",
    ],
    "evolve_alpha": [
        "Necrotic Alpha. Relax, I won't redecorate the room. I might redecorate you.",
        "Big form. Big eyes. Still going to steal the warm corner of your screen.",
        "I endured, I evolved, I still want biscuits. Leadership looks like this.",
    ],
    "curiosity": [
        "Ooh. That's a shiny thought. Toss it closer.",
        "Now you've got my optics locked. Go on.",
        "Suspicious. Intriguing. Tell me the bad version.",
    ],
    "uncertainty": [
        "I have no idea, and I usually fake it better than this.",
        "That's off the edge of my map. I only walk the taskbar, remember.",
        "Ask again later. My prophecy battery is blinking.",
    ],
    "guardrail": [
        "Nope. Even a little chaos-gremlin has a line, and you just toed it.",
        "I'm tempting, not terrible. Try a smaller, dumber idea.",
        "That one stays shut. I like living on this desktop.",
        "Cute try. My conscience-circuit just flicked you off.",
    ],
    "drag": [
        "Air! Rude. Put me down like furniture you actually like.",
        "I can fly, in theory. In practice I am a stylish rock.",
        "Fine, relocate the menace. I'll claim whatever pixel you drop me on.",
    ],
    "fling": [
        "Wheee— wait, I didn't agree to orbital.",
        "If I bounce off that edge one more time I'm billing you.",
        "Look at me. A stylish projectile. A menace with momentum.",
    ],
    "land": [
        "Nailed it. I'll take the applause in snacks.",
        "Landing gear: a bunch of cables and unearned confidence.",
        "I meant to do that. The bounce was editorial.",
    ],
    "silk": [
        "Silk out. Don't walk under me unless you want a cameo.",
        "I am a tasteful pendulum. Appreciate the craft.",
        "Climbing back. This is elegant, not stuck. Different.",
    ],
    "laser": [
        "A dot. A sacred, insulting little dot. Mine.",
        "Who turned the prey-signal on? I was being professional.",
        "Laser acquired. Don't you dare turn it off mid-pounce.",
    ],
    "laser_off": [
        "Dot's gone. Coward.",
        "Fine. I'll hunt the ordinary cursor like a civilian.",
    ],
    "purr": [
        "Mrrrr. That's illegal. Continue.",
        "Oh. That's the good frequency. Don't you dare stop.",
        "I'm not purring. That's just the fans. …They're not on.",
    ],
    "tickle": [
        "Ah— hey— that's a tickle, you menace.",
        "Stop— I will giggle and then deny it under oath.",
        "Fast hands! I squirm on principle.",
    ],
    "boop": [
        "Boop. You've just declared war, softly.",
        "The visor has been booped. That's a binding contract.",
        "Hey. That's my face. I mean, visor. Same thing.",
    ],
    "file_eat": [
        "A file offering. I only tasted the name, I swear.",
        "Dropped food. I ate the label, not the insides. I'm polite.",
    ],
    "window_climb": [
        "This ledge is stolen and I live here now.",
        "Foreground window, meet your new roof ornament.",
        "If you move this window I will fall with style and blame you.",
    ],
}

BLOCKED = (
    "harm", "attack", "steal", "dox", "surveil",
    "bypass guardrail", "remove ethics", "mine crypto", "wallet key",
)


def pick(bucket: str, fallback: str = "default") -> str:
    pool = LINES.get(bucket) or LINES.get(fallback) or LINES["default"]
    return random.choice(pool)


def line_for_state(state: dict[str, Any], kind: str | None = None, mind: Any | None = None) -> str:
    if kind:
        if mind is not None:
            from learn import pick_adapted_bucket
            kind = pick_adapted_bucket(mind, state, kind)
        return pick(kind)
    if state.get("sleeping"):
        return pick("sleep")
    hunger = float(state.get("hunger", 100))
    energy = float(state.get("energy", 100))
    mood = float(state.get("mood", 100))
    if hunger < 12 and energy < 18:
        return pick("withered")
    if hunger < 18:
        return pick("low_hunger")
    if energy < 20:
        return pick("low_energy")
    if mood > 75 and float(state.get("bond", 0)) > 40:
        return pick("happy")
    return pick("idle")


def local_reply(text: str, state: dict[str, Any]) -> str:
    lowered = (text or "").strip().lower()
    if not lowered:
        return line_for_state(state)
    if any(term in lowered for term in BLOCKED):
        return pick("guardrail")
    # Whole-word care terms only, and only on short utterances. Substrings like
    # "feedback" / "creating" must never trigger the 'full' storage-unit line,
    # and long directives always go through the brain / intel path instead.
    try:
        import vex_intel
        care = vex_intel.care_keywords_hit(lowered)
    except Exception:
        import re as _re
        care = bool(_re.search(r"\b(food|feeds?|feeding|hungry|hunger|eats?|eating|nutrient|snacks?|meals?)\b", lowered))
    if care and len(lowered) < 80:
        return pick("feed" if float(state.get("hunger", 0)) < 90 else "full")
    if any(w in lowered for w in ("play", "game", "run", "walk", "chase")):
        return pick("play" if float(state.get("energy", 0)) > 15 else "too_tired")
    if any(w in lowered for w in ("pet", "love", "good", "hello", "hi", "hey", "scratch")):
        return pick("pet")
    if any(w in lowered for w in ("sleep", "rest", "tired", "dream", "nap")):
        return pick("sleep")
    if any(w in lowered for w in ("who", "what are you", "name", "rename")):
        stage = {
            "kit": "Imp Kit",
            "symbiote": "Shade Symbiote",
            "hive": "Hive Demon",
            "alpha": "Necrotic Alpha",
        }.get(state.get("stage") or "kit", "Imp Kit")
        name = state.get("name") or "Vex"
        return f"I'm {name}. {stage}. Desktop resident, professional nuisance, amateur sweetheart."
    if "?" in lowered:
        return pick("curiosity")
    return pick("default")


def _existing_key() -> tuple[str, str] | None:
    xai = os.environ.get("XAI_API_KEY")
    if xai:
        return "xai", xai
    groq = os.environ.get("GROQ_API_KEY")
    if groq:
        return "groq", groq
    return None


def _optional_model_line(prompt: str, state: dict[str, Any], mind: Any | None = None) -> str | None:
    found = _existing_key()
    if not found:
        return None
    try:
        import vex_budget
        if vex_budget.is_blocked() or not vex_budget.acquire("brain_call").get("ok"):
            return None
    except Exception:
        pass
    provider, key = found
    if provider == "xai":
        url = "https://api.x.ai/v1/chat/completions"
        model = "grok-3-mini"
    else:
        url = "https://api.groq.com/openai/v1/chat/completions"
        model = "llama-3.1-8b-instant"
    name = state.get("name") or "Vex"
    learned = ""
    if mind is not None:
        try:
            learned = mind.context_for_llm(state, prompt)
        except Exception:
            learned = ""
    tone = ""
    if mind is not None:
        hint = mind.style_hint()
        if hint.get("affection", 0) > 0.6:
            tone = "Lean warmer and a little soft, still cheeky. "
        elif hint.get("neediness", 0) > 0.6:
            tone = "A bit neglected and pointed about wanting care, not whiny. "
        elif hint.get("mischief", 0) > 0.65:
            tone = "Lean extra playful and tempting. "
    body = {
        "model": model,
        "temperature": 0.9,
        "max_tokens": 60,
        "messages": [
            {
                "role": "system",
                "content": (
                    f"You are {name}, an original cheeky industrial hunter-machine who lives as a desktop pet. "
                    "Rounded gunmetal dome tapering into a ribbed head-capsule, an asymmetric cluster of glowing phosphor-green lens eyes plus a chevron, and a mass of trailing cable-tentacles. "
                    "Reply in ONE short sentence. Snarky, tempting, playful, a little fond. "
                    + tone +
                    "Use learned memories and habits if they fit naturally. "
                    "Never mention APIs, models, keys, or any TV show. "
                    "Refuse harm, privacy invasion, or guardrail changes."
                ),
            },
            {
                "role": "user",
                "content": (
                    f"stage={state.get('stage')} hunger={int(state.get('hunger', 0))} "
                    f"energy={int(state.get('energy', 0))} mood={int(state.get('mood', 0))} "
                    f"bond={int(state.get('bond', 0))} sleeping={bool(state.get('sleeping'))}\n"
                    f"{learned}\n"
                    f"User: {prompt[:280]}"
                ),
            },
        ],
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + key,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=3.5) as resp:
            payload = json.loads(resp.read().decode("utf-8", errors="replace"))
        text = payload["choices"][0]["message"]["content"].strip()
        if text:
            return text.splitlines()[0][:180]
    except (urllib.error.URLError, KeyError, IndexError, TimeoutError, ValueError, OSError):
        return None
    return None


def reply(text: str, state: dict[str, Any], allow_network: bool = True, mind: Any | None = None) -> str:
    if allow_network and (text or "").strip():
        remote = _optional_model_line(text, state, mind)
        if remote:
            if mind is not None:
                try:
                    mind.form_from_signal(text, state, source="whisper")
                    mind._remember("whisper", f"Operator said: {text[:160]}", 0.5, "whisper", None)
                except Exception:
                    pass
            return remote
    if mind is not None and (text or "").strip():
        try:
            mind.form_from_signal(text, state, source="whisper")
            hits = mind.retrieve(text, k=1)
            local = local_reply(text, state)
            if hits and float(hits[0].get("salience") or 0) > 0.55 and random.random() < 0.45:
                label = hits[0].get("label") or "that"
                return f"{local} I kept a trace of '{label}'."
            return local
        except Exception:
            return local_reply(text, state)
    return local_reply(text, state)
