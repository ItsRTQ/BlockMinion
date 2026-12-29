"""Local, bilingual gameplay review of proposals. These are checks to run, never test evidence."""
from __future__ import annotations

import re

from .creative import DecisionConflict, _has, _proposal_text, _words

_XP = r"xp|experience(?! of\b)|experiencia(?! de (?:usar|jugar)\b)"
_REPLACE = (r"(?:replac\w*|remov\w*|overrid\w*|reemplaz\w*|sustitu\w*|elimin\w*) "
            r"(?:\w+ ){0,4}(?:xp|experience|experiencia)"
            r"(?! (?:loss|penalt\w*|drops?|costs?|on death|al morir|por muerte))")
_TRACK = r"(?:rpg|xp|experience|experiencia|levels?|leveling|progres\w*|niveles|track)"
_SEPARATE = r"(?:parallel|separate(?:ly)?|independent(?:ly)?|paralel\w*|aparte|independiente|separad\w*)"
_PARALLEL = rf"{_SEPARATE} {_TRACK}|{_TRACK} (?:is |stays |por |queda |es )?{_SEPARATE}"
_KEEP_VANILLA = (r"(?:keep|preserv\w*|conserv\w*|manten\w*) (?:minecraft|vanilla) (?:xp|experience)"
                 r"|(?:keep|preserv\w*|conserv\w*|manten\w*) (?:la )?(?:xp|experiencia) (?:vanilla|de minecraft)")
_ANVIL = r"anvils?|yunques?|repairs?|reparaciones|reparar"
_ENCHANT = r"enchant(?:ing|ment|ments|ing table)?|encantar|encantamientos?"
_GRIND = r"grindstones?|disenchant\w*|afiladoras?|piedras? de afilar|desencant\w*"
_DEATH = r"death|dying|respawn\w*|morir|muerte|reaparec\w*"
_ABILITY = r"abilit(?:y|ies)|powers?|spells?|barriers?|habilidad(?:es)?|poderes?|hechizos?|barreras?"
_COOLDOWN = r"(?:item)?cooldowns?|getcooldowns|enfriamiento|recarga"
_SHIELD = r"shields?|blocking|escudos?|bloqueo"
_STACK = (r"(?:effects?|bonuses|buffs?|boosts?|barriers?|efectos?|bonificaciones?|barreras?) "
          r"(?:can |will |se )?(?:stacks?|acumula\w*|apila\w*)|(?:stack(?:ing)?|acumula\w*|apila\w*) "
          r"(?:the |los )?(?:effects?|buffs?|bonuses|boosts?|barriers?|efectos?|bonificaciones?|barreras?)")
_REWARD = r"refund\w*|rewards?|reembols\w*|devuelv\w*|recompensas?"
_SWAP = r"swapping|swaps?|dropping|reconnect\w*|relog\w*|cambiar de mano|reconectar|soltar"
_RESET = r"resets?|restarts?|reinicia\w*|bypasses|bypass"
_SWAP_RESET = (rf"(?:{_SWAP}) (?:\w+ ){{0,4}}(?:{_RESET})|"
               rf"(?:{_RESET}) (?:the |a )?(?:cooldown )?(?:on|by|when|after|al|tras) (?:\w+ ){{0,3}}(?:{_SWAP})")
# A feature title such as "Alien Shield cooldown" names the topic, not the scope of the timer.
_LOCK = (r"itemcooldowns?|getcooldowns|(?:item(?:[ -]wide)?|shield[ -]wide)[ -]cooldowns?|"
         r"(?:whole|entire|vanilla) shield cooldowns?|"
         r"(?:vanilla |minecraft )?cooldown on (?:the |an? )?(?:(?:whole|entire|alien) )?shield(?!['’]s| (?:barrier|ability|power|skill))|"
         r"recarga del (?:objeto|escudo)|(?:disable\w*|prevent\w*|stop\w*|lock\w*) (?:normal )?blocking|"
         r"impide bloquear")
_CURRENCY = r"coins?|monedas?|currency|dinero"
_PAYOUT = r"(?:return|refund|give|award|drop|grant|devuelv|otorga|reembols)\w*"
_AMOUNT = r"([+-]?\d+(?:[.,]\d+)?)"
_IN_KIND = r"lapis\w*|materials?|materiales|free|gratis|sin coste|no cost"
_UNBOUNDED = r"unlimited|without (?:a )?limit|indefinitely|sin limite|indefinidamente|infinit\w*"


def _clauses(text):
    # Keep decimal amounts together but separate unrelated sources and sinks.
    return re.split(r"[.,](?!\d)|[;!?\n]|\b(?:and|y|while|mientras)\b", text)


def _xp_payment(text, *, reply=False):
    """Only a payment for the affected stations can answer the XP cost question."""
    rules = " ".join(c for c in _clauses(text) if _has(_ANVIL + "|" + _ENCHANT, c))
    if reply:
        # A short reply can omit the stations already named in our question.
        short = r"(?:(?:use|spend|charge|only|usa\w*|solo|gasta\w*|a|una|separate|aparte|the) )*"
        option = rf"(?:{_IN_KIND}|{_CURRENCY})"
        if re.fullmatch(rf"{short}{option}(?: (?:and|y) {option})?(?: only| aparte)?", text.strip(". ")):
            rules = text
    currency, materials = _has(_CURRENCY, rules), _has(_IN_KIND, rules)
    if currency and materials:
        return "mixed"
    return "b" if currency else "a" if materials else None


def _grindstone_rules(text):
    # "Pay to use a grindstone" is a fee. Only a station paying out is a reward.
    text = re.sub(rf"\b({_GRIND}) (?:pays?|paga\w*)\b", r"\1 returns", text)
    # Preserve a second verb sharing the station as its subject.
    text = re.sub(rf"\b(?:and|y) (?={_PAYOUT}\b)", "", text)
    return "\n".join(c for c in _clauses(text) if _has(_GRIND, c))


def _partial_refund(text, grindstone):
    """Accept one clear rate or one comparable pair. Never infer conversions."""
    def amounts(pattern, source):
        return {float(n.replace(",", ".")) for n in re.findall(pattern, source)}

    percent = amounts(rf"\b{_PAYOUT} (?:only |solo )?{_AMOUNT} *% (?:of|de)\b", grindstone)
    refunds = amounts(rf"\b{_PAYOUT} (?:only |solo )?{_AMOUNT} (?:coins?|monedas?)\b", grindstone)
    if percent:
        return not refunds and len(percent) == 1 and 0 < next(iter(percent)) < 100
    if refunds:
        prices = amounts(rf"\b(?:enchant(?:ing)?|encantar) (?:costs?|for|cuesta|por) {_AMOUNT} (?:coins?|monedas?)\b", text)
        prices |= amounts(rf"\b(?:pay|spend|paga\w*|gasta\w*) {_AMOUNT} (?:coins?|monedas?) "
                          r"(?:to|for|para|por) (?:enchant(?:ing)?|encantar)\b", text)
        return len(refunds) == len(prices) == 1 and 0 < next(iter(refunds)) < next(iter(prices))
    return _has(r"partial|part of|less than|portion|parte de|fraccion", grindstone)


def _cycle(proposal, mod_id):
    """Prove a net gain on an exact single-input recipe or a pair of inverse recipes.

    Skip fuel costs, tags, mixed ingredients and malformed data. Spec validation owns those.
    """
    def canonical(value):
        if not isinstance(value, str):
            return ""
        value = value.strip()
        if not value or value.startswith("#"):
            return ""
        return value if ":" in value else f"{mod_id}:{value}"

    conversions = {}
    rows = proposal.get("recipes")
    for row in rows if isinstance(rows, (tuple, list)) else ():
        if not isinstance(row, dict) or row.get("kind") not in ("shaped", "shapeless"):
            continue
        if row["kind"] == "shaped":
            key, pattern = row.get("key"), row.get("pattern")
            if not isinstance(key, dict) or not isinstance(pattern, (list, tuple)) or len(pattern) > 3:
                continue
            if any(not isinstance(line, str) or len(line) > 3 for line in pattern):
                continue
            inputs = [key.get(c) for line in pattern for c in line if c != " "]
        else:
            inputs = row.get("ingredients")
        result, count = canonical(row.get("result")), row.get("count", 1)
        if (not result or type(count) is not int or not 1 <= count <= 64
                or not isinstance(inputs, (list, tuple)) or not 1 <= len(inputs) <= 9):
            continue
        source = canonical(inputs[0])
        if not source or any(canonical(value) != source for value in inputs):
            continue
        if result == source and count > len(inputs):
            return True
        if any(count * returned > used * len(inputs) for used, returned in conversions.get((result, source), ())):
            return True
        conversions.setdefault((source, result), []).append((len(inputs), count))
    return False


def _positive(text):
    # Do not turn reminders like "never reset on swap" or "avoid item cooldowns"
    # into proposed rule changes. Preserve separate clauses after a contrast.
    return re.sub(r"\b(?:do not|(?:do|does|ca|wo|is)n['’]t|cannot|never|not|avoid|prevent\w*|without|no|sin|evit\w*|nunca)\b"
                  r".*?(?=[.,;!?\n]|\b(?:but|pero|instead)\b|$)", " ", text)


def review(proposal: dict) -> list[dict]:
    """Recompute from gameplay fields only. Ignore any supplied verdict, approval or review."""
    text = _words("\n".join(_proposal_text(proposal, include_checks=True)))
    checks = []

    def add(key, why, check):
        checks.append({"id": key, "why": list(why), "check": list(check)})

    xp = _has(_XP, text)
    positive = _positive(text)
    if xp and _has(_PARALLEL, positive) and not _has(_REPLACE, positive):
        add("progression", ("Two kinds of progress may share a reward.", "Una recompensa podría contar para dos progresiones."),
            ("Check that vanilla XP spending leaves RPG levels intact.", "Comprueba que gastar XP vanilla no baje el nivel RPG."))
    if xp or _has(r"anvils?|yunques?", text):
        add("anvil", ("Repairs and renaming can spend levels.", "Reparar y renombrar puede gastar niveles."),
            ("Try an anvil with and without enough levels.", "Prueba el yunque con y sin niveles suficientes."))
    if xp or _has(_ENCHANT, text):
        add("enchanting", ("Enchanting depends on available levels.", "Encantar depende de los niveles disponibles."),
            ("Check the level requirement and the actual cost.", "Comprueba el nivel requerido y el coste real al encantar."))
    if xp or _has(_GRIND, text):
        add("grindstone", ("Disenchanting can return XP.", "Desencantar puede devolver XP."),
            ("Repeat enchanting and grinding. Check for free rewards.", "Repite el ciclo de encantar y desencantar. Busca recompensas gratis."))
    if xp or _has(_DEATH, text):
        add("death", ("Death can change what a player keeps.", "Morir puede cambiar lo que conserva el jugador."),
            ("Respawn and collect drops. Check for losses or duplicates.", "Reaparece y recoge el botín. Comprueba pérdidas y duplicados."))
    if _cycle(proposal, proposal.get("mod_id", "")):
        add("crafting_gain", ("A crafting loop produces more than it consumes.", "Un ciclo de fabricación produce más de lo que consume."),
            ("Repeat the recipe cycle and count the surplus.", "Repite el ciclo y cuenta el excedente."))
    elif _has(_REWARD + r"|duplicat\w*|duplicar|recycl\w*|recicla\w*", text):
        add("rewards", ("Players may repeat a reward.", "Una recompensa podría repetirse."),
            ("Repeat the action. Check inputs and rewards for duplication.", "Repite la acción. Comprueba que no se dupliquen recursos."))
    ability = _has(_ABILITY, text)
    timer = _has(_COOLDOWN, text)
    if _has(_SHIELD, text) and (timer or ability):
        add("blocking", ("A shield timer can also disable blocking.", "Una espera del escudo puede impedir el bloqueo."),
            ("Try normal blocking during recharge and after an axe hit.", "Prueba el bloqueo durante la recarga y tras un golpe de hacha."))
    if ability or timer or _has(_SWAP, text):
        add("swapping", ("Changing hands or reconnecting can reset limits.", "Cambiar de mano o reconectar puede reiniciar los límites."),
            ("Swap copies, drop the item and reconnect during use.", "Alterna entre copias, suelta el objeto y vuelve a conectarte durante el uso."))
    if ability or _has(_STACK, text):
        add("stacking", ("Repeated effects may add up.", "Los efectos repetidos podrían acumularse."),
            ("Combine two sources and check expiry and total strength.", "Combina dos fuentes y comprueba la duración y potencia total."))
    if ability or timer or _has(r"damage|durability|durabilidad|dano|cooldown|regener\w*|invulnerab\w*", text):
        add("balance", ("Power depends on cost and uptime.", "La potencia depende del coste y la duración."),
            ("Compare repeated use with ordinary gear, including the downtime.", "Compara el uso repetido con equipo normal, incluyendo el tiempo de espera."))
    return checks


# Only a concrete trade-off needs an interruption. A QA reminder alone never triggers one.
_XP_USE = (
    ("Anvils and enchanting normally use levels. What should players spend instead?",
     "Use materials and lapis only. Renaming is free.", "Use a separate spendable currency for repairs and enchanting."),
    ("El yunque y la mesa de encantamientos usan niveles. ¿Qué se gastará ahora?",
     "Solo materiales y lapislázuli. Renombrar es gratis.", "Una moneda aparte para reparar y encantar."),
)
_REFUNDS = (
    ("Players could earn rewards by enchanting and disenchanting repeatedly. What should a grindstone return?",
     "Remove enchantments without a reward.", "Refund only part of what the player paid."),
    ("Repetir encantamientos podría generar recompensas infinitas. ¿Qué devolverá la piedra de afilar?",
     "Quitar encantamientos sin recompensa.", "Devolver solo parte de lo pagado."),
)
_RETAIN = (
    ("Keeping XP and dropping it on death can duplicate progress. Which rule should apply?",
     "Keep XP without dropping it.", "Drop only the XP lost on death."),
    ("Conservar y soltar XP al morir puede duplicarla. ¿Qué prefieres?",
     "Conservar la XP sin soltarla.", "Soltar solo la XP perdida al morir."),
)
_BLOCK = (
    ("Cooling down the entire shield also prevents blocking. What should recharge?",
     "Only the ability goes on cooldown. Keep normal blocking available.", "The whole shield. Disable blocking while it recharges."),
    ("La recarga del escudo completo también impide bloquear. ¿Qué debería recargarse?",
     "Solo la habilidad. Mantener el bloqueo normal.", "Todo el escudo. Impedir el bloqueo durante la recarga."),
)
_SWAP_LIMIT = (
    ("Players could bypass the wait by switching items or reconnecting. How should the cooldown work?",
     "Keep one cooldown per player across copies and reconnects.", "Allow the reset as proposed."),
    ("Cambiar de objeto o reconectar podría evitar la espera. ¿Cómo funcionará la recarga?",
     "Una recarga por jugador incluso al cambiar de copia o reconectar.", "Permitir el reinicio propuesto."),
)
_STACK_LIMIT = (
    ("Repeating this effect could make it stronger without limit. How should it stack?",
     "Keep a single active effect.", "Allow unlimited stacking."),
    ("Repetir este efecto podría aumentar su fuerza sin límite. ¿Cómo se acumulará?",
     "Mantener un solo efecto activo.", "Permitir la acumulación sin límite."),
)
_SURPLUS = (
    ("Repeating this recipe cycle creates extra items. Is that intentional?",
     "Adjust the output so the cycle cannot multiply items.", "Keep the extra items as a reward."),
    ("Repetir este ciclo de fabricación crea objetos extra. ¿Es intencional?",
     "Ajustar el resultado para evitar la multiplicación.", "Mantener los objetos extra como recompensa."),
)


def decision(proposal, requests, answers, spanish, *, mod_id=""):
    """Return one choice, or reject a proposal still in conflict with an answered choice."""
    text = _words("\n".join(_proposal_text(proposal)))
    positive = _positive(text)
    creator = [_words(t) for t in requests]

    def selected(labels):
        for request in reversed(creator):
            for _, a, b in labels:
                if request in (_words(a), _words(b)):
                    return "a" if request == _words(a) else "b"
            if labels == _XP_USE:
                method = _xp_payment(_positive(request), reply=not unresolved(_XP_USE))
                if method in ("a", "b"):
                    return method
            if labels == _BLOCK:
                if _has(r"(?:keep|allow|preserve|maintain) (?:normal |regular )?(?:shield )?blocking|"
                        r"(?:not|don['’]t|never|without) (?:disable|disabling|prevent|lock) (?:normal )?blocking|"
                        r"(?:normal )?blocking (?:stays?|remains?) (?:available|usable)|"
                        r"(?:manten\w*|conserv\w*) (?:el )?bloqueo|(?:no|sin) (?:impedir|desactivar) (?:el )?bloqueo",
                        request):
                    return "a"
                if _has(r"disable (?:normal )?blocking|lock the shield|impedir el bloqueo", _positive(request)):
                    return "b"
        return None

    def unresolved(labels):
        return not any(a["question"] in {pair[0] for pair in labels} for a in answers)

    def conflict(labels):
        option = selected(labels)
        if not option:
            raise DecisionConflict("La propuesta todavía presenta el mismo riesgo. Pide una revisión que respete tu respuesta."
                                   if spanish else "The plan still has the same risk. Ask for a revision that follows your answer.")
        rule = labels[int(spanish)][1 if option == "a" else 2]
        raise DecisionConflict(("La propuesta contradice tu decisión. Pide una revisión que respete esta regla. "
                                if spanish else "The plan conflicts with your choice. Ask for a revision that follows this rule. ") + rule)

    def needs_choice(labels, *, allow_b=True):
        # Called only when the actual risk is still present. A custom answer may
        # resolve it through a revised proposal, but silence never accepts it.
        if allow_b and selected(labels) == "b":
            return False
        if unresolved(labels):
            return True
        conflict(labels)

    from .creative import _XP as xp_choices
    replace = _has(_REPLACE, positive)
    separate = _has(_PARALLEL, positive) and _has(_XP, positive)
    if _has(_XP, text):
        intent = next(("replace" if _has(_REPLACE, t) else "separate"
                       for t in map(_positive, reversed(creator))
                       if _has("|".join((_REPLACE, _PARALLEL, _KEEP_VANILLA)), t)), None)
        if (replace and intent == "separate") or (separate and not replace and intent == "replace"):
            raise DecisionConflict("La propuesta no respeta tu elección sobre la XP de Minecraft. Pide una revisión."
                                   if spanish else "The plan conflicts with your choice about Minecraft XP. Ask for a revision.")
        if (not intent and unresolved(xp_choices)
                and (replace or (separate and _has(_XP, " ".join(creator))))):
            return xp_choices
    if replace:
        payment = selected(_XP_USE)
        if unresolved(_XP_USE) and not payment and not any(_xp_payment(_positive(line)) for line in creator):
            return _XP_USE
        proposed = _xp_payment(positive)
        if (payment == "a" and proposed in ("b", "mixed")) or (payment == "b" and proposed not in ("b", "mixed")):
            conflict(_XP_USE)

    grindstone = _grindstone_rules(positive)
    if grindstone:
        currency = _has(_CURRENCY, grindstone)
        payout = re.search(rf"\b{_PAYOUT} (?:\w+ ){{0,4}}(?:{_AMOUNT} *)?(?:%|(?:{_XP}|{_CURRENCY})\b)", grindstone)
        if payout and selected(_REFUNDS) == "a":
            conflict(_REFUNDS)
        paid_fraction = _partial_refund(positive, grindstone)
        free_enchanting = _has(r"(?:enchant\w*|encantar) (?:is |for )?(?:free|gratis)|free enchanting", positive)
        if (payout and (currency or "%" in grindstone or _has(r"free|gratis|unlimited|infinite|sin limite", positive))
                and (free_enchanting or not paid_fraction)):
            if needs_choice(_REFUNDS, allow_b=False):
                return _REFUNDS

    if (_has(_DEATH, positive) and _has(_XP, positive)
            and _has(r"(?:keep\w*|retain\w*|conserv\w*|mantien\w*) (?:\w+ ){0,3}(?:" + _XP + ")", positive)
            and _has(r"(?:drops?|dropping|suelta\w*|soltar) (?:\w+ ){0,3}(?:xp|experience|experiencia|orbs?|orbes)", positive)
            and not _has(r"only (?:the )?(?:xp )?lost|solo (?:la )?xp perdida", positive)):
        if needs_choice(_RETAIN, allow_b=False):
            return _RETAIN

    if _has(_COOLDOWN, positive):
        # "Cooldown for the shield barrier" is compatible. Only flag direct evidence
        # of locking the item's normal action. Axe disables are a separate mechanic.
        # Keep qualified names like Player.getCooldowns() within their clause.
        item_timer = any(_has(_LOCK, clause) and not _has(
            r"independent (?:of|from)|separate from|decoupled from|apart from|separad\w* de|"
            r"(?:axe|hacha) (?:disabl\w*|only)|only for (?:the )?(?:axe|hacha)", clause)
            for clause in re.split(r"\.(?!\w)|[;!?\n]", positive))
        if item_timer and _has(_SHIELD, text) and _has(_ABILITY, text + "\n" + "\n".join(creator)):
            if needs_choice(_BLOCK):
                return _BLOCK
        if _has(_SWAP_RESET, positive) and needs_choice(_SWAP_LIMIT):
            return _SWAP_LIMIT
    if any(_has(_STACK, _positive(clause)) and _has(_UNBOUNDED, clause)
           for clause in re.split(r"[.;!?\n]", text)):
        if needs_choice(_STACK_LIMIT):
            return _STACK_LIMIT
    if _cycle(proposal, mod_id) and needs_choice(_SURPLUS):
        return _SURPLUS
    return None
