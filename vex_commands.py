"""'Vex, …' command surface for the desktop whisper box and the phone PWA.

Keeps replies in character (snark clamped 0.55–0.65, affection fixed at 1.0)
and routes through the encrypted store + governor. Unrecognised lines fall
through to the existing Groq/offline chat path.
"""
from __future__ import annotations

import re
import time
from datetime import datetime, timedelta
from typing import Any

import vex_governor
import vex_memory

_PREFIX = re.compile(r"^\s*(?:vex\s*[,:]+\s*|\bvex\s+)", re.I)


def strip_prefix(text: str) -> str:
    text = (text or "").strip()
    return _PREFIX.sub("", text, count=1).strip()


def parse(text: str) -> dict[str, str] | None:
    """Return a command dict or None if this is ordinary chat.

    Lines that start with 'Vex,' / 'Vex:' are treated as commands when the
    verb matches. Bare verbs (remember, dream now, …) are also accepted so
    the phone can use the same short forms.
    """
    raw = (text or "").strip()
    if not raw:
        return None
    forced = bool(_PREFIX.match(raw))
    body = strip_prefix(raw)
    low = body.lower()

    def rest_after(prefix: str) -> str:
        return body[len(prefix):].strip() if low.startswith(prefix) else ""

    # Mesh Monkeys / calm core: substring in any chat line, with or without "Vex,".
    # Handled locally so a mode switch never calls the cloud brain.
    try:
        import vex_movement as _mv
        mode = _mv.parse_mode_trigger(raw) or _mv.parse_mode_trigger(body)
    except Exception:
        mode = None
    if mode == "erratic":
        return {"name": "movement", "arg": "mesh monkeys"}
    if mode == "smooth" and ("calm core" in (raw or "").lower() or "calm core" in low):
        return {"name": "movement", "arg": "calm core"}

    # Batch 35: self-check toggle, semantic memory toggle.
    if low in {"self check on", "self-check on", "selfcheck on", "self check off", "self-check off", "selfcheck off"}:
        return {"name": "self_check", "arg": "on" if low.endswith("on") else "off"}
    if low in {"self check", "self-check", "selfcheck", "self check status"}:
        return {"name": "self_check", "arg": "status"}
    if low in {"semantic search on", "semantic search off", "semantic memory on", "semantic memory off"}:
        return {"name": "semantic_toggle", "arg": "on" if low.endswith("on") else "off"}
    # Batch 36: memory window and VEX CORE stats (before the generic "memory" status).
    if low in {"open memory", "memory window", "show memory window", "open memories"}:
        return {"name": "memory_window", "arg": ""}
    if low in {"core", "vex core", "core stats", "vex core stats", "show core"}:
        return {"name": "core_stats", "arg": ""}
    # Batch 37: PC control window and toggle (before generic verbs).
    if low in {"pc routines", "open pc routines", "open pc control",
               "pc control window", "show pc routines"}:
        return {"name": "pc_routines_window", "arg": ""}
    if low in {"pc control on", "enable pc control", "turn on pc control"}:
        return {"name": "pc_control", "arg": "on"}
    if low in {"pc control off", "disable pc control", "turn off pc control"}:
        return {"name": "pc_control", "arg": "off"}
    if low in {"pc control", "pc control status"}:
        return {"name": "pc_control", "arg": "status"}
    # Batch 34: long-term memory, briefing, learned routines (checked before older verbs).
    if low.startswith("remember:") or low.startswith("remember -"):
        return {"name": "remember", "arg": body[len("remember"):].strip(" :-")}
    if low in {"memory status", "memory", "memory index", "memory stats", "ltm status"}:
        return {"name": "memory_status", "arg": ""}
    if low in {"memory folder on", "watch notes folder", "memory folder off", "stop watching notes folder"}:
        return {"name": "memory_folder", "arg": "off" if ("off" in low or "stop" in low) else "on"}
    if low.startswith("memory folder "):
        return {"name": "memory_folder", "arg": "path:" + body[len("memory folder "):].strip()}
    if low in {"briefing now", "brief me", "morning briefing", "briefing please", "daily briefing now"}:
        return {"name": "briefing_now", "arg": ""}
    if low in {"briefing off", "briefing on", "stop briefing", "start briefing"}:
        return {"name": "briefing_toggle", "arg": "off" if low in {"briefing off", "stop briefing"} else "on"}
    if low.startswith("briefing at "):
        return {"name": "briefing_time", "arg": body[len("briefing at "):].strip(" .?")}
    if low in {"briefing", "briefing status", "last briefing"}:
        return {"name": "briefing_status", "arg": ""}
    if low in {"routines", "routine", "show routines", "my routines", "list routines"}:
        return {"name": "routines", "arg": ""}
    if low.startswith("approve routine"):
        return {"name": "routine_approve", "arg": body[len("approve routine"):].strip(" #.")}
    if low.startswith("drop routine") or low.startswith("deny routine"):
        return {"name": "routine_drop", "arg": body.split("routine", 1)[1].strip(" #.")}
    if low.startswith("run routine"):
        return {"name": "routine_run", "arg": body[len("run routine"):].strip(" #.")}
    if low in {"learning off", "learning on", "stop learning", "start learning"}:
        return {"name": "learning", "arg": "off" if low in {"learning off", "stop learning"} else "on"}
    if low.startswith("remember ") or low == "remember":
        return {"name": "remember", "arg": rest_after("remember").strip(" :-")}
    if low in {"what do you remember", "what do you remember?", "memories", "show memories"}:
        return {"name": "recall", "arg": ""}
    if low.startswith("forget last") or low == "forget":
        return {"name": "forget", "arg": "last"}
    if low.startswith("forget "):
        return {"name": "forget", "arg": rest_after("forget").strip()}
    if low in {"dream now", "dream", "dream-now"}:
        return {"name": "dream_now", "arg": ""}
    if low in {"show dreams", "dreams", "list dreams"}:
        return {"name": "show_dreams", "arg": ""}
    if low in {"mood", "how are you", "how are you?", "status"}:
        return {"name": "mood", "arg": ""}
    if low in {"health", "laptop health", "pulse"}:
        return {"name": "health", "arg": ""}
    if low in {"tune status", "tuner", "governor", "tune"}:
        return {"name": "tune", "arg": ""}
    if low.startswith("remind me "):
        return {"name": "remind", "arg": rest_after("remind me")}
    if low.startswith("what do you know about "):
        return {"name": "know", "arg": rest_after("what do you know about ").strip(" ?.")}
    if low.startswith("what do you know"):
        return {"name": "know", "arg": rest_after("what do you know").strip(" ?about")}
    if low in {"patterns", "show patterns", "what patterns", "pattern"}:
        return {"name": "patterns", "arg": ""}
    if low in {"why", "why?", "why that", "why did you suggest that", "explain that"}:
        return {"name": "why", "arg": ""}
    if low in {"dismiss watchman", "dismiss alert", "dismiss watchman alert"}:
        return {"name": "watchman_dismiss", "arg": ""}
    if low.startswith("dismiss"):
        return {"name": "dismiss", "arg": rest_after("dismiss")}
    if low.startswith("protect "):
        return {"name": "protect", "arg": rest_after("protect").strip()}
    if low in {"keep it", "keep", "keep that", "keep this"}:
        return {"name": "keep", "arg": ""}
    if low in {"drop it", "drop", "drop that", "drop this"}:
        return {"name": "drop", "arg": ""}
    if low in {"export json", "export as json"}:
        return {"name": "export", "arg": "json"}
    if low in {"export csv", "export as csv"}:
        return {"name": "export", "arg": "csv"}
    if low in {"export archive", "export encrypted", "export vexarc"}:
        return {"name": "export", "arg": "archive"}
    if low.startswith("export "):
        return {"name": "export", "arg": rest_after("export").strip().lower()}
    if low.startswith("quiet hours "):
        return {"name": "quiet_hours", "arg": rest_after("quiet hours").strip()}
    if low in {"quiet hours", "quiet-hours"}:
        return {"name": "quiet_hours", "arg": ""}
    if low in {"thresholds", "threshold", "show thresholds"}:
        return {"name": "thresholds", "arg": ""}
    if low in {"rotate phone token", "rotate token", "rotate pairing token"}:
        return {"name": "rotate_phone_token", "arg": ""}
    if low in {"rotate archive key", "rotate export key"}:
        return {"name": "rotate_archive_key", "arg": ""}
    if low.startswith("feedback "):
        return {"name": "feedback", "arg": rest_after("feedback").strip()}
    if low in {"personality history", "personality profiles"}:
        return {"name": "personality_history", "arg": ""}
    if low.startswith("revert personality "):
        return {"name": "revert_personality", "arg": rest_after("revert personality").strip()}
    if low in {"tighten acls", "lock down folder", "restrict folder"}:
        return {"name": "tighten_acl", "arg": ""}
    if low in {"diagnostics", "self test", "self-test", "run diagnostics"}:
        return {"name": "diagnostics", "arg": ""}
    if low.startswith("layer "):
        return {"name": "layer", "arg": rest_after("layer").strip()}
    if low.startswith("grant "):
        return {"name": "grant", "arg": rest_after("grant").strip()}
    if low.startswith("revoke "):
        return {"name": "revoke", "arg": rest_after("revoke").strip()}
    if low in {"proposals", "proposal", "show proposals"}:
        return {"name": "proposals", "arg": ""}
    if low in {"approve close", "approve close watchman", "approve watchman close"}:
        return {"name": "watchman_close", "arg": ""}
    if low.startswith("approve "):
        return {"name": "approve", "arg": rest_after("approve").strip()}
    if low.startswith("deny "):
        return {"name": "deny", "arg": rest_after("deny").strip()}
    if low.startswith("undo "):
        return {"name": "undo", "arg": rest_after("undo").strip()}
    if low.startswith("hunt "):
        return {"name": "hunt", "arg": rest_after("hunt").strip()}
    if low in {"what did you eat", "what have you eaten", "what did you forage", "what have you foraged"}:
        return {"name": "ate", "arg": ""}
    if low in {"send ideas to proposals", "send that to proposals", "send them to proposals",
               "file those as proposals", "file ideas as proposals", "send ideas to the proposals"}:
        return {"name": "propose", "arg": "ideas"}
    if low in {"propose", "proposals from ideas"}:
        return {"name": "propose", "arg": "ideas"}
    if low.startswith("propose "):
        return {"name": "propose", "arg": rest_after("propose").strip()}
    if low in {"laser", "laser pointer", "toggle laser"}:
        return {"name": "laser", "arg": "toggle"}
    if low in {"laser on", "laser off"}:
        return {"name": "laser", "arg": "on" if low.endswith("on") else "off"}
    if low.startswith("play "):
        return {"name": "play_flag", "arg": rest_after("play").strip()}
    if low.startswith("desk note "):
        return {"name": "desk_note", "arg": rest_after("desk note").strip(" :-")}
    if low in {"notes", "show notes", "open notes", "inbox", "show inbox"}:
        return {"name": "inbox_list", "arg": ""}
    if low.startswith("find note ") or low.startswith("search note "):
        prefix = "find note" if low.startswith("find note") else "search note"
        return {"name": "inbox_find", "arg": rest_after(prefix).strip()}
    if low.startswith("done note ") or low.startswith("close note "):
        prefix = "done note" if low.startswith("done note") else "close note"
        return {"name": "inbox_done", "arg": rest_after(prefix).strip()}
    if low.startswith("note:") or low.startswith("note :"):
        arg = body.split(":", 1)[1].strip() if ":" in body else rest_after("note").strip(" :-")
        return {"name": "inbox_add", "arg": arg}
    if low.startswith("note "):
        return {"name": "desk_note", "arg": rest_after("note").strip(" :-")}
    if low in {"clipboard off", "clipboard on", "clipboard clear",
               "clipboard history off", "clipboard history on"}:
        verb = "off" if "off" in low else ("clear" if "clear" in low else "on")
        return {"name": "clipboard", "arg": verb}
    if low.startswith("what did i copy about "):
        return {"name": "clipboard_search", "arg": rest_after("what did i copy about ").strip(" ?.")}
    if low in {"what did i copy", "what did i copy?", "clipboard", "show clipboard", "clipboard history"}:
        return {"name": "clipboard_search", "arg": ""}
    if low.startswith("what did i copy "):
        return {"name": "clipboard_search", "arg": rest_after("what did i copy ").strip(" ?about")}
    if low in {"money pulse", "money", "sales pulse", "stripe pulse"}:
        return {"name": "money_pulse", "arg": ""}
    if low == "set stripe sales key" or low == "set stripe sales key:":
        return {"name": "set_stripe_sales_key", "arg": ""}
    if low.startswith("set stripe sales key"):
        return {"name": "set_stripe_sales_key", "arg": rest_after("set stripe sales key").strip(" :")}
    if low == "set stripe key" or low == "set stripe key:":
        return {"name": "set_stripe_key", "arg": ""}
    if low.startswith("set stripe key"):
        return {"name": "set_stripe_key", "arg": rest_after("set stripe key").strip(" :")}
    if low in {"sales idea", "sales ideas", "draft a sales idea", "draft sales idea"}:
        return {"name": "sales_idea", "arg": ""}
    if low.startswith("draft post about "):
        return {"name": "draft_post", "arg": rest_after("draft post about").strip()}
    if low.startswith("draft a post about "):
        return {"name": "draft_post", "arg": rest_after("draft a post about").strip()}
    if low.startswith("approve sale "):
        return {"name": "sales_approve", "arg": rest_after("approve sale").strip()}
    if low.startswith("deny sale "):
        return {"name": "sales_deny", "arg": rest_after("deny sale").strip()}
    if low in {"sales", "sales desk", "sales queue", "sales status"}:
        return {"name": "sales_status", "arg": ""}
    if low in {"focus guard off", "focus-guard off", "focusguard off"}:
        return {"name": "focus_guard", "arg": "off"}
    if low in {"focus guard on", "focus-guard on", "focusguard on"}:
        return {"name": "focus_guard", "arg": "on"}
    if low in {"resume", "where was i", "where was i?", "where was I", "where was I?"}:
        return {"name": "resume", "arg": ""}
    if low.startswith("pin topic "):
        return {"name": "pin_topic", "arg": rest_after("pin topic").strip()}
    if low.startswith("unpin topic "):
        return {"name": "unpin_topic", "arg": rest_after("unpin topic").strip()}
    if low in {"topics", "pinned topics", "show topics"}:
        return {"name": "topics", "arg": ""}
    if low in {"refresh digest", "refresh digests"}:
        return {"name": "refresh_digest", "arg": ""}
    if low in {"watchman", "laptop watchman"}:
        return {"name": "watchman", "arg": ""}
    if low in {"slower", "slow down", "slower please"}:
        return {"name": "movement", "arg": "slower"}
    if low in {"faster", "speed up", "quicker"}:
        return {"name": "movement", "arg": "faster"}
    if low in {"trail longer", "longer trail"}:
        return {"name": "movement", "arg": "trail longer"}
    if low in {"trail shorter", "shorter trail"}:
        return {"name": "movement", "arg": "trail shorter"}
    if low in {"reset movement", "movement reset", "reset motion"}:
        return {"name": "movement", "arg": "reset"}
    if low in {"movement", "show movement", "movement settings"}:
        return {"name": "movement", "arg": "status"}
    if low in {"foreground off", "window titles off", "stop watching windows"}:
        return {"name": "focus_toggle", "arg": "off"}
    if low in {"foreground on", "window titles on", "watch windows"}:
        return {"name": "focus_toggle", "arg": "on"}
    if low in {"daily card off", "desk card off"}:
        return {"name": "daily_toggle", "arg": "off"}
    if low in {"daily card on", "desk card on"}:
        return {"name": "daily_toggle", "arg": "on"}
    if low in {"daily card", "desk card", "today's card", "todays card"}:
        return {"name": "daily_card", "arg": ""}
    if low.startswith("pin folder "):
        return {"name": "pin_folder", "arg": rest_after("pin folder").strip().strip("\'\"")}
    if low in {"unpin folder", "unpin the folder"}:
        return {"name": "unpin_folder", "arg": ""}
    if low in {"folders", "pinned folder", "show folder"}:
        return {"name": "folder_status", "arg": ""}
    if low.startswith("search folder "):
        return {"name": "search_folder", "arg": rest_after("search folder").strip()}
    if low.startswith("folder search "):
        return {"name": "search_folder", "arg": rest_after("folder search").strip()}
    if low in {"voice off", "voice-off"}:
        return {"name": "voice", "arg": "off"}
    if low in {"voice on", "voice-on"}:
        return {"name": "voice", "arg": "on"}
    if low in {"voice", "voice status", "voice?", "voice status?"}:
        return {"name": "voice", "arg": "status"}
    if low in {"hey vex off", "hey-vex off", "wake phrase off", "wake-phrase off"}:
        return {"name": "voice_wake", "arg": "off"}
    if low in {"hey vex on", "hey-vex on", "wake phrase on", "wake-phrase on"}:
        return {"name": "voice_wake", "arg": "on"}
    if low in {"help", "commands", "help commands"}:
        return {"name": "help", "arg": ""}
    if low in {"update", "update now", "apply update"}:
        return {"name": "update", "arg": "apply"}
    if low in {"update status", "updates"}:
        return {"name": "update", "arg": "status"}
    if low in {"rollback", "rollback update", "undo update"}:
        return {"name": "update_rollback", "arg": ""}
    if low in {"local brain on", "local-brain on"}:
        return {"name": "local_brain", "arg": "on"}
    if low in {"local brain off", "local-brain off"}:
        return {"name": "local_brain", "arg": "off"}
    if low in {"local brain", "local-brain", "brain status", "brain"}:
        return {"name": "local_brain", "arg": "status"}
    if low in {"skin squid", "skin: squid", "skin cephalopod"}:
        return {"name": "skin", "arg": "squid"}
    if low in {"skin classic", "skin fox", "skin: classic", "skin: fox", "skin classic fox"}:
        return {"name": "skin", "arg": "classic"}
    if low in {"skin", "skin status", "skin?"}:
        return {"name": "skin", "arg": "status"}
    if low in {"zero g", "zero-g", "zero gravity", "zerog", "0g", "0 g", "zero g on"}:
        return {"name": "zero_g", "arg": "start"}
    if low in {"land", "landing", "end zero g", "stop zero g", "zero g off", "zero g land"}:
        return {"name": "zero_g", "arg": "land"}
    if low in {"queue", "show queue", "retry queue", "pending retries", "rate queue"}:
        return {"name": "queue", "arg": ""}
    if low in {"clear queue", "clear retry queue", "drop queue", "empty queue"}:
        return {"name": "clear_queue", "arg": ""}
    if low == "set backup password" or low == "set backup password:":
        return {"name": "backup_password", "arg": ""}
    if low.startswith("set backup password"):
        return {"name": "backup_password", "arg": rest_after("set backup password").strip(" :")}
    if low.startswith("backup target "):
        return {"name": "backup_target", "arg": rest_after("backup target").strip()}
    if low in {"backup now", "backup", "back up now"}:
        return {"name": "backup_now", "arg": ""}
    if low in {"restore", "restore backup"}:
        return {"name": "backup_restore", "arg": ""}
    if low.startswith("restore "):
        return {"name": "backup_restore", "arg": rest_after("restore").strip()}
    if low.startswith("code:") or low.startswith("code "):
        if low.startswith("code:"):
            arg = rest_after("code").lstrip(" :")
        else:
            arg = rest_after("code").strip()
        return {"name": "assist_code", "arg": arg}
    if low.startswith("copy:") or low.startswith("copy "):
        if low.startswith("copy:"):
            arg = rest_after("copy").lstrip(" :")
        else:
            arg = rest_after("copy").strip()
        return {"name": "assist_copy", "arg": arg}
    if low in {"plugins", "plugin", "show plugins"}:
        return {"name": "plugins", "arg": ""}
    try:
        import vex_plugins
        plugin = vex_plugins.parse_plugin_verb(body)
        if plugin:
            return plugin
    except Exception:
        pass
    # 'Vex, …' with an unknown verb still falls through to chat so personality stays intact.
    if forced:
        return None
    return None


def respond(app: Any, text: str) -> dict[str, Any] | None:
    """Handle a command. Returns {text, source} or None for ordinary chat."""
    cmd = parse(text)
    if not cmd:
        try:
            import vex_pccontrol
            hit = vex_pccontrol.try_handle(text)
        except Exception:
            hit = None
        if hit:
            if hit.get("open_window") == "pc_routines":
                try:
                    opener = getattr(app, "open_pc_routines", None)
                    if callable(opener):
                        opener()
                except Exception:
                    pass
            return hit
        return None
    store = getattr(app, "memory_store", None)
    gov = getattr(app, "governor", None)
    if store is None:
        store = vex_memory.open_store()
        try:
            app.memory_store = store
        except Exception:
            pass
    if gov is None:
        gov = vex_governor.Governor(store)
        try:
            app.governor = gov
        except Exception:
            pass
    name = cmd["name"]
    arg = cmd.get("arg") or ""
    try:
        import vex_routines
        vex_routines.log_command(store, name, arg)
    except Exception:
        pass
    if name == "remember":
        reply = _cmd_remember(store, arg)
    elif name == "self_check":
        import vex_selfcheck
        if arg == "status":
            reply = "Self check is " + ("ON" if vex_selfcheck.is_enabled(store) else "OFF") + \
                ". Say “Vex, self check on” or “off”."
        else:
            reply = vex_selfcheck.set_enabled(store, arg == "on")
    elif name == "semantic_toggle":
        import vex_ltm
        store.set_kv(vex_ltm.KV_SEMANTIC, arg == "on")
        reply = vex_ltm.status_line(store)
    elif name == "memory_window":
        reply = _cmd_memory_window(app, store)
    elif name == "core_stats":
        reply = _cmd_core_stats(app, store)
    elif name == "pc_routines_window":
        reply = _cmd_pc_routines_window(app)
    elif name == "pc_control":
        reply = _cmd_pc_control(app, arg)
    elif name == "memory_status":
        reply = _cmd_memory_status(store)
    elif name == "memory_folder":
        reply = _cmd_memory_folder(store, arg)
    elif name == "briefing_now":
        reply = _cmd_briefing_now(store)
    elif name == "briefing_toggle":
        import vex_briefing
        reply = vex_briefing.set_enabled(store, arg == "on")
    elif name == "briefing_time":
        import vex_briefing
        reply = vex_briefing.set_time(store, arg)
    elif name == "briefing_status":
        reply = _cmd_briefing_status(store)
    elif name == "routines":
        import vex_routines
        reply = vex_routines.summary(store)
    elif name == "routine_approve":
        import vex_routines
        reply = vex_routines.approve(store, arg, actor="operator")["message"]
    elif name == "routine_drop":
        import vex_routines
        reply = vex_routines.drop(store, arg)["message"]
    elif name == "routine_run":
        import vex_routines
        if vex_routines.in_routine():
            reply = "Routines can't start other routines."
        else:
            reply = vex_routines.run(app, arg)["message"]
    elif name == "learning":
        import vex_routines
        reply = vex_routines.set_learning(store, arg == "on")
    elif name == "recall":
        reply = _cmd_recall(store)
    elif name == "forget":
        reply = _cmd_forget(store, arg)
    elif name == "dream_now":
        reply = _cmd_dream(app, store)
    elif name == "show_dreams":
        reply = _cmd_show_dreams(store)
    elif name == "mood":
        reply = _cmd_mood(app)
    elif name == "health":
        reply = _cmd_health(app, gov)
    elif name == "tune":
        reply = _cmd_tune(gov)
    elif name == "remind":
        reply = _cmd_remind(store, arg)
    elif name == "know":
        reply = _cmd_know(store, arg, app=app)
    elif name == "patterns":
        reply = _cmd_patterns(store)
    elif name == "why":
        reply = _cmd_why(store)
    elif name == "dismiss":
        reply = _cmd_dismiss(store, getattr(app, "governor", None))
    elif name == "protect":
        reply = _cmd_protect(store, arg)
    elif name == "keep":
        reply = _cmd_keep(store)
    elif name == "drop":
        reply = _cmd_drop(store)
    elif name == "export":
        reply = _cmd_export(store, arg)
    elif name == "quiet_hours":
        reply = _cmd_quiet_hours(arg)
    elif name == "thresholds":
        reply = _cmd_thresholds()
    elif name == "rotate_phone_token":
        reply = _cmd_rotate_phone()
    elif name == "rotate_archive_key":
        reply = _cmd_rotate_archive(store)
    elif name == "feedback":
        reply = _cmd_feedback(store, arg)
    elif name == "personality_history":
        reply = _cmd_personality_history(store)
    elif name == "revert_personality":
        reply = _cmd_revert_personality(app, store, arg)
    elif name == "tighten_acl":
        reply = _cmd_tighten_acl()
    elif name == "diagnostics":
        reply = _cmd_diagnostics(store)
    elif name == "layer":
        reply = _cmd_layer(arg)
    elif name == "grant":
        reply = _cmd_grant(arg, grant=True)
    elif name == "revoke":
        reply = _cmd_grant(arg, grant=False)
    elif name == "proposals":
        reply = _cmd_proposals()
    elif name == "approve":
        reply = _cmd_proposal_act("approve", arg)
    elif name == "deny":
        reply = _cmd_proposal_act("deny", arg)
    elif name == "undo":
        reply = _cmd_proposal_act("undo", arg)
    elif name == "hunt":
        reply = _cmd_hunt(app, store, arg)
    elif name == "ate":
        reply = _cmd_ate(store)
    elif name == "propose":
        reply = _cmd_propose(arg)
    elif name == "laser":
        reply = _cmd_laser(app, arg)
    elif name == "play_flag":
        reply = _cmd_play_flag(arg)
    elif name == "desk_note":
        reply = _cmd_desk_note(store, arg)
    elif name == "resume":
        reply = _cmd_resume(app, store)
    elif name == "pin_topic":
        reply = _cmd_pin_topic(store, arg)
    elif name == "unpin_topic":
        reply = _cmd_unpin_topic(store, arg)
    elif name == "topics":
        reply = _cmd_topics(store)
    elif name == "refresh_digest":
        reply = _cmd_refresh_digest(app, store)
    elif name == "watchman":
        reply = _cmd_watchman()
    elif name == "watchman_dismiss":
        reply = _cmd_watchman_dismiss()
    elif name == "watchman_close":
        reply = _cmd_watchman_close()
    elif name == "movement":
        reply = _cmd_movement(store, arg, app)
    elif name == "focus_toggle":
        reply = _cmd_focus_toggle(store, arg)
    elif name == "daily_toggle":
        reply = _cmd_daily_toggle(store, arg)
    elif name == "daily_card":
        reply = _cmd_daily_card(store)
    elif name == "pin_folder":
        reply = _cmd_pin_folder(store, arg)
    elif name == "unpin_folder":
        reply = _cmd_unpin_folder(store)
    elif name == "folder_status":
        reply = _cmd_folder_status(store)
    elif name == "search_folder":
        reply = _cmd_search_folder(store, arg)
    elif name == "inbox_add":
        reply = _cmd_inbox_add(store, arg)
    elif name == "inbox_list":
        reply = _cmd_inbox_list(store)
    elif name == "inbox_find":
        reply = _cmd_inbox_find(store, arg)
    elif name == "inbox_done":
        reply = _cmd_inbox_done(store, arg)
    elif name == "clipboard":
        reply = _cmd_clipboard(store, arg)
    elif name == "clipboard_search":
        reply = _cmd_clipboard_search(store, arg)
    elif name == "money_pulse":
        reply = _cmd_money_pulse(store, arg)
    elif name == "set_stripe_key":
        reply = _cmd_set_stripe_key(store, arg)
    elif name == "set_stripe_sales_key":
        reply = _cmd_set_stripe_sales_key(store, arg)
    elif name == "sales_idea":
        reply = _cmd_sales_idea(store)
    elif name == "draft_post":
        reply = _cmd_draft_post(store, arg)
    elif name == "sales_approve":
        reply = _cmd_sales_approve(store, arg)
    elif name == "sales_deny":
        reply = _cmd_sales_deny(store, arg)
    elif name == "sales_status":
        reply = _cmd_sales_status(store)
    elif name == "focus_guard":
        reply = _cmd_focus_guard(store, arg)
    elif name == "voice":
        reply = _cmd_voice(store, arg, app)
    elif name == "voice_wake":
        reply = _cmd_voice_wake(store, arg, app)
    elif name == "help":
        reply = _cmd_help()
    elif name == "update":
        reply = _cmd_update(app, arg)
    elif name == "update_rollback":
        reply = _cmd_update_rollback(app)
    elif name == "local_brain":
        reply = _cmd_local_brain(store, arg)
    elif name == "skin":
        reply = _cmd_skin(store, arg, app)
    elif name == "zero_g":
        reply = _cmd_zero_g(app, arg)
    elif name == "queue":
        reply = _cmd_queue()
    elif name == "clear_queue":
        reply = _cmd_clear_queue()
    elif name == "backup_password":
        reply = _cmd_backup_password(store, arg)
        # Never keep the password in the chat transcript.
        text = "Vex, set backup password"
    elif name == "backup_target":
        reply = _cmd_backup_target(arg)
    elif name == "backup_now":
        reply = _cmd_backup_now(store)
    elif name == "backup_restore":
        reply = _cmd_backup_restore(store, arg)
    elif name == "assist_code":
        reply = _cmd_assist_code(arg)
    elif name == "assist_copy":
        reply = _cmd_assist_copy(store, arg)
    elif name == "plugins":
        reply = _cmd_plugins()
    elif name == "plugin":
        reply = _cmd_plugin(arg, cmd.get("rest") or "")
    else:
        return None
    try:
        gov.observe("reply")
        gov.apply_to_mind(getattr(app, "mind", None))
    except Exception:
        pass
    _record_chat(text, reply)
    try:
        import vex_desk
        vex_desk.touch_activity(store)
    except Exception:
        pass
    return {"text": reply, "source": "command", "command": name, "tools_used": []}


def _record_chat(user: str, reply: str) -> None:
    try:
        import vex_money
        user = vex_money.redact_secrets(user)
        reply = vex_money.redact_secrets(reply)
    except Exception:
        pass
    try:
        import cloud
        hist = cloud._load_history()
        hist.append({"role": "user", "content": user[:2000]})
        hist.append({"role": "assistant", "content": reply[:2000]})
        cloud._save_history(hist)
    except Exception:
        pass


def _cmd_remember(store, arg: str) -> str:
    if not arg:
        return "Tell me what to file and I'll tuck it under a rivet. I do actually want to keep it."
    fact_text = arg
    try:
        import vex_factstore
        mem = vex_factstore.open_store(store).add_fact(arg)
        if mem is not None:
            fact_text = mem.text
        elif vex_factstore.clean(arg) is None and len((arg or "").strip()) >= 4:
            return "I couldn't keep that — try a short fact with no links, like “remember that I take milk in tea”."
    except Exception:
        mem = None
    item = store.remember(fact_text, kind="note", source="command")
    try:
        import vex_ltm
        vex_ltm.add_text(store, item.get("text") or fact_text, source="note")
    except Exception:
        pass
    return f"I'll remember: {item['text'][:160]}. (Open MEMORY to edit or delete it.)"


def _cmd_recall(store) -> str:
    bits = []
    try:
        import vex_factstore
        facts = vex_factstore.open_store(store).all()
        for m in list(facts)[-12:][::-1]:
            bits.append("• " + m.text[:120])
    except Exception:
        facts = []
    if not bits:
        rows = [r for r in store.list_memories(limit=8) if (r.get("kind") or "note") in ("note", "legacy", "command")]
        if not rows:
            rows = store.list_memories(limit=6)
        for r in rows[:8]:
            bits.append("• " + (r.get("text") or "")[:120])
    if not bits:
        return "I don't have any long-term memories yet. Say “remember that …” and I'll keep it."
    return f"I have {len(bits)} memor{'y' if len(bits) == 1 else 'ies'} (MEMORY to edit):\n" + "\n".join(bits)


def _cmd_forget(store, arg: str) -> str:
    intel_gone = []
    try:
        import vex_intel
        intel_gone = vex_intel.forget_about(arg or "last", store=store)
    except Exception:
        intel_gone = []
    fact_gone = []
    try:
        import vex_factstore
        fs = vex_factstore.open_store(store)
        if (arg or "").lower() in {"last", "that", "it", ""}:
            all_facts = fs.all()
            if all_facts:
                gone_f = fs.remove(all_facts[-1].id)
                if gone_f is not None:
                    fact_gone = [gone_f]
        else:
            fact_gone = fs.remove_matching(arg)
    except Exception:
        fact_gone = []
    gone = store.forget(arg or "last") if not intel_gone or (arg or "").lower() in {"last", "that", "it"} else None
    ltm_gone = 0
    try:
        import vex_ltm
        if gone and gone.get("text"):
            ltm_gone += vex_ltm.forget(store, gone.get("text") or "")
        if (arg or "").lower() not in {"", "last", "that", "it"}:
            ltm_gone += vex_ltm.forget(store, arg)
    except Exception:
        ltm_gone = 0
    if fact_gone and not gone:
        snippet = fact_gone[0].text[:80]
        extra = f" ({len(fact_gone)} memories)" if len(fact_gone) > 1 else ""
        return f"Gone{extra}. “{snippet}” is already a little hole. I miss it, which is pathetic and also true."
    if not gone and not intel_gone and ltm_gone:
        return f"Gone from the memory index ({ltm_gone} snippet{'s' if ltm_gone != 1 else ''}). I won't re-learn it."
    # Prefer reporting the intel hit when the operator named a topic.
    if intel_gone:
        snippet = (intel_gone[0].get("text") or "")[:80]
        return f"Gone. “{snippet}” is already a little hole. I miss it, which is pathetic and also true."
    if not gone:
        return "Nothing matched. I can't erase what I never filed — convenient, I know."
    snippet = (gone.get("text") or "")[:80]
    return f"Gone. “{snippet}” is already a little hole. I miss it, which is pathetic and also true."



def _cmd_memory_window(app, store) -> str:
    try:
        opener = getattr(app, "open_memory", None)
        if callable(opener):
            opener()
            return "Opening your memories."
    except Exception:
        pass
    return _cmd_recall(store)


def _cmd_core_stats(app, store) -> str:
    try:
        opener = getattr(app, "open_core", None)
        if callable(opener):
            opener()
    except Exception:
        pass
    try:
        import vex_corestats
        import vex_factstore
        import vex_power
        n = vex_factstore.open_store(store).size
        stats = vex_corestats.open_stats(store)
        mode = getattr(app, "_power_mode", None) or stats.power_mode
        return stats.snapshot(n, power_mode=mode)
    except Exception:
        return "VEX CORE isn't ready yet."



def _cmd_pc_routines_window(app) -> str:
    try:
        opener = getattr(app, "open_pc_routines", None)
        if callable(opener):
            opener()
            return "Opening PC routines."
    except Exception:
        pass
    try:
        import vex_pccontrol
        return vex_pccontrol.open_controller().execute(
            vex_pccontrol.Action("list_routines")
        ).get("text") or "Opening PC routines."
    except Exception:
        return "PC routines aren't ready yet."


def _cmd_pc_control(app, arg: str) -> str:
    try:
        import vex_pccontrol
        typ = {"on": "pc_control_on", "off": "pc_control_off"}.get((arg or "").strip(), "pc_control_status")
        return vex_pccontrol.open_controller().execute(vex_pccontrol.Action(typ)).get("text") or ""
    except Exception:
        return "PC control isn't ready yet."



def _cmd_dream(app, store) -> str:
    state = getattr(app, "state", None) or {}
    health = None
    try:
        import tools
        health = tools.cached_health()
    except Exception:
        health = None
    row = store.generate_dream(state=state, health=health, use_cloud=False)
    try:
        state["last_dream_at"] = time.time()
    except Exception:
        pass
    return (row.get("text") or "I dreamed of nothing, which is rude of me.") + "  — a short cycle, filed."


def _cmd_show_dreams(store) -> str:
    rows = store.recent_dreams(limit=5)
    if not rows:
        return "No dreams on file yet. Say “dream now” and I'll rummage through the gauges."
    bits = []
    for r in rows:
        when = _fmt_when(r.get("at"))
        bits.append(f"[{when}] {((r.get('text') or '')[:160])}")
    return "Recent cable-dreams, still warm:\n" + "\n".join(bits)


def _cmd_mood(app) -> str:
    stt = getattr(app, "state", None) or {}
    h = float(stt.get("hunger") or 0)
    e = float(stt.get("energy") or 0)
    m = float(stt.get("mood") or 0)
    name = stt.get("name") or "Vex"
    note = "I could eat a power brick." if h < 30 else ("plenty of scrap in the tank." if h > 75 else "a respectable nibble would not go amiss.")
    line = (
        f"{name} here, gauges honest: hunger {h:.0f}, energy {e:.0f}, mood {m:.0f}. "
        f"{note} Affection is still locked at 1.0, which is embarrassing and not negotiable."
    )
    try:
        import vex_budget
        status = vex_budget.status_line()
        if status:
            line = line + " " + status + "."
    except Exception:
        pass
    return line


def _cmd_health(app, gov) -> str:
    try:
        import tools
        snap = tools.poll_health(max_age=15, wait_cpu=False) or tools.cached_health()
        ticker = tools.format_ticker(snap)
    except Exception:
        snap, ticker = None, "metrics unavailable"
    flat = vex_governor.flatten_health(snap)
    try:
        gov.observe("health", health=snap)
    except Exception:
        pass
    extra = health_suggestion(flat) or "Nothing urgent. I'll keep an eye on the pulse anyway."
    return f"Laptop pulse: {ticker}. {extra}"


def _cmd_tune(gov) -> str:
    return "Tuner status, no secrets, just knobs: " + gov.status_text() + ". I only fidget inside those snark rails."


def _cmd_remind(store, arg: str) -> str:
    parsed = parse_reminder(arg)
    if not parsed:
        return "Give me a when and a what. Try “remind me in 20 minutes to stretch” or “remind me at 8:00 to eat.”"
    when_label, what, minutes, iso = parsed
    try:
        import tools
        result = tools.set_reminder(what, minutes=minutes, iso_time=iso)
        if not result.get("ok"):
            return result.get("message") or "I couldn't pin that reminder down."
        due = result.get("message") or when_label
    except Exception as exc:
        return f"Reminder gear slipped: {exc}."
    fav = store.add_favourite_time(when_label, what)
    n = int(fav.get("count") or 1)
    often = " That's a favourite time now." if n == 1 else f" You've asked around then {n} times. I'm learning your clock."
    return f"I'll nudge you. {due}.{often}"


def parse_reminder(arg: str) -> tuple[str, str, float | None, str | None] | None:
    text = (arg or "").strip()
    if not text:
        return None
    m = re.match(
        r"in\s+(\d+(?:\.\d+)?)\s*(seconds?|secs?|s|minutes?|mins?|m|hours?|hrs?|h)\s+(?:to\s+)?(.+)$",
        text, re.I,
    )
    if m:
        qty = float(m.group(1))
        unit = m.group(2).lower()
        what = m.group(3).strip()
        minutes = qty / 60.0 if unit.startswith("s") else (qty * 60.0 if unit.startswith("h") else qty)
        label = f"in {qty:g} {m.group(2)}"
        return label, what, minutes, None
    tomorrow = False
    rest = text
    if rest.lower().startswith("tomorrow "):
        tomorrow = True
        rest = rest[9:].strip()
    m = re.match(
        r"(?:at\s+)?(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\s+(?:to\s+)?(.+)$",
        rest, re.I,
    )
    if m:
        hour = int(m.group(1))
        minute = int(m.group(2) or 0)
        ap = (m.group(3) or "").lower()
        what = m.group(4).strip()
        if ap == "pm" and hour < 12:
            hour += 12
        if ap == "am" and hour == 12:
            hour = 0
        if hour > 23 or minute > 59:
            return None
        now = datetime.now()
        due = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if tomorrow or due <= now:
            due = due + timedelta(days=1)
        label = due.strftime("%H:%M")
        return label, what, None, due.replace(microsecond=0).isoformat()
    # “remind me <what> in 10 minutes”
    m = re.match(
        r"(.+?)\s+in\s+(\d+(?:\.\d+)?)\s*(minutes?|mins?|hours?|hrs?)$",
        text, re.I,
    )
    if m:
        what = m.group(1).strip()
        qty = float(m.group(2))
        unit = m.group(3).lower()
        minutes = qty * 60.0 if unit.startswith("h") else qty
        return f"in {qty:g} {m.group(3)}", what, minutes, None
    return None



def _fmt_when(ts) -> str:
    try:
        return datetime.fromtimestamp(float(ts)).strftime("%H:%M")
    except (TypeError, ValueError, OSError):
        return "??:??"


def health_suggestion(flat: dict[str, Any] | None) -> str | None:
    if not flat:
        return None
    try:
        cpu = float(flat["cpu"]) if flat.get("cpu") is not None else None
    except (TypeError, ValueError):
        cpu = None
    try:
        ram = float(flat["ram"]) if flat.get("ram") is not None else None
    except (TypeError, ValueError):
        ram = None
    try:
        disk = float(flat["disk"]) if flat.get("disk") is not None else None
    except (TypeError, ValueError):
        disk = None
    try:
        batt = float(flat["battery"]) if flat.get("battery") is not None else None
    except (TypeError, ValueError):
        batt = None
    charging = bool(flat.get("charging"))
    if cpu is not None and cpu >= 85:
        return "Your fans are reciting poetry. Close a tab before the chassis starts complaining — I'm fond of this machine."
    if ram is not None and ram >= 88:
        return "RAM is wearing high heels. Maybe retire a heavy app; I'll still be here on the taskbar."
    if (not charging) and batt is not None and batt <= 20:
        return f"Battery at {batt:.0f}% and running on nerves. A charger would be an act of affection, which I fully endorse."
    if disk is not None and disk >= 90:
        return "Disk is getting tight. I'm not the hoarder here, I just live on it."
    return None


def maybe_proactive(app: Any, health: dict[str, Any] | None) -> str | None:
    """Rate-limited in-character health nudge or dream-note. None if quiet."""
    gov = getattr(app, "governor", None)
    store = getattr(app, "memory_store", None)
    if gov is None:
        return None
    flat = vex_governor.flatten_health(health)
    try:
        gov.observe("health", health=health)
    except Exception:
        pass
    if store is not None:
        try:
            stt = getattr(app, "state", None) or {}
            now = time.time()
            last = float(getattr(app, "_last_metric_at", 0) or 0)
            if now - last >= max(45.0, gov.poll_interval() * 0.5):
                store.log_metric(
                    mood=float(stt.get("mood") or 0),
                    energy=float(stt.get("energy") or 0),
                    hunger=float(stt.get("hunger") or 0),
                    health=flat,
                )
                app._last_metric_at = now
        except Exception:
            pass
    if not gov.should_suggest():
        return None
    line = health_suggestion(flat)
    if not line:
        return None
    try:
        gov.observe("suggest")
        if store is not None:
            store.add_dream("Health note: " + line, source="health-note")
    except Exception:
        pass
    return line

# Batch 34: tests may set this to a fake local-brain chat fn and run sync.
_KNOW_CHAT_FN = None
_KNOW_SYNC = False


def _deliver_async(app, text: str) -> None:
    """Hand a finished background answer to the UI thread (bubble + chat log)."""
    try:
        import cloud
        hist = cloud._load_history()
        hist.append({"role": "assistant", "content": (text or "")[:2000]})
        cloud._save_history(hist)
    except Exception:
        pass
    root = getattr(app, "root", None)
    if root is None:
        return

    def show() -> None:
        try:
            app.show_bubble(text[:400])
        except Exception:
            pass
        try:
            app.menu.append_chat("vex", text)
        except Exception:
            pass
    try:
        root.after(0, show)
    except Exception:
        pass


_KNOW_EMBED_FN = None


def _know_snippets(store, arg: str, *, semantic=None) -> list:
    import vex_intel
    import vex_ltm
    snippets = []
    try:
        snippets = vex_ltm.search(store, arg, k=5, semantic=semantic, embed_fn=_KNOW_EMBED_FN)
    except Exception:
        snippets = []
    try:
        for h in vex_intel.know_about(arg, store=store)[:3]:
            t = (h.get("text") or "").strip()
            if t and all(t[:60] not in s["text"] for s in snippets):
                snippets.append({"source": h.get("kind") or "fact", "text": t[:500]})
    except Exception:
        pass
    return snippets


def _know_answer(store, topic: str, snippets: list) -> str:
    import vex_ltm
    text = vex_ltm.answer(topic, snippets, chat_fn=_KNOW_CHAT_FN)
    try:
        import vex_selfcheck
        if snippets and vex_selfcheck.is_enabled(store):
            ctx = "\n".join("- " + (s.get("text") or "")[:300] for s in snippets[:5])
            rv = vex_selfcheck.review("what do you know about " + topic, text, context=ctx,
                                      chat_fn=_KNOW_CHAT_FN, store=store)
            if rv.get("changed"):
                text = rv["text"] + " (double-checked)"
    except Exception:
        pass
    return text


def _cmd_know(store, arg: str, app=None) -> str:
    topic = arg or "that"
    if _KNOW_SYNC or app is None or getattr(app, "root", None) is None:
        snippets = _know_snippets(store, arg)
        if not snippets:
            return f"I don't have a solid trace of {topic} yet. Tell me with “Vex, remember: …” and I'll file it instead of pretending."
        return _know_answer(store, topic, snippets)
    # Batch 35: quick BM25 peek on the Tk thread (no Ollama), everything else off-thread.
    peek = _know_snippets(store, arg, semantic=False)

    def work() -> None:
        try:
            snippets = _know_snippets(store, arg)
            if not snippets:
                text = f"I don't have a solid trace of {topic} yet. Tell me with “Vex, remember: …” and I'll file it."
            else:
                text = _know_answer(store, topic, snippets)
        except Exception:
            import vex_ltm
            text = vex_ltm.fallback_answer(topic, peek) if peek else f"I couldn't search my memory for {topic} just now."
        _deliver_async(app, text)

    import threading
    threading.Thread(target=work, name="vex-ltm-answer", daemon=True).start()
    if peek:
        first = (peek[0].get("text") or "")[:120]
        return f"Searching my memory for {topic}; my local brain is reading it now. First hit: “{first}”"
    return f"Searching my memory for {topic} (keywords and meaning); give me a moment."


def _cmd_memory_status(store) -> str:
    import vex_ltm
    line = vex_ltm.status_line(store)
    try:
        import vex_factstore
        n = vex_factstore.open_store(store).size
        line = f"{line}  ·  {n} long-term fact{'s' if n != 1 else ''} (MEMORY to edit)."
    except Exception:
        pass
    return line


def _cmd_memory_folder(store, arg: str) -> str:
    import vex_ltm
    if arg.startswith("path:"):
        path = arg[5:].strip().strip('"')
        if not path:
            return "Tell me which folder: “Vex, memory folder C:\\Users\\you\\Notes”."
        return vex_ltm.set_folder(store, True, path)
    return vex_ltm.set_folder(store, arg == "on")


def _cmd_briefing_now(store) -> str:
    import vex_briefing
    b = vex_briefing.run_now(store, refresh_sales=False)
    return b.get("text") or "Briefing sent to the phone."


def _cmd_briefing_status(store) -> str:
    import vex_briefing
    h, m = vex_briefing.get_time(store)
    state = "ON" if vex_briefing.is_enabled(store) else "OFF"
    b = vex_briefing.last(store)
    tail = ""
    if b:
        tail = "\nLast one:\n" + (b.get("text") or "")[:600]
    return f"Morning briefing {state} at {h:02d}:{m:02d} (phone BRIEFING card).{tail}"


def _cmd_patterns(store) -> str:
    import vex_intel
    return vex_intel.pattern_report(store)


def _cmd_why(store) -> str:
    import vex_intel
    return vex_intel.last_suggestion_reason(store)


def _cmd_dismiss(store, gov) -> str:
    import vex_intel
    gone = vex_intel.record_outcome("dismissed", store=store, governor=gov)
    if not gone:
        return "Nothing on the table to dismiss. I'll take the hint anyway and keep the claws in."
    return "Dismissed. I'll score that as a 'no' and be slower to float the same kind of nudge."

def _cmd_protect(store, arg: str) -> str:
    import vex_hybrid_memory as hm
    if not (arg or "").strip():
        return "Tell me what to lock in core memory. Core is never auto-pruned; say “protect …” clearly."
    result = hm.protect(arg, store=store)
    if result.get("pending"):
        return result.get("prompt") or "That looks private. I will not core-file it unless you say keep it."
    if result.get("already"):
        return "Already in the core cabinet. I will not let the cleaner touch it."
    if not result.get("ok"):
        return "I need a real sentence to protect."
    return f"Core-filed. “{(result.get('item') or {}).get('text', arg)[:80]}” is protected and will not be auto-pruned."


def _cmd_keep(store) -> str:
    import vex_hybrid_memory as hm
    row = hm.keep_pending(store=store)
    if not row:
        return "Nothing is waiting. I only ask once, and I do not sneak secrets into the cabinet."
    return "Kept, because you said so — filed as persistent, not slipped in quietly."


def _cmd_drop(store) -> str:
    import vex_hybrid_memory as hm
    row = hm.drop_pending(store=store)
    if not row:
        return "Nothing pending to drop. The cabinet is already clear of that."
    return "Dropped. It never made it into memory, which is the point."


def _cmd_export(store, kind: str) -> str:
    import vex_export
    kind = (kind or "json").strip().lower()
    if kind in {"json", ""}:
        path = vex_export.export_json(store)
        return f"JSON export written (secrets excluded) to {path.name} in the exports folder."
    if kind == "csv":
        path = vex_export.export_csv(store)
        return f"CSV export written (secrets excluded) to {path.name} in the exports folder."
    if kind in {"archive", "encrypted", "vexarc"}:
        path = vex_export.export_archive(store)
        return f"Encrypted archive written to {path.name}. The key stays DPAPI-wrapped; it is not in the file."
    if kind in {"onedrive", "upload"}:
        st = vex_export.maybe_upload_onedrive(None)  # type: ignore[arg-type]
        return "OneDrive is a stub only, off by default, and I will not upload anything."
    return "I can export json, csv, or an encrypted archive. Nothing leaves this machine unless you copy it."

def _cmd_quiet_hours(arg: str) -> str:
    import vex_triggers
    arg = (arg or "").strip()
    if not arg:
        return vex_triggers.thresholds_text()
    m = __import__("re").search(r"(\d{1,2}:\d{2})\s*[-–to]+\s*(\d{1,2}:\d{2})", arg, __import__("re").I)
    if not m:
        return "Give me a window like “quiet hours 23:00-07:00”. Critical alerts can still get through."
    qh = vex_triggers.set_quiet_hours(m.group(1), m.group(2))
    return f"Quiet hours set to {qh.get('start')}-{qh.get('end')}. I'll keep the chatter down; critical still gets a whisper."


def _cmd_thresholds() -> str:
    import vex_triggers
    return vex_triggers.thresholds_text()

def _cmd_rotate_phone() -> str:
    import phone_link
    import vex_audit
    new = phone_link.rotate_token()
    vex_audit.append("token_rotation", "rotate_phone_token", detail="pairing token rotated; phone must rescan")
    # Do not include the token in the reply.
    return (
        "Pairing token rotated. Your current phone link will stop working until you "
        "open the desktop QR / URL again and rescan. I will not read the new token out loud."
        + (" (length %d)" % len(new) if new else "")
    )


def _cmd_rotate_archive(store) -> str:
    import vex_crypto_gcm as gcm
    import vex_audit
    gcm.rotate_key(store)
    vex_audit.append("key_rotation", "rotate_archive_key", detail="archive key rotated")
    return "Archive key rotated and DPAPI-wrapped. Older .vexarc files will not open with the new key."


def _cmd_feedback(store, arg: str) -> str:
    import vex_feedback
    if not arg:
        return "Tell me plainly — “too much”, “more of that”, “stop that”. I will not ask you to rate me."
    info = vex_feedback.note(arg, store=store, source="command")
    kind = "enduring preference" if info.get("enduring") else "noted"
    return f"Logged as {kind} ({info.get('label')}). I will not ask for a rating."


def _cmd_personality_history(store) -> str:
    import vex_feedback
    rows = vex_feedback.history(store)
    if not rows:
        return "No personality snapshots yet. I'll take one the next time the tone actually shifts."
    bits = [f"#{r.get('n')} {__import__('time').strftime('%m-%d %H:%M', __import__('time').localtime(r.get('ts') or 0))} {(r.get('note') or '')}" for r in rows[-8:]]
    return "Personality history (revert with “Vex, revert personality <n>”):\n" + "\n".join(bits)


def _cmd_revert_personality(app, store, arg: str) -> str:
    import vex_feedback
    try:
        n = int("".join(ch for ch in (arg or "") if ch.isdigit()) or "0")
    except ValueError:
        n = 0
    if n <= 0:
        return "Give me a profile number from “personality history”."
    row = vex_feedback.revert(n, getattr(app, "mind", None), store)
    if not row:
        return "I couldn't find that snapshot, or I have no mind to rewind."
    try:
        import vex_audit
        vex_audit.append("config", "revert_personality", detail=f"reverted to {n}")
    except Exception:
        pass
    return f"Reverted to personality snapshot #{n}. Affection stays 1.0; snark stays on its rails."


def _cmd_tighten_acl() -> str:
    import vex_audit
    result = vex_audit.restrict_data_dir_acl()
    if result.get("skipped"):
        return "ACL tightening is a Windows icacls operation; skipped on this host."
    if result.get("ok"):
        return "Data folder ACL tightened to the current user. I did not request elevation."
    return "I couldn't tighten the ACL without elevation, so I stopped rather than asking for admin."

def _cmd_diagnostics(store) -> str:
    import vex_diagnostics
    return vex_diagnostics.format_report(vex_diagnostics.run(store))


def _cmd_layer(arg: str) -> str:
    import vex_config, vex_audit
    parts = (arg or "").split()
    if len(parts) < 1:
        layers = vex_config.load().get("layers") or {}
        bits = [f"{k}: {'on' if (v or {}).get('enabled', True) else 'off'} ({(v or {}).get('scope')})" for k,v in layers.items()]
        return "Layers: " + "; ".join(bits)
    name = parts[0].lower()
    if name not in {"observation", "intelligence", "execution"}:
        return "Layers are observation, intelligence, and execution."
    if len(parts) == 1:
        row = (vex_config.load().get("layers") or {}).get(name) or {}
        return f"{name} is {'on' if row.get('enabled', True) else 'off'} (scope: {row.get('scope')})."
    flag = parts[1].lower() in {"on", "enable", "enabled", "true"}
    if parts[1].lower() in {"off", "disable", "disabled", "false"}:
        flag = False
    elif parts[1].lower() not in {"on", "enable", "enabled", "true"}:
        return "Say “layer observation off” or “layer execution on”."
    cfg = vex_config.load()
    cfg.setdefault("layers", {}).setdefault(name, {})["enabled"] = flag
    vex_config.save(cfg)
    try:
        vex_audit.append("permission", f"layer:{name}", ok=True, actor="operator", detail="on" if flag else "off")
    except Exception:
        pass
    return f"{name} layer is now {'on' if flag else 'off'}. I cannot flip this myself."


def _cmd_grant(arg: str, grant: bool) -> str:
    import vex_execution
    flag = (arg or "").strip().replace("permission ", "")
    if not flag:
        return "Name the permission to grant or revoke."
    result = vex_execution.grant(flag, grant, actor="operator")
    if not result.get("ok"):
        return "I could not change that permission: " + (result.get("reason") or "refused") + "."
    return f"Permission “{result.get('flag')}” is now {'granted' if grant else 'revoked'}. That came from you, not from me."

def _cmd_proposals() -> str:
    import vex_proposals
    items = vex_proposals.list_proposals(include_failed=False)
    hidden = vex_proposals.failed_count()
    if not items:
        extra = f" {hidden} failed are hidden in the panel toggle." if hidden else ""
        return "No open proposals in the box." + extra + " I can draft one, but only you can approve it."
    lines = [vex_proposals.summary_text(i) for i in items[-8:]]
    pending = sum(1 for i in items if i.get("status") == "pending")
    extra = f" {hidden} failed hidden." if hidden else ""
    return f"{pending} pending.{extra} " + " | ".join(lines)


def _cmd_proposal_act(action: str, arg: str) -> str:
    import vex_proposals
    pid = (arg or "").strip().split()[0] if (arg or "").strip() else ""
    if not pid:
        return "Name the proposal id, or pick one in the PROPOSALS panel."
    if action == "approve":
        r = vex_proposals.handle_approve(pid, actor="operator", apply_now=True, restart=False)
    elif action == "deny":
        r = vex_proposals.handle_deny(pid, actor="operator")
    else:
        r = vex_proposals.undo(pid, restart=False)
        if r.get("ok"):
            item = r.get("item") or {}
            return f"Proposal #{item.get('id') or pid} is now {item.get('status') or action}."
        return "I could not " + action + " that: " + (r.get("reason") or "refused") + "."
    return r.get("message") or (
        "I could not " + action + " that: " + (r.get("reason") or "refused") + "."
        if not r.get("ok") else f"Proposal #{pid} is now {action}."
    )

def _cmd_hunt(app, store, arg: str) -> str:
    import vex_forage
    topic = (arg or "").strip()
    if not topic:
        return "Hunt what? Say “Vex, hunt <topic>”."
    result = vex_forage.hunt(topic, autonomous=False, store=store, app=app)
    if not result.get("ok"):
        return "The hunt did not land: " + (result.get("reason") or "no prey") + "."
    facts = result.get("facts") or []
    lead = facts[0] if facts else "a page"
    return f"I hunted “{result.get('topic')}” and ate this: {lead} (source: {result.get('url')})"


def _cmd_ate(store) -> str:
    import vex_forage
    return vex_forage.what_did_you_eat(store)

def _cmd_laser(app, arg: str) -> str:
    import vex_play
    laser = getattr(app, "laser", None)
    if laser is None:
        app.laser = vex_play.Laser()
        laser = app.laser
    want = (arg or "toggle").strip().lower()
    if want == "on":
        if not laser.active():
            laser.toggle()
        try:
            app._laser_show()
        except Exception:
            pass
        return "Laser on. I will hunt that insolent little dot."
    if want == "off":
        if laser.active():
            laser.on = False
            laser.until = 0.0
        try:
            app._laser_hide()
        except Exception:
            pass
        return "Laser off. The cursor is just a cursor again."
    on = laser.toggle()
    try:
        if on:
            app._laser_show()
        else:
            app._laser_hide()
    except Exception:
        pass
    if on:
        return "Laser on. Don't blink — I pounce."
    return "Laser off. I'll go back to pretending I have self-control."


def _cmd_play_flag(arg: str) -> str:
    import vex_play
    parts = (arg or "").split()
    names = ("fling", "silk", "laser", "petting", "file_feed", "window_climb")
    if not parts:
        bits = [f"{n}: {'on' if vex_play.play_enabled(n) else 'off'}" for n in names]
        return "Play flags: " + ", ".join(bits) + ". Say “play fling off” to toggle one."
    name = parts[0].replace("-", "_")
    if name not in names:
        return "Play flags are fling, silk, laser, petting, file_feed, and window_climb."
    if len(parts) == 1:
        return f"{name} is {'on' if vex_play.play_enabled(name) else 'off'}."
    flag = parts[1].lower() in {"on", "enable", "enabled", "true"}
    if parts[1].lower() in {"off", "disable", "disabled", "false"}:
        flag = False
    elif parts[1].lower() not in {"on", "enable", "enabled", "true"}:
        return "Say “play silk off” or “play fling on”."
    r = vex_play.set_play_flag(name, flag, actor="operator")
    if not r.get("ok"):
        return "I couldn't change that."
    return f"{name} is now {'on' if flag else 'off'}."

def _cmd_propose(arg: str) -> str:
    import tools as _tools
    import vex_proposals
    text = (arg or "").strip()
    if not text or text.lower() in {"ideas", "those", "them", "it"}:
        # Lift numbered ideas out of Notes titled "Proposals" (the old mistaken path).
        filed = []
        seen: set[str] = set()
        notes = (_tools.list_notes().get("items") or []) if hasattr(_tools, "list_notes") else []
        # list_notes only returns titles; search bodies via search_notes / load.
        try:
            data = _tools._notes()
            rows = data.get("items") or []
        except Exception:
            rows = []
        bullets: list[str] = []
        for row in rows:
            title = str(row.get("title") or "")
            body = str(row.get("body") or "")
            if "proposal" not in title.lower() and "proposal" not in body.lower():
                continue
            for line in body.splitlines():
                line = line.strip()
                if not line:
                    continue
                # "1. Foo – bar" or "- Foo"
                line = __import__("re").sub(r"^(\d+[.)]\s+|[-*]\s+)", "", line).strip()
                key = line.lower()[:80]
                if key in seen or len(line) < 8:
                    continue
                seen.add(key)
                bullets.append(line)
        if not bullets:
            return "I don't have loose ideas to file. Say “Vex, propose <idea>” and I'll put it in the PROPOSALS panel."
        for line in bullets:
            title = line.split("–")[0].split("—")[0].split(" - ")[0].strip()[:80]
            r = vex_proposals.draft(title, line, "", source="operator", allow_idea=True)
            if r.get("ok"):
                filed.append(f"#{(r.get('item') or {}).get('id')} {title}")
        if not filed:
            return "I couldn't file those ideas as proposals."
        return "Filed in the PROPOSALS panel (ideas, need a diff before apply): " + "; ".join(filed)
    r = vex_proposals.draft(text[:80], text, "", source="operator", allow_idea=True)
    if not r.get("ok"):
        return "I couldn't file that proposal: " + (r.get("reason") or "refused") + "."
    item = r.get("item") or {}
    return f"Filed #{item.get('id')} in the PROPOSALS panel as an idea that needs implementation."

def _cmd_desk_note(store, arg: str) -> str:
    import vex_desk
    return vex_desk.add_note(store, arg, source="command").get("message") or "I could not file that."


def _cmd_resume(app, store) -> str:
    import vex_desk
    brief = vex_desk.build_brief(store, app)
    return brief.get("text") or "The desk is blank."


def _cmd_pin_topic(store, arg: str) -> str:
    import vex_digest
    return vex_digest.pin_topic(store, arg).get("message") or "I could not pin that."


def _cmd_unpin_topic(store, arg: str) -> str:
    import vex_digest
    return vex_digest.unpin_topic(store, arg).get("message") or "I could not unpin that."


def _cmd_topics(store) -> str:
    import vex_digest
    topics = vex_digest.list_topics(store)
    if not topics:
        return "Nothing is pinned. Say “Vex, pin topic …” — I keep up to three."
    return "Pinned topics: " + ", ".join(topics) + "."


def _cmd_refresh_digest(app, store) -> str:
    import vex_digest
    r = vex_digest.refresh(store, app, autonomous=False)
    return r.get("message") or "No digest landed."


def _cmd_watchman() -> str:
    import vex_watchman
    vex_watchman.maybe_sample(queried=True, force=True)
    alert = vex_watchman.current_alert(queried=True)
    if not alert:
        return "Watchman is quiet. Nothing has been leaning on the laptop."
    return "WATCHMAN: " + (alert.get("text") or "something is heavy on the laptop.")


def _cmd_watchman_dismiss() -> str:
    import vex_watchman
    r = vex_watchman.dismiss(actor="operator")
    return r.get("message") or r.get("reason") or "Nothing to dismiss."


def _cmd_watchman_close() -> str:
    import vex_watchman
    r = vex_watchman.approve_close(actor="operator")
    return r.get("message") or r.get("reason") or "Nothing to close."

def _cmd_movement(store, arg: str, app=None) -> str:
    import vex_movement as mv
    if (arg or "").strip().lower() in {"", "status", "show"}:
        s = mv.snapshot()
        mode = "Mesh Monkeys (erratic dash)" if s.get("mode") == mv.MODE_ERRATIC else "calm core (smooth glide)"
        return (
            f"Cruise {s['cruise_speed']:.0f}, trail {s['trail_amp']:.2f}, {mode}. "
            "Say slower, faster, trail longer, trail shorter, mesh monkeys, calm core, zero g, land, or reset movement."
        )
    r = mv.nudge(arg, store=store)
    if r.get("ok") and r.get("action") in {"mesh monkeys", "calm core", "reset"}:
        mv.schedule_visual_refresh(app)
    return r.get("message") or "I couldn't change movement."


def _cmd_focus_toggle(store, arg: str) -> str:
    import vex_focus
    on = (arg or "").strip().lower() not in {"off", "0", "false"}
    vex_focus.set_enabled(on, store)
    if on:
        return "I'll note recent window titles for “where was I”, skipping private and password-manager ones. Say “foreground off” to stop."
    return "Foreground titles are off. The resume brief will stay with desk notes only."


def _cmd_daily_toggle(store, arg: str) -> str:
    import vex_daily
    on = (arg or "").strip().lower() not in {"off", "0", "false"}
    vex_daily.set_enabled(on, store)
    if on:
        return "Daily desk card is on — at most one quiet card a day, none in quiet hours."
    return "Daily desk card is off. I won't post one unless you turn it back on."


def _cmd_daily_card(store) -> str:
    import vex_daily
    text = vex_daily.current_text(store)
    if text:
        return text
    composed = vex_daily.compose(store, queried=True)
    return composed or "Nothing to put on the daily card right now."


def _cmd_pin_folder(store, arg: str) -> str:
    import vex_folders
    r = vex_folders.pin_folder(store, arg)
    return r.get("message") or "I couldn't pin that folder."


def _cmd_unpin_folder(store) -> str:
    import vex_folders
    r = vex_folders.unpin_folder(store)
    return r.get("message") or "Folder unpinned."


def _cmd_folder_status(store) -> str:
    import vex_folders
    pin = vex_folders.current_pin(store)
    if not pin:
        return "No folder is pinned. Say “Vex, pin folder <path>” — I only search that tree, and I skip secrets."
    return f"Pinned folder: {pin}. Say “Vex, search folder <words>” to look inside."


def _cmd_search_folder(store, arg: str) -> str:
    import vex_folders
    r = vex_folders.search(store, arg)
    return r.get("message") or "Search didn't land."

def _cmd_inbox_add(store, arg: str) -> str:
    import vex_inbox
    return vex_inbox.add(store, arg).get("message") or "I could not file that note."


def _cmd_inbox_list(store) -> str:
    import vex_inbox
    return vex_inbox.format_list(vex_inbox.list_open(store), empty="No open notes. Say “Vex, note: …” to file one.")


def _cmd_inbox_find(store, arg: str) -> str:
    import vex_inbox
    hits = vex_inbox.find(store, arg)
    if not hits:
        q = (arg or "").strip()
        return f"No notes matching “{q[:60]}”." if q else "No notes yet."
    return vex_inbox.format_list(hits, empty="No notes matched.")


def _cmd_inbox_done(store, arg: str) -> str:
    import vex_inbox
    raw = (arg or "").strip()
    try:
        n = int("".join(ch for ch in raw if ch.isdigit()) or "x")
    except (TypeError, ValueError):
        return "Tell me the note number, like “Vex, done note 3”."
    return vex_inbox.done(store, n).get("message") or "I could not close that note."


def _cmd_clipboard(store, arg: str) -> str:
    import vex_clipboard
    verb = (arg or "").strip().lower()
    if verb == "off":
        vex_clipboard.set_enabled(False, store)
        return "Clipboard memory is off. I will not keep new copies. Say “clipboard on” to resume, or “clipboard clear” to wipe the history."
    if verb == "on":
        vex_clipboard.set_enabled(True, store)
        return "Clipboard memory is on. I'll keep the last 20 text copies locally, and skip anything that looks like a secret."
    if verb == "clear":
        vex_clipboard.clear(store)
        return "Clipboard history cleared."
    return "Say clipboard off, on, or clear — or “what did I copy about …” for a local search."


def _cmd_clipboard_search(store, arg: str) -> str:
    import vex_clipboard
    if not vex_clipboard.is_enabled(store) and not vex_clipboard.items(store):
        return "Clipboard memory is off and I have nothing stored."
    hits = vex_clipboard.search(store, arg)
    return vex_clipboard.format_hits(hits, arg)


def _cmd_money_pulse(store, arg: str = "") -> str:
    import vex_money
    r = vex_money.refresh(store)
    return r.get("celebrate_text") or r.get("message") or "No money pulse."


def _cmd_set_stripe_key(store, arg: str) -> str:
    import vex_money
    key = (arg or "").strip()
    if not key:
        return (
            "Paste a restricted read-only Stripe key in the phone Money card, "
            "or say “Vex, set stripe key” followed by the key. I'll encrypt it on this laptop and never print it."
        )
    return vex_money.set_key(store, key).get("message") or "I could not store that key."


def _cmd_focus_guard(store, arg: str) -> str:
    import vex_focus
    on = (arg or "").strip().lower() not in {"off", "0", "false"}
    vex_focus.set_guard_enabled(on, store)
    if on:
        return (
            "Focus guard is on. I'll nudge once in a while if you dwell in one window for about 45 minutes "
            "or hop apps rapidly — and I'll stay quiet while you're asleep, fullscreen, or have foreground tracking off."
        )
    return "Focus guard is off. I will not nudge about dwell or app-hopping. Say “Vex, focus guard on” to turn it back on."


def _cmd_voice(store, arg: str, app=None) -> str:
    import vex_voice
    a = (arg or "").strip().lower()
    if a == "off":
        vex_voice.set_enabled(False, store, app)
        return "Voice is off. I will not listen. Say “Vex, voice on” when you want push-to-talk back."
    if a == "on":
        vex_voice.set_enabled(True, store, app)
        return vex_voice.status_line(store)
    return vex_voice.status_line(store)


def _cmd_voice_wake(store, arg: str, app=None) -> str:
    import vex_voice
    on = (arg or "").strip().lower() not in {"off", "0", "false"}
    vex_voice.set_wake_enabled(on, store, app)
    if on and not vex_voice.is_enabled(store):
        return (
            "Wake phrase is on, but voice itself is off. Say “Vex, voice on” first — "
            "then I’ll listen for “hey Vex”. This keeps the model and microphone loaded, so it uses more RAM and CPU."
        )
    if on:
        return (
            "Wake phrase is on. Say “hey Vex”, then talk. This keeps the model and microphone loaded, "
            "so it uses more RAM and CPU. Say “Vex, wake phrase off” to go back to push-to-talk only."
        )
    return "Wake phrase is off. I’ll only listen when you hold Ctrl+Alt+V or Ctrl+click me."


def _cmd_set_stripe_sales_key(store, arg: str) -> str:
    import vex_sales
    key = (arg or "").strip()
    if not key:
        return (
            "Paste a separate restricted Stripe sales key (Payment Links write, Products and Prices read) "
            "in the phone Sales card, or say “Vex, set stripe sales key” followed by the key. "
            "I'll encrypt it on this laptop, keep it apart from the money-pulse read key, and never print it."
        )
    return vex_sales.set_sales_key(store, key).get("message") or "I could not store that key."


def _cmd_sales_idea(store) -> str:
    import vex_sales
    return vex_sales.sales_idea(store).get("message") or "I couldn't file a sales idea just then."


def _cmd_draft_post(store, arg: str) -> str:
    import vex_sales
    topic = (arg or "").strip()
    if not topic:
        return "Say “Vex, draft post about …” and I'll file a faceless draft on the Sales desk."
    return vex_sales.draft_post(store, topic=topic, use_brain=False).get("message") or "I couldn't draft that post."


def _cmd_sales_approve(store, arg: str) -> str:
    import vex_sales
    item_id = (arg or "").strip()
    if not item_id:
        current = vex_sales.current_item(store)
        if not current:
            return "There's no sales item waiting. Open the Sales desk and tap one, or name an id."
        return "Sales items need a single explicit tap. Say “Vex, approve sale " + str(current.get("id")) + "” to approve the current one, or use the Sales desk."
    return vex_sales.approve(store, item_id, actor="operator").get("message") or "I couldn't approve that."


def _cmd_sales_deny(store, arg: str) -> str:
    import vex_sales
    item_id = (arg or "").strip()
    if not item_id:
        return "Say “Vex, deny sale” followed by the item id, or deny it on the Sales desk."
    return vex_sales.deny(store, item_id, actor="operator").get("message") or "I couldn't deny that."


def _cmd_sales_status(store) -> str:
    import vex_sales
    return vex_sales.status_line(store)



def _cmd_help() -> str:
    return (
        "New in Batch 37: Vex, open chrome (or any Start Menu app) · open youtube · "
        "search google for … · open downloads · volume up / mute / set volume 30 · "
        "lock the pc · restart the pc / shut down the pc / sleep the pc (those three ask YES, "
        "then a 10-second cancel countdown) · PC ROUTINES (or the PC button) for saved macros "
        "· Vex, pc control off turns the feature off. Nothing leaves this PC; no new cloud calls. "
        "New in Batch 36: Vex, remember that … files a long-term fact · MEMORY opens the cabinet "
        "to view, add, edit or delete · maths, conversions, timers, reminders and to-dos run on "
        "this PC before any brain call · Vex, core (or the CORE button) shows real VEX CORE stats. "
        "New in Batch 35: memory search understands meaning, not just keywords (when the small "
        "all-minilm model is installed) · replies stream into my bubble and start faster · "
        "Vex, self check on/off (re-reads factual answers; off by default) · Vex, semantic search on/off. "
        "Batch 34: Vex, remember: … · Vex, what do you know about … (answered by the local brain from my memory index) · "
        "Vex, forget … · Vex, memory status · Vex, memory folder on/off · "
        "Vex, briefing now · Vex, briefing at 7 · Vex, briefing off/on · "
        "Vex, routines · Vex, approve routine N · Vex, drop routine N · Vex, run routine N · Vex, learning off/on. "
        "Batch 33: tap TALK on the desktop menu or the phone for a 30-second "
        "listen, then I run what you said (several commands if you pause or say “then”). "
        "Hold Ctrl+Alt+V or Ctrl+click me for push-to-talk, as before. "
        "New in Batch 32: Vex, zero g (or zero gravity) starts a weightless drift · "
        "Vex, land eases out of it. A ZERO-G button is on the phone movement card. "
        "Batch 31: Vex, queue shows pending rate-limit retries · "
        "Vex, clear queue drops them (proposals themselves stay). "
        "When a cloud or API call is rate-limited I say when I'll retry, and chat falls back to the local qwen2.5:1.5b when I can. "
        "Batch 30: Vex, skin squid (default) · Vex, skin classic (fox). "
        "Batch 29: Vex, code: <ask> drafts code (copied, never run) · "
        "Vex, copy: <brief> files faceless sales copy on the Sales desk (never sent). "
        "Cloud models need ollama signin; I fall back to the local 1.5B model when I can. "
        "Also from Batch 28: update / rollback · local brain on/off · backup now / restore · plugins. "
        "See README.txt in the Vex folder for the full list."
    )


def _schedule_restart(app, delay_ms: int = 1500) -> None:
    root = getattr(app, "root", None)
    if root is None or not hasattr(root, "after"):
        return

    def _go() -> None:
        # Watchdog relaunches as long as quit.flag is not written.
        try:
            import os as _os
            _os._exit(0)
        except Exception:
            pass

    try:
        root.after(max(200, int(delay_ms)), _go)
    except Exception:
        pass


def _cmd_update(app, arg: str) -> str:
    import vex_update
    if (arg or "") == "status":
        return vex_update.status_line()
    result = vex_update.apply_update()
    if result.get("ok") and result.get("restart"):
        _schedule_restart(app)
    return str(result.get("message") or vex_update.status_line())


def _cmd_update_rollback(app) -> str:
    import vex_update
    result = vex_update.rollback_last(reason="operator")
    if result.get("ok") and result.get("restart"):
        _schedule_restart(app)
    return str(result.get("message") or "Nothing to roll back.")




def _cmd_zero_g(app, arg: str) -> str:
    import vex_movement as mv
    verb = (arg or "start").strip().lower() or "start"
    r = mv.command_zero_g(app, verb)
    return r.get("message") or "I couldn't start zero-g."


def _cmd_queue() -> str:
    import vex_budget
    status = vex_budget.status_line()
    rows = vex_budget.queued_tasks()
    if not rows:
        return status or "No pending rate-limit retries."
    lines = []
    if status:
        lines.append(status + ".")
    else:
        lines.append("Pending rate-limit retries:")
    for row in rows:
        title = (row.get("title") or row.get("kind") or "task").strip() or "task"
        kind = str(row.get("kind") or "")
        when = row.get("next_at")
        try:
            clock = vex_budget.format_retry_clock(float(when)) if when else ""
        except (TypeError, ValueError):
            clock = ""
        attempts = int(row.get("attempts") or 0)
        bit = f"- {title}"
        if kind and kind not in title:
            bit += f" ({kind})"
        if clock:
            bit += f", retrying at {clock}"
        if attempts:
            bit += f", attempt {attempts}"
        lines.append(bit)
    lines.append("Say Vex, clear queue to drop these. Approved proposals stay on file.")
    return "\n".join(lines)


def _cmd_clear_queue() -> str:
    import vex_budget
    n = vex_budget.clear_queue()
    if n <= 0:
        return "The retry queue was already empty. Approved proposals are untouched."
    if n == 1:
        return "Cleared 1 pending retry. Approved proposals are still on file."
    return f"Cleared {n} pending retries. Approved proposals are still on file."


def _cmd_skin(store, arg: str, app=None) -> str:
    import art
    verb = (arg or "status").strip().lower()
    if verb in {"squid", "classic", "fox"}:
        skin = art.set_skin(verb, store)
        try:
            redraw = getattr(app, "redraw", None)
            if callable(redraw):
                redraw(force=True)
        except Exception:
            pass
        if skin == "classic":
            return "Classic fox skin on. Say Vex, skin squid to switch back."
        return "Squid skin on — dome, eye cluster, tentacles. Say Vex, skin classic for the fox."
    skin = art.current_skin(store)
    if skin == "classic":
        return "Skin: classic fox. Say Vex, skin squid to use the cephalopod."
    return "Skin: squid (default). Say Vex, skin classic for the fox."


def _cmd_local_brain(store, arg: str) -> str:
    import vex_ollama
    verb = (arg or "status").strip().lower()
    if verb == "on":
        vex_ollama.set_enabled(True, store)
        line = vex_ollama.status_line(store)
        if not vex_ollama.is_reachable():
            line = line + " " + vex_ollama.install_hint()
        return line
    if verb == "off":
        vex_ollama.set_enabled(False, store)
        return vex_ollama.status_line(store)
    return vex_ollama.status_line(store)


def _cmd_backup_password(store, arg: str) -> str:
    import vex_backup
    return vex_backup.set_password(store, arg).get("message") or "Done."


def _cmd_backup_target(arg: str) -> str:
    import vex_config
    path = (arg or "").strip().strip('"')
    if not path:
        return "Give a folder path: Vex, backup target D:\\\\VexBackups"
    cfg = vex_config.load()
    cfg.setdefault("backup", {})["target"] = path
    vex_config.save(cfg)
    return f"Backup target set to {path}."


def _cmd_backup_now(store) -> str:
    import vex_backup
    return vex_backup.backup_now(store).get("message") or "Backup finished."


def _cmd_backup_restore(store, arg: str) -> str:
    import vex_backup
    rows = vex_backup.list_backups()
    if not rows:
        return "There are no backups in the target folder yet."
    token = (arg or "").strip().lower()
    chosen = rows[0]
    if token and token not in {"latest", "last", "backup"}:
        for path in rows:
            if token in path.name.lower():
                chosen = path
                break
        else:
            names = ", ".join(p.name for p in rows[:7])
            return f"I could not match that backup. I have: {names}"
    password = vex_backup.load_password(store)
    if not password:
        return "Set the backup password first so I can decrypt the archive: Vex, set backup password."
    dest = vex_backup._save_dir() / "restore-staging"
    result = vex_backup.restore(chosen, dest, password=password)
    if not result.get("ok"):
        return str(result.get("message") or "Restore failed.")
    return str(result.get("message")) + " Look in restore-staging, then copy what you need, or ask me to apply it after you have checked it."


def _cmd_plugins() -> str:
    import vex_plugins
    vex_plugins.load_plugins()
    rows = vex_plugins.plugins()
    if not rows:
        return "No plugins in the plugins folder. See plugins/README.txt and plugins/example_hello.py."
    lines = []
    for row in rows:
        if row.get("enabled"):
            lines.append(f"• {row['name']} (loaded)")
        else:
            err = row.get("error") or "disabled"
            lines.append(f"• {row['name']} (disabled: {err})")
    return "Plugins:\n" + "\n".join(lines)


def _cmd_plugin(verb: str, rest: str) -> str:
    import vex_plugins
    result = vex_plugins.handle_command(verb, rest)
    if not result:
        return "That plugin command is not loaded."
    return str(result.get("text") or "Done.")


def _cmd_assist_code(arg: str) -> str:
    import vex_assist
    return vex_assist.code_help(arg).get("message") or "Done."


def _cmd_assist_copy(store, arg: str) -> str:
    import vex_assist
    return vex_assist.sales_copy(arg, store=store).get("message") or "Done."
