"""Small, version-pinned planning references. See docs/ARCHITECTURE.md for evidence."""
from __future__ import annotations

import re


# Topic matching selects notes only. It never makes a gameplay decision or grants an action.
_NOTES = (
    (r"shields?|escudos?|barriers?|barreras?|cooldowns?|enfriamiento",
     "ItemCooldowns tracks an item type, not an individual ability. For a power on a usable item, "
     "keep the normal action available unless the creator wants it locked too. Check axe disables "
     "separately on shields. Test swapping hands, duplicates, dropping, and reconnecting. "
     "For partial protection, distinguish blocking, armor and existing absorption. ALLOW_DAMAGE "
     "can cancel an entire hit and AFTER_DAMAGE observes nonfatal damage after the fact."),
    (r"xp|exp|experience(?! of\b)|experiencia(?! de (?:usar|jugar)\b)|enchant(?:ing|ments?)?|encantamientos?|anvils?|yunques?|grindstones?|afiladoras?",
     "Distinguish an independent progression track from changing vanilla XP. If replacing XP, account "
     "for levels spent at the anvil and enchanting table, XP returned by the grindstone, and death. "
     "Check for repeatable refund loops. Do not silently introduce a currency or remove a cost."),
    (r"right[ -]?click(?:ing)?|clic derecho|off[ -]?hand|mano secundaria|sneak(?:ing)?|agachar\w*|shields?|escudos?",
     "UseItemCallback and UseBlockCallback run before spectator checks. Check which hand acts, "
     "sneaking and interaction with blocks. Preserve placement and ordinary use when an ability "
     "cannot activate. Avoid duplicate activations from both hands."),
    (r"craft\w*|recipes?|refund\w*|rewards?|recetas?|fabricar|recompensas?|reembols\w*",
     "Count inputs and outputs across crafting, recycling and rewards. Check whether repeating a cycle "
     "duplicates items, XP or currency. Include any fuel or durability costs. Ask before changing a payout."),
    (r"abilities|ability|habilidad(?:es)?|cooldowns?|enfriamiento|multiplayer|multijugador|powers?|poder(?:es)?",
     "For shared gameplay, validate triggers and costs on the server. Keep client effects separate. "
     "Consider ServerTickEvents for timers. Decide what persists on death and reconnect only when relevant."),
)


def instructions(store, pid, *, draft):
    """Use the creator's current request, including short replies to a preceding decision."""
    if draft:
        request = store.project(pid)["spec"]["idea"]
    else:
        from .chat import current_plan
        from .creative import _proposal_text

        parts = []
        for message in reversed(store.chat_messages(pid, 24)):
            if message["role"] == "user":
                parts.append(message["text"])
            elif parts and not message["meta"].get("choice"):
                break
        # A follow-up such as "Review that plan for conflicts" often names no feature.
        # Select references from the pending proposal without treating it as a user answer.
        pending = current_plan(store, pid)
        if pending and not pending.get("launched"):
            parts.extend(_proposal_text(pending, include_checks=True))
        request = " ".join(parts)
    # Match @alien_shield as two words, without copying any chat data into the notes.
    words = request.casefold().replace("_", " ")
    notes = [note for pattern, note in _NOTES if re.search(r"\b(?:" + pattern + r")\b", words)]
    if not notes:
        return ""
    return (
        "\n\n## Minecraft Java 1.21.1 / Fabric planning notes\n"
        "Check applicable conflicts before proposing the design. These notes are not requests. "
        "Keep technical checks in acceptance criteria. Ask only about unresolved gameplay trade-offs, "
        "one at a time. Do not claim to have inspected code or tested the result.\n- "
        + "\n- ".join(notes) + "\n"
    )
